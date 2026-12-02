import { defineConfig, devices } from "@playwright/test";

import { WEB_URL } from "./e2e/stack";

/**
 * Browser end-to-end tests (Phase 23). See docs/e2e.md.
 *
 *   npm run e2e            # full suite against the isolated stack
 *   npm run e2e:smoke      # the CI subset (@smoke)
 *
 * Locally the installed Google Chrome is used (no browser download); CI uses
 * Playwright's Chromium (E2E_BROWSER_CHANNEL unset there).
 */
const channel = process.env.CI ? undefined : (process.env.E2E_BROWSER_CHANNEL ?? "chrome");

export default defineConfig({
  testDir: "./e2e",
  globalSetup: "./e2e/global-setup.ts",
  // One shared stack with real worker processes: tests run one at a time.
  workers: 1,
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 20_000 },
  outputDir: "./e2e/.results",
  reporter: [["list"], ["html", { outputFolder: "./e2e/.report", open: "never" }]],
  use: {
    baseURL: WEB_URL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "off",
    actionTimeout: 15_000,
  },
  projects: [{ name: "chrome", use: { ...devices["Desktop Chrome"], channel, viewport: { width: 1600, height: 1000 } } }],
});
