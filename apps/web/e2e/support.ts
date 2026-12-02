import { expect, type Page } from "@playwright/test";

import { API_URL } from "./stack";

export const PASSWORD = "correct horse battery staple";
let counter = 0;

export function uniqueEmail(tag: string): string {
  counter += 1;
  return `e2e-${tag}-${Date.now().toString(36)}${counter}@example.com`;
}

export interface Account {
  name: string;
  email: string;
  token: string;
}

async function call<T>(method: string, path: string, token?: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    method,
    headers: { "content-type": "application/json", ...(token ? { authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${method} ${path} -> ${res.status}: ${await res.text()}`);
  return (res.status === 204 ? undefined : await res.json()) as T;
}

/** Seed an account through the API (the browser flows sign in through the UI). */
export async function apiSignup(tag: string): Promise<Account> {
  const name = `E2E ${tag}`;
  const email = uniqueEmail(tag);
  const { access_token } = await call<{ access_token: string }>("POST", "/auth/signup", undefined,
                                                                 { name, email, password: PASSWORD });
  return { name, email, token: access_token };
}

export interface Workflow {
  id: string;
  name: string;
}

export function apiCreateWorkflow(account: Account, name: string, graph: Graph): Promise<Workflow> {
  return call<Workflow>("POST", "/workflows", account.token, { name, graph });
}

export function apiCreateRun(account: Account, workflowId: string, input: Record<string, unknown> = {},
                             runConfig?: Record<string, unknown>): Promise<{ id: string; status: string }> {
  return call("POST", `/workflows/${workflowId}/run`, account.token,
              runConfig ? { input, run_config: runConfig } : { input });
}

export function apiGetRun(account: Account, runId: string): Promise<{ id: string; status: string }> {
  return call("GET", `/runs/${runId}`, account.token);
}

export async function signInUI(page: Page, account: { email: string }): Promise<void> {
  await page.goto("/signin");
  await page.getByLabel("Email").fill(account.email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: /sign in/i }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
}

// --- graphs ----------------------------------------------------------------------------------

export interface Graph {
  nodes: { id: string; type: string; position: { x: number; y: number }; config: Record<string, unknown> }[];
  edges: { id: string; source: string; target: string; sourceHandle?: string }[];
}

export const node = (id: string, type: string, x: number, y = 0, config: Record<string, unknown> = {}) => ({
  id, type, position: { x, y }, config: { label: id, ...config },
});

export const edge = (source: string, target: string, sourceHandle?: string) => ({
  id: `${source}-${target}`, source, target, ...(sourceHandle ? { sourceHandle } : {}),
});

export const agent = (id: string, x: number, y = 0, config: Record<string, unknown> = {}) =>
  node(id, "agent", x, y, { prompt: `You are step ${id}.`, modelPolicy: "cheap", maxRetries: 0, ...config });

// --- canvas and run page -----------------------------------------------------------------

export const canvasNode = (page: Page, id: string) => page.locator(`.react-flow__node[data-id="${id}"]`);
export const nodeStatus = (page: Page, id: string) => canvasNode(page, id).getByTestId("node-status");

export async function openBuilder(page: Page, workflowId: string): Promise<void> {
  await page.goto(`/workflows/${workflowId}/builder`);
  await expect(page.locator(".react-flow__node").first()).toBeVisible();
}

/** Click Run in the builder; returns the new run id from the live panel. */
export async function runFromBuilder(page: Page): Promise<string> {
  await page.getByRole("button", { name: "Run", exact: true }).click();
  const link = page.getByRole("link", { name: /open run details/i });
  await expect(link).toBeVisible();
  const href = await link.getAttribute("href");
  return href!.split("/").pop()!;
}

export async function expectRunStatus(page: Page, status: string): Promise<void> {
  await expect(page.getByTestId("run-status")).toHaveAttribute("data-status", status);
}
