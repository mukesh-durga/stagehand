import { expect, test } from "@playwright/test";

import {
  agent, apiCreateRun, apiCreateWorkflow, apiSignup, edge, expectRunStatus, node, nodeStatus, openBuilder,
  runFromBuilder, signInUI,
} from "./support";

// Two branches that each take ~1.5 s, so they are visibly running together.
const PARALLEL = {
  nodes: [
    node("in", "input", 0),
    agent("left", 250, -80, { mockDelayMs: 1500 }),
    agent("right", 250, 80, { mockDelayMs: 1500 }),
    node("out", "output", 500),
  ],
  edges: [edge("in", "left"), edge("in", "right"), edge("left", "out"), edge("right", "out")],
};

test("@smoke run from the builder: live trace, parallel branches, and the run page summary", async ({ page }) => {
  const account = await apiSignup("live");
  const wf = await apiCreateWorkflow(account, "E2E parallel", PARALLEL);
  await signInUI(page, account);
  await openBuilder(page, wf.id);

  await page.getByLabel("Run input").fill("check both regions");
  const runId = await runFromBuilder(page);

  // Both branches are running at the same moment (observed, not assumed).
  await expect.poll(async () => [
    await nodeStatus(page, "left").getAttribute("data-status"),
    await nodeStatus(page, "right").getAttribute("data-status"),
  ], { timeout: 15_000, intervals: [50] }).toEqual(["running", "running"]);
  await expect(page.getByText("2 branches running")).toBeVisible();

  for (const id of ["in", "left", "right", "out"]) {
    await expect(nodeStatus(page, id)).toHaveAttribute("data-status", "completed");
  }
  await expect(page.getByText("run_completed")).toBeVisible();
  // The live panel follows the newest event: the end of the run is in view
  // without scrolling (it used to stay at the first six events).
  await expect(page.getByTestId("live-trace-list").getByText("run_completed")).toBeInViewport();

  // The run page explains the outcome and measures the overlap.
  await page.getByRole("link", { name: /open run details/i }).click();
  await expect(page).toHaveURL(new RegExp(`/runs/${runId}$`));
  await expectRunStatus(page, "completed");
  await expect(page.getByTestId("run-explanation")).toContainText("Completed");
  await expect(page.getByTestId("run-explanation")).toContainText("4 nodes finished");
  const summary = page.getByTestId("execution-summary");
  await expect(summary.getByTitle("most nodes executing at once")).toContainText("2");
  await expect(page.getByTestId("node-lanes")).toContainText("Node timeline (4)");
  await expect(page.getByTestId("trace-timeline")).toContainText("run_completed");
});

test("@smoke the run page streams a running run without a refresh", async ({ page }) => {
  const account = await apiSignup("stream");
  const wf = await apiCreateWorkflow(account, "E2E slow", {
    nodes: [node("in", "input", 0), agent("slow", 250, 0, { mockDelayMs: 2500 }), node("out", "output", 500)],
    edges: [edge("in", "slow"), edge("slow", "out")],
  });
  await signInUI(page, account);
  const run = await apiCreateRun(account, wf.id, { query: "stream me" });
  await page.goto(`/runs/${run.id}`);

  await expect(page.getByTestId("stream-status")).toHaveAttribute("data-state", "live");
  await expect(page.getByTestId("trace-timeline")).toContainText("node_started");
  await expectRunStatus(page, "running");
  // Completion arrives over the socket; the record refresh follows it.
  await expectRunStatus(page, "completed");
  await expect(page.getByTestId("stream-status")).toHaveCount(0); // ended: pill hidden
  await expect(page.getByTestId("trace-timeline")).toContainText("run_completed");
});
