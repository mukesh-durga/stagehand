#!/usr/bin/env node
/**
 * Accessibility sweep of every page on a running stack, with axe-core
 * (WCAG 2.1 A and AA rules), at desktop and phone widths.
 *
 *   node scripts/a11y-sweep.mjs --out <file.json> --email <account> --password <pw>
 *        [--web http://localhost:5173] [--api http://localhost:8010]
 *
 * Each page is scrolled through and given time for entrance animations to
 * finish before it is measured, so contrast is checked on the settled page.
 * The React Flow canvas internals are excluded (third-party markup); the
 * nodes, palette and inspector around it are included. Nothing is modified.
 */
import { writeFileSync } from "node:fs";

import AxeBuilder from "@axe-core/playwright";
import { chromium } from "@playwright/test";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, a, i, all) => (a.startsWith("--") ? [...acc, [a.slice(2), all[i + 1]]] : acc), []),
);
const WEB = args.web ?? "http://localhost:5173";
const API = args.api ?? "http://localhost:8010";
const VIEWPORTS = { desktop: [1600, 1000], mobile: [390, 844] };

async function api(pathname, token, body) {
  const res = await fetch(API + pathname, {
    method: body ? "POST" : "GET",
    headers: { "content-type": "application/json", ...(token ? { authorization: `Bearer ${token}` } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw new Error(`${pathname}: HTTP ${res.status}`);
  return res.json();
}

const session = await api("/auth/signin", null, { email: args.email, password: args.password });
const token = session.access_token;
const workflows = await api("/workflows", token);
const runs = await api("/runs?limit=50", token).catch(() => []);
const runList = Array.isArray(runs) ? runs : (runs.items ?? []);
const done = runList.filter((r) => r.status === "completed");
const replay = done.find((r) => r.replay_of_run_id);
const wf = (Array.isArray(workflows) ? workflows : workflows.items ?? [])[0];

const PAGES = [
  ["landing", "/", false],
  ["signin", "/signin", false],
  ["signup", "/signup", false],
  ["dashboard", "/dashboard", true],
  ["workflows", "/workflows", true],
  ["templates", "/templates", true],
  wf && ["builder", `/workflows/${wf.id}/builder`, true],
  ["runs", "/runs", true],
  done[0] && ["run-debugger", `/runs/${done[0].id}`, true],
  replay && ["run-diff", `/runs/${replay.replay_of_run_id}/diff/${replay.id}`, true],
  ["routing", "/routing", true],
  ["demos", "/demos", true],
  ["ops", "/ops", true],
  ["usage", "/usage", true],
  ["files", "/files", true],
  ["providers", "/settings/providers", true],
  ["settings", "/settings", true],
].filter(Boolean);

const browser = await chromium.launch({ channel: process.env.CHANNEL ?? "chrome" });
const results = [];
for (const [vpName, [width, height]] of Object.entries(VIEWPORTS)) {
  const context = await browser.newContext({ viewport: { width, height } });
  const page = await context.newPage();
  await page.goto(`${WEB}/signin`);
  await page.getByLabel("Email").fill(args.email);
  await page.getByLabel("Password").fill(args.password);
  await page.getByRole("button", { name: /sign in/i }).click();
  await page.waitForURL(/\/dashboard$/);
  for (const [name, route, auth] of PAGES) {
    const p = auth ? page : await (await browser.newContext({ viewport: { width, height } })).newPage();
    await p.goto(WEB + route, { waitUntil: "networkidle" }).catch(() => {});
    await p.evaluate(async () => {
      for (const el of [document.scrollingElement, document.querySelector("main")]) {
        if (!el) continue;
        for (let y = 0; y < el.scrollHeight; y += 400) { el.scrollTo(0, y); await new Promise((r) => setTimeout(r, 50)); }
        el.scrollTo(0, 0);
      }
    });
    await p.waitForTimeout(1200);
    const { violations, passes } = await new AxeBuilder({ page: p })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
      .exclude(".react-flow__viewport").exclude(".react-flow__minimap").exclude(".react-flow__controls")
      .analyze();
    results.push({
      page: name, viewport: vpName, route, rulesPassed: passes.length,
      violations: violations.map((v) => ({
        id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.length,
        examples: v.nodes.slice(0, 3).map((n) => ({ html: n.html.slice(0, 200), summary: n.failureSummary?.slice(0, 260) })),
      })),
    });
    const n = violations.reduce((a, v) => a + v.nodes.length, 0);
    console.log(`${vpName.padEnd(8)} ${name.padEnd(14)} ${violations.length ? `${violations.length} rules, ${n} nodes: ${violations.map((v) => `${v.id}(${v.impact})`).join(", ")}` : "no violations"}`);
    if (!auth) await p.context().close();
  }
  await context.close();
}
await browser.close();

const summary = {
  measuredAt: new Date().toISOString(),
  tool: "axe-core via @axe-core/playwright, tags wcag2a wcag2aa wcag21a wcag21aa",
  pagesChecked: results.length,
  pagesWithViolations: results.filter((r) => r.violations.length).length,
  results,
};
if (args.out) writeFileSync(args.out, JSON.stringify(summary, null, 2) + "\n");
console.log(`${summary.pagesChecked} page/viewport combinations, ${summary.pagesWithViolations} with violations`);
