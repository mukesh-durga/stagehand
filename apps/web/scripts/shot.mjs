#!/usr/bin/env node
/**
 * One screenshot of one route of the running dev stack, for visual iteration.
 *
 *   node scripts/shot.mjs <route> <out.png> [--w 1600] [--h 1000] [--full]
 *        [--auth] [--wait 900] [--scroll 0] [--click "<role>:<name>"] [--reduced]
 *        [--email demo@stagehand.local] [--password …] [--web http://localhost:5173]
 */
import { chromium } from "@playwright/test";

const [route, out, ...rest] = process.argv.slice(2);
const flag = (n) => rest.includes(`--${n}`);
const opt = (n, d) => (rest.includes(`--${n}`) ? rest[rest.indexOf(`--${n}`) + 1] : d);
const WEB = opt("web", "http://localhost:5173");

const browser = await chromium.launch({ channel: process.env.CHANNEL ?? "chrome" });
const context = await browser.newContext({
  viewport: { width: Number(opt("w", 1600)), height: Number(opt("h", 1000)) },
  deviceScaleFactor: Number(opt("dpr", 1)),
  reducedMotion: flag("reduced") ? "reduce" : "no-preference",
});
const page = await context.newPage();
page.on("console", (m) => m.type() === "error" && console.log("console error:", m.text().slice(0, 300)));
page.on("pageerror", (e) => console.log("page error:", String(e).slice(0, 300)));
if (flag("auth")) {
  await page.goto(`${WEB}/signin`);
  await page.getByLabel("Email").fill(opt("email", "demo@stagehand.local"));
  await page.getByLabel("Password").fill(opt("password", "stagehand-demo-123"));
  await page.getByRole("button", { name: /sign in/i }).click();
  await page.waitForURL(/\/dashboard$/);
}
await page.goto(WEB + route, { waitUntil: "networkidle" }).catch(() => {});
await page.waitForTimeout(Number(opt("wait", 900)));
for (let i = 0; i < rest.length; i++) {
  if (rest[i] === "--click") {
    const [role, name] = rest[i + 1].split(":");
    await page.getByRole(role, { name }).first().click();
    await page.waitForTimeout(500);
  }
}
if (opt("scroll")) {
  await page.evaluate((y) => window.scrollTo(0, Number(y)), opt("scroll"));
  await page.waitForTimeout(900);
}
if (flag("full")) {
  // Reveal-on-scroll sections only appear once seen: walk the page first.
  await page.evaluate(async () => {
    for (let y = 0; y < document.documentElement.scrollHeight; y += 500) {
      window.scrollTo(0, y);
      await new Promise((r) => setTimeout(r, 120));
    }
    window.scrollTo(0, 0);
  });
  await page.waitForTimeout(900);
}
await page.screenshot({ path: out, fullPage: flag("full") });
await browser.close();
