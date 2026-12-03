import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test, type Page } from "@playwright/test";

import { API_URL, ROOT } from "./stack";
import { apiSignup, signInUI, type Account } from "./support";

/**
 * Multimodal UI (Phase 49) on the isolated E2E stack (mock provider): files,
 * media nodes, attaching files to a run, the media debugger views, provider
 * keys and quota meters. Real-model execution is covered by
 * apps/worker/demos/run_multimodal_workflows.py; here the mock provider
 * answers, so only the mechanics and the UI are asserted.
 *
 * SCREENSHOTS=1 also writes docs/release/screenshots/multimodal-*.jpg.
 */
const MEDIA = path.join(ROOT, "apps/worker/demos/media");
const OUT = path.join(ROOT, "docs/release/screenshots");

async function shot(page: Page, name: string, fullPage = false) {
  if (!process.env.SCREENSHOTS) return;
  await page.waitForTimeout(300);
  await page.screenshot({ path: path.join(OUT, `multimodal-${name}.jpg`), type: "jpeg", quality: 82, fullPage, animations: "disabled" });
}

async function apiUpload(account: Account, file: string, type: string): Promise<{ id: string; filename: string }> {
  const form = new FormData();
  form.append("file", new Blob([new Uint8Array(readFileSync(path.join(MEDIA, file)))], { type }), file);
  const res = await fetch(`${API_URL}/artifacts`, { method: "POST", headers: { authorization: `Bearer ${account.token}` }, body: form });
  expect(res.status, await res.clone().text()).toBe(201);
  return res.json();
}

async function apiClone(account: Account, slug: string): Promise<{ id: string }> {
  const res = await fetch(`${API_URL}/templates/${slug}/clone`, {
    method: "POST",
    headers: { "content-type": "application/json", authorization: `Bearer ${account.token}` },
    body: "{}",
  });
  expect(res.status).toBe(201);
  return res.json();
}

test.describe("multimodal", () => {
  test.use({ viewport: { width: 1500, height: 950 } });

  test("files: upload through the dropzone, preview, delete", async ({ page }) => {
    const account = await apiSignup("files");
    await signInUI(page, account);
    await page.goto("/files");
    await expect(page.getByRole("heading", { name: "Files" })).toBeVisible();
    await page.locator('input[type="file"]').setInputFiles([path.join(MEDIA, "alert_checkout.png"), path.join(MEDIA, "contract.pdf"), path.join(MEDIA, "call_routine.wav")]);
    for (const f of ["alert_checkout.png", "contract.pdf", "call_routine.wav"]) {
      await expect(page.getByText(f, { exact: true })).toBeVisible();
    }
    // Previews are fetched with the token and shown from object URLs.
    await expect(page.getByAltText("Preview of alert_checkout.png")).toBeVisible();
    await expect(page.getByAltText("Preview of contract.pdf")).toBeVisible();
    await expect(page.getByText(/1 page/)).toBeVisible();
    await shot(page, "files");
    // The summary strip counts what is stored, by kind.
    await expect(page.getByTestId("files-summary")).toContainText("3 files");
    // Search narrows the list by name; clearing it brings every file back.
    await page.getByLabel("Search files by name").fill("contract");
    await expect(page.getByTestId("file-card")).toHaveCount(1);
    await page.getByRole("button", { name: "Clear search" }).click();
    await expect(page.getByTestId("file-card")).toHaveCount(3);
    // Deleting asks first (Phase 62, a styled dialog since Phase 72): cancel keeps the file, confirm removes it.
    await page.getByRole("button", { name: "Delete call_routine.wav" }).click();
    const confirm = page.getByRole("dialog", { name: "Delete call_routine.wav?" });
    await expect(confirm).toContainText("Workflows that reference it by name will no longer find it.");
    await confirm.getByRole("button", { name: "Cancel" }).click();
    await expect(page.getByTestId("file-card")).toHaveCount(3);
    await page.getByRole("button", { name: "Delete call_routine.wav" }).click();
    await page.getByRole("dialog", { name: "Delete call_routine.wav?" }).getByRole("button", { name: "Delete file" }).click();
    await expect(page.getByText("call_routine.wav", { exact: true })).toHaveCount(0);
  });

  test("files: a list longer than one page offers 'Load more' (Phase 64)", async ({ page }) => {
    // The API pages at 100 by default; the page used to stop there silently.
    // 103 synthetic text files are served for the list call only (text has no
    // preview, so nothing else is requested for them).
    const fake = (i: number) => ({
      id: `00000000-0000-4000-8000-${String(i).padStart(12, "0")}`, filename: `note-${i}.txt`, kind: "text",
      media_type: "text/plain", size_bytes: 10, sha256: "0".repeat(64), metadata: {}, status: "ready",
      created_at: new Date().toISOString(), expires_at: null,
    });
    const offsets: string[] = [];
    await page.route(/\/artifacts\?/, async (route) => {
      const url = new URL(route.request().url());
      const offset = Number(url.searchParams.get("offset") ?? 0);
      offsets.push(String(offset));
      const all = Array.from({ length: 103 }, (_, i) => fake(i));
      await route.fulfill({ json: all.slice(offset, offset + Number(url.searchParams.get("limit") ?? 100)) });
    });
    const account = await apiSignup("filespage");
    await signInUI(page, account);
    await page.goto("/files");
    await expect(page.getByText("note-99.txt", { exact: true })).toBeVisible();
    await expect(page.getByText("note-100.txt", { exact: true })).toHaveCount(0);
    await page.getByRole("button", { name: "Load more files" }).click();
    await expect(page.getByText("note-102.txt", { exact: true })).toBeVisible();
    await expect(page.getByTestId("file-card").filter({ hasText: /note-\d+\.txt/ })).toHaveCount(103);
    await expect(page.getByRole("button", { name: "Load more files" })).toHaveCount(0);
    expect(offsets).toEqual(["0", "100"]);
  });

  test("builder: media nodes, attach a file, run, inspect media events", async ({ page }) => {
    const account = await apiSignup("mmbuild");
    const invoice = await apiUpload(account, "inv_native_full.pdf", "application/pdf");
    const wf = await apiClone(account, "document-review-evidence");
    await signInUI(page, account);
    await page.goto(`/workflows/${wf.id}/builder`);
    await expect(page.locator(".react-flow__node").first()).toBeVisible();

    // Palette lists the four media steps.
    for (const label of ["Vision", "Document", "Transcribe", "Retrieve"]) {
      await expect(page.getByRole("button", { name: label, exact: true })).toBeVisible();
    }
    // Document node configuration.
    await page.locator('.react-flow__node[data-id="doc"]').click();
    const inspector = page.getByRole("complementary", { name: "Node configuration" });
    await expect(inspector.getByText("Reads artifacts")).toBeVisible();
    await expect(inspector.getByText("Fields to extract")).toBeVisible();
    await expect(inspector.getByLabel("Field 1 name")).toHaveValue("invoice_number");
    await expect(inspector.getByText("Model resources")).toBeVisible();
    await shot(page, "builder-document");

    // Attach the uploaded invoice as input.artifacts.invoice, then run.
    await page.getByRole("button", { name: /Files 0\/1/ }).click();
    const dialog = page.getByRole("dialog", { name: "Files for this run" });
    await dialog.getByLabel("File for invoice").selectOption(invoice.id);
    await shot(page, "run-files");
    await dialog.getByRole("button", { name: "Done" }).click();
    await expect(page.getByRole("button", { name: /Files 1\/1/ })).toBeVisible();
    await page.getByRole("button", { name: "Run", exact: true }).click();
    const link = page.getByRole("link", { name: /open run details/i });
    await expect(link).toBeVisible();
    const runId = (await link.getAttribute("href"))!.split("/").pop()!;

    await page.goto(`/runs/${runId}`);
    await expect(page.getByText(/completed/i).first()).toBeVisible({ timeout: 30_000 });
    // Media events are tagged and readable.
    await page.getByRole("button", { name: "media", exact: true }).click().catch(() => undefined);
    await expect(page.getByText("document_processed").first()).toBeVisible();
    await page.getByText("document_processed").first().click();
    await expect(page.getByText("How pages were read")).toBeVisible();
    await shot(page, "run-document-event");
  });

  test("providers: a saved key is never shown again and never stored in the browser", async ({ page }) => {
    const account = await apiSignup("byok");
    await signInUI(page, account);
    await page.goto("/settings/providers");
    await expect(page.getByRole("heading", { name: "Models and providers" })).toBeVisible();
    await expect(page.getByText("Stagehand-hosted models")).toBeVisible();
    const fake = "sk-e2e-not-a-real-key-7f3a91";
    await page.getByLabel("Name").fill("Team OpenAI");
    await page.getByLabel(/^API key/).fill(fake);
    await page.getByRole("button", { name: "Save key" }).click();
    await expect(page.getByText("Team OpenAI")).toBeVisible();
    await expect(page.getByText("yours · key …3a91")).toBeVisible();
    await expect(page.getByLabel(/^API key/)).toHaveValue("");
    const html = await page.content();
    expect(html).not.toContain(fake);
    const stored = await page.evaluate(() => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }));
    expect(stored).not.toContain(fake);
    await shot(page, "providers", true);
    // OpenAI's adapter is labelled as emulator-tested, never as verified live.
    await expect(page.getByRole("list", { name: "Supported providers" }).getByText("emulator-tested").first()).toBeVisible();
    // Revoking asks first, in a styled dialog (Phase 73).
    await page.getByRole("button", { name: "Revoke", exact: true }).click();
    const confirm = page.getByRole("dialog", { name: 'Revoke "Team OpenAI"?' });
    await expect(confirm).toContainText("The stored key is wiped at once.");
    await confirm.getByRole("button", { name: "Revoke key" }).click();
    await expect(page.getByText("revoked", { exact: true })).toBeVisible();
    await expect(page.getByText("yours · key wiped")).toBeVisible();
  });

  test("usage: quota meters and who pays", async ({ page }) => {
    const account = await apiSignup("quota");
    await signInUI(page, account);
    await page.goto("/usage");
    await expect(page.getByText("Today's quota", { exact: true })).toBeVisible();
    await expect(page.getByRole("meter", { name: "Workflow runs" })).toBeVisible();
    await expect(page.getByText(/Resets/)).toBeVisible();
    await shot(page, "usage", true);
  });
});
