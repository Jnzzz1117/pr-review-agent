from decimal import Decimal

import pytest

from app.db.models import LLMCallLog
from app.schemas.review import Finding
from app.services.diff_parser import parse_diff
from tests.eval import benchmark as bench


def test_every_label_has_a_replay_and_changed_line():
    cases, replies = bench.load_data()
    assert sum(c.defect for c in cases) >= 30
    groups = {c.category for c in cases}
    assert groups >= {"security", "bug", "style", "maintainability"}
    for category in groups:
        assert {c.defect for c in cases if c.category == category} == {False, True}
    for i, case in enumerate(cases, 1):
        assert case.line in parse_diff(case.fixture(i))[case.file_path]
        assert case.id in replies


def test_missing_replay_cannot_silently_lower_scores(tmp_path):
    (tmp_path / "cases.jsonl").write_bytes((bench.DATA / "cases.jsonl").read_bytes())
    (tmp_path / "replay.jsonl").write_bytes(b"")
    with pytest.raises(ValueError, match="exactly one"):
        bench.load_data(tmp_path)


def test_metrics_and_strict_matching():
    cases, _ = bench.load_data()
    positive = next(c for c in cases if c.defect and c.category == "bug")
    clean = next(c for c in cases if not c.defect)
    hit = Finding(
        file_path=positive.file_path,
        line=positive.line,
        severity=positive.severity,
        category=positive.category,
        title="hit",
        body="problem",
        suggestion="fix",
        confidence=0.9,
        source="static",
        in_diff=True,
    )
    assert positive.matches(hit)
    for field, value in dict(
        file_path="other.py", line=999, severity="minor", category="security", in_diff=False
    ).items():
        assert not positive.matches(hit.model_copy(update={field: value}))
    rows = [
        bench.Observation(positive, [hit], 20, Decimal("0.1")),
        bench.Observation(positive, [], 1, Decimal("0.1")),
        bench.Observation(clean, [hit, hit], 2, None),
        *[bench.Observation(clean, [], i, Decimal(0)) for i in range(3, 20)],
    ]
    stats = bench.summarize(rows)
    assert stats["recall"] == 0.5 and stats["false_positive_rate"] == 1 / 18
    assert stats["p95_ms"] == 19
    assert stats["usd_per_pr"] is None


def test_cost_requires_usage_and_both_prices(settings):
    call = LLMCallLog(prompt_tokens=10, completion_tokens=20, estimated_cost=Decimal("0.00005"))
    assert bench.bill([], settings) == 0
    assert bench.bill([call], settings) is None
    settings.llm_input_cost_per_1m_tokens = Decimal(1)
    settings.llm_output_cost_per_1m_tokens = Decimal(2)
    assert bench.bill([call, call], settings) == Decimal("0.0001")
    call.prompt_tokens = None
    assert bench.bill([call], settings) is None


def test_mode_separation_and_offline_config(monkeypatch):
    monkeypatch.setenv("LLM_ENABLED", "true")
    settings = bench.OfflineSettings(_env_file=None, database_url="sqlite://", llm_model="replay")
    assert not settings.llm_enabled and not settings.llm_configured
    cases, _ = bench.load_data()
    case = cases[0]
    fixture = case.fixture(1)
    calls = []

    def scanner(*args):
        calls.append("scan")
        return []

    monkeypatch.setattr(bench, "scan", scanner)
    static = bench.measure("static", case, fixture, "not JSON", settings)
    assert static.cost == 0 and calls == ["scan"]
    llm = bench.measure("llm", case, fixture, "[]", settings)
    assert llm.cost is None and calls == ["scan"]
    hybrid = bench.measure("hybrid", case, fixture, "[]", settings)
    assert hybrid.cost is None and calls == ["scan", "scan"]
    with pytest.raises(RuntimeError, match="replay failed"):
        bench.measure("llm", case, fixture, "invalid", settings)
