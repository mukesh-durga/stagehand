#!/usr/bin/env node
/**
 * Product screenshots shown on the landing page (public/previews/*.jpg).
 *
 * They are real: taken from the running dev stack (scripts/dev_stack.sh),
 * signed in as an account that has at least one completed run, on whatever
 * models the workers use. Nothing is drawn or edited.
 *
 *   node scripts/capture-previews.mjs --email <account> --password <pw>
 *        [--web http://localhost:5173] [--api http://localhost:8010]
 *        [--workflow <id>] [--run <id>] [--select <node id>]
 *        [--only evidence] [--evidence-run <id>] [--evidence-node <node id>]
 *
 * --evidence-run / --evidence-node add previews/evidence.jpg: a media step of a
 * real run (for example a document step) open beside the graph. --only evidence
 * leaves the other three untouched.
 */
import { mkdirSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { chromium } from "@playwright/test";

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, a, i, all) => (a.startsWith("--") ? [...acc, [a.slice(2), all[i + 1]]] : acc), []),
);
const WEB = args.web ?? "http://localhost:5173";
const API = args.api ?? "http://localhost:8010";
const OUT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../public/previews");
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
const run = runs.find((r) => r.id === args.run) ?? runs.find((r) => r.status === "completed");
if (!run) throw new Error("this account has no completed run to show");
const workflowId = args.workflow ?? run.workflow_id;

const browser = await chromium.launch({ channel: process.env.CHANNEL ?? "chrome" });
const context = await browser.newContext({ viewport: { width: 1600, height: 1000 }, deviceScaleFactor: 1 });
const page = await context.newPage();
await page.goto(`${WEB}/signin`);
await page.getByLabel("Email").fill(args.email);
await page.getByLabel("Password").fill(args.password);
await page.getByRole("button", { name: /sign in/i }).click();
await page.waitForURL(/\/dashboard$/);
const shot = (name) => page.screenshot({ path: path.join(OUT, `${name}.jpg`), type: "jpeg", quality: 84 });

// 0. Media evidence: a document, speech or vision step of a real run, open beside the graph.
if (args["evidence-run"]) {
  await page.goto(`${WEB}/runs/${args["evidence-run"]}`, { waitUntil: "networkidle" });
  await page.getByTestId("node-lanes").waitFor();
  await page.getByRole("button", { name: new RegExp(`^${args["evidence-node"] ?? "doc"}: `) }).first().click();
  await page.getByTestId("media-output").waitFor();
  await page.evaluate(() => document.getElementById("run-graph")?.scrollIntoView({ block: "start" }));
  await page.waitForTimeout(1500);
  await shot("evidence");
}
if (args.only === "evidence") {
  await browser.close();
  console.log(`previews/evidence.jpg written to ${OUT}`);
  process.exit(0);
}

// 1. Run debugger: the execution graph and the span waterfall of a real run.
await page.goto(`${WEB}/runs/${run.id}`, { waitUntil: "networkidle" });
await page.getByTestId("node-lanes").waitFor();
await page.evaluate(() => document.getElementById("run-graph")?.scrollIntoView({ block: "start" }));
await page.waitForTimeout(1200);
await shot("debugger");

// 2. Builder: the workflow on the canvas with a node open in the inspector.
await page.goto(`${WEB}/workflows/${workflowId}/builder`, { waitUntil: "networkidle" });
await page.locator(".react-flow__node").first().waitFor();
const node = args.select ? page.locator(`.react-flow__node[data-id="${args.select}"]`) : page.locator(".react-flow__node-agent").first();
await node.click();
await page.waitForTimeout(900);
await shot("builder");

// 3. Dashboard.
await page.goto(`${WEB}/dashboard`, { waitUntil: "networkidle" });
await page.getByTestId("run-graph").locator(".react-flow__node").first().waitFor();
await page.waitForTimeout(1500);
await shot("dashboard");

await browser.close();
console.log(`previews written to ${OUT}`);
