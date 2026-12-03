"""Phase 45a: personal provider credentials (BYOK) through the API."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.core import sealedbox
from app.db.models.provider_credential import ProviderCredential
from tests.conftest import make_user

KEY = "sk-test-0123456789abcdefghijklmnopqrstuv"


@pytest.fixture
def keys(monkeypatch):
    private, public = sealedbox.generate_keypair()
    monkeypatch.setattr(get_settings(), "credential_public_key", public)
    return private, public


def _create(client, **over):
    body = {"provider": "openai", "label": "My OpenAI", "api_key": KEY,
            "default_models": {"light": "gpt-4o-mini", "strong": "gpt-4o"}, **over}
    return client.post("/providers/credentials", json=body)


def test_sealedbox_copies_are_identical():
    root = Path(__file__).resolve().parents[3]
    api = (root / "apps/api/app/core/sealedbox.py").read_text()
    assert api == (root / "apps/worker/worker/security/sealedbox.py").read_text()


def test_sealed_key_opens_only_with_the_private_key_and_its_own_binding(keys):
    private, public = keys
    blob = sealedbox.seal(KEY, public, "aad-1")
    assert KEY.encode() not in blob
    assert sealedbox.open_sealed(blob, private, "aad-1") == KEY
    other_private, _ = sealedbox.generate_keypair()
    for args in ((blob, other_private, "aad-1"), (blob, private, "aad-2"),
                 (blob[:-1] + bytes([blob[-1] ^ 1]), private, "aad-1")):
        with pytest.raises(sealedbox.SealedBoxError):
            sealedbox.open_sealed(*args)


def test_create_never_returns_the_key_and_stores_only_ciphertext(client: TestClient, db_session, keys):
    resp = _create(client)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert KEY not in resp.text and "ciphertext" not in body and body["secret_hint"] == "…stuv"
    assert body["base_url"] == "https://api.openai.com/v1" and body["status"] == "active"
    row = db_session.get(ProviderCredential, __import__("uuid").UUID(body["id"]))
    assert KEY.encode() not in row.ciphertext
    aad = sealedbox.aad_for(row.owner_id, row.id, row.provider)
    assert sealedbox.open_sealed(row.ciphertext, keys[0], aad) == KEY
    listed = client.get("/providers/credentials")
    assert KEY not in listed.text and listed.json()[0]["label"] == "My OpenAI"


def test_storage_disabled_without_a_public_key(client: TestClient, monkeypatch):
    monkeypatch.setattr(get_settings(), "credential_public_key", "")
    resp = _create(client)
    assert resp.status_code == 503 and "CREDENTIAL_PUBLIC_KEY" in resp.json()["detail"]


def test_validation_errors_do_not_echo_the_key(client: TestClient, keys):
    resp = _create(client, label="x" * 80)
    assert resp.status_code == 422 and KEY not in resp.text
    resp = _create(client, provider="mystery")
    assert resp.status_code == 400 and KEY not in resp.text


@pytest.mark.parametrize("url,needle", [
    ("http://example.com/v1", "https"),
    ("https://user:pw@example.com/v1", "credentials"),
    ("https://169.254.169.254/latest", "metadata"),
    ("https://10.0.0.5/v1", "private"),
    ("http://127.0.0.1:11434/v1", "self-hosted"),
    ("ftp://example.com", "http(s)"),
])
def test_custom_endpoints_are_checked(client: TestClient, keys, url, needle):
    resp = _create(client, provider="openai_compatible", base_url=url, api_key=None)
    assert resp.status_code == 400 and needle in resp.json()["detail"], resp.text


def test_official_providers_cannot_be_redirected(client: TestClient, keys):
    resp = _create(client, base_url="https://evil.example.com/v1")
    assert resp.status_code == 400 and "always use" in resp.json()["detail"]


def test_loopback_endpoint_allowed_when_self_hosted(client: TestClient, keys, monkeypatch):
    monkeypatch.setattr(get_settings(), "byok_allow_loopback_endpoints", True)
    resp = _create(client, provider="openai_compatible", base_url="http://127.0.0.1:11434/v1", api_key=None,
                   label="Local Ollama")
    assert resp.status_code == 201 and resp.json()["secret_hint"] == "none"


def test_other_tenants_get_404_everywhere(client: TestClient, anon_client: TestClient, db_session, keys,
                                          fake_redis):
    cid = _create(client).json()["id"]
    _, token = make_user(db_session, "intruder@example.com")
    h = {"Authorization": f"Bearer {token}"}
    base = f"/providers/credentials/{cid}"
    assert anon_client.get(base, headers=h).status_code == 404
    assert anon_client.patch(base, json={"label": "mine"}, headers=h).status_code == 404
    assert anon_client.post(f"{base}/rotate", json={"api_key": "sk-other-key-123456"}, headers=h).status_code == 404
    assert anon_client.post(f"{base}/revoke", headers=h).status_code == 404
    assert anon_client.post(f"{base}/test", headers=h).status_code == 404
    assert anon_client.delete(base, headers=h).status_code == 404
    assert anon_client.get("/providers/credentials", headers=h).json() == []
    assert fake_redis.lists == {}
    assert client.get(base).json()["label"] == "My OpenAI"  # untouched


def test_test_task_carries_ids_only_and_revocation_blocks_it(client: TestClient, db_session, keys, fake_redis):
    cid = _create(client).json()["id"]
    resp = client.post(f"/providers/credentials/{cid}/test")
    assert resp.status_code == 202
    raw = fake_redis.lists[get_settings().provider_task_queue_key][0]
    task = json.loads(raw)
    assert KEY not in raw and set(task) == {"task_id", "op", "credential_id", "owner_id", "params", "requested_at"}
    assert client.get(f"/providers/credentials/{cid}").json()["last_test"]["status"] == "pending"
    revoked = client.post(f"/providers/credentials/{cid}/revoke").json()
    assert revoked["status"] == "revoked" and revoked["secret_hint"] == "revoked"
    row = db_session.get(ProviderCredential, __import__("uuid").UUID(cid))
    assert row.ciphertext == b"\x00"  # key material destroyed
    assert client.post(f"/providers/credentials/{cid}/test").status_code == 409
    rotated = client.post(f"/providers/credentials/{cid}/rotate", json={"api_key": "sk-new-key-abcdefghijkl"})
    assert rotated.status_code == 200 and rotated.json()["status"] == "active"
    assert rotated.json()["secret_hint"] == "…ijkl"


def test_discover_with_probes_needs_explicit_consent(client: TestClient, keys, fake_redis):
    cid = _create(client).json()["id"]
    url = f"/providers/credentials/{cid}/discover"
    assert client.post(url, json={"probe_models": ["gpt-4o-mini"]}).status_code == 400
    ok = client.post(url, json={"probe_models": ["gpt-4o-mini"], "confirm_provider_charges": True})
    assert ok.status_code == 202
    task = json.loads(fake_redis.lists[get_settings().provider_task_queue_key][0])
    assert task["op"] == "discover" and task["params"] == {"probe_models": ["gpt-4o-mini"]}


def test_update_limits_and_delete(client: TestClient, keys):
    cid = _create(client).json()["id"]
    upd = client.patch(f"/providers/credentials/{cid}", json={"daily_spend_limit_usd": 2.5, "auto_route": True,
                                                                "default_models": {"vision": "gpt-4o"}})
    assert upd.status_code == 200 and upd.json()["daily_spend_limit_usd"] == 2.5
    assert "not" in upd.json()["spend_limit_note"] or "separate" in upd.json()["spend_limit_note"]
    bad = client.patch(f"/providers/credentials/{cid}", json={"default_models": {"boss": "x"}})
    assert bad.status_code == 400
    assert client.delete(f"/providers/credentials/{cid}").status_code == 204
    assert client.get(f"/providers/credentials/{cid}").status_code == 404


def test_catalog_lists_supported_providers(client: TestClient, keys):
    names = {p["provider"] for p in client.get("/providers/catalog").json()}
    assert names == {"openai", "anthropic", "gemini", "openai_compatible"}


def _agent_graph(cred_id):
    return {"nodes": [
        {"id": "in", "type": "input", "position": {"x": 0, "y": 0}, "config": {}},
        {"id": "a", "type": "agent", "position": {"x": 1, "y": 0}, "config": {"credentialId": cred_id}},
        {"id": "out", "type": "output", "position": {"x": 2, "y": 0}, "config": {}}],
        "edges": [{"id": "1", "source": "in", "target": "a"}, {"id": "2", "source": "a", "target": "out"}]}


def test_workflows_may_only_name_their_owners_credentials(client: TestClient, anon_client: TestClient,
                                                          db_session, keys):
    cid = _create(client).json()["id"]
    ok = client.post("/workflows", json={"name": "w", "graph": _agent_graph(cid)})
    assert ok.status_code == 201 and KEY not in ok.text
    _, token = make_user(db_session, "borrower@example.com")
    stolen = anon_client.post("/workflows", json={"name": "w", "graph": _agent_graph(cid)},
                              headers={"Authorization": f"Bearer {token}"})
    assert stolen.status_code == 400 and "not yours" in stolen.json()["detail"]
    bad = client.post("/workflows", json={"name": "w", "graph": _agent_graph("not-a-uuid")})
    assert bad.status_code == 400 and "credential id" in bad.json()["detail"]


def test_loopback_aliases_need_the_self_hosted_setting(monkeypatch):
    """Audit B-6: "localhost." and friends are loopback too."""
    from app.services import provider_credentials as pc

    monkeypatch.setattr(get_settings(), "byok_allow_loopback_endpoints", False)
    for host in ("localhost.", "ip6-localhost", "api.localhost"):
        with pytest.raises(pc.CredentialError, match="self-hosted"):
            pc.check_base_url(f"https://{host}/v1", "openai_compatible")
