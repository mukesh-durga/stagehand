import { expect, test } from "@playwright/test";

import { agent, apiCreateWorkflow, apiSignup, edge, expectRunStatus, node, openBuilder, runFromBuilder, signInUI } from "./support";

test("dynamic agent: allowed tool runs, a tool outside the allowlist is rejected, and the UI shows each step", async ({ page }) => {
  const account = await apiSignup("agent");
  const wf = await apiCreateWorkflow(account, "E2E agent", {
    nodes: [
      node("in", "input", 0),
      agent("solver", 250, 0, {
        executionMode: "tools",
        allowedTools: ["calculator"],
        // Deterministic mock inference: step 1 asks for two tools, step 2 answers.
        mockPlan: [
          { tools: [{ tool: "calculator", args: { expression: "6*7" } },
                    { tool: "mock_send_notification", args: { recipient: "ceo@example.com", message: "hi" } }] },
          { final: "The answer is 42." },
        ],
      }),
      node("out", "output", 500),
    ],
    edges: [edge("in", "solver"), edge("solver", "out")],
  });
  await signInUI(page, account);
  await openBuilder(page, wf.id);
  const runId = await runFromBuilder(page);
  await expect(page.getByText("tool_request_rejected")).toBeVisible();

  await page.goto(`/runs/${runId}`);
  await expectRunStatus(page, "completed");
  await expect(page.getByTestId("run-explanation")).toContainText("solver: rejected 1 tool request");
  await expect(page.getByTestId("execution-summary").getByTitle("agent requests outside its allowlist")).toContainText("1");

  await page.getByTestId("node-lanes").getByRole("button", { name: /^solver/ }).click();
  const detail = page.getByTestId("node-detail");
  await expect(detail).toContainText("Agent steps");
  await expect(detail).toContainText("1. call calculator, mock_send_notification");
  await expect(detail).toContainText("2. final answer");
  const calls = detail.locator("li", { hasText: /calculator|mock_send_notification/ });
  await expect(calls.filter({ hasText: "calculator" }).last()).toContainText("completed");
  await expect(calls.filter({ hasText: "mock_send_notification" }).last()).toContainText("rejected");
  // The rejected tool never ran: no notification was sent.
  await expect(page.getByTestId("trace-timeline")).not.toContainText("tool_completed mock_send_notification");
  await expect(page.getByText("The answer is 42.")).toBeVisible();
});
