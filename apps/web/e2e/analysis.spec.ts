import { expect, test } from "@playwright/test";

import { agent, apiCreateRun, apiCreateWorkflow, apiSignup, edge, expectRunStatus, node, signInUI } from "./support";

test("evaluation, adaptive routing statistics, replay, and run comparison", async ({ page }) => {
  const account = await apiSignup("analysis");
  const wf = await apiCreateWorkflow(account, "E2E adaptive", {
    nodes: [node("in", "input", 0), agent("answer", 250, 0, { modelPolicy: "adaptive" }), node("out", "output", 500)],
    edges: [edge("in", "answer"), edge("answer", "out")],
  });
  await signInUI(page, account);
  const run = await apiCreateRun(account, wf.id, { query: "what is our refund window?" });
  await page.goto(`/runs/${run.id}`);
  await expectRunStatus(page, "completed");
  await expect(page.getByTestId("run-explanation")).toContainText("answer: mock-cheap chosen by the");

  // Evaluation results. The LLM judge is opt-in; without JUDGE_MODEL the
  // server's reason is shown instead of a generic failure.
  await expect(page.getByText("No evals yet.")).toBeVisible();
  await page.getByLabel("LLM judge (needs JUDGE_MODEL)").check();
  await page.getByRole("button", { name: "Run eval" }).click();
  await expect(page.getByText(/Eval not run: set JUDGE_MODEL/)).toBeVisible();
  await page.getByLabel("LLM judge (needs JUDGE_MODEL)").uncheck();
  await page.getByRole("button", { name: "Run eval" }).click();
  await expect(page.getByText(/score \d\.\d\d/).first()).toBeVisible();
  await expect(page.getByText(/^Evals \([1-9]\d*\)$/)).toBeVisible();

  // The evaluated adaptive decision feeds the routing statistics.
  await page.getByRole("link", { name: "Routing" }).click();
  await expect(page.getByText(/^Routing stats \(\d+\)$/)).toBeVisible();
  const row = page.locator("tr", { hasText: "answer" }).first();
  await expect(row).toContainText("mock-cheap");

  // Replay: a new run of the same version and input, linked to the original.
  await page.goto(`/runs/${run.id}`);
  await page.getByRole("button", { name: "Replay run" }).click();
  await expect(page).not.toHaveURL(new RegExp(`/runs/${run.id}$`));
  await expect(page.getByText(`${run.id.slice(0, 8)}…`)).toBeVisible();
  await expectRunStatus(page, "completed");
  const replayId = page.url().split("/").pop()!;

  // Run comparison.
  await page.getByRole("link", { name: "compare with original" }).click();
  await expect(page).toHaveURL(new RegExp(`/runs/${run.id}/diff/${replayId}$`));
  await expect(page.getByText(/^Node comparison \(\d+\)$/)).toBeVisible();
  await expect(page.locator("tr", { hasText: "answer" }).first()).toBeVisible();
  await expect(page.getByText("Event differences")).toBeVisible();
});
