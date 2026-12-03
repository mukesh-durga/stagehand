import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test, type Page } from "@playwright/test";

import { API_URL, ROOT, killTracked, startWorker } from "./stack";
import { apiSignup, expectRunStatus, signInUI, type Account } from "./support";

/**
 * Optional: the multimodal reference workflows through the browser on REAL
 * local models (Ollama qwen2.5:3b, qwen2.5vl:3b, nomic-embed-text; whisper.cpp;
 * Tesseract). Skipped unless E2E_REAL_MULTIMODAL=1. No commercial API.
 *
 *   E2E_REAL_MULTIMODAL=1 SCREENSHOTS=1 npx playwright test e2e/real-multimodal.spec.ts
 *
 * SCREENSHOTS=1 writes docs/release/screenshots/real-*.jpg.
 */
const REAL = !!process.env.E2E_REAL_MULTIMODAL;
const MEDIA = path.join(ROOT, "apps/worker/demos/media");
const OUT = path.join(ROOT, "docs/release/screenshots");

async function shot(page: Page, name: string, fullPage = false) {
  if (!process.env.SCREENSHOTS) return;
  await page.waitForTimeout(400);
  await page.screenshot({ path: path.join(OUT, `real-${name}.jpg`), type: "jpeg", quality: 82, fullPage, animations: "disabled" });
}

async function upload(account: Account, file: string, type: string): Promise<string> {
  const form = new FormData();
  form.append("file", new Blob([new Uint8Array(readFileSync(path.join(MEDIA, file)))], { type }), file);
  const res = await fetch(`${API_URL}/artifacts`, { method: "POST", headers: { authorization: `Bearer ${account.token}` }, body: form });
  expect(res.status).toBe(201);
  return (await res.json()).id;
}

async function clone(account: Account, slug: string): Promise<string> {
  const res = await fetch(`${API_URL}/templates/${slug}/clone`, {
    method: "POST", headers: { "content-type": "application/json", authorization: `Bearer ${account.token}` }, body: "{}",
  });
  expect(res.status).toBe(201);
  return (await res.json()).id;
}

/** Attach files by name in the builder's run dialog, run, and open the run page. */
async function runWithFiles(page: Page, workflowId: string, files: Record<string, string>): Promise<string> {
  await page.goto(`/workflows/${workflowId}/builder`);
  await expect(page.locator(".react-flow__node").first()).toBeVisible();
  await page.getByRole("button", { name: /^Files \d+\/\d+$/ }).click();
  const dialog = page.getByRole("dialog", { name: "Files for this run" });
  for (const [name, id] of Object.entries(files)) {
    await dialog.getByLabel(`File for ${name}`).selectOption(id);
  }
  await dialog.getByRole("button", { name: "Done" }).click();
  await page.getByRole("button", { name: "Run", exact: true }).click();
  const link = page.getByRole("link", { name: /open run details/i });
  await expect(link).toBeVisible();
  const runId = (await link.getAttribute("href"))!.split("/").pop()!;
  await page.goto(`/runs/${runId}`);
  await expectRunStatus(page, "completed");
  return runId;
}

async function openNode(page: Page, id: string) {
  await page.getByRole("tab", { name: "Graph" }).click().catch(() => undefined);
  await page.locator(`.react-flow__node[data-id="${id}"]`).first().click();
  await expect(page.getByTestId("node-detail")).toBeVisible();
}

test.describe("real local multimodal models", () => {
  test.skip(!REAL, "set E2E_REAL_MULTIMODAL=1 (needs Ollama with qwen2.5:3b, qwen2.5vl:3b, nomic-embed-text)");
  test.use({ viewport: { width: 1500, height: 950 } });

  test("vision, retrieval, documents and speech through the browser", async ({ page }) => {
    test.setTimeout(600_000);
    const account = await apiSignup("realmm");
    await killTracked("worker");
    const real = await startWorker("real-mm", {
      MODEL_PROVIDER: "ollama", CHEAP_MODEL_NAME: "qwen2.5:0.5b", STRONG_MODEL_NAME: "qwen2.5:3b",
    });
    try {
      await signInUI(page, account);

      // Capabilities come from the live worker's probe-backed registry.
      await page.goto("/settings/providers");
      await expect(page.getByText("qwen2.5vl:3b", { exact: true })).toBeVisible({ timeout: 30_000 });
      await shot(page, "models");

      // B: a vision model reads the screenshot; retrieval finds the runbook page.
      const triage = await clone(account, "visual-incident-triage");
      const shotId = await upload(account, "alert_checkout.png", "image/png");
      const runbook = await upload(account, "runbooks.pdf", "application/pdf");
      await runWithFiles(page, triage, { screenshot: shotId, runbook });
      await openNode(page, "see");
      const detail = page.getByTestId("node-detail");
      await expect(detail).toContainText("5021");
      await expect(detail).toContainText("eu-west-1");
      await expect(detail).toContainText("image understanding: verified");
      await shot(page, "vision-output");
      await openNode(page, "find");
      await expect(page.getByTestId("node-detail")).toContainText("runbooks.pdf, page 2");
      await shot(page, "retrieval-output");

      // A: a scanned invoice is OCR'd; fields carry page evidence.
      const review = await clone(account, "document-review-evidence");
      const scan = await upload(account, "inv_scan_full.pdf", "application/pdf");
      await runWithFiles(page, review, { invoice: scan });
      await openNode(page, "doc");
      await expect(page.getByTestId("node-detail")).toContainText("INV-3317");
      await expect(page.getByTestId("node-detail")).toContainText("page 1");
      await shot(page, "document-evidence");

      // C: speech is transcribed locally; the router picks the urgent branch.
      const support = await clone(account, "audio-support-intelligence");
      const call = await upload(account, "call_urgent.wav", "audio/wav");
      await runWithFiles(page, support, { call });
      await openNode(page, "hear");
      await expect(page.getByTestId("node-detail")).toContainText(/checkout|check out/i);
      await expect(page.getByTestId("node-detail")).toContainText("whisper.cpp");
      await shot(page, "transcript");

      await page.goto("/usage");
      await expect(page.getByText("Today's quota", { exact: true })).toBeVisible();
      await shot(page, "usage", true);
    } finally {
      await real.stop();
      await startWorker("worker");
    }
  });
});
