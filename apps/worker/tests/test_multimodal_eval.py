"""The multimodal evaluation's data and scoring (Phase 47), without models."""

from __future__ import annotations

import json

import pypdfium2 as pdfium

from evals.multimodal import run as ev
from evals.multimodal.dataset import DATA, INVOICES, POLICIES, QUERIES

REFS = json.loads((DATA / "references.json").read_text())


def test_every_reference_points_at_a_committed_file() -> None:
    files = [i["file"] for k in ("ocr", "invoices", "vision_qa", "asr") for i in REFS[k]]
    files += [d["file"] for d in REFS["retrieval"]["documents"]]
    assert len(files) == len(set(files)) == 26
    for f in files:
        assert (DATA / f).stat().st_size > 0, f


def test_invoice_ground_truth_matches_the_printed_text() -> None:
    for iid, lines, fields, scanned in INVOICES:
        pdf = pdfium.PdfDocument(str(DATA / f"{iid}.pdf"))
        text = "\n".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))
        pdf.close()
        if scanned:
            assert text.strip() == "", iid  # image-only: needs OCR or vision
            continue
        for k, v in fields.items():
            if v is None:
                continue
            printed = f"{v:,.2f}" if isinstance(v, float) else v
            assert printed in text, (iid, k)
    # four fields are genuinely absent: a correct extractor must return null for them
    assert sum(1 for *_, f, _s in INVOICES for v in f.values() if v is None) == 4


def test_retrieval_queries_name_real_pages() -> None:
    for _q, (doc, page) in QUERIES:
        assert 1 <= page <= len(POLICIES[doc])


def test_summary_counts_fabrication_and_evidence() -> None:
    ev._REFS.update(REFS)
    rows = [
        {"task": "invoice", "id": "inv_native_no_po", "mode": "auto", "scanned": False, "latency_ms": 100,
         "error": None, "field_accuracy": 0.75, "fabricated": ["po_number"], "evidence_located": 3,
         "evidence_expected": 3, "needs_review": True},
        {"task": "invoice", "id": "inv_scan_full", "mode": "auto", "scanned": True, "latency_ms": 300,
         "error": None, "field_accuracy": 1.0, "fabricated": [], "evidence_located": 3, "evidence_expected": 4,
         "needs_review": False},
        {"task": "vision_qa", "id": "vq_alert", "exact": True, "contains": True, "latency_ms": 500, "error": None,
         "input_tokens": 1000},
        {"task": "vision_qa", "id": "vq_shape", "exact": False, "contains": True, "latency_ms": 700, "error": None,
         "input_tokens": 1200},
    ]
    s = ev.summarize(rows)
    auto = s["invoices"]["auto"]
    assert auto["field_accuracy"] == 0.875
    assert auto["field_accuracy_native"] == 0.75 and auto["field_accuracy_scanned"] == 1.0
    assert auto["fabricated_fields"] == 1 and auto["absent_fields"] == 1
    assert auto["evidence_located"] == "6/7" and auto["flagged_for_review"] == 1
    assert s["vision_qa"]["exact_match"] == 0.5 and s["vision_qa"]["answer_contained"] == 1.0
    assert "| auto |" in ev.markdown(s, {"started_at": "t", "host": {"machine": "m", "system": "s", "ram_gb": 1,
                                                                     "ollama_version": "v", "models": {},
                                                                     "whisper_model": "w"}})
