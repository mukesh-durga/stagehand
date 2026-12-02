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
