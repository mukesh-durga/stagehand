"""Audit M-1: page renders and media child processes have hard resource limits."""

from __future__ import annotations

import io
import subprocess
import sys

import pytest

from worker.media import pdf as pdf_mod
from worker.media import proc


def _pdf_with_page(width_pt: float, height_pt: float) -> bytes:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument.new()
    doc.new_page(width_pt, height_pt)
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


def test_render_scale_respects_dpi_side_and_pixel_ceiling() -> None:
    letter = pdf_mod.render_scale(612, 792, 200, None)
    assert letter == pytest.approx(200 / 72)  # normal pages are untouched
    assert pdf_mod.render_scale(612, 792, 200, 1000) == pytest.approx(1000 / 792)
    huge = pdf_mod.render_scale(14_400, 14_400, 200, None)
    assert (14_400 * huge) ** 2 <= pdf_mod.MAX_RENDER_PIXELS * 1.0001


def test_a_hostile_page_size_renders_within_the_pixel_ceiling() -> None:
    from PIL import Image

    png = pdf_mod.render_page_png(_pdf_with_page(14_400, 14_400), 1, dpi=200)
    with Image.open(io.BytesIO(png)) as img:
        w, h = img.size
    # Uncapped this would be 40,000 x 40,000 px (1.6 Gpx, ~4.8 GB of RGB).
    assert w * h <= pdf_mod.MAX_RENDER_PIXELS


def test_children_get_an_address_space_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    real = subprocess.Popen

    def spy(*args, **kwargs):  # type: ignore[no-untyped-def]
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(proc.subprocess, "Popen", spy)
    done = proc.run_cancellable([sys.executable, "-c", "print('ok')"], slot="pdf", timeout_s=30,
                                memory_limit_mb=1536)
    assert done.stdout.strip() == b"ok" and seen["preexec_fn"] is not None
    seen.clear()
    proc.run_cancellable([sys.executable, "-c", "pass"], slot="pdf", timeout_s=30)
    assert seen["preexec_fn"] is None  # whisper etc. are not limited (mmap'd models)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="RLIMIT_AS is enforced on Linux only")
def test_address_space_limit_stops_a_runaway_child() -> None:
    with pytest.raises(proc.ProcessorError):
        proc.run_cancellable([sys.executable, "-c", "x = bytearray(3 * 1024**3)"], slot="pdf", timeout_s=30,
                             memory_limit_mb=512)


def test_worker_clamps_page_counts_it_did_not_validate() -> None:
    """Audit M-7: maxPages is clamped in the worker, not only by the API."""
    from worker.ai.content import UnsupportedContentError
    from worker.engine.nodes import media_common

    class Ref:
        id, kind, filename, media_type = "a", "document", "x.pdf", "application/pdf"
        metadata = {"page_count": 50}

    # An unvalidated graph asking for 10,000 pages gets at most 8 page images.
    with pytest.raises(UnsupportedContentError, match="at most 8 page images"):
        media_common.image_inputs([Ref()], pages=None, max_pages=10_000, max_side=1000)
    ok = media_common.image_inputs([Ref()], pages=list(range(1, 9)), max_pages=10_000, max_side=1000)
    assert len(ok.parts) == media_common.MAX_PAGES_PER_CALL


def test_probe_results_do_not_carry_over_to_a_different_build() -> None:
    """Audit M-5: a model re-pulled under the same name is not "verified" by the
    old build's probes."""
    from worker.ai import capabilities as caps

    probes = {"models": {"vl": {"probed_at": "2026-12-03T04:49:43+00:00", "digest": "fb90415cde1e",
                                "results": {"image_understanding": {"passed": True}}}}}
    same = caps.ModelEntry(model="vl", provider="ollama", capabilities={"image_understanding": "declared"},
                           digest="fb90415cde1e0123456789")
    caps._apply_probes(same, probes)
    assert same.capabilities["image_understanding"] == "verified"
    other = caps.ModelEntry(model="vl", provider="ollama", capabilities={"image_understanding": "declared"},
                            digest="0000aaaa1111ffff")
    caps._apply_probes(other, probes)
    assert other.capabilities["image_understanding"] == "declared" and "re-run" in other.notes[0]
