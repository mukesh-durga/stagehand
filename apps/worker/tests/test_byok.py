"""Phase 45a: BYOK credentials in the worker - authorisation, isolation, redaction.

Provider HTTP APIs are emulated by a local server, so no paid key is needed.
The live test uses Ollama's OpenAI-compatible endpoint through the BYOK path.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from worker.ai import limits
from worker.ai.providers import byok
from worker.ai.providers.base import ModelRateLimitError
from worker.config import get_settings
from worker.engine.context import ExecutionContext
from worker.engine.nodes.agent_node import AgentNode
from worker.engine.trace_emitter import TraceEmitter
from worker.models import ProviderCredential
from worker.security import sealedbox
from worker import provider_tasks
from tests.multimodal_support import make_owner, use_session

KEY = "sk-live-SECRET-0123456789abcdefghijkl"


class FakeProviders:
    """OpenAI / Anthropic / Gemini shaped responses; records every request."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.script: list[tuple[int, dict]] = []  # queued (status, body) overrides
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def _reply(self, status, body):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                outer.requests.append({"method": "GET", "path": self.path, "headers": dict(self.headers)})
                if outer.script:
                    return self._reply(*outer.script.pop(0))
                if "/gemini/" in self.path:
                    return self._reply(200, {"models": [{"name": "models/gemini-x",
                                                         "supportedGenerationMethods": ["generateContent"]}]})
                self._reply(200, {"data": [{"id": "model-a"}, {"id": "model-b"}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append({"method": "POST", "path": self.path, "headers": dict(self.headers),
                                       "body": body})
                if outer.script:
                    return self._reply(*outer.script.pop(0))
                if self.path.endswith("/messages"):
                    return self._reply(200, {"model": body["model"], "content": [{"type": "text", "text": "hi"}],
                                             "usage": {"input_tokens": 11, "output_tokens": 2}})
                if ":generateContent" in self.path:
                    return self._reply(200, {"candidates": [{"content": {"parts": [{"text": "hi"}]}}],
                                             "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 1, "thoughtsTokenCount": 4}})
                self._reply(200, {"model": body["model"], "choices": [{"message": {"content": "READY 42 7391"}}],
                                  "usage": {"prompt_tokens": 12, "completion_tokens": 3}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


@pytest.fixture
def fake():
    f = FakeProviders()
    yield f
    f.server.shutdown()


@pytest.fixture
def worker_keys(monkeypatch):
    private, public = sealedbox.generate_keypair()
    s = get_settings()
    monkeypatch.setattr(s, "credential_private_key", private)
    monkeypatch.setattr(s, "credential_private_key_previous", "")
    monkeypatch.setattr(s, "byok_allow_loopback_endpoints", True)
    return private, public


@pytest.fixture
def officials_on(fake, monkeypatch):
    """Point the 'official' endpoints at the fake server for this test."""
    monkeypatch.setitem(byok.OFFICIAL_BASE, "openai", f"{fake.url}/openai/v1")
    monkeypatch.setitem(byok.OFFICIAL_BASE, "anthropic", f"{fake.url}/anthropic/v1")
    monkeypatch.setitem(byok.OFFICIAL_BASE, "gemini", f"{fake.url}/gemini/v1beta")


def _store(db, owner, public, provider="openai", *, base_url=None, status="active", key=KEY, models=None,
           legacy=False):
    cid = uuid.uuid4()
    aad = (sealedbox.legacy_aad_for(owner, cid, provider) if legacy
           else sealedbox.aad_for(owner, cid, provider, base_url))
    row = ProviderCredential(id=cid, owner_id=owner, provider=provider, label=f"{provider}-{cid.hex[:4]}",
                             base_url=base_url, key_id=sealedbox.key_id(public), status=status,
                             ciphertext=sealedbox.seal(key, public, aad),
                             default_models=models or {"light": "model-a", "strong": "model-b"}, models_json={})
    db.add(row)
    db.flush()
    return str(cid)


def _ctx(owner):
    return ExecutionContext(run_id="r", workflow_id="w", workflow_version_id="v", input={"q": "hello"},
                            run_config={}, max_steps=25, max_runtime_seconds=120, max_cost_usd=0.5,
                            emitter=TraceEmitter("r", "w", "v"), owner_id=str(owner))


def test_credentials_are_bound_to_owner_status_and_key(db_session, monkeypatch, worker_keys, officials_on):
    use_session(monkeypatch, db_session)
    owner, other = make_owner(db_session), make_owner(db_session)
    cid = _store(db_session, owner, worker_keys[1])
    info, secret = byok.load_credential(cid, str(owner))
    assert secret == KEY and info.provider == "openai"
    with pytest.raises(byok.CredentialUnavailableError, match="not found"):
        byok.load_credential(cid, str(other))
    revoked = _store(db_session, owner, worker_keys[1], status="revoked")
    with pytest.raises(byok.CredentialUnavailableError, match="revoked.*not run with any other provider"):
        byok.load_credential(revoked, str(owner))
    # A ciphertext moved to another tenant's row does not open (AAD binding).
    moved = _store(db_session, other, worker_keys[1])
    row = db_session.get(ProviderCredential, uuid.UUID(moved))
    row.ciphertext = db_session.get(ProviderCredential, uuid.UUID(cid)).ciphertext
    db_session.flush()
    with pytest.raises(byok.CredentialUnavailableError, match="cannot be opened"):
        byok.load_credential(moved, str(other))
    monkeypatch.setattr(get_settings(), "credential_private_key", "")
    with pytest.raises(byok.CredentialUnavailableError, match="no CREDENTIAL_PRIVATE_KEY"):
        byok.load_credential(cid, str(owner))


def test_wire_formats_and_auth_headers(db_session, monkeypatch, worker_keys, officials_on, fake):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    png = b"\x89PNG-fake"
    msgs = [{"role": "system", "content": "be brief"},
            {"role": "user", "content": [{"type": "text", "text": "what?"}, {"type": "image", "artifact_id": "a"}]}]
    for provider in ("openai", "anthropic", "gemini"):
        prov = byok.provider_for(_store(db_session, owner, worker_keys[1], provider), str(owner))
        r = prov.generate(model="m-1", messages=msgs, image_loader=lambda p: png, format="json")
        assert r.usage_reported and r.input_tokens > 0
    oa, an, ge = fake.requests[-3:]
    assert oa["headers"]["Authorization"] == f"Bearer {KEY}"
    assert oa["body"]["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert oa["body"]["response_format"] == {"type": "json_object"}
    assert an["headers"]["x-api-key"] == KEY and an["headers"]["anthropic-version"] == byok.ANTHROPIC_VERSION
    assert "Authorization" not in an["headers"] and an["body"]["system"].startswith("be brief")
    assert an["body"]["messages"][0]["content"][1]["source"]["media_type"] == "image/png"
    assert ge["headers"]["x-goog-api-key"] == KEY and ge["path"].endswith("/models/m-1:generateContent")
    assert ge["body"]["generationConfig"]["responseMimeType"] == "application/json"
    assert ge["body"]["contents"][0]["parts"][1]["inline_data"]["mime_type"] == "image/png"


def test_key_never_reaches_traces_errors_or_reprs(db_session, monkeypatch, worker_keys, officials_on, fake):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    cid = _store(db_session, owner, worker_keys[1])
    ctx = _ctx(owner)
    out = AgentNode().execute({"id": "a1", "type": "agent", "config": {"credentialId": cid, "modelPolicy": "cheap",
                                                                        "prompt": "P"}}, ctx, ctx.input)
    assert out["model"] == "model-a"
    dump = json.dumps([e.model_dump(mode="json") for e in ctx.emitter.events])
    assert KEY not in dump and cid in dump  # the id is traced, the key is not
    prov = byok.provider_for(cid, str(owner))
    assert KEY not in repr(prov) and KEY not in repr(prov.http)
    fake.script.append((400, {"error": f"bad request for key {KEY}"}))
    with pytest.raises(byok.CredentialRejectedError) as err:
        prov.generate(model="model-a", messages=[{"role": "user", "content": "x"}])
    assert KEY not in str(err.value) and "[REDACTED]" in str(err.value)
    fake.script.append((401, {"error": "invalid key"}))
    with pytest.raises(byok.CredentialRejectedError, match="no other provider was used"):
        prov.generate(model="model-a", messages=[{"role": "user", "content": "x"}])


def test_fallback_stays_on_the_users_credential(db_session, monkeypatch, worker_keys, officials_on, fake):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    cid = _store(db_session, owner, worker_keys[1])

    def platform(*a, **k):
        raise AssertionError("the platform provider must never be used for a BYOK step")
    monkeypatch.setattr("worker.engine.nodes.agent_node.get_provider", platform)
    monkeypatch.setattr("worker.engine.nodes.agent_node._resolve_fallback", platform)
    fake.script.append((500, {"error": "upstream exploded"}))
    ctx = _ctx(owner)
    out = AgentNode().execute({"id": "a1", "type": "agent", "config": {
        "credentialId": cid, "modelPolicy": "cheap", "maxRetries": 0, "fallbackModel": "strong"}}, ctx, ctx.input)
    assert out["model"] == "model-b"
    assert [r["body"]["model"] for r in fake.requests if r["method"] == "POST"] == ["model-a", "model-b"]


def test_revoked_credential_fails_without_substitution(db_session, monkeypatch, worker_keys, officials_on, fake):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    cid = _store(db_session, owner, worker_keys[1], status="revoked")
    monkeypatch.setattr("worker.engine.nodes.agent_node.get_provider",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("platform provider used")))
    ctx = _ctx(owner)
    with pytest.raises(byok.CredentialUnavailableError):
        AgentNode().execute({"id": "a1", "type": "agent", "config": {"credentialId": cid, "fallbackModel": "cheap"}},
                            ctx, ctx.input)
    assert fake.requests == []


def test_rate_limits_are_isolated_per_credential(db_session, monkeypatch, worker_keys, officials_on, fake):
    use_session(monkeypatch, db_session)
    limits.reset_for_tests()
    owner_a, owner_b = make_owner(db_session), make_owner(db_session)
    a = _store(db_session, owner_a, worker_keys[1])
    b = _store(db_session, owner_b, worker_keys[1])
    fake.script.append((429, {"error": "slow down"}))
    ctx_a = _ctx(owner_a)
    with pytest.raises(ModelRateLimitError):
        AgentNode().execute({"id": "a1", "type": "agent", "config": {"credentialId": a, "modelPolicy": "cheap",
                                                                      "maxRetries": 0}}, ctx_a, ctx_a.input)
    ctx_b = _ctx(owner_b)
    out = AgentNode().execute({"id": "a1", "type": "agent", "config": {"credentialId": b, "modelPolicy": "cheap"}},
                              ctx_b, ctx_b.input)
    assert out["text"]  # B is not cooled down by A's 429
    limits.reset_for_tests()


def test_endpoint_policy_for_custom_endpoints(monkeypatch, worker_keys):
    s = get_settings()
    info = byok.CredentialInfo(id=str(uuid.uuid4()), owner_id="o", provider="openai_compatible", label="x",
                               base_url="http://127.0.0.1:9/v1")
    monkeypatch.setattr(s, "byok_allow_loopback_endpoints", False)
    with pytest.raises(byok.CredentialUnavailableError, match="self-hosted"):
        byok.build_provider(info, "")
    with pytest.raises(byok.CredentialUnavailableError, match="https"):
        byok.build_provider(byok.CredentialInfo(**{**info.__dict__, "base_url": "http://example.com/v1"}), "")
    with pytest.raises(byok.CredentialUnavailableError, match="must use"):
        byok.build_provider(byok.CredentialInfo(**{**info.__dict__, "provider": "openai",
                                                   "base_url": "https://evil.example.com/v1"}), "k")
    # A public name that resolves to a private address is refused at connect time.
    monkeypatch.setattr(s, "byok_allow_loopback_endpoints", True)
    prov = byok.build_provider(byok.CredentialInfo(**{**info.__dict__, "base_url": "https://rebind.example/v1"}), "")
    prov.http._resolver = lambda host, port: ["10.1.2.3"]
    with pytest.raises(byok.CredentialUnavailableError, match="network policy"):
        prov.list_models()


def test_provider_tasks_record_results_without_secrets(db_session, monkeypatch, worker_keys, officials_on, fake):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    cid = _store(db_session, owner, worker_keys[1])
    res = provider_tasks.handle({"op": "discover", "credential_id": cid, "owner_id": str(owner),
                                 "params": {"probe_models": ["model-a"]}})
    row = db_session.get(ProviderCredential, uuid.UUID(cid))
    assert res["ok"] and row.last_test_status == "ok" and "2 models" in row.last_test_detail
    probe = row.models_json["probes"]["model-a"]["results"]
    assert probe["text_generation"]["passed"] and probe["image_understanding"]["passed"]
    assert [m["id"] for m in row.models_json["models"]] == ["model-a", "model-b"]
    fake.script.append((401, {"error": f"bad key {KEY}"}))
    provider_tasks.handle({"op": "test", "credential_id": cid, "owner_id": str(owner)})
    db_session.refresh(row)
    assert row.last_test_status == "failed" and KEY not in (row.last_test_detail or "")
    # A task naming another owner never touches the row.
    intruder = make_owner(db_session)
    out = provider_tasks.handle({"op": "test", "credential_id": cid, "owner_id": str(intruder)})
    assert not out["ok"] and "not found" in out["detail"]


@pytest.mark.skipif(not os.environ.get("STAGEHAND_LIVE_VISION"), reason="set STAGEHAND_LIVE_VISION=1 (local Ollama)")
def test_live_byok_path_against_local_ollama(db_session, monkeypatch, worker_keys):
    """Real inference through the BYOK path: Ollama's OpenAI-compatible API (no paid key)."""
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    cid = _store(db_session, owner, worker_keys[1], "openai_compatible", base_url="http://127.0.0.1:11434/v1",
                 key="", models={"light": "qwen2.5:0.5b"})
    ctx = _ctx(owner)
    out = AgentNode().execute({"id": "a1", "type": "agent", "config": {
        "credentialId": cid, "modelPolicy": "cheap", "prompt": "Reply with exactly the word READY."}}, ctx, ctx.input)
    done = [e for e in ctx.emitter.events if e.event_type == "model_completed"][0]
    print("LIVE", out["model"], repr(out["text"][:40]), done.input_tokens, done.output_tokens,
          done.metadata_json["cost_source"])
    assert "READY" in out["text"].upper() and done.metadata_json["cost_source"] == "local_compute"
    models = byok.provider_for(cid, str(owner)).list_models()
    assert any(m["id"].startswith("qwen2.5") for m in models)


def test_a_changed_endpoint_no_longer_opens_the_key(db_session, monkeypatch, worker_keys):
    """Audit B-1: someone who can write the database (but not read keys) repoints
    an OpenAI-compatible credential at their own host. The key must not open."""
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    cid = _store(db_session, owner, worker_keys[1], "openai_compatible", base_url="https://llm.example.com/v1")
    assert byok.load_credential(cid, str(owner))[1] == KEY
    row = db_session.get(ProviderCredential, uuid.UUID(cid))
    row.base_url = "https://attacker.example.net/v1"
    db_session.flush()
    with pytest.raises(byok.CredentialUnavailableError, match="different endpoint"):
        byok.load_credential(cid, str(owner))


def test_legacy_seals_open_only_where_the_endpoint_is_fixed_in_code(db_session, monkeypatch, worker_keys):
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    official = _store(db_session, owner, worker_keys[1], "anthropic", legacy=True)
    assert byok.load_credential(official, str(owner))[1] == KEY
    custom = _store(db_session, owner, worker_keys[1], "openai_compatible", base_url="https://llm.example.com/v1",
                    legacy=True)
    with pytest.raises(byok.CredentialUnavailableError, match="save the key again"):
        byok.load_credential(custom, str(owner))


@pytest.mark.parametrize("host", ["localhost.", "ip6-localhost", "LOCALHOST", "api.localhost"])
def test_loopback_aliases_are_treated_as_loopback(monkeypatch, worker_keys, host):
    """Audit B-6."""
    monkeypatch.setattr(get_settings(), "byok_allow_loopback_endpoints", False)
    info = byok.CredentialInfo(id=str(uuid.uuid4()), owner_id="o", provider="openai_compatible", label="x",
                               base_url=f"https://{host}/v1")
    with pytest.raises(byok.CredentialUnavailableError, match="self-hosted"):
        byok.build_provider(info, "")


def test_provider_specific_request_shapes(db_session, monkeypatch, worker_keys, officials_on, fake):
    """Audit B-7/B-8/B-3, checked against the emulator only (no live calls):
    OpenAI uses max_completion_tokens and omits temperature for reasoning
    models; JSON mode always mentions "json"; Anthropic never gets an empty
    text block; Gemini thinking tokens are billed as output."""
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    oa = byok.provider_for(_store(db_session, owner, worker_keys[1], "openai"), str(owner))
    oa.generate(model="gpt-4o-mini", messages=[{"role": "user", "content": "hi"}], max_tokens=50, format="json")
    body = fake.requests[-1]["body"]
    assert body["max_completion_tokens"] == 50 and "max_tokens" not in body and "temperature" in body
    assert "json" in str(body["messages"]).lower()
    oa.generate(model="o4-mini", messages=[{"role": "user", "content": "hi"}], max_tokens=50)
    assert "temperature" not in fake.requests[-1]["body"]

    an = byok.provider_for(_store(db_session, owner, worker_keys[1], "anthropic"), str(owner))
    an.generate(model="m", messages=[{"role": "user", "content": ""}, {"role": "assistant", "content": "ok"},
                                     {"role": "user", "content": "go"}])
    assert all(b.get("text", "x").strip() for m in fake.requests[-1]["body"]["messages"] for b in m["content"])
    ge = byok.provider_for(_store(db_session, owner, worker_keys[1], "gemini"), str(owner))
    assert ge.generate(model="m", messages=[{"role": "user", "content": "go"}]).output_tokens == 1 + 4


def test_revoking_a_key_stops_the_next_call_of_a_running_step(db_session, monkeypatch, worker_keys, officials_on,
                                                                fake):
    """Audit B-4: the provider is opened once per step; revocation must still
    stop its next call (retry, fallback or tool-loop turn)."""
    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    cid = _store(db_session, owner, worker_keys[1])
    prov = byok.provider_for(cid, str(owner))
    prov.generate(model="m", messages=[{"role": "user", "content": "one"}])
    sent = len(fake.requests)
    db_session.get(ProviderCredential, uuid.UUID(cid)).status = "revoked"
    db_session.flush()
    with pytest.raises(byok.CredentialUnavailableError, match="revoked during this step"):
        prov.generate(model="m", messages=[{"role": "user", "content": "two"}])
    assert len(fake.requests) == sent  # nothing reached the provider


def test_exhausted_account_429_is_not_retried_and_http_dates_are_honoured(db_session, monkeypatch, worker_keys,
                                                                          officials_on, fake):
    """Audit B-10."""
    from email.utils import format_datetime
    from datetime import datetime, timedelta, timezone

    from worker.integrations.http import _retry_after

    use_session(monkeypatch, db_session)
    owner = make_owner(db_session)
    prov = byok.provider_for(_store(db_session, owner, worker_keys[1]), str(owner))
    fake.script.append((429, {"error": {"code": "insufficient_quota", "message": "You exceeded your quota"}}))
    with pytest.raises(byok.CredentialRejectedError, match="not retried"):
        prov.generate(model="m", messages=[{"role": "user", "content": "x"}])
    later = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=30), usegmt=True)
    assert 25 <= _retry_after(later) <= 31 and _retry_after("7") == 7.0 and _retry_after("soon") is None
