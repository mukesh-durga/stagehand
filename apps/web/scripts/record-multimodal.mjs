#!/usr/bin/env node
/**
 * Screen recording of one multimodal workflow on the running dev stack
 * (scripts/dev_stack.sh), for docs/design-review/multimodal-refinement.
 * Nothing is simulated: a file already in the account's library is attached,
 * the workflow runs on whatever models the workers use, and the finished run
 * is opened in the debugger. Video only; the browser records no audio.
 *
 *   node scripts/record-multimodal.mjs --out <dir> --account <file> --workflow <id>
 *        --file <filename in the library> [--step <node id to open, default "doc">]
 *        [--name document-workflow] [--web http://localhost:5173]
 *
 * `--account` is a two-line file (email, password). Writes <name>.webm and
 * three stills (<name>-attach.jpg, -running.jpg, -evidence.jpg).
 */
import { mkdirSync, readFileSync, renameSync } from "node:fs";
import path from "node:path";

import { chromium } from "@playwright/test";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, a, i, all) => (a.startsWith("--") ? [...acc, [a.slice(2), all[i + 1]]] : acc), []),
);
const WEB = args.web ?? "http://localhost:5173";
const OUT = path.resolve(args.out ?? "recordings");
const NAME = args.name ?? "document-workflow";
const STEP = args.step ?? "doc";
const SIZE = { width: 1440, height: 900 };
const [email, password] = readFileSync(args.account, "utf8").split(/\s+/);
mkdirSync(OUT, { recursive: true });
const still = (page, suffix) => page.screenshot({ path: path.join(OUT, `${NAME}-${suffix}.jpg`), type: "jpeg", quality: 82 });

const browser = await chromium.launch({ channel: process.env.E2E_BROWSER_CHANNEL ?? "chrome" });

// Sign in off camera; the recorded context reuses the session.
const auth = await browser.newContext({ viewport: SIZE });
const signin = await auth.newPage();
await signin.goto(`${WEB}/signin`);
await signin.getByLabel("Email").fill(email);
await signin.getByLabel("Password").fill(password);
await signin.getByRole("button", { name: /sign in/i }).click();
await signin.waitForURL(/\/dashboard$/);
const storageState = await auth.storageState();
await auth.close();

const context = await browser.newContext({ viewport: SIZE, recordVideo: { dir: OUT, size: SIZE }, storageState });
const page = await context.newPage();
await page.goto(`${WEB}/workflows/${args.workflow}/builder`, { waitUntil: "networkidle" });
await page.locator(".react-flow__node").first().waitFor();
await page.waitForTimeout(1800);

// Attach the file by name in the run-files dialog.
await page.getByRole("button", { name: /Files \d+\/\d+/ }).click();
const dialog = page.getByRole("dialog", { name: "Files for this run" });
await dialog.waitFor();
await page.waitForTimeout(900);
const select = dialog.getByRole("combobox").first();
const value = await select.locator("option").evaluateAll((opts, file) => opts.find((o) => o.textContent?.includes(file))?.value, args.file);
if (!value) throw new Error(`"${args.file}" is not in this account's library`);
await select.selectOption(value);
await page.waitForTimeout(1400);
await still(page, "attach");
await dialog.getByRole("button", { name: "Done" }).click();
await page.waitForTimeout(700);

// Run, and hold on the canvas until the run has finished.
await page.getByRole("button", { name: "Run", exact: true }).click();
await page.locator('[data-testid="node-status"][data-status="running"]').first().waitFor({ timeout: 30_000 }).catch(() => {});
await still(page, "running");
await page.getByRole("button", { name: "Run", exact: true }).waitFor({ timeout: 180_000 });
await page.locator('[data-testid="node-status"][data-status="running"]').first().waitFor({ state: "detached", timeout: 180_000 }).catch(() => {});
await page.waitForTimeout(2500);

// The same run in the debugger: open the media step and its evidence.
await page.goto(`${WEB}/runs`, { waitUntil: "networkidle" });
await page.waitForTimeout(700);
await page.locator("main a[href^='/runs/']").first().click();
await page.getByTestId("node-lanes").waitFor();
await page.waitForTimeout(1500);
await page.getByRole("button", { name: new RegExp(`^${STEP}: `) }).first().click();
await page.getByTestId("media-output").waitFor();
await page.waitForTimeout(1200);
await page.getByTestId("media-output").scrollIntoViewIfNeeded();
await page.waitForTimeout(3000);
await still(page, "evidence");

const video = page.video();
await context.close();
renameSync(await video.path(), path.join(OUT, `${NAME}.webm`));
await browser.close();
console.log(`${NAME}.webm and 3 stills -> ${OUT}`);
