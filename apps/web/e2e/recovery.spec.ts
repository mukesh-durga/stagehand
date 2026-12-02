import { expect, test } from "@playwright/test";

import { killTracked, logOf, startWorker } from "./stack";
import { agent, apiCreateRun, apiCreateWorkflow, apiSignup, edge, expectRunStatus, node, signInUI } from "./support";

test("worker recovery: the worker process dies mid-run; another takes over and reuses finished steps", async ({ page }) => {
  test.setTimeout(120_000);
  const account = await apiSignup("recovery");
  const wf = await apiCreateWorkflow(account, "E2E recovery", {
    nodes: [node("in", "input", 0), agent("draft", 220, 0), agent("review", 440, 0), node("out", "output", 660)],
    edges: [edge("in", "draft"), edge("draft", "review"), edge("review", "out")],
  });
  await signInUI(page, account);

  // Only a worker armed to die (os._exit(137), no cleanup) after its 2nd checkpoint.
  await killTracked("worker");
  const doomed = await startWorker("doomed", { STAGEHAND_FAULTS: "after_checkpoint:exit@1" });
  let healthy: Awaited<ReturnType<typeof startWorker>> | null = null;
  try {
    const run = await apiCreateRun(account, wf.id, { query: "draft and review" });
    await page.goto(`/runs/${run.id}`);
    expect(await doomed.exited).toBe(137);
    await expectRunStatus(page, "running"); // leased by a dead worker; nothing finishes it yet

    healthy = await startWorker("worker"); // reclaims once the lease expires (4 s in this stack)
    await expectRunStatus(page, "completed");
    const why = page.getByTestId("run-explanation");
    await expect(why).toContainText("Recovered on attempt 2");
    await expect(why).toContainText(/reused \d+ completed checkpoints? \(/);
    await expect(page.getByTestId("execution-summary").getByTitle("worker takeovers after a lost lease")).toContainText("1");
    await expect(page.getByTestId("trace-timeline")).toContainText("run_recovered");
  } finally {
    if (!healthy) await startWorker("worker").catch(() => undefined); // keep the suite's worker
    test.info().attach("doomed-worker.log", { body: logOf("doomed"), contentType: "text/plain" });
  }
});
