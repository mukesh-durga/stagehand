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
    // Local inference is free and is labelled so, never shown as API spending.
    await expect(page.getByTestId("execution-summary")).toContainText("free · local");
  } finally {
    await real?.stop();
    await startWorker("worker");
  }
});

const TOOL_MODEL = process.env.E2E_REAL_TOOL_MODEL ?? "qwen2.5:3b";

test("real local model: an agent pinned to an installed model decides to call a tool", async ({ page }) => {
  test.skip(!MODEL, "set E2E_REAL_MODEL to an installed Ollama model to run this test");
  test.setTimeout(180_000);
  const account = await apiSignup("realtools");
  const wf = await apiCreateWorkflow(account, "E2E real tools", {
    nodes: [node("in", "input", 0),
            agent("calc", 250, 0, {
              model: TOOL_MODEL, executionMode: "tools", allowedTools: ["calculator"], toolCallMode: "auto",
              maxIterations: 4, maxTokens: 200, temperature: 0,
              prompt: "Use the calculator tool to compute the expression in the input, then answer with the number.",
            }),
            node("out", "output", 500)],
    edges: [edge("in", "calc"), edge("calc", "out")],
  });
  await signInUI(page, account);
  await killTracked("worker");
  let real: Awaited<ReturnType<typeof startWorker>> | null = null;
  try {
    real = await startWorker("real-tools", { MODEL_PROVIDER: "ollama", CHEAP_MODEL_NAME: MODEL!, STRONG_MODEL_NAME: TOOL_MODEL });
    await openBuilder(page, wf.id);
    // The canvas shows the pinned model, not a policy.
    await expect(page.locator('.react-flow__node[data-id="calc"]')).toContainText(TOOL_MODEL);
    await page.getByLabel("Run input").fill('{"expression": "12 * 34"}');
    const runId = await runFromBuilder(page);
    await page.goto(`/runs/${runId}`);
    await expectRunStatus(page, "completed");
    const timeline = page.getByTestId("trace-timeline");
    await expect(timeline).toContainText(TOOL_MODEL);
    await expect(timeline).toContainText("calculator");
    await expect(page.getByTestId("execution-summary")).toContainText("free · local");
  } finally {
    await real?.stop();
    await startWorker("worker");
  }
});
