import path from "node:path";

import { expect, test, type Page } from "@playwright/test";

import { ROOT } from "./stack";
import { agent, apiCreateRun, apiCreateWorkflow, apiGetRun, apiSignup, edge, node, signInUI } from "./support";

/**
 * Release screenshots of every redesigned page (Phase 37). Not part of the
 * normal suite; run with:
 *
 *   SCREENSHOTS=1 npx playwright test e2e/screenshots.spec.ts
 *
 * Output: docs/release/screenshots/*.jpg. All data shown is created by this
 * spec on the isolated E2E stack (mock provider); none of it is real usage.
 */
test.skip(!process.env.SCREENSHOTS, "set SCREENSHOTS=1 to capture release screenshots");

const OUT = path.join(ROOT, "docs/release/screenshots");
const shot = (page: Page, name: string, fullPage = false) =>
  page.screenshot({ path: path.join(OUT, `${name}.jpg`), type: "jpeg", quality: 82, fullPage, animations: "disabled" });

const refund = { field: "query", op: "contains", value: "refund", ci: true };
const BRANCHING = {
  nodes: [
    node("in", "input", 0, 0),
    node("triage", "router", 230, 0, {
      mode: "first_match", default: "other",
      branches: [{ id: "refund", label: "Refund", condition: refund }, { id: "other", label: "Other", condition: { not: refund } }],
    }),
    agent("refunds", 480, -90, { mockDelayMs: 300 }),
    agent("general", 480, 90, { mockDelayMs: 300 }),
    agent("reply", 730, 0, { modelPolicy: "adaptive" }),
    node("out", "output", 970, 0),
  ],
  edges: [edge("in", "triage"), edge("triage", "refunds", "refund"), edge("triage", "general", "other"),
    edge("refunds", "reply"), edge("general", "reply"), edge("reply", "out")],
};

/** Full navigation, then wait for the app shell (session restored) and data. */
async function go(page: Page, route: string) {
  await page.goto(route);
  await page.getByRole("navigation").first().waitFor();
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(400);
}

async function waitDone(account: Parameters<typeof apiGetRun>[0], runId: string) {
  await expect.poll(async () => (await apiGetRun(account, runId)).status, { timeout: 30_000 }).toMatch(/completed|failed|cancelled/);
}

test("capture release screenshots", async ({ page, browser }) => {
  test.setTimeout(240_000);
  // Public pages.
  await page.setViewportSize({ width: 1600, height: 1000 });
  await page.goto("/");
  await page.waitForTimeout(1200);
  await shot(page, "01-landing");
  await shot(page, "01-landing-full", true);
  await page.goto("/signin");
  await shot(page, "02-sign-in");

  const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 });
  const m = await mobile.newPage();
  await m.goto("/");
  await m.waitForTimeout(1200);
  await m.screenshot({ path: path.join(OUT, "01-landing-mobile.jpg"), type: "jpeg", quality: 80 });
  await mobile.close();

  // Data for the app pages, created through the API.
  const account = await apiSignup("screens");
  const wf = await apiCreateWorkflow(account, "Refund triage", BRANCHING);
  const runs = [];
  for (const q of ["I would like a REFUND for order 7", "where is my parcel?", "refund please", "change my address"]) {
    runs.push(await apiCreateRun(account, wf.id, { query: q }));
  }
  for (const r of runs) await waitDone(account, r.id);

  await signInUI(page, account);
  await go(page, "/dashboard");
  await page.waitForTimeout(1500);
  await shot(page, "03-dashboard");
  await go(page, "/workflows");
  await shot(page, "04-workflows");
  await go(page, `/workflows/${wf.id}/builder`);
  await page.locator(".react-flow__node").first().waitFor();
  await page.locator('.react-flow__node[data-id="triage"]').click();
  await page.waitForTimeout(400);
  await shot(page, "05-builder");
  await page.getByLabel("Run input").fill("I would like a REFUND for order 7");
  await page.getByRole("button", { name: "Run", exact: true }).click();
  await page.waitForTimeout(2500);
  await shot(page, "05-builder-live-run");
  await page.keyboard.press("?");
  await shot(page, "05-builder-shortcuts");
  await page.keyboard.press("Escape");

  await go(page, `/runs/${runs[0].id}`);
  await page.getByTestId("run-graph").locator(".react-flow__node").first().waitFor();
  await page.waitForTimeout(800);
  await shot(page, "06-run-debugger");
  for (const [section, name] of [["Graph", "06-run-debugger-graph"], ["Models & tools", "06-run-debugger-calls"], ["Recovery", "06-run-debugger-recovery"]] as const) {
    await page.getByRole("navigation", { name: "Run sections" }).getByRole("link", { name: section }).click();
    await page.waitForTimeout(700);
    await shot(page, name);
  }
  await go(page, `/runs/${runs[0].id}/diff/${runs[1].id}`);
  await page.waitForTimeout(800);
  await shot(page, "07-run-diff");
  await go(page, "/runs");
  await shot(page, "08-runs");
  await go(page, "/routing");
  await page.waitForTimeout(800);
  await shot(page, "09-routing");
  await page.getByTestId("ucb-explainer").scrollIntoViewIfNeeded();
  await shot(page, "09-routing-ucb-explainer");
  await go(page, "/demos");
  await shot(page, "10-demos");
  await go(page, "/templates");
  await shot(page, "11-templates");
  await go(page, "/usage");
  await shot(page, "12-usage");
  await go(page, "/settings");
  await shot(page, "13-settings");
  await go(page, "/design-system");
  await shot(page, "14-design-system");
  await page.keyboard.press("ControlOrMeta+k");
  await shot(page, "15-command-palette");
});
