#!/usr/bin/env node
/**
 * Visual inspection of every page at desktop, laptop and phone sizes.
 *
 *   node scripts/inspect-ui.mjs --out <dir> [--web http://localhost:5173]
 *        [--api http://localhost:8010] --email <account> --password <pw>
 *        [--viewports desktop,laptop,mobile] [--pages builder,runs]
 *
 * Signs in as an existing account on a running stack (scripts/dev_stack.sh),
 * picks a real workflow, run and replay from that account, then for each page
 * and viewport saves a screenshot and records automatic findings:
 *   - horizontal page overflow (the page scrolls sideways)
 *   - clipped text (an element's text is wider than its box, no ellipsis)
 *   - console errors and failed requests
 * It also writes contact sheets (contact-<viewport>.png) for quick review.
 * Findings: <out>/findings.json. Nothing is modified.
 */
import { mkdirSync, writeFileSync } from "node:fs";
import path from "node:path";

import { chromium } from "@playwright/test";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, a, i, all) => (a.startsWith("--") ? [...acc, [a.slice(2), all[i + 1]]] : acc), []),
);
const OUT = path.resolve(args.out ?? "inspect-out");
const WEB = args.web ?? "http://localhost:5173";
const API = args.api ?? "http://localhost:8010";
const ALL_VIEWPORTS = { desktop: [1600, 1000], laptop: [1280, 800], mobile: [390, 844] };
const VIEWPORTS = Object.fromEntries(
  Object.entries(ALL_VIEWPORTS).filter(([k]) => !args.viewports || args.viewports.split(",").includes(k)),
);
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

const { access_token: token } = await api("/auth/signin", null, { email: args.email, password: args.password });
const runs = await api("/runs?limit=100", token);
const done = runs.filter((r) => r.status === "completed");
const replay = done.find((r) => r.replay_of_run_id);
const runId = (replay ? runs.find((r) => r.id === replay.replay_of_run_id) : done[0])?.id ?? runs[0]?.id;
const workflowId = runs.find((r) => r.id === runId)?.workflow_id;

const PAGES = [
  ["landing", "/", false],
  ["signin", "/signin", false],
  ["signup", "/signup", false],
  ["dashboard", "/dashboard", true],
  ["workflows", "/workflows", true],
  ["builder", `/workflows/${workflowId}/builder`, true],
  ["runs", "/runs", true],
  ["run-debugger", `/runs/${runId}`, true],
  ["run-diff", replay ? `/runs/${replay.replay_of_run_id}/diff/${replay.id}` : null, true],
  ["routing", "/routing", true],
  ["templates", "/templates", true],
  ["ops", "/ops", true],
  ["usage", "/usage", true],
  ["settings", "/settings", true],
  ["demos", "/demos", true],
  ["not-found", "/no-such-page", true],
].filter(([name, url]) => url && (!args.pages || args.pages.split(",").includes(name)));

const browser = await chromium.launch({ channel: process.env.CHANNEL ?? "chrome" });
const findings = [];
const shots = {};
for (const [vp, [width, height]] of Object.entries(VIEWPORTS)) {
  const context = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: 1 });
  const page = await context.newPage();
  const errors = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text().slice(0, 200)));
  page.on("requestfailed", (r) => {
    const why = r.failure()?.errorText ?? "";
    if (!why.includes("ERR_ABORTED")) errors.push(`request failed: ${r.url()} ${why}`);
  });
  // Sign in through the UI once per viewport (the refresh cookie lives in the context).
  await page.goto(`${WEB}/signin`);
  await page.getByLabel("Email").fill(args.email);
  await page.getByLabel("Password").fill(args.password);
  await page.getByRole("button", { name: /sign in/i }).click();
  await page.waitForURL(/\/dashboard$/);
  for (const [name, url, authed] of PAGES) {
    errors.length = 0;
    if (!authed) await context.clearCookies().catch(() => {});
    await page.goto(WEB + url, { waitUntil: "networkidle" }).catch(() => {});
    await page.waitForTimeout(name === "landing" ? 1500 : 800);
    const issues = await page.evaluate(() => {
      const out = [];
      const doc = document.documentElement;
      if (doc.scrollWidth > window.innerWidth + 1) out.push(`page scrolls sideways: ${doc.scrollWidth}px > ${window.innerWidth}px`);
      for (const el of document.querySelectorAll("body *")) {
        const cs = getComputedStyle(el);
        if (cs.visibility === "hidden" || cs.display === "none" || el.closest(".sr-only,[aria-hidden=true],svg,.react-flow__minimap")) continue;
        const text = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim().length > 1);
        if (!text) continue;
        const clips = cs.overflowX === "hidden" || cs.overflow === "hidden" || cs.overflowX === "clip";
        if (clips && cs.textOverflow !== "ellipsis" && el.scrollWidth > el.clientWidth + 2) {
          out.push(`clipped text <${el.tagName.toLowerCase()} class="${String(el.className).slice(0, 60)}">: "${el.textContent.trim().slice(0, 50)}"`);
        }
        const r = el.getBoundingClientRect();
        if (r.width > 0 && r.right > window.innerWidth + 1 && cs.position !== "fixed" && !el.closest("[data-scroll-x],.overflow-x-auto,.overflow-auto,.react-flow")) {
          out.push(`past the right edge <${el.tagName.toLowerCase()}>: "${el.textContent.trim().slice(0, 40)}" (right=${Math.round(r.right)})`);
        }
      }
      return [...new Set(out)].slice(0, 12);
    });
    const file = `${vp}-${name}.png`;
    if (vp === "mobile" && name === "landing") {
      // Sections reveal as they scroll into view: walk the page before a full-page capture.
      await page.evaluate(async () => {
        for (let y = 0; y < document.documentElement.scrollHeight; y += 400) {
          window.scrollTo(0, y);
          await new Promise((r) => setTimeout(r, 100));
        }
        window.scrollTo(0, 0);
      });
      await page.waitForTimeout(800);
    }
    await page.screenshot({ path: path.join(OUT, file), fullPage: vp === "mobile" });
    shots[vp] = [...(shots[vp] ?? []), [name, file]];
    if (issues.length || errors.length) findings.push({ viewport: vp, page: name, url, issues, errors: [...errors] });
    if (!authed) {
      // Sign back in for the next protected page.
      await page.goto(`${WEB}/signin`);
      await page.getByLabel("Email").fill(args.email);
      await page.getByLabel("Password").fill(args.password);
      await page.getByRole("button", { name: /sign in/i }).click();
      await page.waitForURL(/\/dashboard$/);
    }
  }
  await context.close();
}

// Contact sheets: a grid of thumbnails per viewport, screenshotted as one image.
const sheet = await (await browser.newContext({ viewport: { width: 1800, height: 1200 } })).newPage();
for (const [vp, list] of Object.entries(shots)) {
  const cols = vp === "mobile" ? 8 : 4;
  const html = `<body style="margin:0;background:#111;font:12px system-ui;color:#ddd">
    <div style="display:grid;grid-template-columns:repeat(${cols},1fr);gap:6px;padding:6px">
    ${list.map(([n, f]) => `<figure style="margin:0"><img src="file://${path.join(OUT, f)}" style="width:100%;${vp === "mobile" ? "max-height:900px;object-fit:cover;object-position:top" : ""}"><figcaption>${n}</figcaption></figure>`).join("")}
    </div></body>`;
  writeFileSync(path.join(OUT, `contact-${vp}.html`), html);
  await sheet.goto(`file://${path.join(OUT, `contact-${vp}.html`)}`);
  await sheet.waitForTimeout(300);
  await sheet.screenshot({ path: path.join(OUT, `contact-${vp}.png`), fullPage: true });
}
await browser.close();
writeFileSync(path.join(OUT, "findings.json"), JSON.stringify({ runId, workflowId, replay: replay?.id ?? null, findings }, null, 2));
console.log(`${findings.length} page/viewport combinations with findings; screenshots in ${OUT}`);
for (const f of findings) console.log(`- ${f.viewport} ${f.page}: ${[...f.issues, ...f.errors].join(" | ").slice(0, 400)}`);
