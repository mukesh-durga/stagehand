import { expect, test } from "@playwright/test";

import { cli } from "./stack";
import { agent, apiCreateRun, apiCreateWorkflow, apiSignup, edge, node, signInUI } from "./support";

const GRAPH = {
  nodes: [node("in", "input", 0), agent("private_step", 250, 0), node("out", "output", 500)],
  edges: [edge("in", "private_step"), edge("private_step", "out")],
};

test("@smoke tenant isolation: another account cannot see or open someone else's workflow or run", async ({ browser }) => {
  const owner = await apiSignup("owner");
  const wf = await apiCreateWorkflow(owner, "Owner's confidential flow", GRAPH);
  const run = await apiCreateRun(owner, wf.id, { query: "secret plans" });

  const context = await browser.newContext();
  const page = await context.newPage();
  const intruder = await apiSignup("intruder");
  await signInUI(page, intruder);

  await page.goto("/workflows");
  await expect(page.getByRole("heading", { name: /workflows/i }).first()).toBeVisible();
  await expect(page.getByText("Owner's confidential flow")).toHaveCount(0);

  await page.goto(`/runs/${run.id}`);
  await expect(page.getByText("Run not found")).toBeVisible();
  await expect(page.getByText("secret plans")).toHaveCount(0);

  await page.goto(`/workflows/${wf.id}/builder`);
  await expect(page.getByText(/not found/i)).toBeVisible();
  await expect(page.locator(".react-flow__node")).toHaveCount(0);

  await page.goto("/runs");
  await expect(page.getByText(run.id)).toHaveCount(0);
  await context.close();
});

test("administrative access: platform queue and workers are admin-only, and admins still cannot read other tenants' runs", async ({ page }) => {
  const tenant = await apiSignup("tenant");
  const wf = await apiCreateWorkflow(tenant, "Tenant flow", GRAPH);
  const run = await apiCreateRun(tenant, wf.id);

  const operator = await apiSignup("operator");
  await signInUI(page, operator);
  await page.goto("/ops");
  await expect(page.getByText(/visible to administrators only/)).toBeVisible();
  await expect(page.getByText("Queue (all tenants)")).toHaveCount(0);

  // Roles change only through the operator CLI, never through the API.
  cli(["set-role", operator.email, "admin"]);
  await page.reload();
  await expect(page.getByText("Queue (all tenants)")).toBeVisible();
  await expect(page.getByText(/^Workers \([1-9]\d* live\)$/)).toBeVisible();

  // Admin is a platform role, not a key to tenants' data.
  await page.goto(`/runs/${run.id}`);
  await expect(page.getByText("Run not found")).toBeVisible();
});

/**
 * Phase 27: authorization under concurrency, against the real server and
 * Postgres. An intruder fires every object-id route in parallel (480
 * requests) while the owner is changing the same workflow and starting runs.
 * Each intruder request must be a 404, and none may change owner data.
 */
test("@smoke authorization holds under concurrent foreign requests while the owner mutates", async () => {
  const { API_URL } = await import("./stack");
  const owner = await apiSignup("race-owner");
  const intruder = await apiSignup("race-intruder");
  const wf = await apiCreateWorkflow(owner, "Owner flow v0", GRAPH);
  const run = await apiCreateRun(owner, wf.id, { query: "owner input" });

  const req = (token: string, method: string, path: string, body?: unknown) =>
    fetch(`${API_URL}${path}`, {
      method,
      headers: { "content-type": "application/json", authorization: `Bearer ${token}` },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  const probes: [string, string, unknown?][] = [
    ["GET", `/workflows/${wf.id}`], ["PUT", `/workflows/${wf.id}`, { name: "pwned" }],
    ["DELETE", `/workflows/${wf.id}`], ["GET", `/workflows/${wf.id}/versions`],
    ["POST", `/workflows/${wf.id}/run`, { input: {} }], ["GET", `/runs/${run.id}`],
    ["POST", `/runs/${run.id}/replay`], ["GET", `/runs/${run.id}/trace`], ["GET", `/runs/${run.id}/nodes`],
    ["POST", `/runs/${run.id}/eval`, { eval_types: ["latency"] }], ["POST", `/runs/${run.id}/cancel`],
    ["GET", `/runs/${run.id}/tool-receipts`],
  ];
  const intruderCalls = Array.from({ length: 40 }, () =>
    probes.map(([m, p, b]) => req(intruder.token, m, p, b).then((r) => `${m} ${p} ${r.status}`))).flat();
  const ownerCalls = Array.from({ length: 10 }, (_, i) => [
    req(owner.token, "PUT", `/workflows/${wf.id}`, { name: `Owner flow v${i + 1}` }).then((r) => r.status),
    req(owner.token, "POST", `/workflows/${wf.id}/run`, { input: { i } }).then((r) => r.status),
  ]).flat();

  const [intruderResults, ownerResults] = await Promise.all([Promise.all(intruderCalls), Promise.all(ownerCalls)]);
  const leaked = intruderResults.filter((line) => !line.endsWith(" 404"));
  expect(leaked, "foreign requests that were not 404").toEqual([]);
  expect(intruderResults).toHaveLength(480);
  expect(ownerResults.every((s) => s === 200 || s === 201 || s === 202)).toBe(true);

  const after = await (await req(owner.token, "GET", `/workflows/${wf.id}`)).json();
  expect(after.name).toMatch(/^Owner flow v\d+$/);
  const ownerRun = await (await req(owner.token, "GET", `/runs/${run.id}`)).json();
  expect(ownerRun.status).not.toBe("cancelled");
});
