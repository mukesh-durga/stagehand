import { expect, test } from "@playwright/test";

import {
  agent, apiCreateRun, apiCreateWorkflow, apiSignup, edge, expectRunStatus, node, nodeStatus, openBuilder,
  runFromBuilder, signInUI,
} from "./support";

const LINE = (config: Record<string, unknown> = {}) => ({
  nodes: [node("in", "input", 0), agent("writer", 250, 0, config), node("out", "output", 500)],
  edges: [edge("in", "writer"), edge("writer", "out")],
});

test("budget termination: a run cost limit set in the builder stops the run before the step and says why", async ({ page }) => {
  const account = await apiSignup("budget");
  const wf = await apiCreateWorkflow(account, "E2E budget", LINE({ modelPolicy: "strong" }));
  await signInUI(page, account);
  await openBuilder(page, wf.id);
  await page.getByLabel("Run cost limit (USD)").fill("0.000001");
  const runId = await runFromBuilder(page);
  await expect(page.getByText("failed · budget exceeded")).toBeVisible();
  await expect(nodeStatus(page, "out")).toHaveAttribute("data-status", "not_run");

  await page.goto(`/runs/${runId}`);
  await expectRunStatus(page, "failed");
  const why = page.getByTestId("run-explanation");
  await expect(why).toContainText("Stopped: the cost budget was exceeded at node writer");
  await expect(why).toContainText("of the $0.000001 limit remained, so it was not started");
  await expect(page.getByText("Stopped: budget exhausted")).toBeVisible(); // budget panel
  // The model was never called: nothing was spent.
  await expect(page.getByTestId("execution-summary").getByText("Model calls")).toBeVisible();
  await expect(page.getByTestId("trace-timeline")).not.toContainText("model_completed");
});

test("cancellation aborts the in-flight model call and the run page explains it", async ({ page }) => {
  const account = await apiSignup("cancel");
  const wf = await apiCreateWorkflow(account, "E2E cancel", LINE({ mockDelayMs: 60_000 }));
  await signInUI(page, account);
  const run = await apiCreateRun(account, wf.id, { query: "take your time" });
  await page.goto(`/runs/${run.id}`);
  await expect(page.getByTestId("trace-timeline")).toContainText("model_called");

  const started = Date.now();
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await expectRunStatus(page, "cancelled");
  // A 60 s model call did not have to finish first.
  expect(Date.now() - started).toBeLessThan(20_000);
  const why = page.getByTestId("run-explanation");
  await expect(why).toContainText("Cancelled on request");
  await expect(why).toContainText("aborts in-flight model calls; 1 node finished before it stopped");
  await expect(page.getByTestId("trace-timeline")).toContainText("run_cancelled");
});
