import { expect, test } from "@playwright/test";

import { killTracked, startWorker } from "./stack";
import { agent, apiCreateWorkflow, apiSignup, edge, expectRunStatus, node, openBuilder, runFromBuilder, signInUI } from "./support";

/**
 * Optional smoke test with a real local model (Ollama). Skipped unless
 * E2E_REAL_MODEL names an installed model, e.g.
 *   E2E_REAL_MODEL=qwen2.5:0.5b npm run e2e -- real-model
 * No commercial API is involved.
 */
const MODEL = process.env.E2E_REAL_MODEL;

test("real local model: a run through the browser uses the model and reports real usage", async ({ page }) => {
  test.skip(!MODEL, "set E2E_REAL_MODEL to an installed Ollama model to run this test");
  test.setTimeout(180_000);
  const account = await apiSignup("realmodel");
  const wf = await apiCreateWorkflow(account, "E2E real model", {
    nodes: [node("in", "input", 0),
            agent("answer", 250, 0, { prompt: "Answer in one short sentence.", maxTokens: 40, temperature: 0 }),
            node("out", "output", 500)],
    edges: [edge("in", "answer"), edge("answer", "out")],
  });
  await signInUI(page, account);
  await killTracked("worker");
  let real: Awaited<ReturnType<typeof startWorker>> | null = null;
  try {
    real = await startWorker("real-model", { MODEL_PROVIDER: "ollama", CHEAP_MODEL_NAME: MODEL!, STRONG_MODEL_NAME: MODEL! });
    await openBuilder(page, wf.id);
    await page.getByLabel("Run input").fill("What colour is a clear daytime sky?");
    const runId = await runFromBuilder(page);
    await page.goto(`/runs/${runId}`);
    await expectRunStatus(page, "completed");
    await expect(page.getByTestId("trace-timeline")).toContainText(MODEL!);
    await expect(page.getByTestId("execution-summary")).toContainText(new RegExp(`${MODEL!.replace(/[.:]/g, "\\$&")} ×1`));
  } finally {
    await real?.stop();
    await startWorker("worker");
  }
});
