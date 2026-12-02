import { expect, test } from "@playwright/test";

import { agent, apiCreateWorkflow, apiSignup, edge, node, nodeStatus, openBuilder, runFromBuilder, signInUI } from "./support";

const refund = { field: "query", op: "contains", value: "refund", ci: true };

test("@smoke conditional routing: the taken branch runs, the other is skipped and explained", async ({ page }) => {
  const account = await apiSignup("router");
  const wf = await apiCreateWorkflow(account, "E2E router", {
    nodes: [
      node("in", "input", 0),
      node("triage", "router", 220, 0, {
        mode: "first_match", default: "other",
        branches: [{ id: "refund", label: "Refund", condition: refund },
                   { id: "other", label: "Other", condition: { not: refund } }],
      }),
      agent("refunds", 480, -90),
      agent("general", 480, 90),
      node("out", "output", 740),
    ],
    edges: [edge("in", "triage"), edge("triage", "refunds", "refund"), edge("triage", "general", "other"),
            edge("refunds", "out"), edge("general", "out")],
  });
  await signInUI(page, account);
  await openBuilder(page, wf.id);

  await page.getByLabel("Run input").fill("I would like a REFUND for order 7");
  const runId = await runFromBuilder(page);
  await expect(nodeStatus(page, "out")).toHaveAttribute("data-status", "completed");
  await expect(nodeStatus(page, "refunds")).toHaveAttribute("data-status", "completed");
  await expect(nodeStatus(page, "general")).toHaveAttribute("data-status", "skipped");
  await expect(page.getByTestId("rf__edge-triage-refunds")).toHaveClass(/run-taken/);
  await expect(page.getByTestId("rf__edge-triage-general")).toHaveClass(/run-not-taken/);

  await page.goto(`/runs/${runId}`);
  const why = page.getByTestId("run-explanation");
  await expect(why).toContainText("triage: took refund");
  await expect(why).toContainText("refund matched; other did not match");
  await expect(why).toContainText("Skipped 1 node: general");
  await page.getByTestId("node-lanes").getByRole("button", { name: /^triage/ }).click();
  await expect(page.getByTestId("node-detail")).toContainText("→ refund: condition true");

  // A different input takes the other branch.
  await openBuilder(page, wf.id);
  await page.getByLabel("Run input").fill("where is my parcel?");
  await runFromBuilder(page);
  await expect(nodeStatus(page, "general")).toHaveAttribute("data-status", "completed");
  await expect(nodeStatus(page, "refunds")).toHaveAttribute("data-status", "skipped");
  await expect(page.getByTestId("rf__edge-triage-general")).toHaveClass(/run-taken/);
});
