#!/usr/bin/env node
/**
 * Release evidence from the running application (real Ollama inference).
 *
 *   node scripts/capture-evidence.mjs --email <account> --password <pw>
 *        [--web http://localhost:5173] [--api http://localhost:8010]
 *        [--out ../../docs/release] [--frames <dir>]
 *
 * Needs the dev stack (scripts/dev_stack.sh start) with MODEL_PROVIDER=ollama.
 * Creates the account if it does not exist, builds a few workflows through the
 * API (synthetic inputs), runs them on the local models, then captures:
 *   <out>/screenshots-final/*.png   actual application screenshots
 *   <out>/recordings/*.webm         browser recordings (landing, live run, recovery demo)
 *   <frames>/                       frame sequences of the animations, for review
 * Every number on screen comes from these real runs; nothing is staged.
 */
import { mkdirSync, renameSync, writeFileSync } from "node:fs";
import path from "node:path";

import { chromium } from "@playwright/test";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, a, i, all) => (a.startsWith("--") ? [...acc, [a.slice(2), all[i + 1]]] : acc), []),
);
const WEB = args.web ?? "http://localhost:5173";
const API = args.api ?? "http://localhost:8010";
const OUT = path.resolve(args.out ?? "../../docs/release");
const SHOTS = path.join(OUT, "screenshots-final");
const VIDEOS = path.join(OUT, "recordings");
const FRAMES = path.resolve(args.frames ?? "frames");
for (const d of [SHOTS, VIDEOS, FRAMES]) mkdirSync(d, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let token = null;
async function api(method, pathname, body, ok = [200, 201, 202]) {
  const res = await fetch(API + pathname, {
    method,
    headers: { "content-type": "application/json", ...(token ? { authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (!ok.includes(res.status)) throw new Error(`${method} ${pathname} -> ${res.status} ${JSON.stringify(data)}`);
  return data;
}
async function waitRun(id, timeoutMs = 180_000) {
  const end = Date.now() + timeoutMs;
  for (;;) {
    const run = await api("GET", `/runs/${id}`);
    if (!["queued", "running"].includes(run.status)) return run;
    if (Date.now() > end) throw new Error(`run ${id} still ${run.status}`);
    await sleep(400);
  }
}
const n = (id, type, x, y, config = {}) => ({ id, type, position: { x, y }, config: { label: id, ...config } });
const e = (s, t, h) => ({ id: `${s}-${t}`, source: s, target: t, ...(h ? { sourceHandle: h } : {}) });

// ---------------------------------------------------------------- seed (API)
const signin = await fetch(`${API}/auth/signin`, {
  method: "POST", headers: { "content-type": "application/json" },
  body: JSON.stringify({ email: args.email, password: args.password }),
});
if (signin.ok) token = (await signin.json()).access_token;
else token = (await api("POST", "/auth/signup", { name: "Stagehand Demo", email: args.email, password: args.password })).access_token;

const triage = await api("POST", "/templates/support-incident-triage/clone", {});
const tools = await api("POST", "/workflows", {
  name: "Agent with a calculator",
  description: "An agent pinned to a local model decides when to call the calculator.",
  graph: {
    nodes: [n("in", "input", 0, 80), n("solve", "agent", 260, 80, {
      model: "qwen2.5:3b", executionMode: "tools", allowedTools: ["calculator"], toolCallMode: "auto",
      maxIterations: 4, maxTokens: 200, temperature: 0,
      prompt: "Use the calculator tool to compute the arithmetic in the input, then answer with the number.",
    }), n("out", "output", 520, 80)],
    edges: [e("in", "solve"), e("solve", "out")],
  },
});
const toolRun = await waitRun((await api("POST", `/workflows/${tools.id}/run`, { input: { query: "What is 48 * 12 + 7?" } })).id);
await api("POST", `/runs/${toolRun.id}/eval`, {
  eval_types: ["latency", "cost", "keyword_coverage", "tool_usage", "llm_as_judge"],
  expected_keywords: ["583"], expected_tools: ["calculator"],
});
const replay = await api("POST", `/runs/${toolRun.id}/replay`);
await waitRun(replay.id);
for (const q of ["I was charged twice for the March subscription.", "Do you have an office in Lisbon?"]) {
  await waitRun((await api("POST", `/workflows/${triage.id}/run`, { input: { message: q } })).id);
}
console.log(`seeded: triage ${triage.id}, tools run ${toolRun.id}, replay ${replay.id}`);

// ---------------------------------------------------------------- browser
const browser = await chromium.launch({ channel: process.env.CHANNEL ?? "chrome" });
const desktop = { viewport: { width: 1600, height: 1000 }, deviceScaleFactor: 1 };

async function signedInPage(ctx) {
  const page = await ctx.newPage();
  await page.goto(`${WEB}/signin`);
  await page.getByLabel("Email").fill(args.email);
  await page.getByLabel("Password").fill(args.password);
  await page.getByRole("button", { name: /sign in/i }).click();
  await page.waitForURL(/\/dashboard$/);
  return page;
}
const shot = (page, name, opts = {}) => page.screenshot({ path: path.join(SHOTS, `${name}.png`), ...opts });
async function frames(page, name, count, everyMs, clip) {
  const files = [];
  for (let i = 0; i < count; i += 1) {
    const f = path.join(FRAMES, `${name}-${String(i).padStart(2, "0")}.png`);
    await page.screenshot({ path: f, clip });
    files.push(f);
    await sleep(everyMs);
  }
  return files;
}
async function saveVideo(ctx, page, name) {
  const video = page.video();
  await ctx.close();
  if (video) renameSync(await video.path(), path.join(VIDEOS, `${name}.webm`));
}

// 1. Landing page: desktop and mobile shots, a recording and animation frames.
{
  const ctx = await browser.newContext({ ...desktop, recordVideo: { dir: VIDEOS, size: { width: 1280, height: 800 } } });
  const page = await ctx.newPage();
  await page.goto(WEB);
  await sleep(1200);
  await shot(page, "01-landing-desktop");
  const hero = await page.locator("figure, [data-testid=hero-illustration]").first().boundingBox().catch(() => null);
  await frames(page, "landing", 16, 350, hero ?? undefined);
  await sleep(4000);
  await saveVideo(ctx, page, "landing-animation");
  const mctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 });
  const m = await mctx.newPage();
  await m.goto(WEB);
  await sleep(1200);
  await shot(m, "02-landing-mobile");
  await mctx.close();
}

// 2. Live execution on real models in the builder (recorded).
let liveRunId = null;
{
  const ctx = await browser.newContext({ ...desktop, recordVideo: { dir: VIDEOS, size: { width: 1600, height: 1000 } } });
  const page = await signedInPage(ctx);
  await shot(page, "03-dashboard");
  await page.goto(`${WEB}/workflows/${triage.id}/builder`);
  await page.locator(".react-flow__node").first().waitFor();
  await sleep(800);
  await shot(page, "04-builder");
  await page.getByLabel("Run input").fill("Checkout returns HTTP 500 for every customer since the 14:00 deploy.");
  const created = page.waitForResponse((r) => /\/workflows\/[^/]+\/run$/.test(r.url()) && r.request().method() === "POST");
  await page.getByRole("button", { name: "Run", exact: true }).click();
  liveRunId = (await (await created).json()).id;
  let savedActive = false;
  for (let i = 0; i < 40; i += 1) {
    const f = path.join(FRAMES, `live-${String(i).padStart(2, "0")}.png`);
    await page.screenshot({ path: f });
    if (!savedActive && (await page.locator('[data-testid="node-status"][data-status="running"]').count()) > 0) {
      await shot(page, "05-active-real-model-execution");
      savedActive = true;
    }
    const done = await page.locator('[data-testid="node-status"][data-status="running"]').count() === 0
      && (await api("GET", `/runs/${liveRunId}`)).status !== "running" && i > 3;
    if (done) break;
    await sleep(150);
  }
  await waitRun(liveRunId);
  await sleep(1500);
  await shot(page, "06-builder-after-run");
  await saveVideo(ctx, page, "live-real-model-run");
}

// 3. Run debugger, tool use, evaluation, comparison, routing, demos.
{
  const ctx = await browser.newContext(desktop);
  const page = await signedInPage(ctx);
  await page.goto(`${WEB}/runs/${liveRunId}`);
  await page.getByTestId("run-status").waitFor();
  await sleep(1200);
  await shot(page, "07-run-debugger");
  await page.goto(`${WEB}/runs/${toolRun.id}`);
  await page.getByTestId("run-status").waitFor();
  await sleep(1000);
  await page.getByRole("link", { name: "Models & tools", exact: true }).click();
  await sleep(800);
  await shot(page, "08-dynamic-tool-invocation");
  await page.getByRole("link", { name: "Evals", exact: true }).click();
  await sleep(800);
  await shot(page, "09-evaluation-results");
  await page.goto(`${WEB}/runs/${toolRun.id}/diff/${replay.id}`);
  await sleep(1500);
  await shot(page, "10-run-comparison");
  await page.goto(`${WEB}/routing`);
  await sleep(1500);
  await shot(page, "11-model-routing");
  await page.goto(`${WEB}/runs`);
  await sleep(1000);
  await shot(page, "12-runs");
  await page.goto(`${WEB}/demos`);
  await sleep(1200);
  await page.getByText(/crash recovery/i).first().scrollIntoViewIfNeeded();
  await sleep(600);
  await shot(page, "13-recovery-demonstration");
  await page.getByText(/runtime governance/i).first().scrollIntoViewIfNeeded();
  await sleep(600);
  await shot(page, "14-runtime-governance-demonstration");
  await ctx.close();
}

// 4. Recovery demonstration page, recorded.
{
  const ctx = await browser.newContext({ ...desktop, recordVideo: { dir: VIDEOS, size: { width: 1600, height: 1000 } } });
  const page = await signedInPage(ctx);
  await page.goto(`${WEB}/demos`);
  await sleep(1000);
  await page.getByText(/crash recovery/i).first().scrollIntoViewIfNeeded();
  await sleep(6000);
  await saveVideo(ctx, page, "recovery-demonstration");
}
await browser.close();
writeFileSync(path.join(FRAMES, "index.json"), JSON.stringify({ liveRunId, toolRun: toolRun.id, replay: replay.id }, null, 2));
console.log(`screenshots: ${SHOTS}\nrecordings: ${VIDEOS}\nframes: ${FRAMES}`);
