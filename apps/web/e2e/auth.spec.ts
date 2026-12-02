import { expect, test } from "@playwright/test";

import { PASSWORD, signInUI, uniqueEmail } from "./support";

test("@smoke account creation, sign-out, sign-in, and session restore after reload", async ({ page }) => {
  const email = uniqueEmail("auth");

  // Account creation through the public sign-up form.
  await page.goto("/signup");
  await page.getByLabel("Name").fill("Ada E2E");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create Account" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);

  // The access token lives in memory only; a reload restores it from the
  // HttpOnly refresh cookie (Phase 20).
  await page.reload();
  await expect(page).toHaveURL(/\/dashboard$/);
  // Wait until the restore has finished (the dashboard renders only after it).
  // Navigating away mid-refresh aborts the response that carries the rotated
  // cookie; see the audit entry A-P36-1.
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await page.goto("/settings");
  await expect(page.getByText(`(${email})`)).toBeVisible();

  // Sign out: back to the public site; protected pages now redirect.
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(page).toHaveURL(/\/$/);
  await page.goto("/workflows");
  await expect(page).toHaveURL(/\/signin$/);

  // A wrong password is refused with a message, not a crash.
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("not the password");
  await page.getByRole("button", { name: /sign in/i }).click();
  await expect(page.getByText(/invalid|incorrect/i)).toBeVisible();

  // Sign in again.
  await signInUI(page, { email });
});
