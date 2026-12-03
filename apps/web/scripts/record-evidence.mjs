#!/usr/bin/env node
/**
 * Screen recordings of the running dev stack (scripts/dev_stack.sh), for
 * docs/design-review/recordings. Nothing is simulated: the workflow run is a
 * real run on whatever models the workers use.
 *
 *   node scripts/record-evidence.mjs --out <dir> --email <account> --password <pw>
 *        --workflow <id> [--query "..."] [--web http://localhost:5173]
 *
 * Writes:
 *   landing-hero.webm        the landing page: hero illustration, then a scroll through the sections
 *   workflow-execution.webm  the builder during a real run, then that run in the debugger
 *   workflow-execution-*.jpg stills from the same run (running, finished, debugger)
 */
import { mkdirSync, renameSync } from "node:fs";
import path from "node:path";

import { chromium } from "@playwright/test";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, a, i, all) => (a.startsWith("--") ? [...acc, [a.slice(2), all[i + 1]]] : acc), []),
);
const WEB = args.web ?? "http://localhost:5173";
const OUT = path.resolve(args.out ?? "recordings");
const SIZE = { width: 1280, height: 800 };
mkdirSync(OUT, { recursive: true });

const browser = await chromium.launch({ channel: process.env.CHANNEL ?? "chrome" });
const record = async (name, storageState, fn) => {
  const context = await browser.newContext({ viewport: SIZE, recordVideo: { dir: OUT, size: SIZE }, storageState });
  const page = await context.newPage();
  await fn(page);
  const video = page.video();
  await context.close();
  renameSync(await video.path(), path.join(OUT, `${name}.webm`));
  console.log(`${name}.webm`);
};

// 1. Landing page: the hero plays through its stages, then the page is scrolled.
await record("landing-hero", undefined, async (page) => {
  await page.goto(WEB + "/", { waitUntil: "networkidle" });
  await page.evaluate(() => document.querySelector("[aria-label^='Illustration'], svg[role='img']")?.scrollIntoView({ block: "center" }));
  await page.waitForTimeout(13_000);
  const height = await page.evaluate(() => document.documentElement.scrollHeight);
  for (let y = await page.evaluate(() => window.scrollY); y < height - SIZE.height; y += 16) {
    await page.evaluate((to) => window.scrollTo(0, to), y);
    await page.waitForTimeout(16);
  }
  await page.waitForTimeout(800);
});

// 2. A real run, watched from the builder, then opened in the debugger.
// Sign in off camera; the recorded context reuses the session cookie.
const auth = await browser.newContext({ viewport: SIZE });
const signin = await auth.newPage();
await signin.goto(`${WEB}/signin`);
await signin.getByLabel("Email").fill(args.email);
await signin.getByLabel("Password").fill(args.password);
await signin.getByRole("button", { name: /sign in/i }).click();
await signin.waitForURL(/\/dashboard$/);
const state = await auth.storageState();
await auth.close();

await record("workflow-execution", state, async (page) => {
  await page.goto(`${WEB}/workflows/${args.workflow}/builder`, { waitUntil: "networkidle" });
  await page.locator(".react-flow__node").first().waitFor();
  await page.waitForTimeout(1500);
  await page.getByLabel("Run input").fill(args.query ?? "The checkout API returns 502 since the last deploy");
  await page.waitForTimeout(400);
  await page.getByRole("button", { name: "Run", exact: true }).click();
  await page.waitForTimeout(450);
  await page.screenshot({ path: path.join(OUT, "workflow-execution-running.jpg"), type: "jpeg", quality: 80 });
  // Wait for the run to finish (the Stop button goes away), then hold on the result.
  await page.getByRole("button", { name: "Run", exact: true }).waitFor({ timeout: 120_000 });
  await page.locator('[data-testid="node-status"][data-status="running"]').first().waitFor({ state: "detached", timeout: 120_000 }).catch(() => {});
  await page.waitForTimeout(2500);
  await page.screenshot({ path: path.join(OUT, "workflow-execution-finished.jpg"), type: "jpeg", quality: 80 });
  await page.goto(`${WEB}/runs`, { waitUntil: "networkidle" });
  await page.waitForTimeout(700);
  await page.locator("main a[href^='/runs/']").first().click();
  await page.getByTestId("node-lanes").waitFor();
  await page.waitForTimeout(1200);
  await page.getByTestId("node-lanes").scrollIntoViewIfNeeded();
  await page.waitForTimeout(2500);
  await page.screenshot({ path: path.join(OUT, "workflow-execution-debugger.jpg"), type: "jpeg", quality: 80 });
});

await browser.close();
