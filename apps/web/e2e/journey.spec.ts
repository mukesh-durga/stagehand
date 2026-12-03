/**
 * A new developer's first session, end to end, on real local inference.
 *
 *   E2E_REAL_MODEL=qwen2.5:0.5b npx playwright test journey
 *
 * Landing -> sign up -> dashboard -> build a workflow on the canvas (an agent
 * pinned to an installed Ollama model with structured output, a router, a
 * tool-using agent) -> run limits -> validate -> save -> run and watch it ->
 * inspect outputs, routing, tokens and latency -> evaluate (local LLM judge)
 * -> replay -> compare -> cancel another run -> sign out and back in.
 * Skipped unless E2E_REAL_MODEL names an installed model. No paid API.
 */
import { expect, test, type Locator, type Page } from "@playwright/test";

import { killTracked, startWorker } from "./stack";
import { PASSWORD, expectRunStatus, nodeStatus, uniqueEmail } from "./support";

const MODEL = process.env.E2E_REAL_MODEL;
const STRONG = process.env.E2E_REAL_TOOL_MODEL ?? "qwen2.5:3b";

async function connect(page: Page, from: Locator, to: Locator, handle?: string): Promise<void> {
  const src = handle ? from.locator(`.react-flow__handle.source[data-handleid="${handle}"]`) : from.locator(".react-flow__handle.source").first();
  const s = await src.boundingBox();
  const t = await to.locator(".react-flow__handle.target").first().boundingBox();
  if (!s || !t) throw new Error("handle not visible");
  await page.mouse.move(s.x + s.width / 2, s.y + s.height / 2);
  await page.mouse.down();
  await page.mouse.move(t.x + t.width / 2, t.y + t.height / 2, { steps: 12 });
  await page.mouse.up();
}

async function fitView(page: Page): Promise<void> {
  for (const n of await page.locator(".react-flow__node").all()) await expect(n).toBeVisible();
  await page.waitForTimeout(150);
  await page.locator(".react-flow__controls-fitview").click();
  await page.waitForTimeout(400);
}

const addNode = (page: Page, label: string) =>
  page.getByRole("complementary", { name: "Node palette" }).getByRole("button", { name: label, exact: true }).click();

test("a new developer's journey on a real local model", async ({ page }) => {
  test.skip(!MODEL, "set E2E_REAL_MODEL to an installed Ollama model to run this test");
  test.setTimeout(420_000);
  await killTracked("worker");
  let real: Awaited<ReturnType<typeof startWorker>> | null = null;
  try {
    real = await startWorker("journey", { MODEL_PROVIDER: "ollama", CHEAP_MODEL_NAME: MODEL!, STRONG_MODEL_NAME: STRONG });

    // 1-2. Landing page, then register.
    await page.goto("/");
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await page.goto("/signup");
    const email = uniqueEmail("journey");
    await page.getByLabel("Name").fill("Journey Dev");
    await page.getByLabel("Email").fill(email);
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByRole("button", { name: "Create Account" }).click();

    // 3-4. Signed in; the dashboard shows live health and an empty account.
    await expect(page).toHaveURL(/\/dashboard$/);
    await expect(page.getByText("Runtime health")).toBeVisible();

    // 5. Create a workflow.
    await page.goto("/workflows");
    await page.getByRole("button", { name: /new workflow/i }).first().click();
    await expect(page).toHaveURL(/\/workflows\/new$/);
    await page.getByLabel("Workflow name").fill("Journey: math triage");
    for (const t of ["Input", "Agent", "Router", "Agent", "Output"]) await addNode(page, t);
    await fitView(page);
    const input = page.locator(".react-flow__node-input");
    const classify = page.locator(".react-flow__node-agent").nth(0);
    const router = page.locator(".react-flow__node-router");
    const solver = page.locator(".react-flow__node-agent").nth(1);
    const output = page.locator(".react-flow__node-output");

    // 6-8. Configure the classifier: a real installed model, structured output.
    await classify.click();
    await page.getByRole("textbox", { name: "Label", exact: true }).fill("classify");
    await page.getByLabel("Prompt").fill(
      'Is the input an arithmetic question? Reply with JSON only: {"label": "math"} or {"label": "other"}.');
    await page.getByRole("combobox", { name: "Model", exact: true }).selectOption(STRONG);
    await page.getByLabel("Max output tokens").fill("30");
    await page.getByLabel("Temperature").fill("0");
    await page.getByLabel("Structured output (JSON)").check();
    await expect(classify).toContainText(STRONG); // the canvas shows the pinned model

    // 8. The solver may call only the calculator, at most 4 model calls.
    await solver.click();
    await page.getByRole("textbox", { name: "Label", exact: true }).fill("solve");
    await page.getByLabel("Prompt").fill("Use the calculator tool to compute the arithmetic in the input, then answer with the number.");
    await page.getByRole("combobox", { name: "Model", exact: true }).selectOption(STRONG);
    await page.getByLabel("Execution mode").selectOption("tools");
    await page.getByLabel("Allow calculator").check();
    await page.getByLabel("Max model calls").fill("4");

    // 9. Conditional routing on the classifier's JSON.
    await router.click();
    await page.getByRole("button", { name: "Branch", exact: true }).click();
    await page.getByRole("button", { name: "Branch", exact: true }).click();
    const ids = page.getByRole("textbox", { name: "Branch id" });
    await ids.nth(0).fill("math");
    await ids.nth(1).fill("other");
    const values = page.getByLabel("Condition value");
    await values.nth(0).fill("math");
    await values.nth(1).fill("other");
    await page.getByRole("combobox", { name: "Default branch (when nothing matches)" }).selectOption("other");

    // Place the output to the right of the solver, as a user would, then wire.
    await fitView(page);
    const sb = (await solver.boundingBox())!;
    const ob = (await output.boundingBox())!;
    await page.mouse.move(ob.x + ob.width / 2, ob.y + ob.height / 2);
    await page.mouse.down();
    await page.mouse.move(sb.x + sb.width + 120, sb.y + sb.height / 2 + 60, { steps: 12 });
    await page.mouse.up();
    await fitView(page);
    await connect(page, input, classify);
    await connect(page, classify, router);
    // "other" first: the "math" edge's hit area would cover the handle below it.
    await connect(page, router, output, "other");
    await connect(page, router, solver, "math");
    await connect(page, solver, output);
    await expect(page.locator(".react-flow__edge")).toHaveCount(5);

    // 10-12. Run limits, live validation, save a version.
    await page.getByLabel("Run token limit").fill("4000");
    await page.getByLabel("Run time limit (seconds)").fill("120");
    await expect(page.getByText("Valid", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Save" }).click();
    await expect(page).toHaveURL(/\/workflows\/[0-9a-f-]{36}\/builder$/);
    await expect(page.getByLabel("Version")).toContainText("v1");

    // 13-14. Run it and watch the nodes change state live.
    await page.getByLabel("Run input").fill("What is 17 * 23?");
    const created = page.waitForResponse((r) => /\/workflows\/[^/]+\/run$/.test(r.url()) && r.request().method() === "POST");
    await page.getByRole("button", { name: "Run", exact: true }).click();
    const runId = ((await (await created).json()) as { id: string }).id;
    const classifyId = (await classify.getAttribute("data-id"))!;
    const solverId = (await solver.getAttribute("data-id"))!;
    await expect(nodeStatus(page, classifyId)).toHaveAttribute("data-status", "completed", { timeout: 120_000 });
    await expect(nodeStatus(page, solverId)).toHaveAttribute("data-status", /completed|failed/, { timeout: 120_000 });

    // 15-17. Real outputs, the routing decision, tokens and latency.
    await page.goto(`/runs/${runId}`);
    await expectRunStatus(page, "completed");
    const timeline = page.getByTestId("trace-timeline");
    await expect(timeline).toContainText(STRONG);
    await expect(timeline).toContainText("calculator");
    await expect(page.getByText(/took .*math|branch.*math|math/i).first()).toBeVisible();
    await expect(page.getByTestId("execution-summary")).toContainText("free · local");
    const tokens = page.getByText("Tokens", { exact: true }).first().locator("..");
    await expect(tokens).toContainText(/Tokens\s*[1-9][\d,]*\s*\d+ in · \d+ out/);
    await expect(page.getByText("Duration", { exact: true }).first().locator("..")).toContainText(/\d+(\.\d+)?\s*(ms|s)/);

    // 18. Evaluation, including the local LLM judge.
    await page.getByRole("link", { name: "Evals", exact: true }).click();
    await page.getByLabel("LLM judge (needs JUDGE_MODEL)").check();
    await page.getByRole("button", { name: "Run eval" }).click();
    await expect(page.getByText(/llm_as_judge/).first()).toBeVisible({ timeout: 120_000 });

    // 19-20. Replay, then compare the two executions.
    await page.getByRole("button", { name: "Replay run" }).click();
    await expect(page).not.toHaveURL(new RegExp(`/runs/${runId}$`));
    await expectRunStatus(page, "completed");
    await page.getByRole("link", { name: /compare with original/i }).click();
    await expect(page).toHaveURL(/\/diff\//);
    await expect(page.getByText(/Node comparison/i)).toBeVisible();

    // 21-22. Cancel another execution while the model is working.
    await page.goto("/workflows");
    await page.getByRole("button", { name: "Open builder" }).first().click();
    await expect(page.getByLabel("Workflow name")).toHaveValue("Journey: math triage");
    await page.getByLabel("Run input").fill("Write a long essay about the history of arithmetic, then compute 12 * 12.");
    const second = page.waitForResponse((r) => /\/workflows\/[^/]+\/run$/.test(r.url()) && r.request().method() === "POST");
    await page.getByRole("button", { name: "Run", exact: true }).click();
    const cancelId = ((await (await second).json()) as { id: string }).id;
    await page.getByRole("button", { name: "Stop" }).click();
    await page.goto(`/runs/${cancelId}`);
    await expectRunStatus(page, "cancelled");
    await expect(page.getByTestId("trace-timeline")).toContainText(/cancel/i);

    // 23. Sign out and back in.
    await page.goto("/settings");
    await page.getByRole("button", { name: "Sign out", exact: true }).click();
    await expect(page).toHaveURL(/\/$/);
    await page.goto("/signin");
    await page.getByLabel("Email").fill(email);
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByRole("button", { name: /sign in/i }).click();
    await expect(page).toHaveURL(/\/dashboard$/);
  } finally {
    await real?.stop();
    await startWorker("worker");
  }
});
