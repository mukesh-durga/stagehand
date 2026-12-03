/**
 * The browser side of failures: the API going away, and the live stream
 * dropping in the middle of a run. Both use Playwright interception only; the
 * suite's API and workers keep running.
 */
import { expect, test } from "@playwright/test";

import { BROWSER_API_URL } from "./stack";
import { agent, apiCreateRun, apiCreateWorkflow, apiSignup, edge, expectRunStatus, node, signInUI } from "./support";

test("a reload while the API is unreachable keeps the session, explains, and recovers", async ({ page }) => {
  const account = await apiSignup("api-down");
  await signInUI(page, account);
  await page.goto("/runs");
  await expect(page.getByRole("heading", { name: "Runs", level: 1 })).toBeVisible();

  const block = (route: { abort: () => Promise<void> }) => route.abort();
  await page.route(`${BROWSER_API_URL}/**`, block);
  await page.reload();
  // Not sent to sign in: the server never said the session ended.
  await expect(page.getByTestId("api-unreachable")).toBeVisible();
  await expect(page).toHaveURL(/\/runs$/);

  await page.unroute(`${BROWSER_API_URL}/**`, block);
  await page.getByRole("button", { name: "Retry now" }).click();
  await expect(page.getByRole("heading", { name: "Runs", level: 1 })).toBeVisible();
  await expect(page.getByTestId("api-unreachable")).toHaveCount(0);
});

test("a live stream that drops mid-run reconnects and shows every event exactly once", async ({ page }) => {
  const account = await apiSignup("ws-drop");
  const steps = ["a", "b", "c"];
  const wf = await apiCreateWorkflow(account, "E2E stream drop", {
    nodes: [node("in", "input", 0), ...steps.map((id, i) => agent(id, 250 * (i + 1), 0, { mockDelayMs: 1200 })),
            node("out", "output", 1000)],
    edges: [edge("in", "a"), edge("a", "b"), edge("b", "c"), edge("c", "out")],
  });
  await signInUI(page, account);

  // The first connection is cut after two events; later ones pass through.
  let connections = 0;
  await page.routeWebSocket(/\/ws\/runs\//, (ws) => {
    connections += 1;
    const server = ws.connectToServer();
    if (connections > 1) return; // default forwarding both ways
    let seen = 0;
    ws.onMessage((m) => server.send(m));
    server.onMessage((m) => {
      ws.send(m);
      seen += 1;
      if (seen === 2) void ws.close({ code: 4000, reason: "test: connection dropped" });
    });
  });

  const run = await apiCreateRun(account, wf.id, { query: "drop me" });
  await page.goto(`/runs/${run.id}`);
  await expectRunStatus(page, "completed");
  expect(connections).toBeGreaterThan(1); // it reconnected

  const timeline = page.getByTestId("trace-timeline");
  await expect(timeline).toContainText("run_completed");
  // Every node finished once in the view: nothing lost, nothing duplicated.
  await expect(timeline.getByText("node_completed", { exact: true })).toHaveCount(steps.length + 2);
  await expect(timeline.getByText("run_completed", { exact: true })).toHaveCount(1);
});
