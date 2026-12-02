import { writeFileSync } from "node:fs";
import path from "node:path";

import { expect, test, type Page } from "@playwright/test";

import { ROOT } from "./stack";
import { agent, apiCreateRun, apiCreateWorkflow, apiGetRun, apiSignup, edge, node, signInUI } from "./support";

/**
 * Frontend performance measurements (Phase 36). Not part of the normal suite:
 *
 *   PERF=1 npx playwright test e2e/perf.spec.ts
 *
 * Runs against the production build served by `vite preview` on this machine
 * (no network throttling, no CPU throttling). Writes
 * docs/release/evidence/frontend_perf.json.
 */
test.skip(!process.env.PERF, "set PERF=1 to measure");

interface Load { route: string; fcpMs: number | null; lcpMs: number | null; domContentLoadedMs: number; loadMs: number; jsKb: number; cssKb: number; longTasks: number; longTaskMs: number }

async function observeLoad(page: Page, route: string, ready: () => Promise<unknown>): Promise<Load> {
  await page.addInitScript(() => {
    const w = window as unknown as { __lcp: number; __lt: number[] };
    w.__lcp = 0;
    w.__lt = [];
    new PerformanceObserver((l) => { for (const e of l.getEntries()) w.__lcp = e.startTime; }).observe({ type: "largest-contentful-paint", buffered: true });
    new PerformanceObserver((l) => { for (const e of l.getEntries()) w.__lt.push(e.duration); }).observe({ type: "longtask", buffered: true });
  });
  await page.goto(route);
  await ready();
  await page.waitForTimeout(500);
  return page.evaluate((r) => {
    const w = window as unknown as { __lcp: number; __lt: number[] };
    const nav = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming;
    const fcp = performance.getEntriesByName("first-contentful-paint")[0]?.startTime ?? null;
    const res = performance.getEntriesByType("resource") as PerformanceResourceTiming[];
    const kb = (ext: string) => Math.round(res.filter((x) => x.name.split("?")[0].endsWith(ext)).reduce((a, x) => a + (x.encodedBodySize || x.transferSize), 0) / 1024);
    return {
      route: r, fcpMs: fcp && Math.round(fcp), lcpMs: Math.round(w.__lcp) || null,
      domContentLoadedMs: Math.round(nav.domContentLoadedEventEnd), loadMs: Math.round(nav.loadEventEnd),
      jsKb: kb(".js"), cssKb: kb(".css"), longTasks: w.__lt.length, longTaskMs: Math.round(w.__lt.reduce((a, b) => a + b, 0)),
    };
  }, route);
}

/** Frame intervals over `ms` of requestAnimationFrame. */
async function frames(page: Page, ms: number, during?: () => Promise<void>) {
  const done = page.evaluate((dur) => new Promise<number[]>((resolve) => {
    const out: number[] = [];
    let last = performance.now();
    const end = last + dur;
    const tick = (t: number) => { out.push(t - last); last = t; if (t < end) requestAnimationFrame(tick); else resolve(out); };
    requestAnimationFrame(tick);
  }), ms);
  if (during) await during();
  const d = (await done).slice(1).sort((a, b) => a - b);
  const pct = (p: number) => Math.round(d[Math.min(d.length - 1, Math.floor(p * d.length))] * 10) / 10;
  return { frames: d.length, p50Ms: pct(0.5), p95Ms: pct(0.95), maxMs: Math.round(d[d.length - 1]), over33ms: d.filter((x) => x > 33.4).length };
}

function grid(n: number) {
  const cols = 10;
  const nodes = [node("in", "input", -260, 0)];
  const edges = [];
  for (let i = 0; i < n; i++) {
    nodes.push(agent(`a${i}`, (i % cols) * 260, Math.floor(i / cols) * 120));
    edges.push(i < cols ? edge("in", `a${i}`) : edge(`a${i - cols}`, `a${i}`));
  }
  nodes.push(node("out", "output", cols * 260, 0));
  for (let i = n - cols; i < n; i++) edges.push(edge(`a${i}`, "out"));
  return { nodes, edges };
}

test("measure frontend performance", async ({ browser }) => {
  test.setTimeout(300_000);
  const result: Record<string, unknown> = { measuredAt: new Date().toISOString(), build: "vite production build via vite preview", throttling: "none" };

  // Cold loads, a fresh context each (empty cache).
  const loads: Load[] = [];
  for (const route of ["/", "/signin"]) {
    const ctx = await browser.newContext();
    const page = await ctx.newPage();
    loads.push(await observeLoad(page, route, () => page.getByRole("heading", { level: 1 }).first().waitFor()));
    await ctx.close();
  }
  const account = await apiSignup("perf");
  const small = await apiCreateWorkflow(account, "Perf small", { nodes: [node("in", "input", 0), agent("a", 250), node("out", "output", 500)], edges: [edge("in", "a"), edge("a", "out")] });
  const run = await apiCreateRun(account, small.id, { query: "x" });
  await expect.poll(async () => (await apiGetRun(account, run.id)).status, { timeout: 30_000 }).toBe("completed");
  const big = await apiCreateWorkflow(account, "Perf 100 nodes", grid(98));
  for (const [route, ready] of [
    ["/dashboard", (p: Page) => p.getByRole("heading", { level: 1 }).waitFor()],
    [`/runs/${run.id}`, (p: Page) => p.getByTestId("run-graph").locator(".react-flow__node").first().waitFor()],
    [`/workflows/${big.id}/builder`, (p: Page) => p.locator(".react-flow__node").nth(99).waitFor()],
  ] as const) {
    const ctx = await browser.newContext();
    const page = await ctx.newPage();
    await signInUI(page, account);
    loads.push(await observeLoad(page, route, () => ready(page)));
    await ctx.close();
  }
  result.loads = loads;

  // Landing hero animation smoothness while it plays.
  {
    const ctx = await browser.newContext();
    const page = await ctx.newPage();
    await page.goto("/");
    await page.waitForTimeout(800);
    result.heroAnimation = await frames(page, 3000);
    await ctx.close();
  }

  // Canvas responsiveness at the 100-node limit: frame times while panning.
  {
    const ctx = await browser.newContext();
    const page = await ctx.newPage();
    await signInUI(page, account);
    await page.goto(`/workflows/${big.id}/builder`);
    await page.locator(".react-flow__node").nth(99).waitFor();
    const pane = (await page.locator(".react-flow__pane").boundingBox())!;
    result.canvasPan100Nodes = await frames(page, 2500, async () => {
      await page.mouse.move(pane.x + pane.width / 2, pane.y + pane.height / 2);
      await page.mouse.down();
      for (let i = 0; i < 60; i++) await page.mouse.move(pane.x + pane.width / 2 - i * 6, pane.y + pane.height / 2 - i * 3);
      await page.mouse.up();
    });
    await page.locator(".react-flow__pane").click({ position: { x: 5, y: 5 } });
    await page.keyboard.press("f"); // fit view (builder shortcut)
    await page.waitForTimeout(600);
    let target: { x: number; y: number } | null = null;
    for (const n of await page.locator(".react-flow__node-agent").all()) {
      const b = await n.boundingBox();
      if (b && b.x > pane.x && b.y > pane.y && b.x + b.width < pane.x + pane.width && b.y + b.height < pane.y + pane.height) {
        target = { x: b.x + b.width / 2, y: b.y + b.height / 2 };
        break;
      }
    }
    if (!target) throw new Error("no agent node inside the canvas");
    const t0 = Date.now();
    await page.mouse.click(target.x, target.y);
    await page.getByLabel("Prompt").waitFor();
    result.selectNodeToInspectorMs = Date.now() - t0;
    await ctx.close();
  }

  const out = path.join(ROOT, "docs/release/evidence/frontend_perf.json");
  writeFileSync(out, JSON.stringify(result, null, 2) + "\n");
  console.log(JSON.stringify(result, null, 2));
});
