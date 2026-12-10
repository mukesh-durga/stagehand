#!/usr/bin/env python3
"""Cloud-profile rehearsal on a disposable Linux host (CI: native ARM64 runner).

    python3 scripts/release/cloud_stack_rehearsal.py --report /tmp/stack-report.json

Runs the documented cloud stack (docker-compose.yml + docker-compose.cloud.yml,
profiles app + ollama) exactly as the runbook starts it, then checks it the way
an operator would on the VM:

  config      only Caddy publishes host ports
  start       `up -d --build --wait`, every health check green
  runtime     native architecture, non-root uid 10001, writable artifact volume
  exposure    Postgres, Redis, ClickHouse, the API and Ollama unreachable from the host
  https       Caddy TLS, HSTS, /metrics hidden, /health/{db,redis,clickhouse}
  tools       Tesseract OCR, whisper.cpp transcription (WER), RLIMIT_AS, in the worker image
  guards      unsafe production settings stop the API and worker
  secrets     no generated secret value appears in any container log
  workload    sign-up (invite), tool workflow run through Redis -> worker -> ClickHouse,
              artifact upload, sealed BYOK credential
  durability  queued runs survive a SIGKILL of Redis (AOF); worker stop/kill and recovery
  resources   idle memory per container, limits, image and volume sizes
  backup      scripts/cloud/backup.sh + ClickHouse trace export
  restore     fresh volumes, scripts/cloud/restore.sh, ClickHouse import, data verified,
              credential opens with the backed-up key and not with another
  rollback    previous API image (one migration behind): naive start fails,
              documented procedure (downgrade with the new image first) works, roll forward

No model is pulled: inference is NOT exercised here (that needs the Oracle VM).
The .env must come from scripts/release/ci_cloud_env.py. Secret values are read
from it but never printed; every line this script prints is redacted.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ["docker", "compose", "-f", "docker-compose.yml", "-f", "docker-compose.cloud.yml",
           "--profile", "app", "--profile", "ollama"]
BASE = "https://localhost"
SECRET_NAMES = ("POSTGRES_PASSWORD", "REDIS_PASSWORD", "CLICKHOUSE_PASSWORD", "JWT_SECRET_KEY",
                "CREDENTIAL_PUBLIC_KEY", "CREDENTIAL_PRIVATE_KEY", "SIGNUP_INVITE_CODES")
RUN_STREAM = "stream:workflow_runs"  # worker/config.py run_stream_key; not overridden by the cloud .env
CALL_REFERENCE = ("Hi, this is Dana from accounting. Our invoice export has failed twice since Monday with error "
                  "code 5021. Please escalate it before the quarter closes on Friday.")

ENV: dict[str, str] = {}
RESULTS: list[dict[str, Any]] = []
MEASURED: dict[str, Any] = {}


# ---------------------------------------------------------------- helpers

def load_env() -> None:
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            ENV[k.strip()] = v.split(" #")[0].strip()


def redact(text: str) -> str:
    for name in SECRET_NAMES:
        v = ENV.get(name, "")
        if len(v) >= 8:
            text = text.replace(v, f"<{name}>")
    return text


def say(msg: str) -> None:
    print(redact(msg), flush=True)


def record(section: str, name: str, ok: bool, detail: Any = "") -> bool:
    RESULTS.append({"section": section, "check": name, "ok": bool(ok), "detail": redact(str(detail))[:400]})
    say(f"  [{'PASS' if ok else 'FAIL'}] {section}: {name}" + (f" - {detail}" if detail != "" else ""))
    return bool(ok)


def sh(args: list[str], *, input: str | bytes | None = None, check: bool = True, timeout: float = 900,
       env: dict[str, str] | None = None, binary: bool = False) -> subprocess.CompletedProcess:
    # .env is the only source of deployment values, as on the VM: Compose lets
    # shell variables override .env, and CI's workflow-level POSTGRES_PASSWORD
    # (for the x86 jobs' service containers) once replaced the generated one.
    base = {k: v for k, v in os.environ.items()
            if k not in ENV and not k.startswith(("POSTGRES_", "REDIS_", "CLICKHOUSE_"))}
    p = subprocess.run(args, cwd=ROOT, input=input, capture_output=True, timeout=timeout,
                       text=not binary, env={**base, **(env or {})})
    if check and p.returncode != 0:
        out = p.stdout if not binary else p.stdout.decode(errors="replace")
        err = p.stderr if not binary else p.stderr.decode(errors="replace")
        raise RuntimeError(redact(f"command failed ({p.returncode}): {' '.join(args[:12])}\n{out[-3000:]}\n{err[-3000:]}"))
    return p


def dc(*args: str, **kw: Any) -> subprocess.CompletedProcess:
    return sh([*COMPOSE, *args], **kw)


def container_id(service: str) -> str:
    return dc("ps", "-a", "-q", service).stdout.strip().splitlines()[0]


def exit_code(service: str) -> str:
    return sh(["docker", "inspect", "-f", "{{.State.ExitCode}}", container_id(service)]).stdout.strip()


def in_worker(code: str, *, env: dict[str, str] | None = None, timeout: float = 600) -> subprocess.CompletedProcess:
    extra = [x for k, v in (env or {}).items() for x in ("-e", f"{k}={v}")]
    return dc("exec", "-T", *extra, "worker", "python", "-c", code, check=False, timeout=timeout)


_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE  # Caddy's internal CA for "localhost" (a real host gets Let's Encrypt)


def http(method: str, path: str, body: Any = None, token: str = "", *, raw: bytes | None = None,
         ctype: str = "application/json", timeout: float = 60) -> tuple[int, dict[str, str], bytes]:
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    headers = {"Content-Type": ctype} if data is not None else {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def jhttp(method: str, path: str, body: Any = None, token: str = "") -> Any:
    code, _, data = http(method, path, body, token)
    if code >= 400:
        raise RuntimeError(f"{method} {path} -> {code}: {data[:300]!r}")
    return json.loads(data or b"null")


def wait_health(timeout: float = 240) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if http("GET", "/health/db", timeout=5)[0] == 200:
                return True
        except OSError:
            pass
        time.sleep(2)
    return False


TOOL_GRAPH = {
    "nodes": [{"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
              {"id": "t", "type": "tool", "position": {"x": 1, "y": 0},
               "config": {"toolName": "calculator", "expression": "6*7"}},
              {"id": "out", "type": "output", "position": {"x": 2, "y": 0}, "config": {}}],
    "edges": [{"id": "1", "source": "in", "target": "t"}, {"id": "2", "source": "t", "target": "out"}],
}


def wait_run(run_id: str, token: str, timeout: float = 120) -> dict[str, Any]:
    end = time.time() + timeout
    run: dict[str, Any] = {}
    while time.time() < end:
        run = jhttp("GET", f"/runs/{run_id}", token=token)
        if run["status"] in ("completed", "failed", "cancelled"):
            return run
        time.sleep(0.5)
    return run


def ch_count(run_id: str | None = None) -> int:
    where = f" WHERE run_id = '{run_id}'" if run_id else ""
    q = f"SELECT count() FROM stagehand.trace_events{where}"
    out = dc("exec", "-T", "clickhouse", "sh", "-c", f'clickhouse-client --password "$CLICKHOUSE_PASSWORD" -q "{q}"')
    return int(out.stdout.strip())


def redis_cli(*args: str) -> str:
    cmd = "REDISCLI_AUTH=\"$REDIS_PASSWORD\" redis-cli " + " ".join(args)
    return dc("exec", "-T", "redis", "sh", "-c", cmd).stdout.strip()


# ---------------------------------------------------------------- stages

def stage_config() -> None:
    cfg = json.loads(dc("config", "--format", "json").stdout)
    MEASURED["project"] = cfg.get("name")
    published = {name: [p.get("published") for p in svc.get("ports") or []]
                 for name, svc in cfg["services"].items() if svc.get("ports")}
    record("config", "only caddy publishes host ports", set(published) == {"caddy"}, published)
    limits = {name: (svc.get("deploy") or {}).get("resources", {}).get("limits", {})
              for name, svc in cfg["services"].items()}
    MEASURED["limits"] = limits
    record("config", "every service has a memory limit", all(v.get("memory") for v in limits.values()), limits)


PREFLIGHT = {
    "api": ("import os;from app.config import get_settings;from app.core import production_guard as g;"
            "s=get_settings();u=os.environ.get('DATABASE_URL','');"
            "print({'env_DATABASE_URL':bool(u),'settings_url':bool(s.database_url),"
            "'url_pw_len':len(g.url_password(s.database_url) or ''),'postgres_pw_len':len(s.postgres_password),"
            "'fatal':g.problems(s)[0],'warn':g.problems(s)[1]})"),
    "worker": ("import os;from worker.config import get_settings;from worker import production_guard as g;"
               "s=get_settings();u=os.environ.get('DATABASE_URL','');"
               "print({'env_DATABASE_URL':bool(u),'settings_url':bool(s.database_url),"
               "'url_pw_len':len(g.url_password(s.database_url) or ''),"
               "'fatal':g.problems(s)[0],'warn':g.problems(s)[1]})"),
}


def stage_preflight() -> None:
    """Settings as each container resolves them (lengths and guard messages only, never values)."""
    for svc, code in PREFLIGHT.items():
        p = dc("run", "--rm", "--no-deps", "-T", "--entrypoint", "python", svc, "-c", code, check=False, timeout=180)
        out = (p.stdout.strip().splitlines() or [p.stderr[-300:]])[-1]
        record("preflight", f"{svc}: production guard has no fatal problem in the container", "'fatal': []" in out, out)


def stage_start() -> None:
    t0 = time.time()
    dc("up", "-d", "--build", "--wait", "--wait-timeout", "900", timeout=1800)
    MEASURED["stack_start_seconds"] = round(time.time() - t0, 1)
    rows = []
    out = dc("ps", "-a", "--format", "json").stdout.strip()
    items = json.loads(out) if out.startswith("[") else [json.loads(x) for x in out.splitlines() if x.strip()]
    for it in items:
        rows.append((it["Service"], it["State"], it.get("Health", "")))
    MEASURED["services"] = rows
    expected = {"postgres", "redis", "clickhouse", "api", "worker", "ollama", "caddy"}
    record("start", "all seven services running", {r[0] for r in rows if r[1] == "running"} == expected, rows)
    healthy = {r[0] for r in rows if r[2] == "healthy"}
    record("start", "health checks green (postgres, redis, clickhouse, api, ollama)",
           {"postgres", "redis", "clickhouse", "api", "ollama"} <= healthy, sorted(healthy))
    logs = dc("logs", "api").stdout
    record("start", "API applied migrations on start (start.sh)", "alembic upgrade head" in logs, "")


def stage_runtime() -> None:
    for svc in ("api", "worker"):
        out = dc("exec", "-T", svc, "python", "-c",
                 "import os,platform,pathlib,tempfile;"
                 "p=pathlib.Path('/data/artifacts');f=p/'.probe';f.write_text('x');f.unlink();"
                 "print(platform.machine(),os.getuid(),os.getgid())").stdout.split()
        record("runtime", f"{svc}: native arch, uid 10001, artifacts writable",
               out[0] in ("aarch64", "x86_64") and out[1] == "10001", " ".join(out))
        MEASURED["arch"] = out[0]
    imports = dc("exec", "-T", "worker", "python", "-c",
                 "import psycopg2,redis,clickhouse_connect,pypdfium2,PIL,cryptography;"
                 "print(psycopg2.__version__.split()[0],redis.__version__,clickhouse_connect.__version__)",
                 check=False)
    record("runtime", "worker: native drivers import (psycopg2, redis, clickhouse_connect, pypdfium2, PIL)",
           imports.returncode == 0, (imports.stdout or imports.stderr).strip()[-200:])
    packaged = dc("exec", "-T", "api", "python", "-c",
                  "from app.services.reconciliation_service import known_tool_names; print(len(known_tool_names()))",
                  check=False)
    record("runtime", "api: packaged data present", packaged.returncode == 0 and int(packaged.stdout.strip() or 0) > 0,
           packaged.stdout.strip())


def stage_exposure() -> None:
    open_ports = []
    for port in (5432, 6379, 8123, 9000, 8000, 11434):
        s = socket.socket()
        s.settimeout(2)
        try:
            s.connect(("127.0.0.1", port))
            open_ports.append(port)
        except OSError:
            pass
        finally:
            s.close()
    record("exposure", "no data/model/API port reachable from the host", not open_ports, open_ports or "none open")
    ps = sh(["docker", "ps", "--format", "{{.Names}}\t{{.Ports}}"]).stdout.splitlines()
    pub = [line for line in ps if "->" in line]
    record("exposure", "only the caddy container publishes ports",
           all("caddy" in line for line in pub) and len(pub) == 1, pub)


def stage_https() -> None:
    code, headers, body = http("GET", "/health")
    record("https", "GET /health through Caddy (TLS)", code == 200, body[:80])
    h = {k.lower(): v for k, v in headers.items()}
    record("https", "HSTS header set, Server header removed",
           "max-age" in h.get("strict-transport-security", "") and "server" not in h, h.get("strict-transport-security"))
    for p in ("/health/db", "/health/redis", "/health/clickhouse"):
        code, _, body = http("GET", p)
        record("https", f"GET {p}", code == 200 and b"connected" in body, body[:120])
    code, _, _ = http("GET", "/metrics")
    record("https", "/metrics is not public", code == 404, code)
    try:
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_CTX))
        r = opener.open("http://localhost/health", timeout=10)
        record("https", "plain HTTP redirects to HTTPS", r.geturl().startswith("https://"), r.geturl())
    except Exception as exc:  # noqa: BLE001
        record("https", "plain HTTP redirects to HTTPS", False, exc)


def stage_tools() -> None:
    dc("cp", "apps/worker/tests/data/support_call.wav", "worker:/tmp/call.wav")
    dc("cp", "apps/worker/demos/media/inv_scan_full.pdf", "worker:/tmp/scan.pdf")
    v = dc("exec", "-T", "worker", "tesseract", "--version", check=False)
    record("tools", "tesseract runs", v.returncode == 0, (v.stdout or v.stderr).splitlines()[0])
    ocr = in_worker(
        "import json,pathlib;from worker.media.pdf import render_page_png;from worker.media.ocr import ocr_png;"
        "png=render_page_png(pathlib.Path('/tmp/scan.pdf').read_bytes(),1);r=ocr_png(png);"
        "print(json.dumps({'words':r['words'],'conf':r['mean_confidence'],'ms':r['duration_ms'],"
        "'invoice':'invoice' in r['text'].lower()}))")
    try:
        o = json.loads(ocr.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        o = {"error": (ocr.stderr or "")[-300:]}
    record("tools", "OCR of the scanned invoice (render + tesseract under RLIMIT_AS)",
           o.get("invoice") and o.get("words", 0) >= 10 and (o.get("conf") or 0) >= 80, o)
    MEASURED["ocr_page_ms"] = o.get("ms")
    w = in_worker(
        "import json,subprocess,time;from worker.media.metrics import wer;t=time.monotonic();"
        "p=subprocess.run(['whisper-cli','-m','/models/whisper/ggml-base.bin','-f','/tmp/call.wav','-t','4','-nt',"
        "'-l','en'],capture_output=True,text=True,timeout=600);"
        f"ref={CALL_REFERENCE!r};"
        "print(json.dumps({'rc':p.returncode,'s':round(time.monotonic()-t,2),'wer':round(wer(ref,p.stdout),3)}))")
    try:
        r = json.loads(w.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        r = {"error": (w.stderr or "")[-300:]}
    record("tools", "whisper.cpp transcribes the 10.9 s call (base model, 4 threads), WER <= 0.25",
           r.get("rc") == 0 and r.get("wer", 1) <= 0.25, r)
    MEASURED["whisper_10_9s_clip_seconds"] = r.get("s")
    lim = in_worker(
        "import sys;from worker.media import proc\n"
        "try:\n proc.run_cancellable([sys.executable,'-c','x = bytearray(3 * 1024**3)'],slot='pdf',timeout_s=30,"
        "memory_limit_mb=512);print('NOT STOPPED')\n"
        "except proc.ProcessorError as e:\n print('stopped:',type(e).__name__)")
    record("tools", "RLIMIT_AS stops a runaway child inside the worker container",
           "stopped:" in lim.stdout, lim.stdout.strip() or lim.stderr[-200:])


def stage_scripts() -> None:
    """The cloud scripts' own Compose command lines resolve every service they use."""
    import re
    import shlex
    for script, args in (("install_models.sh", ["exec", "-T", "ollama", "ollama", "list"]),
                         ("backup.sh", ["exec", "-T", "api", "true"]),
                         ("restore.sh", ["ps", "--services", "api", "worker"])):
        line = re.search(r"^COMPOSE=\((.*)\)$", (ROOT / "scripts/cloud" / script).read_text(), re.M)
        p = sh([*shlex.split(line.group(1)), *args], check=False, timeout=120) if line else None
        record("scripts", f"{script}: its Compose command reaches {args[2] if args[0] == 'exec' else 'api, worker'}",
               p is not None and p.returncode == 0, (p.stderr.strip()[-160:] if p else "no COMPOSE line"))


def stage_guards() -> None:
    # A short secret is rejected by settings validation (before the guard); a long
    # low-entropy one passes validation and must be refused by the guard.
    p = dc("run", "--rm", "--no-deps", "-T", "-e", "JWT_SECRET_KEY=changeme", "api", check=False, timeout=180)
    record("guards", "api refuses a short JWT_SECRET_KEY (settings validation)",
           p.returncode != 0 and "JWT_SECRET_KEY must be a random value" in p.stdout + p.stderr, f"exit {p.returncode}")
    cases = [("api", {"JWT_SECRET_KEY": "ab" * 24}, "JWT_SECRET_KEY"),
             ("api", {"BYOK_ALLOW_LOOPBACK_ENDPOINTS": "true"}, "BYOK_ALLOW_LOOPBACK_ENDPOINTS"),
             ("api", {"COOKIE_SECURE": "false"}, "COOKIE_SECURE"),
             ("worker", {"MODEL_PROVIDER": "mock"}, "MODEL_PROVIDER"),
             ("worker", {"BYOK_ALLOW_LOOPBACK_ENDPOINTS": "true"}, "BYOK_ALLOW_LOOPBACK_ENDPOINTS")]
    for svc, env, needle in cases:
        extra = [x for k, v in env.items() for x in ("-e", f"{k}={v}")]
        try:
            p = dc("run", "--rm", "--no-deps", "-T", *extra, svc, check=False, timeout=180)
            out = p.stdout + p.stderr
            ok = p.returncode != 0 and "refusing to start" in out and needle in out
            record("guards", f"{svc} refuses {next(iter(env))}={next(iter(env.values()))}", ok, f"exit {p.returncode}")
        except subprocess.TimeoutExpired:
            record("guards", f"{svc} refuses {next(iter(env))}", False, "still running after 180 s")


def stage_secrets_not_logged() -> None:
    logs = dc("logs", "--no-color").stdout
    leaked = [n for n in SECRET_NAMES if len(ENV.get(n, "")) >= 8 and ENV[n] in logs]
    record("secrets", "no generated secret value appears in any container log", not leaked, leaked or "none")


def stage_workload(state: dict[str, Any]) -> None:
    email, password = f"ci-{uuid.uuid4().hex[:8]}@example.com", secrets.token_urlsafe(18)
    invite = ENV["SIGNUP_INVITE_CODES"].split(",")[0]
    code, _, _ = http("POST", "/auth/signup", {"name": "ci", "email": email, "password": password})
    record("workload", "sign-up without an invite code is refused (SIGNUP_MODE=invite)", code in (400, 403), code)
    tok = jhttp("POST", "/auth/signup", {"name": "ci", "email": email, "password": password,
                                         "invite_code": invite})["access_token"]
    wf = jhttp("POST", "/workflows", {"name": "arm64 rehearsal", "graph": TOOL_GRAPH}, tok)
    run = jhttp("POST", f"/workflows/{wf['id']}/run", {"input": {"q": "x"}}, tok)
    t0 = time.time()
    run = wait_run(run["id"], tok)
    MEASURED["tool_run_seconds"] = round(time.time() - t0, 2)
    record("workload", "tool workflow: API -> Redis -> worker -> completed", run["status"] == "completed",
           {"status": run["status"], "output": run.get("output")})
    time.sleep(2)
    trace = jhttp("GET", f"/runs/{run['id']}/trace", token=tok)
    types = [e["event_type"] for e in trace]
    n_ch = ch_count(run["id"])
    record("workload", "trace stored in ClickHouse and served by the API",
           types[:1] == ["run_started"] and types[-1:] == ["run_completed"] and n_ch == len(types),
           f"{len(types)} events via API, {n_ch} rows in ClickHouse")
    wav = (ROOT / "apps/worker/tests/data/support_call.wav").read_bytes()
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"call.wav\"\r\n"
            f"Content-Type: audio/wav\r\n\r\n").encode() + wav + f"\r\n--{boundary}--\r\n".encode()
    code, _, data = http("POST", "/artifacts", raw=body, token=tok, ctype=f"multipart/form-data; boundary={boundary}")
    art = json.loads(data) if code == 201 else {}
    record("workload", "artifact upload stored on the shared volume", code == 201, {"code": code, "kind": art.get("kind")})
    fake_key = "sk-ci-" + secrets.token_hex(16)
    cred = jhttp("POST", "/providers/credentials", {"provider": "openai", "label": "ci rehearsal", "api_key": fake_key}, tok)
    record("workload", "BYOK credential sealed by the API (public key only)", bool(cred.get("id")),
           {"hint": cred.get("secret_hint"), "status": cred.get("status")})
    state.update(email=email, password=password, token=tok, workflow_id=wf["id"], run_id=run["id"],
                 trace_events=len(types), artifact_id=art.get("id"), artifact_sha=hashlib.sha256(wav).hexdigest(),
                 credential_id=cred.get("id"), key_sha=hashlib.sha256(fake_key.encode()).hexdigest(),
                 owner_id=jhttp("GET", "/auth/me", token=tok)["id"])
    opened = open_credential(state)
    record("workload", "worker opens the credential with CREDENTIAL_PRIVATE_KEY", opened == state["key_sha"],
           "sha256 matches" if opened == state["key_sha"] else opened)


OPEN_CODE = """
import hashlib, os, uuid
from worker import artifacts
from worker.config import get_settings
from worker.models import ProviderCredential
from worker.security import sealedbox
with artifacts.session_factory() as db:
    row = db.get(ProviderCredential, uuid.UUID(os.environ['CI_CRED']))
    blob, aad = bytes(row.ciphertext), sealedbox.aad_for(row.owner_id, row.id, row.provider, row.base_url)
key = get_settings().credential_private_key
if os.environ.get('CI_OTHER_KEY'):
    key = sealedbox.generate_keypair()[0]
try:
    print(hashlib.sha256(sealedbox.open_sealed(blob, key, aad).encode()).hexdigest())
except sealedbox.SealedBoxError:
    print('cannot open')
"""


def open_credential(state: dict[str, Any], *, other_key: bool = False) -> str:
    env = {"CI_CRED": state["credential_id"], **({"CI_OTHER_KEY": "1"} if other_key else {})}
    p = in_worker(OPEN_CODE, env=env)
    return (p.stdout.strip().splitlines() or [p.stderr[-200:]])[-1]


def stage_durability(state: dict[str, Any]) -> None:
    tok = state["token"]
    t0 = time.time()
    dc("stop", "worker")
    MEASURED["worker_stop_seconds"] = round(time.time() - t0, 1)
    record("durability", "worker stops on SIGTERM with exit code 0", exit_code("worker") == "0",
           f"exit {exit_code('worker')} after {MEASURED['worker_stop_seconds']} s")
    queued = [jhttp("POST", f"/workflows/{state['workflow_id']}/run", {"input": {"q": 0}}, tok)["id"]]
    code, _, _ = http("POST", f"/workflows/{state['workflow_id']}/run", {"input": {"q": 1}}, tok)
    record("durability", "free-tier limit: a second active run is refused (MAX_ACTIVE_RUNS_PER_USER=1)",
           code == 429, code)
    stream = RUN_STREAM
    before = int(redis_cli("XLEN", stream))
    aof = redis_cli("INFO", "persistence")
    record("durability", "Redis AOF enabled (appendfsync everysec)", "aof_enabled:1" in aof, "aof_enabled:1" in aof)
    time.sleep(2)  # one fsync interval
    dc("kill", "-s", "SIGKILL", "redis")
    dc("up", "-d", "--wait", "redis")
    after = int(redis_cli("XLEN", stream))
    record("durability", "a queued run survives SIGKILL of Redis (AOF replay)", after == before and before >= 1,
           f"stream length {before} -> {after}")
    dc("up", "-d", "worker")
    runs = [wait_run(r, tok) for r in queued]
    record("durability", "restarted worker completes the runs queued while it was down",
           all(r["status"] == "completed" for r in runs), [r["status"] for r in runs])
    dc("kill", "-s", "SIGKILL", "worker")
    dc("up", "-d", "worker")
    r = wait_run(jhttp("POST", f"/workflows/{state['workflow_id']}/run", {"input": {"q": "k"}}, tok)["id"], tok)
    record("durability", "worker recovers after SIGKILL and runs new work", r["status"] == "completed", r["status"])


def stage_resources() -> None:
    stats = sh(["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}"]).stdout
    MEASURED["idle_memory"] = [line.split("\t") for line in stats.strip().splitlines()]
    say("  idle container memory (no model loaded):\n    " + stats.strip().replace("\n", "\n    "))
    imgs = sh(["docker", "image", "ls", "--format", "{{.Repository}}:{{.Tag}}\t{{.Size}}"]).stdout
    MEASURED["images"] = [line.split("\t") for line in imgs.strip().splitlines()]
    df = sh(["docker", "system", "df", "-v"]).stdout
    vols = df.split("Local Volumes space usage:")[-1].split("Build cache usage")[0]
    MEASURED["volumes"] = [line.split() for line in vols.strip().splitlines()[1:] if line.strip()]
    say("  volumes:\n    " + vols.strip().replace("\n", "\n    "))
    record("resources", "measurements captured", True, "")


def stage_backup(state: dict[str, Any]) -> Path:
    before = set((ROOT / "backups").glob("*")) if (ROOT / "backups").exists() else set()
    sh(["bash", "scripts/cloud/backup.sh"], timeout=600)
    out = sorted(set((ROOT / "backups").glob("*")) - before)[-1]
    files = {p.name: p.stat().st_size for p in out.iterdir()}
    record("backup", "backup.sh wrote postgres.dump, artifacts.tgz, redis.aof.tgz",
           {"postgres.dump", "artifacts.tgz", "redis.aof.tgz"} <= set(files) and all(files.values()), files)
    p = dc("exec", "-T", "clickhouse", "sh", "-c",
           'clickhouse-client --password "$CLICKHOUSE_PASSWORD" -q "SELECT * FROM stagehand.trace_events FORMAT Native"',
           binary=True)
    (out / "trace_events.native").write_bytes(p.stdout)
    state["ch_rows"] = ch_count()
    record("backup", "ClickHouse trace export (FORMAT Native)", len(p.stdout) > 0,
           f"{state['ch_rows']} rows, {len(p.stdout)} bytes")
    return out


def stage_restore(state: dict[str, Any], backup: Path) -> None:
    dc("down", "-v", timeout=300)
    dc("up", "-d", "--wait", "--wait-timeout", "600", timeout=900)
    code, _, _ = http("POST", "/auth/signin", {"email": state["email"], "password": state["password"]})
    record("restore", "fresh volumes: the account is gone before restore", code == 401, code)
    p = sh(["bash", "scripts/cloud/restore.sh", str(backup.relative_to(ROOT))], input="restore\n",
           check=False, timeout=600)
    record("restore", "restore.sh completes", p.returncode == 0, f"exit {p.returncode}: {(p.stderr or '')[-300:]}")
    dc("exec", "-T", "clickhouse", "sh", "-c",
       'clickhouse-client --password "$CLICKHOUSE_PASSWORD" -q "INSERT INTO stagehand.trace_events FORMAT Native"',
       input=(backup / "trace_events.native").read_bytes(), binary=True)
    dc("up", "-d", "--wait", "--wait-timeout", "300", timeout=600)
    record("restore", "API healthy after restore", wait_health(), "")
    tok = jhttp("POST", "/auth/signin", {"email": state["email"], "password": state["password"]})["access_token"]
    record("restore", "account signs in with its old password", bool(tok), "")
    run = jhttp("GET", f"/runs/{state['run_id']}", token=tok)
    record("restore", "workflow run restored with its output", run["status"] == "completed", run.get("output"))
    code, _, data = http("GET", f"/artifacts/{state['artifact_id']}/content", token=tok)
    record("restore", "artifact bytes identical (sha256)", code == 200 and hashlib.sha256(data).hexdigest() == state["artifact_sha"],
           code)
    trace = jhttp("GET", f"/runs/{state['run_id']}/trace", token=tok)
    record("restore", "trace restored from the ClickHouse export", len(trace) == state["trace_events"],
           f"{len(trace)} of {state['trace_events']} events; {ch_count()} of {state['ch_rows']} rows")
    record("restore", "BYOK credential opens with the backed-up private key",
           open_credential(state) == state["key_sha"], "")
    record("restore", "...and NOT with any other private key (key backup is mandatory)",
           open_credential(state, other_key=True) == "cannot open", "")
    r = wait_run(jhttp("POST", f"/workflows/{state['workflow_id']}/run", {"input": {"q": "after"}}, tok)["id"], tok)
    record("restore", "new run completes on the restored stack", r["status"] == "completed", r["status"])
    state["token"] = tok


def stage_rollback(state: dict[str, Any]) -> None:
    added = sh(["git", "log", "-1", "--format=%H", "--diff-filter=A", "--",
                "apps/api/alembic/versions/0024_trace_event_spill.py"]).stdout.strip()
    prev = sh(["git", "rev-parse", f"{added}^"]).stdout.strip()
    wt = Path(tempfile.mkdtemp(prefix="rollback-")) / "prev"
    sh(["git", "worktree", "add", "--detach", str(wt), prev])
    try:
        sh(["docker", "build", "-q", "-t", "stagehand-api:previous", str(wt / "apps/api")], timeout=1200)
    finally:
        sh(["git", "worktree", "remove", "--force", str(wt)], check=False)
    prev_head = sh(["docker", "run", "--rm", "stagehand-api:previous", "python", "-m", "alembic", "heads"]
                   ).stdout.split()[0]
    MEASURED["rollback"] = {"previous_commit": prev[:12], "previous_head": prev_head}
    override = Path(tempfile.mkdtemp()) / "rollback.yml"
    override.write_text("services:\n  api:\n    image: stagehand-api:previous\n")
    rb = [*COMPOSE, "-f", str(override)]

    # Naive rollback: old code, database already at the newer revision.
    dc("stop", "api", "worker")
    p = sh([*rb, "run", "--rm", "--no-deps", "-T", "api", "python", "-m", "alembic", "upgrade", "head"],
           check=False, timeout=300)
    record("rollback", "naive rollback (previous image on a database at head) fails at migration",
           p.returncode != 0 and "Can't locate revision" in (p.stdout + p.stderr), f"exit {p.returncode}")

    # Documented procedure: downgrade with the CURRENT image, then start the previous one.
    p = dc("run", "--rm", "--no-deps", "-T", "api", "python", "-m", "alembic", "downgrade", prev_head,
           check=False, timeout=300)
    record("rollback", f"current image downgrades to {prev_head} (guarded: spill table empty)",
           p.returncode == 0, f"exit {p.returncode}")
    sh([*rb, "up", "-d", "--no-build", "--wait", "--wait-timeout", "300", "api"], timeout=600)
    ok = wait_health()
    code, _, _ = http("POST", "/auth/signin", {"email": state["email"], "password": state["password"]})
    record("rollback", "previous API serves the restored data", ok and code == 200, f"health {ok}, sign-in {code}")

    # Roll forward again.
    dc("up", "-d", "--wait", "--wait-timeout", "300", "api", timeout=600)
    dc("up", "-d", "worker")
    tok = jhttp("POST", "/auth/signin", {"email": state["email"], "password": state["password"]})["access_token"]
    r = wait_run(jhttp("POST", f"/workflows/{state['workflow_id']}/run", {"input": {"q": "fwd"}}, tok)["id"], tok)
    record("rollback", "roll forward: migrations re-applied, run completes", r["status"] == "completed", r["status"])


def stage_shutdown() -> None:
    t0 = time.time()
    dc("stop", timeout=300)
    codes = {s: exit_code(s) for s in ("api", "worker", "postgres", "redis", "clickhouse", "caddy", "ollama")}
    MEASURED["full_stop_seconds"] = round(time.time() - t0, 1)
    MEASURED["exit_codes"] = codes
    record("shutdown", "API and worker exit 0 on SIGTERM", codes["api"] == "0" and codes["worker"] == "0", codes)


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default="stack-report.json")
    args = ap.parse_args()
    load_env()
    state: dict[str, Any] = {}
    stages = [("config", stage_config), ("preflight", stage_preflight), ("start", stage_start), ("runtime", stage_runtime),
              ("exposure", stage_exposure), ("https", stage_https), ("tools", stage_tools),
              ("scripts", stage_scripts), ("guards", stage_guards), ("workload", lambda: stage_workload(state)),
              ("durability", lambda: stage_durability(state)), ("resources", stage_resources),
              ("secrets", stage_secrets_not_logged)]
    try:
        for name, fn in stages:
            say(f"== {name}")
            fn()
        say("== backup")
        backup = stage_backup(state)
        say("== restore")
        stage_restore(state, backup)
        say("== rollback")
        stage_rollback(state)
        say("== shutdown")
        stage_shutdown()
    except Exception as exc:  # noqa: BLE001 - report, then fail
        record("error", "stage raised", False, f"{type(exc).__name__}: {exc}")
        say(dc("ps", "-a", check=False).stdout)
        say(dc("logs", "--tail", "60", check=False).stdout)
    failed = [r for r in RESULTS if not r["ok"]]
    Path(args.report).write_text(json.dumps({"results": RESULTS, "measured": MEASURED}, indent=2))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(f"### Cloud stack rehearsal ({MEASURED.get('arch', '?')})\n\n| | Check | Detail |\n|---|---|---|\n")
            for r in RESULTS:
                f.write(f"| {'✅' if r['ok'] else '❌'} | {r['section']}: {r['check']} | "
                        f"{r['detail'][:160].replace('|', '/')} |\n")
    say(f"{len(RESULTS) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
