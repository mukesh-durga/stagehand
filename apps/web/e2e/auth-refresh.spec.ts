/**
 * Session restore under navigation, reload and multiple tabs (audit A-P36-1).
 *
 * The race: a reload starts a refresh; the server rotates the refresh token;
 * the page navigates away before the response (and its new cookie) arrives.
 * To make the race deterministic, the test holds a row lock on the user's
 * session in the suite's own database (stagehand_e2e), so the refresh is
 * provably in flight inside the server while the browser navigates. Releasing
 * the lock lets the server rotate the token and answer a page that is gone.
 *
 * Reuse detection stays strict: presenting a token that was already rotated,
 * after the grace window, still revokes the session (last test).
 */
import { spawn } from "node:child_process";
import path from "node:path";

import { expect, test, type BrowserContext, type Page } from "@playwright/test";

import { BROWSER_API_URL, ROOT, WEB_URL, stackEnv } from "./stack";
import { apiSignup, signInUI } from "./support";

const GRACE_S = 10; // REFRESH_REUSE_GRACE_SECONDS default

/** Hold FOR UPDATE on the user's live sessions for `seconds` (own DB only). */
function holdSessionLock(email: string, seconds: number): { ready: Promise<void>; done: Promise<void> } {
  const code = `
import os, sys, time, psycopg2
c = psycopg2.connect(host=os.environ["POSTGRES_HOST"], port=os.environ["POSTGRES_PORT"],
                     user=os.environ["POSTGRES_USER"], password=os.environ["POSTGRES_PASSWORD"],
                     dbname=os.environ["POSTGRES_DB"])
cur = c.cursor()
cur.execute("SELECT s.id FROM auth_sessions s JOIN users u ON u.id = s.user_id "
            "WHERE u.email = %s AND s.revoked_at IS NULL FOR UPDATE OF s", (sys.argv[1],))
print("locked", cur.rowcount, flush=True)
time.sleep(float(sys.argv[2]))
c.rollback()
print("released", flush=True)
`;
  const py = path.join(ROOT, "apps/api/.venv/bin/python");
  const proc = spawn(py, ["-c", code, email, String(seconds)], { env: stackEnv() });
  let out = "";
  let err = "";
  proc.stderr.on("data", (d) => (err += String(d)));
  const ready = new Promise<void>((resolve, reject) => {
    proc.stdout.on("data", (d) => {
      out += String(d);
      if (/locked [1-9]/.test(out)) resolve();
    });
    proc.on("exit", () => reject(new Error(`lock holder exited early: ${out} ${err}`)));
  });
  const done = new Promise<void>((resolve) => proc.on("exit", () => resolve()));
  return { ready, done };
}

async function expectSignedIn(page: Page, url: RegExp): Promise<void> {
  await expect(page).toHaveURL(url);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(page.getByText("Restoring your session…")).toHaveCount(0);
}

const refreshRequest = (page: Page) =>
  page.waitForRequest((r) => r.url() === `${BROWSER_API_URL}/auth/refresh` && r.method() === "POST");

async function signedInContext(context: BrowserContext, tag: string) {
  const account = await apiSignup(tag);
  const page = await context.newPage();
  await signInUI(page, account);
  return { account, page };
}

test("navigating away while a session restore is in flight keeps the session (A-P36-1)", async ({ context }) => {
  test.setTimeout(90_000);
  const { account, page } = await signedInContext(context, "refresh-nav");
  await page.goto("/workflows");
  await expectSignedIn(page, /\/workflows$/);

  const lock = holdSessionLock(account.email, 2.5);
  await lock.ready;
  const sent = refreshRequest(page);
  await page.reload({ waitUntil: "commit" });
  await sent; // the restore is in flight and blocked inside the server
  await page.goto("/dashboard", { waitUntil: "commit" }); // abandons that page and its request
  await lock.done; // the server now rotates the token for a page that is gone

  await expectSignedIn(page, /\/dashboard$/);

  // The session was not revoked: past the reuse-grace window, a reload still
  // restores it (the old code presented the stale token here and was signed out).
  await page.waitForTimeout((GRACE_S + 1) * 1000);
  await page.reload();
  await expectSignedIn(page, /\/dashboard$/);
});

test("a reload while a refresh is in flight keeps the session", async ({ context }) => {
  const { account, page } = await signedInContext(context, "refresh-reload");
  await page.goto("/runs");
  await expectSignedIn(page, /\/runs$/);

  const lock = holdSessionLock(account.email, 2);
  await lock.ready;
  const sent = refreshRequest(page);
  await page.reload({ waitUntil: "commit" });
  await sent;
  await page.reload({ waitUntil: "commit" });
  await lock.done;
  await expectSignedIn(page, /\/runs$/);
});

test("several tabs restoring at once all stay signed in; signing out in one signs out the others", async ({ context }) => {
  const { page } = await signedInContext(context, "refresh-tabs");
  const others = [await context.newPage(), await context.newPage()];
  // All three tabs start without an access token and restore concurrently.
  await Promise.all([page, ...others].map((p, i) => p.goto(["/dashboard", "/workflows", "/runs"][i])));
  await expectSignedIn(page, /\/dashboard$/);
  await expectSignedIn(others[0], /\/workflows$/);
  await expectSignedIn(others[1], /\/runs$/);

  // Several authenticated requests at once after a reload share one refresh.
  const refreshes: string[] = [];
  page.on("request", (r) => {
    if (r.url().endsWith("/auth/refresh")) refreshes.push(r.url());
  });
  await page.reload();
  await expectSignedIn(page, /\/dashboard$/);
  expect(refreshes).toHaveLength(1);

  await page.goto("/settings");
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(page).toHaveURL(/\/$/);
  // The other tabs notice through the storage event and leave protected pages.
  await expect(others[0]).toHaveURL(/\/signin$/);
  await expect(others[1]).toHaveURL(/\/signin$/);
});

test("reusing a rotated refresh token after the grace window still revokes the session", async ({ context, page }) => {
  test.setTimeout(60_000);
  const { account } = await signedInContext(context, "refresh-reuse");
  await page.goto("/dashboard");
  await expectSignedIn(page, /\/dashboard$/);
  // The refresh cookie is scoped to Path=/auth on the API host.
  const stale = (await context.cookies(`${BROWSER_API_URL}/auth/refresh`)).find((c) => c.httpOnly);
  expect(stale, "refresh cookie").toBeTruthy();

  await page.reload(); // rotates the cookie
  await expectSignedIn(page, /\/dashboard$/);
  await page.waitForTimeout((GRACE_S + 1) * 1000);

  // An attacker replays the old cookie (with the CSRF token and an allowed Origin).
  const csrf = await page.evaluate(() => localStorage.getItem("stagehand_csrf"));
  const replay = await fetch(`${BROWSER_API_URL}/auth/refresh`, {
    method: "POST",
    headers: { Cookie: `${stale!.name}=${stale!.value}`, "X-CSRF-Token": csrf ?? "", Origin: WEB_URL },
  });
  expect(replay.status).toBe(401);
  expect(await replay.text()).toMatch(/reuse detected/i);

  // The whole session is revoked, including the legitimate tab.
  await page.reload();
  await expect(page).toHaveURL(/\/signin$/);
  expect(account.email).toBeTruthy();
});
