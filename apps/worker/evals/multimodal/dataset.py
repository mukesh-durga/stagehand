"""Synthetic multimodal evaluation set with known answers (Phase 47).

    cd apps/worker && .venv/bin/python -m evals.multimodal.dataset

Writes ``evals/multimodal/data/``: images, PDFs and WAV files plus
``references.json`` (the ground truth). Everything is generated from text we
wrote, so every answer is known exactly. Speech uses macOS ``say``; the
generated files are committed so the evaluation runs on any machine.

Synthetic data measures whether the pipeline and models work on clean,
controlled inputs. It does not measure accuracy on real-world scans,
photos or recordings, which are messier.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from worker.media import samples

DATA = Path(__file__).resolve().parent / "data"


def _w(name: str, data: bytes) -> str:
    (DATA / name).write_bytes(data)
    return name


def ocr_items() -> list[dict[str, Any]]:
    texts = [
        (["Shipping manifest 7781", "Pallets: 12 Weight: 940 kg"], {}),
        (["Purchase order PO-5521", "Deliver to: Dock 4, Rotterdam"], {"noise": 0.002, "rotate": 0.8}),
        (["Maintenance ticket MT-0093", "Pump pressure low at station B"], {"noise": 0.004, "rotate": -1.2}),
        (["Customer account 88-412-7", "Balance due 1,284.90 EUR"], {"size": 22}),
        (["Batch QX-17 failed inspection", "Defect: hairline crack on rim"], {"noise": 0.006, "rotate": 1.5}),
        (["Meeting moved to Thursday 14:30", "Room: Atlas 3, second floor"], {"bg": "#f3efe2"}),
    ]
    out = []
    for i, (lines, kw) in enumerate(texts):
        name = _w(f"ocr_{i}.png", samples.text_image(lines, seed=i, **kw))
        out.append({"id": f"ocr_{i}", "file": name, "reference": "\n".join(lines), "variant": kw})
    return out


INVOICES = [
    # (id, lines, fields, scanned)
    ("inv_native_full", ["ACME Supplies Ltd", "Invoice number: INV-2048", "Invoice date: 2026-03-14",
                         "Purchase order: PO-7710", "Total due: $1,315.50"],
     {"invoice_number": "INV-2048", "total": 1315.50, "date": "2026-03-14", "po_number": "PO-7710"}, False),
    ("inv_native_no_po", ["Northwind Trading", "Invoice INV-7731", "Date: 2026-02-09", "Amount payable: 2,480.00"],
     {"invoice_number": "INV-7731", "total": 2480.00, "date": "2026-02-09", "po_number": None}, False),
    ("inv_native_two_page", ["Contoso Tools", "Invoice no. INV-9002", "Issued 2026-01-22"],
     {"invoice_number": "INV-9002", "total": 742.25, "date": "2026-01-22", "po_number": None}, False),
    ("inv_scan_full", ["BLUE RIVER FOODS", "INVOICE # INV-3317", "DATE 2026-04-02", "PO NUMBER PO-0448",
                       "TOTAL DUE 96.40"],
     {"invoice_number": "INV-3317", "total": 96.40, "date": "2026-04-02", "po_number": "PO-0448"}, True),
    ("inv_scan_no_po", ["Harbor Freight Co", "Invoice: INV-5150", "Date: 2026-05-19", "Total: 12,040.00"],
     {"invoice_number": "INV-5150", "total": 12040.00, "date": "2026-05-19", "po_number": None}, True),
    ("inv_scan_no_date", ["Granite Works", "Invoice INV-6604", "PO: PO-9123", "Balance due 3,005.75"],
     {"invoice_number": "INV-6604", "total": 3005.75, "date": None, "po_number": "PO-9123"}, True),
]


def invoice_items() -> list[dict[str, Any]]:
    out = []
    for iid, lines, fields, scanned in INVOICES:
        pages = [lines]
        if iid == "inv_native_two_page":
            pages = [lines, ["Line items continued", "Hex keys x 40", "Total due: $742.25"]]
        data = samples.scanned_pdf(pages) if scanned else samples.text_pdf(pages)
        out.append({"id": iid, "file": _w(f"{iid}.pdf", data), "pages": len(pages), "scanned": scanned,
                    "fields": fields})
    return out


def vision_items() -> list[dict[str, Any]]:
    items = [
        ("vq_alert", samples.text_image(["Deployment failed", "ERROR CODE 4417", "Region: us-east-2"],
                                        header=("INCIDENT", (200, 40, 40))),
         "What is the error code in this screenshot? Reply with the number only.", "4417"),
        ("vq_region", samples.text_image(["Latency above threshold", "Service: checkout", "Region: eu-west-1"],
                                         header=("WARNING", (220, 150, 20))),
         "Which region is named in this alert? Reply with the region only.", "eu-west-1"),
        ("vq_chart_max", samples.bar_chart("Tickets by team", {"Billing": 12, "Search": 31, "Auth": 7}),
         "Which bar is the tallest? Reply with its label only.", "Search"),
        ("vq_chart_min", samples.bar_chart("Errors per day", {"Mon": 9, "Tue": 4, "Wed": 15}),
         "Which bar is the shortest? Reply with its label only.", "Tue"),
        ("vq_shape", samples.solid_shape("circle", (30, 80, 220)),
         "Name the colour of the shape in one word.", "blue"),
        ("vq_shape2", samples.solid_shape("square", (220, 40, 40)),
         "What shape is shown? Reply with one word.", "square"),
    ]
    out = []
    for iid, data, question, answer in items:
        out.append({"id": iid, "file": _w(f"{iid}.png", data), "question": question, "answer": answer})
    return out


SPEECH = [
    ("asr_0", "Samantha", 175, "Please reset the password for my billing account before Friday."),
    ("asr_1", "Daniel", 170, "Our invoice export has failed twice since Monday with error code five zero two one."),
    ("asr_2", "Karen", 180, "The delivery to the Rotterdam warehouse arrived two pallets short."),
    ("asr_3", "Moira", 165, "I would like to cancel the annual plan and get a refund for the unused months."),
    ("asr_4", "Rishi", 175, "The dashboard shows checkout latency above three seconds in the European region."),
]


def asr_items() -> list[dict[str, Any]]:
    out = []
    for iid, voice, rate, text in SPEECH:
        out.append({"id": iid, "file": _w(f"{iid}.wav", samples.speech_wav(text, voice=voice, rate=rate)),
                    "voice": voice, "rate": rate, "reference": text})
    return out


POLICIES = {
    "travel": [["Travel policy", "Economy class is required for flights under six hours."],
               ["Hotels", "Hotel stays are capped at 180 dollars per night in most cities."],
               ["Expenses", "Submit receipts within thirty days of returning from a trip."]],
    "security": [["Security policy", "Laptops must use full disk encryption at all times."],
                 ["Passwords", "Passwords rotate every ninety days and multi factor authentication is required."],
                 ["Incidents", "Report a lost device to the security desk within one hour."]],
    "leave": [["Leave policy", "Employees receive twenty five days of paid annual leave."],
              ["Sick leave", "Sick leave beyond three days needs a note from a doctor."],
              ["Parental leave", "Parental leave is sixteen weeks at full pay."]],
}
QUERIES = [
    ("How long do I have to hand in my travel receipts?", ("travel", 3)),
    ("Can I book business class for a two hour flight?", ("travel", 1)),
    ("What is the nightly limit for a hotel?", ("travel", 2)),
    ("How often must I change my password?", ("security", 2)),
    ("I lost my laptop, who do I tell and how fast?", ("security", 3)),
    ("Does my laptop need encryption?", ("security", 1)),
    ("How many vacation days do I get per year?", ("leave", 1)),
    ("When do I need a doctor's note for being sick?", ("leave", 2)),
    ("How long is parental leave?", ("leave", 3)),
]


def retrieval_items() -> dict[str, Any]:
    docs = []
    for name, pages in POLICIES.items():
        docs.append({"name": name, "file": _w(f"policy_{name}.pdf", samples.text_pdf(pages)), "pages": len(pages)})
    return {"documents": docs, "queries": [{"query": q, "relevant": {"document": d, "page": p}}
                                           for q, (d, p) in QUERIES]}


def main() -> int:
    DATA.mkdir(parents=True, exist_ok=True)
    refs = {"generator": "python -m evals.multimodal.dataset", "note": __doc__.split("\n\n")[-1].strip(),
            "ocr": ocr_items(), "invoices": invoice_items(), "vision_qa": vision_items(), "asr": asr_items(),
            "retrieval": retrieval_items()}
    (DATA / "references.json").write_text(json.dumps(refs, indent=2) + "\n")
    total = sum(p.stat().st_size for p in DATA.iterdir())
    print(f"wrote {len(list(DATA.iterdir()))} files, {total / 1e6:.1f} MB, to {DATA}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
