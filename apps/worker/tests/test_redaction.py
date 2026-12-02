"""Secret redaction in traces and scrubbing before provider calls."""

from worker.ai.providers.mock_provider import MockModelProvider
from worker.engine.budget import BudgetLedger
from worker.engine.metering import metered_generate
from worker.engine.trace_emitter import TraceEmitter
from worker.security.redaction import MASK, redact, scrub_text

SECRET = "sk-proj-abcdefghijklmnopqrstuvwxyz0123456789"


def test_key_based_and_pattern_redaction():
    out = redact({"api_key": "x", "nested": {"password": "p", "note": f"use {SECRET} now"},
                  "items": ["AKIAABCDEFGHIJKLMNOP"], "count": 3})
    assert out["api_key"] == MASK and out["nested"]["password"] == MASK
    assert SECRET not in out["nested"]["note"] and MASK in out["nested"]["note"]
    assert out["items"] == [MASK] and out["count"] == 3


def test_jwt_and_bearer_and_pem_are_masked():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop"
    text, n = scrub_text(f"Authorization: Bearer abcdefghijklmnopqrstuvwxyz {jwt} "
                         "-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----")
    assert n == 3 and "eyJ" not in text and "MIIE" not in text


def test_trace_events_are_redacted():
    em = TraceEmitter("r", "w", "v")
    e = em.emit("node_failed", "failed", error_message=f"auth failed for {SECRET}",
                metadata={"token": "t", "input_summary": f"key={SECRET}"})
    assert SECRET not in e.error_message
    assert e.metadata_json["token"] == MASK
    assert SECRET not in e.metadata_json["input_summary"]


def test_secrets_are_scrubbed_before_reaching_the_provider():
    seen = {}

    class Spy(MockModelProvider):
        def generate(self, *, model, messages, **kw):
            seen["messages"] = messages
            return super().generate(model=model, messages=messages, **kw)

    metered_generate(
        BudgetLedger(), Spy(), model="mock-cheap",
        messages=[{"role": "user", "content": f"my key is {SECRET}"}],
        temperature=0, max_tokens=16, node_id="n", label="p",
    )
    assert SECRET not in seen["messages"][0]["content"]
    assert MASK in seen["messages"][0]["content"]


def test_token_counts_are_not_redacted() -> None:
    """Audit A-SEC-8: budget snapshots lost their token figures to the "token" key rule."""
    from worker.security.redaction import MASK, redact

    out = redact({"consumed_tokens": 5, "limit_tokens": 100, "max_tokens": 64, "tokenizer": "bpe",
                  "access_token": "abc", "refresh_token": "def", "api_token": "x", "token": "y"})
    assert out["consumed_tokens"] == 5 and out["limit_tokens"] == 100 and out["max_tokens"] == 64
    assert out["tokenizer"] == "bpe"
    assert out["access_token"] == out["refresh_token"] == out["api_token"] == out["token"] == MASK


def test_passwords_in_urls_are_masked_but_the_url_stays_diagnosable() -> None:
    from worker.security.redaction import scrub_text

    text, n = scrub_text("connect failed: redis://default:s3cr3tpass@cache:6379/0 (timeout)")
    assert "s3cr3tpass" not in text and n == 1
    assert "redis://default:[REDACTED]@cache:6379/0" in text
    assert scrub_text("see https://example.com/a@b and http://host:8080/x")[1] == 0  # no credentials


def test_worker_logs_are_scrubbed(caplog) -> None:
    import logging

    from worker.security.redaction import install_log_scrubbing

    install_log_scrubbing()
    install_log_scrubbing()  # idempotent
    log = logging.getLogger("stagehand.worker.test")
    with caplog.at_level(logging.INFO):
        log.info("provider key %s", "sk-proj-abcdefghijklmnopqrstuvwxyz0123")
        try:
            raise RuntimeError("postgresql+psycopg2://stagehand:pw-in-url-123@pg/db unreachable")
        except RuntimeError:
            log.exception("checkpoint write failed")
    assert "abcdefghijklmnop" not in caplog.text and "pw-in-url-123" not in caplog.text
    assert "postgresql+psycopg2://stagehand:[REDACTED]@pg/db" in caplog.text
