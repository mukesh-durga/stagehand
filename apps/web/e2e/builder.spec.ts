import { expect, test, type Locator, type Page } from "@playwright/test";

import { apiSignup, signInUI } from "./support";

/** Drag from a node's output handle to another node's input handle. */
async function connect(page: Page, from: Locator, to: Locator): Promise<void> {
  const s = await from.locator(".react-flow__handle.source").first().boundingBox();
  const t = await to.locator(".react-flow__handle.target").first().boundingBox();
  if (!s || !t) throw new Error("handle not visible");
  await page.mouse.move(s.x + s.width / 2, s.y + s.height / 2);
  await page.mouse.down();
  await page.mouse.move(t.x + t.width / 2, t.y + t.height / 2, { steps: 12 });
  await page.mouse.up();
}

/** Fit the graph into view. React Flow fits only measured nodes, so wait for
 * every node to render first, then for the viewport to stop moving. */
async function fitView(page: Page): Promise<void> {
  const nodes = page.locator(".react-flow__node");
  for (const n of await nodes.all()) await expect(n).toBeVisible();
  await page.waitForTimeout(100); // one more frame for the size observer
  await page.locator(".react-flow__controls-fitview").click();
  const viewport = page.locator(".react-flow__viewport");
  let last = "";
  await expect.poll(async () => {
    const now = (await viewport.getAttribute("style")) ?? "";
    const settled = now === last;
    last = now;
    return settled;
  }, { intervals: [100] }).toBe(true);
}

const addNode = (page: Page, label: string) =>
  page.getByRole("complementary").getByRole("button", { name: label, exact: true }).click();

test("@smoke create, validate, save, edit, and version a workflow on the canvas", async ({ page }) => {
  const account = await apiSignup("builder");
  await signInUI(page, account);
  await page.goto("/workflows/new");

  // Client-side validation: nothing to save yet.
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Workflow name is required.")).toBeVisible();
  await expect(page.getByText("Graph must contain at least one node.")).toBeVisible();

  await page.getByPlaceholder("Workflow name").fill("E2E support flow");
  await addNode(page, "Input");
  await addNode(page, "Agent");
  await addNode(page, "Output");
  const input = page.locator(".react-flow__node-input");
  const agentNode = page.locator(".react-flow__node-agent").first();
  const output = page.locator(".react-flow__node-output");
  await expect(output).toBeVisible();
  await fitView(page); // new nodes can land outside the zoomed viewport

  // Unconnected nodes are rejected before anything is sent.
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText(/Connect your nodes/)).toBeVisible();

  await connect(page, input, agentNode);
  await connect(page, agentNode, output);
  await expect(page.locator(".react-flow__edge")).toHaveCount(2);

  await agentNode.click();
  await page.getByLabel("Prompt").fill("Summarize the request in one sentence.");
  await page.getByRole("button", { name: "Save" }).click();
  // Created: the builder moves to the saved workflow and reloads it from the API.
  await expect(page).toHaveURL(/\/workflows\/[0-9a-f-]{36}\/builder$/);
  await expect(page.locator(".react-flow__edge")).toHaveCount(2);
  const workflowId = page.url().split("/").at(-2)!;

  // Server-side validation: a cycle passes the client checks but not the API.
  await addNode(page, "Agent");
  const second = page.locator(".react-flow__node-agent").nth(1);
  await fitView(page);
  // Move the new node clear of the others (it is placed next to the output).
  const box = (await second.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2 - 150, box.y + box.height / 2 + 180, { steps: 10 });
  await page.mouse.up();
  await fitView(page);
  await connect(page, agentNode, second);
  await connect(page, second, agentNode);
  await expect(page.locator(".react-flow__edge")).toHaveCount(4);
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText(/cycle/i)).toBeVisible();
  await expect(page.getByText("Error")).toBeVisible();

  // Reload discards the invalid edit: the saved version is intact.
  await page.reload();
  await expect(page.locator(".react-flow__node")).toHaveCount(3);
  await page.goto("/workflows");
  const card = page.locator("a, div").filter({ hasText: "E2E support flow" }).filter({ hasText: /nodes · v\d/ }).last();
  await expect(card).toContainText("3 nodes · v1");

  // Editing creates a new version.
  await page.goto(`/workflows/${workflowId}/builder`);
  await page.locator(".react-flow__node-agent").first().click();
  await expect(page.getByLabel("Prompt")).toHaveValue("Summarize the request in one sentence.");
  await page.getByLabel("Prompt").fill("Summarize the request in at most ten words.");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Saved")).toBeVisible();
  await page.goto("/workflows");
  await expect(card).toContainText("3 nodes · v2");
});
