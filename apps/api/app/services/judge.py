"""LLM-as-judge via a LOCAL Ollama model (no paid API).

Used as a *secondary* quality signal only: reference-based evaluators
(normalized/classification/field/schema/tool checks) are preferred whenever a
reference exists. Known limitations (documented in docs/evals.md): small local
judges are noisy, favor longer and more fluent answers, and may prefer outputs
from their own model family. Each judgment is sampled twice (greedy, then temperature 0.7)
and the spread is reported as a consistency check.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from app.config import get_settings

RUBRIC = """You are grading an AI assistant's answer.
Score from 1 to 5:
5 = fully correct, complete and directly answers the task
4 = correct with minor omissions
3 = partially correct or missing important parts
2 = mostly incorrect or off-task
1 = wrong, empty, or harmful
Reply with JSON only: {"score": <1-5>, "reason": "<one sentence>"}"""


class JudgeNotConfiguredError(Exception):
    """No judge model configured (JUDGE_MODEL / OLLAMA_BASE_URL)."""


class JudgeUnavailableError(Exception):
    """The judge model could not be reached or returned unusable output."""


@dataclass
class Judgment:
    quality: float  # (score - 1) / 4, in [0, 1]
    scores: list[int]
    reason: str
    model: str
    spread: int


def _call(
    base_url: str, model: str, task: str, answer: str, criteria: str | None, seed: int,
    temperature: float = 0.0,
) -> dict[str, Any]:
    user = f"Task:\n{task}\n\nAnswer:\n{answer}"
    if criteria:
        user += f"\n\nAdditional criteria:\n{criteria}"
    payload = {
        "model": model,
        "stream": False,
        "format": "json",
        "options": {"temperature": temperature, "seed": seed, "num_predict": 96},
        "messages": [{"role": "system", "content": RUBRIC}, {"role": "user", "content": user}],
    }
    req = urllib.request.Request(
        base_url.rstrip("/") + "/api/chat",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=get_settings().judge_timeout_s) as resp:
            body = json.loads(resp.read())
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise JudgeUnavailableError(f"judge unreachable: {exc}") from exc
    text = (body.get("message") or {}).get("content", "")
    try:
        parsed = json.loads(text)
    except ValueError:
        m = re.search(r"[1-5]", text)
        parsed = {"score": int(m.group()) if m else None, "reason": text[:200]}
    score = parsed.get("score")
    if not isinstance(score, (int, float)) or not 1 <= score <= 5:
        raise JudgeUnavailableError(f"judge returned no valid score: {text[:120]!r}")
    return {"score": int(round(score)), "reason": str(parsed.get("reason", ""))[:300]}


def judge(task: str, answer: str, criteria: str | None = None) -> Judgment:
    s = get_settings()
    if not s.judge_model:
        raise JudgeNotConfiguredError("set JUDGE_MODEL (an Ollama model) to enable llm_as_judge")
    # Sample 1 is greedy (the score); sample 2 is stochastic (T=0.7) so the
    # spread measures how stable the judgment is. Two greedy samples would
    # agree trivially and prove nothing.
    samples = [
        _call(s.ollama_base_url, s.judge_model, task, answer, criteria, 7, 0.0),
        _call(s.ollama_base_url, s.judge_model, task, answer, criteria, 11, 0.7),
    ]
    scores = [x["score"] for x in samples]
    mean = sum(scores) / len(scores)
    return Judgment(
        quality=round((mean - 1) / 4, 4),
        scores=scores,
        reason=samples[0]["reason"],
        model=s.judge_model,
        spread=max(scores) - min(scores),
    )
