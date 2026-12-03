"""Reference-based metrics for multimodal outputs (Phase 47)."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

_NUM_WORDS = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
              "six": "6", "seven": "7", "eight": "8", "nine": "9"}


def normalize_words(text: str, *, digits: bool = True) -> list[str]:
    """Lower-case, strip punctuation, split; optionally spell single-digit
    words as digits and split digit runs, so "4572" and "four five seven two"
    compare equal."""
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = re.sub(r"[^\w\s]", " ", text)
    words = text.split()
    if not digits:
        return words
    out: list[str] = []
    for w in words:
        if w in _NUM_WORDS:
            out.append(_NUM_WORDS[w])
        elif w.isdigit():
            out.extend(list(w))
        else:
            out.append(w)
    return out


def _edit_distance(a: list[Any], b: list[Any]) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def wer(reference: str, hypothesis: str) -> float:
    """Word error rate: (substitutions + insertions + deletions) / reference words."""
    ref, hyp = normalize_words(reference), normalize_words(hypothesis)
    return _edit_distance(ref, hyp) / max(1, len(ref))


def cer(reference: str, hypothesis: str) -> float:
    """Character error rate over whitespace-collapsed, lower-cased text."""
    ref = re.sub(r"\s+", " ", (reference or "").lower()).strip()
    hyp = re.sub(r"\s+", " ", (hypothesis or "").lower()).strip()
    return _edit_distance(list(ref), list(hyp)) / max(1, len(ref))


def norm_value(v: Any) -> str:
    """Comparable form of an extracted field: numbers without currency or
    thousands separators, strings lower-cased and trimmed."""
    if v is None:
        return ""
    s = str(v).strip().lower()
    num = re.sub(r"[,$€£\s]", "", s)
    try:
        f = float(num)
        return f"{f:.2f}"
    except ValueError:
        return re.sub(r"\s+", " ", s)


def field_accuracy(expected: dict[str, Any], got: dict[str, Any] | None) -> dict[str, Any]:
    """Per-field exact match after normalisation. An expected ``None`` means the
    field is absent from the source: the right answer is null/missing, and a
    value there is a fabrication."""
    got = got or {}
    per: dict[str, bool] = {}
    fabricated = []
    for k, want in expected.items():
        have = got.get(k)
        if want is None:
            ok = have in (None, "", "null", "missing", "not found", "N/A", "n/a")
            if not ok:
                fabricated.append(k)
        else:
            ok = norm_value(have) == norm_value(want)
        per[k] = ok
    return {"fields": per, "accuracy": sum(per.values()) / max(1, len(per)), "fabricated": fabricated}


def precision_recall(retrieved: list[str], relevant: set[str]) -> dict[str, float]:
    hits = sum(1 for r in retrieved if r in relevant)
    return {"precision": hits / max(1, len(retrieved)), "recall": hits / max(1, len(relevant))}
