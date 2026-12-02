"""Eval dataset, scorers, and routing policies (pure logic, no model calls)."""

from __future__ import annotations

import pytest

from evals import routing_experiment as rx
from evals.dataset import build_tasks
from evals.scorers import (
    score_fields,
    score_json_record,
    score_label,
    score_number,
    score_summary,
    score_tool_call,
    score_workflow,
)

# --- dataset -----------------------------------------------------------------------


def test_dataset_is_deterministic_and_split_is_stratified():
    a, b = build_tasks(), build_tasks()
    assert [(t.id, t.expected, t.split) for t in a] == [(t.id, t.expected, t.split) for t in b]
    assert len({t.id for t in a}) == len(a)
    by_cat: dict[str, list[str]] = {}
    for t in a:
        by_cat.setdefault(t.category, []).append(t.split)
    for cat, splits in by_cat.items():
        share = (splits.count("tuning") + splits.count("dev")) / len(splits)  # former "explore"
        assert 0.5 <= share <= 0.7, cat
        assert splits.count("dev") >= 1 and splits.count("heldout") >= 1, cat
    assert {t.category for t in a} == {
        "classification", "extraction", "reasoning", "tool_selection", "tool_calling",
        "json_generation", "summarization", "multi_step",
    }


def test_math_references_are_correct():
    for t in build_tasks():
        if t.category == "reasoning" and "crate" in t.user:
            nums = [int(x) for x in t.user.replace("?", "").split() if x.isdigit()]
            assert t.expected == nums[0] * nums[1]


# --- scorers ---------------------------------------------------------------------------


def test_label_scorer():
    meta = {"labels": ["positive", "negative", "neutral"]}
    assert score_label("Negative.", "negative", meta)[0] == 1.0
    assert score_label("positive", "negative", meta)[0] == 0.0
    q, exact, _ = score_label("The sentiment is neutral", "neutral", meta)
    assert q == 1.0 and exact is False


def test_number_scorer_prefers_answer_line():
    assert score_number("first 10 then 20\nANSWER: 1,250.5", 1250.5, {})[0] == 1.0
    assert score_number("so it is 42", 42, {})[0] == 1.0
    assert score_number("ANSWER: 41", 42, {})[0] == 0.0


def test_fields_scorer_partial_credit():
    exp = {"name": "Ana Silva", "date": "2026-03-01", "amount": 99.5}
    q, ok, d = score_fields('{"name": "ana silva", "date": "2026-03-01", "amount": "$99.50"}', exp, {})
    assert q == 1.0 and ok
    q, _, d = score_fields('Here: {"name": "Ana", "date": "2026-03-01", "amount": 99.5}', exp, {})
    assert q == pytest.approx(2 / 3) and d["fields"]["name"] is False
    assert score_fields("no json", exp, {})[0] == 0.0


def test_tool_call_scorer_executes_calculator():
    good = '{"tool": "calculator", "arguments": {"expression": "(3 + 4) * 2"}}'
    assert score_tool_call(good, 14, {})[0] == 1.0
    wrong_tool = '{"tool": "mock_search", "arguments": {"expression": "(3 + 4) * 2"}}'
    assert score_tool_call(wrong_tool, 14, {})[0] == 0.0
    unsafe = '{"tool": "calculator", "arguments": {"expression": "__import__(\'os\')"}}'
    assert score_tool_call(unsafe, 14, {})[0] == 0.0


def test_json_record_scorer_requires_schema():
    task = next(t for t in build_tasks() if t.category == "json_generation")
    e = task.expected
    good = (f'{{"title": "Improve the {e["title_contains"]}", "priority": "{e["priority"]}", '
            f'"tags": {list(e["tags"])!r}, "estimate_hours": {e["estimate_hours"]}}}').replace("'", '"')
    q, valid, _ = score_json_record(good, e, task.meta)
    assert valid and q == 1.0
    extra = good[:-1] + ', "owner": "x"}'
    q2, valid2, _ = score_json_record(extra, e, task.meta)
    assert not valid2 and q2 == 0.5


def test_summary_scorer_recall_and_length():
    exp = {"keywords": ["revenue", "12"], "max_words": 10}
    assert score_summary("Revenue grew 12 percent.", exp, {})[0] == 1.0
    assert score_summary("Revenue grew a lot.", exp, {})[0] == 0.5
    long = "revenue 12 " + "word " * 40
    assert score_summary(long, exp, {})[0] == 0.5


def test_workflow_scorer_reads_tool_result():
    out = {"type": "tool_output", "result": {"expression": "2*3", "result": 6.0}}
    assert score_workflow(out, 6, {})[0] == 1.0
    assert score_workflow(None, 6, {})[0] == 0.0


# --- reward + policies ------------------------------------------------------------------


def _o(q: float, lat: float = 500, tok: int = 100) -> dict:
    return {"quality": q, "latency_ms": lat, "input_tokens": tok, "output_tokens": 0}


def test_reward_terms_are_normalized():
    r = rx.RewardConfig()
    assert r(_o(1.0, 0, 0)) == pytest.approx(1.0)
    assert r(_o(0.0, 10**9, 10**9)) == pytest.approx(0.0)
    assert 0 <= r(_o(0.5, 4000, 500)) <= 1


class _T:
    def __init__(self, i: int, cat: str, split: str) -> None:
        self.id, self.category, self.split = f"{cat}-{i}", cat, split


def _synthetic():
    tasks, outcomes = [], {"cheap": {}, "strong": {}}
    for i in range(40):
        for cat in ("easy", "hard"):
            t = _T(i, cat, "tuning" if i < 30 else "heldout")
            tasks.append(t)
            # cheap: perfect+fast on easy, wrong on hard; strong: right but slow everywhere
            outcomes["cheap"][t.id] = _o(1.0 if cat == "easy" else 0.0, 300)
            outcomes["strong"][t.id] = _o(1.0, 4000, 400)
    return tasks, outcomes


def test_ucb_learns_category_specific_routing(monkeypatch):
    tasks, outcomes = _synthetic()
    monkeypatch.setattr(rx, "_cat", lambda ts, tid: tid.split("-")[0])
    res = rx.run_policy(lambda: rx.UCB1(), tasks, outcomes, rx.RewardConfig(), seeds=5)
    by_cat = res["heldout_by_category"]
    assert by_cat["easy"]["strong_share"] == 0.0
    assert by_cat["hard"]["strong_share"] == 1.0
    assert res["heldout"]["quality_mean"]["mean"] == 1.0


def test_missing_feedback_never_updates():
    pol = rx.UCB1()
    assert pol.exploit("ctx", "x") == "cheap"  # cold start default
    tasks, outcomes = _synthetic()
    res = rx.run_policy(lambda: rx.UCB1(), tasks, outcomes, rx.RewardConfig(), seeds=2, drop_rate=1.0)
    # With every evaluation missing, nothing is learned: frozen policy stays at cold-start.
    assert res["heldout"]["strong_share"]["mean"] == 0.0


def _switch_latency(pol, pre_steps: int) -> int:
    """Steps after the cheap model breaks until 10 consecutive strong picks."""
    reward = rx.RewardConfig()
    streak = 0
    for step in range(pre_steps + 5000):
        arm = pol.choose("c", "c")
        broken = step >= pre_steps
        q = 1.0 if (arm == "strong" or not broken) else 0.0
        pol.update("c", arm, reward(_o(q, 300 if arm == "cheap" else 3000)))
        if broken:
            streak = streak + 1 if arm == "strong" else 0
            if streak == 10:
                return step - pre_steps
    return 10**9


def test_ucb1_switch_latency_grows_with_history_discounted_does_not():
    """UCB1's reaction time to a model breaking grows with how long it was
    stable (its counts never decay); discounted UCB (gamma=0.99, window ~100)
    stays bounded. gamma=0.95 over-explores and never settles (10 in a row)."""
    ucb_short, ucb_long = _switch_latency(rx.UCB1(), 300), _switch_latency(rx.UCB1(), 10_000)
    d_short = _switch_latency(rx.DiscountedUCB(gamma=0.99), 300)
    d_long = _switch_latency(rx.DiscountedUCB(gamma=0.99), 10_000)
    assert ucb_long > 5 * ucb_short
    assert d_long < 2 * d_short and d_long < ucb_long / 10
    assert _switch_latency(rx.DiscountedUCB(gamma=0.95), 3000) == 10**9


def test_discounted_ucb_keeps_exploring_in_stationary_periods():
    """The trade-off: discounted counts stay small (~1/(1-gamma)), so it keeps
    sampling the worse arm more than UCB1 does when nothing changes."""
    reward = rx.RewardConfig()

    def worse_arm_share(pol):
        picks = []
        for _ in range(2000):
            arm = pol.choose("c", "c")
            pol.update("c", arm, reward(_o(1.0 if arm == "cheap" else 0.6, 300)))
            picks.append(arm)
        return picks[1000:].count("strong") / 1000

    assert worse_arm_share(rx.DiscountedUCB(gamma=0.99)) > worse_arm_share(rx.UCB1())
