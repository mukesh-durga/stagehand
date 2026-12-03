import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { agent, apiCreateRun, apiCreateWorkflow, apiSignup, edge, expectRunStatus, node, openBuilder, signInUI } from "./support";

/**
 * Phases 29–36: the redesigned interfaces work, stay accessible, and fit a
 * phone. Accessibility uses axe (WCAG 2.1 A/AA rules); serious and critical
 * violations fail the test.
 */

/**
 * Contrast is measured on what a reader ends up seeing, so first bring
 * scroll-revealed sections into view and let entrance animations finish
 * (a half-faded element reads as low contrast).
 */
async function settle(page: Page) {
  await page.evaluate(async () => {
    const top = window.scrollY;
    for (let y = 0; y < document.documentElement.scrollHeight; y += 400) {
      window.scrollTo(0, y);
      await new Promise((r) => setTimeout(r, 60));
    }
    window.scrollTo(0, top);
  });
  // Polled with evaluate: the app's Content Security Policy forbids the eval that waitForFunction needs.
  await expect.poll(() => page.evaluate(() =>
    document.querySelector('[data-reveal="pending"]') === null &&
    document.getAnimations().every((a) => a.playState !== "running" || a.effect?.getComputedTiming().iterations === Infinity)), { timeout: 10_000 }).toBe(true);
}

async function axe(page: Page, exclude: string[] = []) {
  await settle(page);
  let builder = new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]);
  for (const sel of exclude) builder = builder.exclude(sel);
  const { violations } = await builder.analyze();
  const bad = violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(bad.map((v) => `${v.id}: ${v.help} (${v.nodes.length} nodes, e.g. ${v.nodes[0]?.html.slice(0, 160)} | ${v.nodes[0]?.failureSummary?.slice(0, 200)})`)).toEqual([]);
}

const noHorizontalScroll = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);

const LINEAR = {
  nodes: [node("in", "input", 0), agent("answer", 250), node("out", "output", 500)],
  edges: [edge("in", "answer"), edge("answer", "out")],
};

test("@smoke landing: hero illustration, honest routing result, no accessibility violations", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1 })).toContainText("The runtime for reliable AI agents.");
  await expect(page.getByText(/illustration/i).first()).toBeVisible();
  // The online adaptive result is shown below always-strong, as measured.
  await expect(page.getByText(/0\.826/).first()).toBeVisible();
  await expect(page.getByText(/0\.844/).first()).toBeVisible();
  await axe(page);
});

test("landing and sign-in fit a phone without horizontal scrolling", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  expect(await noHorizontalScroll(page)).toBe(true);
  await page.goto("/signin");
  expect(await noHorizontalScroll(page)).toBe(true);
  await axe(page);
});

test("@smoke app shell, dashboard and command palette", async ({ page }) => {
  const account = await apiSignup("shell");
  await signInUI(page, account);
  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.getByRole("heading", { level: 1, name: /welcome back|dashboard/i })).toBeVisible();
  // Health is polled by the shell, not only by the dashboard (A-FE-5).
  await page.goto("/runs");
  await expect(page.getByText(/API/).first()).toBeVisible();
  // ⌘K opens the command palette and navigates.
  await page.keyboard.press("ControlOrMeta+k");
  const palette = page.getByRole("dialog");
  await expect(palette).toBeVisible();
  await palette.getByLabel("Search pages").fill("Routing");
  await palette.getByLabel("Search pages").press("Enter");
  await expect(page).toHaveURL(/\/routing$/);
  await page.goto("/dashboard");
  await axe(page);
});

test("mobile: the navigation is a drawer and pages do not scroll sideways", async ({ page }) => {
  const account = await apiSignup("mobile");
  await page.setViewportSize({ width: 390, height: 844 });
  await signInUI(page, account);
  for (const path of ["/dashboard", "/workflows", "/runs", "/routing", "/demos"]) {
    await page.goto(path);
    await page.waitForLoadState("networkidle");
    expect(await noHorizontalScroll(page), path).toBe(true);
  }
  await page.getByRole("button", { name: /open navigation|menu/i }).click();
  await page.getByRole("link", { name: "Runs" }).click();
  await expect(page).toHaveURL(/\/runs$/);
});

test("@smoke builder: drag from the palette, keyboard shortcuts, live validation, save", async ({ page }) => {
  const account = await apiSignup("builder2");
  await signInUI(page, account);
  await page.goto("/workflows/new");
  await expect(page.getByText("Start with an Input node")).toBeVisible();

  // Drag an Input node from the palette onto the canvas.
  const canvas = page.locator(".react-flow__pane");
  await page.getByRole("complementary", { name: "Node palette" }).getByRole("button", { name: "Input", exact: true })
    .dragTo(canvas, { targetPosition: { x: 200, y: 200 } });
  await expect(page.locator(".react-flow__node-input")).toHaveCount(1);

  // Number keys add nodes; live validation counts issues before saving.
  await canvas.click({ position: { x: 600, y: 400 } });
  await page.keyboard.press("5");
  await expect(page.locator(".react-flow__node-output")).toHaveCount(1);
  await expect(page.getByRole("button", { name: /\d+ issues?/ })).toBeVisible();

  // ? opens the shortcut sheet.
  await page.keyboard.press("?");
  await expect(page.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeVisible();
  await page.keyboard.press("Escape");

  // Mod+S saves (validation errors listed, since the graph is not connected).
  await page.getByPlaceholder("Workflow name").fill("Keyboard flow");
  await canvas.click({ position: { x: 600, y: 400 } });
  await page.keyboard.press("ControlOrMeta+s");
  await expect(page.getByRole("alert")).toBeVisible();
  await axe(page, [".react-flow"]);
});

test("builder: the right-click menu adds, duplicates and deletes nodes", async ({ page }) => {
  const account = await apiSignup("ctxmenu");
  await signInUI(page, account);
  await page.goto("/workflows/new");
  const canvas = page.locator(".react-flow__pane");

  // On empty canvas the menu adds a node where the pointer is.
  await canvas.click({ button: "right", position: { x: 300, y: 220 } });
  const menu = page.getByRole("menu", { name: "Canvas actions" });
  await expect(menu).toBeVisible();
  await menu.getByRole("menuitem", { name: /Agent/ }).click();
  await expect(menu).toBeHidden();
  await expect(page.locator(".react-flow__node-agent")).toHaveCount(1);

  // On a node it duplicates, then deletes; the keyboard drives it too.
  await page.locator(".react-flow__node-agent").first().click({ button: "right" });
  const nodeMenu = page.getByRole("menu", { name: /Actions for agent-/ });
  await expect(nodeMenu.getByRole("menuitem", { name: /Duplicate/ })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator(".react-flow__node-agent")).toHaveCount(2);
  // The copy sits on top of the original and is the selected one.
  await page.locator(".react-flow__node-agent.selected").click({ button: "right" });
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(page.locator(".react-flow__node-agent")).toHaveCount(1);

  // Escape closes it without changing the graph.
  await canvas.click({ button: "right", position: { x: 90, y: 90 } });
  await expect(menu).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();
  await expect(page.locator(".react-flow__node")).toHaveCount(1);
});

test("builder: an earlier version can be loaded onto the canvas", async ({ page }) => {
  const account = await apiSignup("versions");
  const wf = await apiCreateWorkflow(account, "Versioned flow", LINEAR);
  await signInUI(page, account);
  await openBuilder(page, wf.id);
  // Version 2 adds a node (press 2 = Agent) to the 3-node version 1.
  await page.locator(".react-flow__pane").click({ position: { x: 40, y: 40 } });
  await page.keyboard.press("2");
  await expect(page.locator(".react-flow__node")).toHaveCount(4);
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Saved")).toBeVisible();
  const version = page.getByLabel("Version");
  await expect(version.locator("option")).toHaveCount(2);
  await version.selectOption("1");
  await expect(page.locator(".react-flow__node")).toHaveCount(3);
  await expect(page.getByText("Modified")).toBeVisible();
});

test("@smoke run debugger: graph, story, calls and sections for a completed run", async ({ page }) => {
  const account = await apiSignup("debugger");
  const wf = await apiCreateWorkflow(account, "Debugged flow", LINEAR);
  const run = await apiCreateRun(account, wf.id, { query: "hello" });
  await signInUI(page, account);
  await page.goto(`/runs/${run.id}`);
  await expectRunStatus(page, "completed");
  await expect(page.getByTestId("run-graph").locator(".react-flow__node")).toHaveCount(3);
  await expect(page.getByTestId("run-graph").locator('[data-testid="node-status"][data-status="completed"]')).toHaveCount(3);
  await expect(page.getByTestId("calls-panel")).toContainText("Model calls (1)");
  await page.getByRole("navigation", { name: "Run sections" }).getByRole("link", { name: "Timeline" }).click();
  await expect(page.getByTestId("trace-timeline")).toBeInViewport();
  // Clicking a node in the graph opens its detail.
  await page.getByTestId("run-graph").locator('.react-flow__node[data-id="answer"]').click();
  await expect(page.getByTestId("node-detail")).toBeVisible();
  await axe(page, [".react-flow"]);
});

test("routing page: providers, measured comparison and the UCB explainer", async ({ page }) => {
  const account = await apiSignup("routing2");
  await signInUI(page, account);
  await page.goto("/routing");
  const findings = page.getByTestId("routing-findings");
  await expect(findings).toContainText("no learning policy beat always-strong on reward");
  await expect(findings).toContainText("0.844");
  await expect(page.getByText("Providers and models")).toBeVisible();
  await expect(page.getByText("deterministic; no network, no cost")).toBeVisible();
  const explainer = page.getByTestId("ucb-explainer");
  await expect(explainer).toContainText("simulation, not measured");
  await explainer.getByLabel("Inspect step").fill("3");
  await expect(explainer).toContainText(/mean \d\.\d{3} \+ bonus \d\.\d{3}/);
  await axe(page);
});

test("@smoke demos: governance budget demo stops the run before the step", async ({ page }) => {
  const account = await apiSignup("demos");
  await signInUI(page, account);
  await page.goto("/demos");
  await expect(page.getByTestId("demo-recovery")).toContainText("Recorded 2026-12-01");
  // Every card says where its content comes from; multimodal recordings are dated and labelled synthetic.
  await expect(page.getByTestId("demo-provenance")).toContainText("Emulator-tested");
  await expect(page.getByTestId("demo-documents")).toContainText("Recorded 2026-12-03");
  await expect(page.getByTestId("demo-documents").getByRole("list", { name: "Where this comes from" })).toContainText("Synthetic data");
  await expect(page.getByTestId("demo-calls")).toContainText("No sample call ships with the app");
  await expect(page.getByTestId("demo-own-key")).toContainText("not a paid provider");
  await page.getByRole("button", { name: /\$0\.000001 budget/ }).click();
  await expect(page).toHaveURL(/\/runs\/[0-9a-f-]{36}$/);
  await expect(page.getByTestId("run-status")).toHaveAttribute("data-status", "failed");
  await expect(page.getByText("Stopped: budget exhausted")).toBeVisible();
  await page.goto("/demos");
  await axe(page);
});

test("reduced motion: the hero shows its final state without animating", async ({ browser }) => {
  const ctx = await browser.newContext({ reducedMotion: "reduce" });
  const page = await ctx.newPage();
  await page.goto("/");
  const running = await page.evaluate(() =>
    document.getAnimations().filter((a) => a.playState === "running" && (a.effect as KeyframeEffect | null)?.getComputedTiming().duration as number > 50).length);
  expect(running).toBe(0);
  await ctx.close();
});
