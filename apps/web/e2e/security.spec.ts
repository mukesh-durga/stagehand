import { expect, test, type Page } from "@playwright/test";

import { agent, apiCreateWorkflow, apiSignup, edge, node, nodeStatus, openBuilder, runFromBuilder, signInUI } from "./support";

/**
 * Phase 27: the production build runs under its Content-Security-Policy with
 * no violations, across the canvas (React Flow), a live run over WebSocket,
 * charts and animations. The policy is enforced (not report-only), so a
 * violation would also break the page; this test makes it visible and named.
 */

async function watchCsp(page: Page): Promise<string[]> {
  const violations: string[] = [];
  await page.addInitScript(() => {
    document.addEventListener("securitypolicyviolation", (e) => {
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      ((window as any).__csp ??= []).push(`${e.violatedDirective} ${e.blockedURI}`);
    });
  });
  page.on("console", (msg) => {
    if (/content security policy/i.test(msg.text())) violations.push(msg.text());
  });
  return violations;
}

async function pageViolations(page: Page): Promise<string[]> {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  return page.evaluate(() => ((window as any).__csp ?? []) as string[]);
}

test("@smoke the app is served with a CSP and security headers", async ({ page }) => {
  const resp = await page.goto("/");
  const headers = resp!.headers();
  const csp = headers["content-security-policy"];
  expect(csp).toContain("script-src 'self'");
  expect(csp).toContain("frame-ancestors 'none'");
  expect(csp).not.toContain("unsafe-eval");
  expect(csp).not.toContain("unsafe-inline");
  expect(csp).toMatch(/connect-src [^;]*ws:\/\/localhost:\d+/);
  expect(headers["x-content-type-options"]).toBe("nosniff");
  expect(headers["x-frame-options"]).toBe("DENY");
  // The built index.html carries the same policy as a <meta> tag for static hosts.
  await expect(page.locator('meta[http-equiv="Content-Security-Policy"]')).toHaveAttribute("content", /script-src 'self'/);
});

test("@smoke no CSP violations across the canvas, a live run and the analysis pages", async ({ page }) => {
  const violations = await watchCsp(page);
  const account = await apiSignup("csp");
  const wf = await apiCreateWorkflow(account, "E2E csp", {
    nodes: [node("in", "input", 0), agent("a", 250, 0, { mockDelayMs: 600 }), node("out", "output", 500)],
    edges: [edge("in", "a"), edge("a", "out")],
  });
  await page.goto("/");
  await signInUI(page, account);
  await openBuilder(page, wf.id);
  const runId = await runFromBuilder(page);
  await expect(nodeStatus(page, "out")).toHaveAttribute("data-status", "completed");
  expect(await pageViolations(page)).toEqual([]);

  for (const path of [`/runs/${runId}`, "/runs", "/dashboard", "/routing", "/usage", "/templates", "/settings"]) {
    await page.goto(path);
    await page.waitForLoadState("networkidle");
    expect(await pageViolations(page), path).toEqual([]);
  }
  expect(violations).toEqual([]);
});
