#!/usr/bin/env node
/**
 * Accessibility check of the multimodal interface's opened states: dialogs and
 * detail panels that the page-level sweep (a11y-sweep.mjs) does not open.
 *
 *   node scripts/a11y-states.mjs --account <file> --state <file>.state.json [--out <file.json>]
 *        [--web http://localhost:5173]
 *
 * `--account` is a two-line file (email, password); `--state` is the JSON the
 * capture seed wrote (workflow and run ids). axe-core, WCAG 2.1 A and AA, at
 * desktop and phone widths. Nothing is saved, uploaded or deleted: dialogs
 * are opened and cancelled.
 */
import { readFileSync, writeFileSync } from "node:fs";

import AxeBuilder from "@axe-core/playwright";
import { chromium } from "@playwright/test";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, a, i, all) => (a.startsWith("--") ? [...acc, [a.slice(2), all[i + 1]]] : acc), []),
);
const WEB = args.web ?? "http://localhost:5173";
const [email, password] = readFileSync(args.account, "utf8").split(/\s+/);
const state = JSON.parse(readFileSync(args.state, "utf8"));
const runOf = (prefix) => Object.entries(state.runs ?? {}).find(([k]) => k.startsWith(prefix))?.[1]?.id;
const wfDoc = state.wf?.["document-review-evidence"];
const runDoc = runOf("A ");
const runAudio = runOf("C ");

const STATES = [
  ["files: details dialog", "/files", async (p) => { await p.getByRole("button", { name: /^Details of / }).first().click(); await p.getByRole("dialog").waitFor(); }],
  ["files: delete confirmation", "/files", async (p) => { await p.getByRole("button", { name: /^Delete / }).first().click(); await p.getByRole("dialog", { name: /^Delete .+\?$/ }).waitFor(); }],
  ["files: search with no match", "/files", async (p) => { await p.getByLabel("Search files by name").fill("zzz-no-such-file"); await p.getByText(/No file name contains/).waitFor(); }],
  wfDoc && ["builder: document step inspector", `/workflows/${wfDoc}/builder`, async (p) => { await p.locator('.react-flow__node[data-id="doc"]').click(); await p.getByTestId("step-readiness").waitFor(); }],
  wfDoc && ["builder: files for this run", `/workflows/${wfDoc}/builder`, async (p) => { await p.getByRole("button", { name: /Files \d+\/\d+/ }).click(); await p.getByRole("dialog", { name: "Files for this run" }).waitFor(); }],
  runDoc && ["run: document step detail", `/runs/${runDoc}`, async (p) => { await p.getByRole("button", { name: /^doc: / }).first().click(); await p.getByTestId("media-output").waitFor(); }],
  runDoc && ["run: document_processed event", `/runs/${runDoc}`, async (p) => { await p.getByText("document_processed").first().click(); await p.waitForTimeout(500); }],
  runAudio && ["run: transcript detail", `/runs/${runAudio}`, async (p) => { await p.getByRole("button", { name: /^hear: / }).first().click(); await p.getByTestId("media-output").waitFor(); }],
  ["providers: revoke confirmation", "/settings/providers", async (p) => { await p.getByRole("button", { name: "Revoke", exact: true }).first().click(); await p.getByRole("dialog", { name: /^Revoke / }).waitFor(); }],
].filter(Boolean);

const VIEWPORTS = { desktop: [1600, 1000], mobile: [390, 844] };
const browser = await chromium.launch({ channel: process.env.E2E_BROWSER_CHANNEL ?? "chrome" });
const results = [];
for (const [vp, [width, height]] of Object.entries(VIEWPORTS)) {
  const ctx = await browser.newContext({ viewport: { width, height }, reducedMotion: "reduce" });
  const page = await ctx.newPage();
  await page.goto(`${WEB}/signin`);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: /sign in/i }).click();
  await page.waitForURL(/\/dashboard$/);
  for (const [name, route, open] of STATES) {
    let row = { state: name, viewport: vp, route };
    try {
      await page.goto(WEB + route, { waitUntil: "networkidle" }).catch(() => {});
      await page.waitForTimeout(600);
      await open(page);
      await page.waitForTimeout(500);
      const { violations, passes } = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
        .exclude(".react-flow__viewport").exclude(".react-flow__minimap").exclude(".react-flow__controls")
        .analyze();
      row = {
        ...row, rulesPassed: passes.length,
        violations: violations.map((v) => ({
          id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.length,
          examples: v.nodes.slice(0, 3).map((n) => ({ html: n.html.slice(0, 200), summary: n.failureSummary?.slice(0, 260) })),
        })),
      };
      console.log(`${vp.padEnd(8)} ${name.padEnd(36)} ${violations.length ? violations.map((v) => `${v.id} ×${v.nodes.length}`).join(", ") : "no violations"}`);
    } catch (err) {
      row = { ...row, notReached: String(err).split("\n")[0].slice(0, 200) };
      console.log(`${vp.padEnd(8)} ${name.padEnd(36)} NOT REACHED: ${row.notReached}`);
    }
    results.push(row);
  }
  await ctx.close();
}
await browser.close();
if (args.out) writeFileSync(args.out, JSON.stringify(results, null, 2));
const bad = results.filter((r) => r.violations?.length).length;
const missed = results.filter((r) => r.notReached).length;
console.log(`${results.length} states checked, ${bad} with violations, ${missed} not reached`);
process.exit(bad || missed ? 1 : 0);
