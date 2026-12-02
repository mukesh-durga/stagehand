import { expect, test } from "@playwright/test";

import { apiCreateRun, apiCreateWorkflow, apiSignup, edge, expectRunStatus, node, signInUI } from "./support";

test("reconciliation: an unknown side effect pauses the run; resolving and resuming completes it without re-sending", async ({ page }) => {
  const account = await apiSignup("reconcile");
  const wf = await apiCreateWorkflow(account, "E2E reconcile", {
    nodes: [
      node("in", "input", 0),
      node("notify", "tool", 250, 0, {
        toolName: "mock_send_notification", recipient: "ops@example.com", message: "deploy done",
        simulate: "lost_response", // the send happened, the response was lost
      }),
      node("out", "output", 500),
    ],
    edges: [edge("in", "notify"), edge("notify", "out")],
  });
  await signInUI(page, account);
  const run = await apiCreateRun(account, wf.id);
  await page.goto(`/runs/${run.id}`);

  await expectRunStatus(page, "needs_reconciliation");
  const why = page.getByTestId("run-explanation");
  await expect(why).toContainText("Paused: a tool call needs reconciliation");
  await expect(why).toContainText("mock_send_notification at node notify");

  // The operator checked the notification service: it was delivered. The form
  // starts from the tool's required output, filled from the call input.
  await page.getByRole("button", { name: "It happened" }).click();
  const observed = page.getByLabel(/Result observed in the target system/);
  await expect(observed).toHaveValue(/"recipient": "ops@example.com"/);
  await expect(observed).toHaveValue(/"notification_id": ""/);
  // An incomplete record is refused with the reason (it would fail on resume).
  await observed.fill('{"notification_id": "ntf-778"}');
  await page.getByRole("button", { name: "Record as happened" }).click();
  await expect(page.getByText(/'recipient' is a required property/)).toBeVisible();
  await observed.fill('{"notification_id": "ntf-778", "recipient": "ops@example.com"}');
  await page.getByRole("button", { name: "Record as happened" }).click();
  await expect(page.getByText(/resolved as succeeded by/)).toBeVisible();
  await page.getByRole("button", { name: "Resume run" }).click();
  await expectRunStatus(page, "completed");
  // Resumed over the same page: the recorded outcome is reused, nothing is re-sent.
  await expect(page.getByTestId("trace-timeline")).toContainText("tool_receipt_reused");
  await expect(page.getByTestId("run-explanation")).toContainText("Recovered on attempt 2");
  await expect(page.getByText(/ntf-778/).first()).toBeVisible(); // the recorded result flows to the output
});
