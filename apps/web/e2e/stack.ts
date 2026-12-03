/**
 * Isolated browser-test stack (Phase 23).
 *
 * Everything the suite touches is its own:
 *   Postgres database  stagehand_e2e   (dropped and recreated per suite run)
 *   Redis logical DB   13              (flushed per suite run)
 *   API                127.0.0.1:8012  (trace history in Postgres; no ClickHouse)
 *   web (Vite dev)     localhost:5174
 *   engine workers     spawned and killed by the suite, PIDs tracked
 * The developer's own database (stagehand), Redis DB 0, ClickHouse, and any
 * other project's containers are never touched. Model calls use the
 * deterministic mock provider (no keys, no network).
 */
import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { existsSync, mkdirSync, openSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const ROOT = path.resolve(HERE, "../../..");
const STATE_DIR = path.join(HERE, ".stack");
const STATE_FILE = path.join(STATE_DIR, "state.json");
export const LOG_DIR = path.join(STATE_DIR, "logs");

export const API_PORT = Number(process.env.E2E_API_PORT ?? 8012);
export const WEB_PORT = Number(process.env.E2E_WEB_PORT ?? 5174);
export const API_URL = `http://127.0.0.1:${API_PORT}`;
/** The browser talks to the API as "localhost" (same site as the web origin). */
export const BROWSER_API_URL = `http://localhost:${API_PORT}`;
export const WEB_URL = `http://localhost:${WEB_PORT}`;
const E2E_DB = "stagehand_e2e";
const E2E_REDIS_DB = 13;

/** POSTGRES_* from the repo .env (local) or the environment (CI). */
function postgresEnv(): Record<string, string> {
  const fromFile: Record<string, string> = {};
  const envPath = path.join(ROOT, ".env");
  if (existsSync(envPath)) {
    for (const line of readFileSync(envPath, "utf8").split("\n")) {
      const m = /^(POSTGRES_(?:HOST|PORT|USER|PASSWORD))=(.*)$/.exec(line.trim());
      if (m) fromFile[m[1]] = m[2].replace(/^["']|["']$/g, "");
    }
  }
  const pick = (k: string, d: string) => process.env[k] ?? fromFile[k] ?? d;
  return {
    POSTGRES_HOST: pick("POSTGRES_HOST", "localhost"),
    POSTGRES_PORT: pick("POSTGRES_PORT", "5432"),
    POSTGRES_USER: pick("POSTGRES_USER", "stagehand"),
    POSTGRES_PASSWORD: pick("POSTGRES_PASSWORD", "stagehand"),
  };
}

const redisBase = () => (process.env.E2E_REDIS_BASE ?? "redis://localhost:6379").replace(/\/\d*$/, "");

/** Environment shared by the API, the workers, and the CLI. */
export function stackEnv(extra: Record<string, string> = {}): NodeJS.ProcessEnv {
  return {
    ...process.env,
    ...postgresEnv(),
    DATABASE_URL: "",
    POSTGRES_DB: E2E_DB,
    REDIS_URL: `${redisBase()}/${E2E_REDIS_DB}`,
    APP_ENV: "development",
    TRACE_STORAGE: "postgres",
    CLICKHOUSE_ENABLED: "false",
    MODEL_PROVIDER: "mock",
    CHEAP_MODEL_NAME: "",
    STRONG_MODEL_NAME: "",
    OPENAI_API_KEY: "",
    ANTHROPIC_API_KEY: "",
    JWT_SECRET_KEY: "e2e-only-secret-not-used-anywhere-else-0123456789",
    BACKEND_CORS_ORIGINS: WEB_URL,
    // Many sign-ups per suite; limits themselves are covered by API tests.
    AUTH_RATE_LIMIT_PER_MINUTE: "10000",
    RUN_RATE_LIMIT_PER_MINUTE: "10000",
    EVAL_RATE_LIMIT_PER_MINUTE: "10000",
    // Fast recovery: a dead worker's run is reclaimed within seconds.
    LEASE_TTL_SECONDS: "4",
    HEARTBEAT_INTERVAL_SECONDS: "1",
    VISIBILITY_TIMEOUT_MS: "4000",
    RECLAIM_INTERVAL_SECONDS: "1",
    SWEEP_INTERVAL_SECONDS: "2",
    DISPATCH_GRACE_SECONDS: "1",
    ORPHAN_GRACE_SECONDS: "1",
    STAGEHAND_FAULTS: "",
    // Uploaded files stay inside the e2e state directory, never the dev store.
    ARTIFACT_STORE_DIR: path.join(STATE_DIR, "artifacts"),
    ...extra,
  };
}

function python(app: "api" | "worker"): string {
  const override = process.env[app === "api" ? "E2E_API_PYTHON" : "E2E_WORKER_PYTHON"];
  if (override) return override;
  const venv = path.join(ROOT, "apps", app, ".venv", "bin", "python");
  return existsSync(venv) ? venv : "python";
}

function run(cmd: string, args: string[], cwd: string, env: NodeJS.ProcessEnv): string {
  const r = spawnSync(cmd, args, { cwd, env, encoding: "utf8" });
  if (r.status !== 0) throw new Error(`${cmd} ${args.join(" ")} failed:\n${r.stdout}\n${r.stderr}`);
  return r.stdout;
}

/** Drop and recreate the e2e database, flush the e2e Redis DB, migrate. */
export function resetInfra(): void {
  const env = stackEnv();
  const script = `
import os, sqlalchemy as sa, redis
from sqlalchemy.engine import URL
db = os.environ["POSTGRES_DB"]
assert db.endswith("_e2e"), db  # never drop anything else
url = URL.create("postgresql+psycopg2", username=os.environ["POSTGRES_USER"],
                 password=os.environ["POSTGRES_PASSWORD"], host=os.environ["POSTGRES_HOST"],
                 port=int(os.environ["POSTGRES_PORT"]), database="postgres")
eng = sa.create_engine(url, isolation_level="AUTOCOMMIT")
with eng.connect() as c:
    c.execute(sa.text(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)'))
    c.execute(sa.text(f'CREATE DATABASE "{db}"'))
r = os.environ["REDIS_URL"]
assert r.endswith("/${E2E_REDIS_DB}"), r  # never flush anything else
redis.Redis.from_url(r).flushdb()
`;
  run(python("api"), ["-c", script], path.join(ROOT, "apps", "api"), env);
  run(python("api"), ["-m", "alembic", "upgrade", "head"], path.join(ROOT, "apps", "api"), env);
}

// --- processes ----------------------------------------------------------------------------

interface State {
  pids: Record<string, number>;
}

function readState(): State {
  try {
    return JSON.parse(readFileSync(STATE_FILE, "utf8")) as State;
  } catch {
    return { pids: {} };
  }
}

function track(name: string, pid: number | undefined): void {
  if (!pid) return;
  const s = readState();
  s.pids[name] = pid;
  writeFileSync(STATE_FILE, JSON.stringify(s));
}

function untrack(name: string): void {
  const s = readState();
  delete s.pids[name];
  writeFileSync(STATE_FILE, JSON.stringify(s));
}

function launch(name: string, cmd: string, args: string[], cwd: string, env: NodeJS.ProcessEnv): ChildProcess {
  mkdirSync(LOG_DIR, { recursive: true });
  const out = openSync(path.join(LOG_DIR, `${name}.log`), "w");
  const child = spawn(cmd, args, { cwd, env, stdio: ["ignore", out, out] });
  track(name, child.pid);
  child.on("exit", () => untrack(name));
  return child;
}

export function logOf(name: string): string {
  try {
    return readFileSync(path.join(LOG_DIR, `${name}.log`), "utf8");
  } catch {
    return "";
  }
}

/** Poll until `check` passes; no fixed sleeps in tests. */
export async function waitUntil(check: () => boolean | Promise<boolean>, what: string, timeoutMs = 30_000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    try {
      if (await check()) return;
    } catch {
      // not ready yet
    }
    if (Date.now() > deadline) throw new Error(`timed out waiting for ${what}`);
    await new Promise((r) => setTimeout(r, 150));
  }
}

const httpOk = (url: string) => async () => (await fetch(url)).ok;

/**
 * With E2E_REAL_MODEL set (real-model specs), the API reports Ollama in
 * GET /models, so the builder lists the installed models, and the local LLM
 * judge is enabled. Workers stay on the mock provider unless a spec starts an
 * Ollama worker itself, so the rest of the suite is unaffected.
 */
function realModelApiEnv(): Record<string, string> {
  const model = process.env.E2E_REAL_MODEL;
  if (!model) return {};
  const strong = process.env.E2E_REAL_TOOL_MODEL ?? "qwen2.5:3b";
  return {
    MODEL_PROVIDER: "ollama",
    CHEAP_MODEL_NAME: model,
    STRONG_MODEL_NAME: strong,
    JUDGE_MODEL: process.env.E2E_JUDGE_MODEL ?? strong,
  };
}

export async function startApi(): Promise<void> {
  launch("api", python("api"), ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(API_PORT)],
         path.join(ROOT, "apps", "api"), stackEnv(realModelApiEnv()));
  await waitUntil(httpOk(`${API_URL}/health`), "API /health", 60_000);
}

/**
 * The suite runs against the production build served by `vite preview`, so
 * the Content-Security-Policy and security headers are enforced exactly as
 * deployed (Phase 27). E2E_WEB_MODE=dev uses the dev server instead (no CSP).
 */
export async function startWeb(): Promise<void> {
  const web = path.join(ROOT, "apps", "web");
  const vite = path.join(web, "node_modules", "vite", "bin", "vite.js");
  const env = { ...process.env, VITE_API_BASE_URL: BROWSER_API_URL };
  if (process.env.E2E_WEB_MODE === "dev") {
    launch("web", process.execPath, [vite, "--port", String(WEB_PORT), "--strictPort"], web, env);
  } else {
    const outDir = path.join(STATE_DIR, "dist");
    const built = spawnSync(process.execPath, [vite, "build", "--outDir", outDir, "--emptyOutDir", "--logLevel", "warn"],
                            { cwd: web, env, encoding: "utf8" });
    if (built.status !== 0) throw new Error(`web build failed:\n${built.stdout}\n${built.stderr}`);
    launch("web", process.execPath, [vite, "preview", "--outDir", outDir, "--port", String(WEB_PORT), "--strictPort"],
           web, env);
  }
  await waitUntil(httpOk(WEB_URL), "web server", 60_000);
}

export interface EngineWorker {
  name: string;
  child: ChildProcess;
  /** Resolves with the exit code once the process exits. */
  exited: Promise<number | null>;
  stop: () => Promise<void>;
}

/** Start an engine worker; resolves once it is consuming the run stream. */
export async function startWorker(name = "worker", extraEnv: Record<string, string> = {}): Promise<EngineWorker> {
  const child = launch(name, python("worker"), ["-m", "worker.main"], path.join(ROOT, "apps", "worker"),
                       stackEnv(extraEnv));
  const exited = new Promise<number | null>((resolve) => child.on("exit", (code) => resolve(code)));
  let dead = false;
  void exited.then(() => (dead = true));
  await waitUntil(() => {
    if (dead) throw new Error(`${name} exited during startup:\n${logOf(name)}`);
    return logOf(name).includes("consuming stream");
  }, `${name} startup`, 30_000);
  return {
    name, child, exited,
    stop: async () => {
      if (dead) return;
      child.kill("SIGTERM");
      const timer = setTimeout(() => child.kill("SIGKILL"), 8000);
      await exited;
      clearTimeout(timer);
    },
  };
}

/** Kill every process this suite started (also those started by tests). */
export async function stopAll(): Promise<void> {
  const { pids } = readState();
  for (const pid of Object.values(pids)) {
    try {
      process.kill(pid, "SIGTERM");
    } catch {
      // already gone
    }
  }
  await waitUntil(() => Object.values(pids).every((pid) => {
    try {
      process.kill(pid, 0);
      return false;
    } catch {
      return true;
    }
  }), "processes to stop", 10_000).catch(() => {
    for (const pid of Object.values(pids)) {
      try {
        process.kill(pid, "SIGKILL");
      } catch {
        // gone
      }
    }
  });
  writeFileSync(STATE_FILE, JSON.stringify({ pids: {} }));
}

/** A tracked process by name (for tests that stop the shared worker). */
export function trackedPid(name: string): number | undefined {
  return readState().pids[name];
}

export async function killTracked(name: string): Promise<void> {
  const pid = trackedPid(name);
  if (!pid) return;
  try {
    process.kill(pid, "SIGTERM");
  } catch {
    untrack(name);
    return;
  }
  await waitUntil(() => {
    try {
      process.kill(pid, 0);
      return false;
    } catch {
      return true;
    }
  }, `${name} to stop`, 15_000);
  untrack(name);
}

/** Run the operator CLI against the e2e database (e.g. set-role). */
export function cli(args: string[]): string {
  return run(python("api"), ["-m", "app.cli", ...args], path.join(ROOT, "apps", "api"), stackEnv());
}

export function initStateDir(): void {
  mkdirSync(LOG_DIR, { recursive: true });
  writeFileSync(STATE_FILE, JSON.stringify({ pids: {} }));
}
