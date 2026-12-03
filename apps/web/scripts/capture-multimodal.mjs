#!/usr/bin/env node
/**
 * Screenshots of the multimodal and BYOK surfaces of a running stack, for
 * before/after review (docs/design-review/multimodal-refinement).
 *
 *   node scripts/capture-multimodal.mjs --out <dir> --account <file> [--state <file>]
 *        [--web http://localhost:5173] [--api http://localhost:8010]
 *        [--viewports desktop,laptop,mobile] [--only files,providers] [--reduced]
 *
 * <account file>: two lines, email then password, of an existing account.
 * <state file>: optional JSON {"wf": {slug: workflowId}, "runs": {label: {id}}}
 * naming the workflows and runs to open; without it the newest workflow and
 * run of the account are used. Nothing is created, changed or deleted.
 */
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";

import { chromium } from "@playwright/test";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, a, i, all) => (a.startsWith("--") ? [...acc, [a.slice(2), all[i + 1]?.startsWith("--") ? "1" : (all[i + 1] ?? "1")]] : acc), []),
);
const OUT = path.resolve(args.out ?? "capture-out");
const WEB = args.web ?? "http://localhost:5173";
const API = args.api ?? "http://localhost:8010";
const [email, password] = readFileSync(args.account, "utf8").split(/\s+/);
const state = args.state ? JSON.parse(readFileSync(args.state, "utf8")) : { wf: {}, runs: {} };
const SIZES = { desktop: [1600, 1000], laptop: [1280, 800], mobile: [390, 844] };
const want = (args.viewports ?? "desktop,laptop,mobile").split(",");
const only = args.only ? args.only.split(",") : null;
mkdirSync(OUT, { recursive: true });

async function api(pathname, token, body) {
  const res = await fetch(API + pathname, {
    method: body ? "POST" : "GET",
    headers: { "content-type": "application/json", ...(token ? { authorization: `Bearer ${token}` } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw new Error(`${pathname} -> ${res.status}`);
  return res.json();
}

const { access_token: token } = await api("/auth/signin", null, { email, password });
const runs = await api("/runs?limit=100", token);
const workflows = await api("/workflows", token);
const runOf = (prefix) => Object.entries(state.runs ?? {}).find(([k]) => k.startsWith(prefix))?.[1]?.id;
const wfDoc = state.wf?.["document-review-evidence"] ?? workflows[0]?.id;
const wfAudio = state.wf?.["audio-support-intelligence"];
const wfCross = state.wf?.["cross-modal-briefing"];
const wfVision = state.wf?.["visual-incident-triage"];
const runDoc = runOf("A inv_scan") ?? runs[0]?.id;
const runDocReview = runOf("A inv_native_no_po");
const runAudio = runOf("C call_urgent");
const runVision = runOf("B ");
const runCross = runOf("D ");

/** First node of one of these types in a workflow (for opening the inspector). */
async function nodeOfType(workflowId, types) {
  if (!workflowId) return null;
  const wf = await api(`/workflows/${workflowId}`, token);
  return wf.graph.nodes.find((n) => types.includes(n.type))?.id ?? null;
}
const docNode = await nodeOfType(wfDoc, ["document"]);
const audioNode = await nodeOfType(wfAudio, ["transcribe"]);

/** [name, url, {full, viewports, act}] */
const SHOTS = [
  ["landing", "/", { full: true, public: true, viewports: ["desktop", "mobile"] }],
  ["dashboard", "/dashboard", { viewports: ["desktop"] }],
  ["files", "/files", { full: true }],
  ["templates", "/templates", { full: true, viewports: ["desktop"] }],
  ["builder-document", wfDoc && `/workflows/${wfDoc}/builder`, {}],
  ["builder-document-inspector", wfDoc && docNode && `/workflows/${wfDoc}/builder`, {
    viewports: ["desktop", "laptop"],
    act: async (page) => { await page.locator(`.react-flow__node[data-id="${docNode}"]`).click(); },
  }],
  ["builder-audio-inspector", wfAudio && audioNode && `/workflows/${wfAudio}/builder`, {
    viewports: ["desktop"],
    act: async (page) => { await page.locator(`.react-flow__node[data-id="${audioNode}"]`).click(); },
  }],
  ["builder-cross-modal", wfCross && `/workflows/${wfCross}/builder`, { viewports: ["desktop", "laptop"] }],
  ["builder-vision", wfVision && `/workflows/${wfVision}/builder`, { viewports: ["desktop"] }],
  ["builder-run-files", wfDoc && `/workflows/${wfDoc}/builder`, {
    viewports: ["desktop", "mobile"],
    act: async (page) => { await page.getByRole("button", { name: /Files \d+\/\d+/ }).click(); },
  }],
  ["run-document", runDoc && `/runs/${runDoc}`, { full: true }],
  ["run-document-node", runDoc && docNode && `/runs/${runDoc}`, {
    act: async (page) => { await page.getByRole("button", { name: new RegExp(`^${docNode}: `) }).first().click(); },
  }],
  ["run-document-event", runDoc && `/runs/${runDoc}`, {
    viewports: ["desktop"],
    act: async (page) => { await page.getByText("document_processed").first().click(); },
  }],
  ["run-document-review", runDocReview && docNode && `/runs/${runDocReview}`, {
    viewports: ["desktop"],
    act: async (page) => { await page.getByRole("button", { name: new RegExp(`^${docNode}: `) }).first().click(); },
  }],
  ["run-audio-node", runAudio && audioNode && `/runs/${runAudio}`, {
    viewports: ["desktop", "mobile"],
    act: async (page) => { await page.getByRole("button", { name: new RegExp(`^${audioNode}: `) }).first().click(); },
  }],
  ["run-vision", runVision && `/runs/${runVision}`, { full: true, viewports: ["desktop"] }],
  ["run-cross-modal", runCross && `/runs/${runCross}`, { full: true, viewports: ["desktop"] }],
  ["providers", "/settings/providers", { full: true }],
  ["usage", "/usage", { full: true }],
  ["demos", "/demos", { full: true, viewports: ["desktop", "mobile"] }],
].filter(([name, url]) => url && (!only || only.includes(name)));

const browser = await chromium.launch({ channel: process.env.CHANNEL ?? "chrome" });
const problems = [];
for (const vp of want) {
  const [width, height] = SIZES[vp];
  const context = await browser.newContext({
    viewport: { width, height }, deviceScaleFactor: 1, reducedMotion: args.reduced ? "reduce" : "no-preference",
  });
  const page = await context.newPage();
  const errors = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text().slice(0, 200)));
  page.on("pageerror", (e) => errors.push(String(e).slice(0, 200)));
  await page.goto(`${WEB}/signin`);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: /sign in/i }).click();
  await page.waitForURL(/\/dashboard$/);
  for (const [name, url, o] of SHOTS) {
    if (o.viewports && !o.viewports.includes(vp)) continue;
    errors.length = 0;
    await page.goto(WEB + url, { waitUntil: "networkidle" }).catch(() => {});
    await page.waitForTimeout(o.public ? 1500 : 900);
    try {
      if (o.act) {
        await o.act(page);
        await page.waitForTimeout(700);
      }
    } catch (e) {
      problems.push(`${vp}/${name}: action failed: ${String(e).split("\n")[0].slice(0, 160)}`);
    }
    if (o.full) {
      // Reveal-on-scroll and lazily loaded previews appear only once seen.
      await page.evaluate(async () => {
        const el = document.querySelector("main") ?? document.documentElement;
        for (const target of [document.documentElement, el]) {
          for (let y = 0; y < target.scrollHeight; y += 500) {
            target.scrollTo?.(0, y);
            if (target === document.documentElement) window.scrollTo(0, y);
            await new Promise((r) => setTimeout(r, 90));
          }
          target.scrollTo?.(0, 0);
        }
        window.scrollTo(0, 0);
      });
      await page.waitForTimeout(700);
    }
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (overflow > 1) problems.push(`${vp}/${name}: page scrolls sideways by ${overflow}px`);
    for (const e of errors) problems.push(`${vp}/${name}: ${e}`);
    await page.screenshot({ path: path.join(OUT, `${vp}-${name}.jpg`), type: "jpeg", quality: 74, fullPage: Boolean(o.full), animations: "disabled" });
  }
  await context.close();
}
await browser.close();
writeFileSync(path.join(OUT, "capture-notes.json"), JSON.stringify({ captured_at: new Date().toISOString(), web: WEB, problems }, null, 2));
console.log(`${SHOTS.length} pages x ${want.join(",")} -> ${OUT}`);
console.log(problems.length ? `problems:\n  ${problems.join("\n  ")}` : "no console errors or sideways scroll");
