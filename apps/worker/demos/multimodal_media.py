"""Generate the demo inputs for the multimodal reference workflows (Phase 48).

    cd apps/worker && .venv/bin/python demos/multimodal_media.py

Writes ``demos/media/`` (committed; speech needs macOS ``say``). Invoices and
the alert screenshot are reused from ``evals/multimodal/data``.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from worker.media import samples

HERE = Path(__file__).resolve().parent
OUT = HERE / "media"
EVAL = HERE.parent / "evals" / "multimodal" / "data"


def main() -> int:
    OUT.mkdir(exist_ok=True)
    for name in ("inv_native_full.pdf", "inv_native_no_po.pdf", "inv_scan_full.pdf", "vq_alert.png"):
        shutil.copy(EVAL / name, OUT / name)
    (OUT / "alert_checkout.png").write_bytes(samples.text_image(
        ["Service: checkout-api", "ERROR CODE 5021", "Region: eu-west-1", "Payment authorisations timing out"],
        header=("INCIDENT", (200, 40, 40))))
    (OUT / "runbooks.pdf").write_bytes(samples.text_pdf([
        ["Runbook: search-api", "Error 4410 means the index replica is stale.", "Action: trigger a reindex."],
        ["Runbook: checkout-api", "Error 5021 means the payment gateway connection pool is exhausted.",
         "Action 1: check gateway status. Action 2: raise the pool size to 200.",
         "Action 3: fail over to the secondary gateway if timeouts persist."],
        ["Runbook: auth-service", "Error 3307 means token signing keys expired.", "Action: rotate the keys."]]))
    (OUT / "contract.pdf").write_bytes(samples.text_pdf([[
        "Master services agreement", "Customer: Northwind Trading", "Monthly fee: 4,500.00",
        "Uptime commitment: 99.9% per calendar month", "Service credits apply below the commitment."]]))
    (OUT / "status_page.png").write_bytes(samples.text_image(
        ["Status: checkout-api DEGRADED", "Uptime this month: 98.7%", "Incident ongoing since 09:10 UTC"],
        header=("STATUS", (220, 150, 20))))
    (OUT / "call_urgent.wav").write_bytes(samples.speech_wav(
        "Hi, this is Dana from Northwind Trading. Checkout has been failing for all our customers since nine "
        "this morning and we are losing orders right now. Please escalate this immediately.", voice="Samantha"))
    (OUT / "call_routine.wav").write_bytes(samples.speech_wav(
        "Hello, I would like to know whether my invoice for March can be sent to a different email address. "
        "There is no rush, next week is fine.", voice="Daniel"))
    print(sorted(p.name for p in OUT.iterdir()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
