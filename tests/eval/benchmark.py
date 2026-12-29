"""Run an offline comparison on new-file diffs. Never import or run fixture text."""

import argparse
import asyncio
import json
import math
import platform
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from time import perf_counter_ns
from typing import Literal

from loguru import logger
from pydantic import Field, TypeAdapter, model_validator

from app.core.config import ROOT, Settings
from app.db.models import LLMCallLog
from app.integrations.llm_client import OfflineLLMClient
from app.schemas.review import (
    Category,
    ChangedFile,
    Finding,
    Fixture,
    ModelFinding,
    Severity,
    StrictModel,
)
from app.services.context_builder import build_prompt
from app.services.dedupe import select_findings
from app.services.diff_parser import parse_diff
from app.services.model_review import review_with_model
from app.services.static_scanner import scan

DATA = Path(__file__).parent
Mode = Literal["static", "llm", "hybrid"]
MODES: dict[Mode, str] = {"static": "纯静态", "llm": "纯 LLM（回放）", "hybrid": "混合（回放）"}


class OfflineSettings(Settings):
    # Ignore process variables and local .env even on a developer machine.
    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, **kwargs):
        return (init_settings,)


class Case(StrictModel):
    id: str = Field(pattern=r"^[a-z0-9_]+$")
    file_path: str = Field(pattern=r"^[a-z0-9_]+\.py$")
    line: int = Field(ge=1)
    category: Category
    severity: Severity | None
    defect: bool
    reason: str = Field(min_length=1)
    content: str

    @model_validator(mode="after")
    def check_label(self):
        if self.defect != (self.severity is not None):
            raise ValueError("Only negative controls have null severity")
        lines = self.content.splitlines()
        if self.line > len(lines) or not lines[self.line - 1].strip():
            raise ValueError("Label must point to a nonblank line")
        return self

    def fixture(self, number: int) -> Fixture:
        lines = self.content.splitlines()
        patch = f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{s}\n" for s in lines)
        return Fixture(
            repo_full_name="offline/benchmark",
            pr_number=number,
            head_sha=f"{number:040x}",
            title="Review Python changes",
            files=[
                ChangedFile(
                    filename=self.file_path, status="added", content=self.content, patch=patch
                )
            ],
        )

    def matches(self, finding: Finding) -> bool:
        return (
            self.defect
            and finding.in_diff
            and self.file_path == finding.file_path
            and self.line == finding.line
            and self.category == finding.category
            and self.severity == finding.severity
        )


class Replay(StrictModel):
    id: str
    response: list[ModelFinding]


def load_data(directory: Path = DATA) -> tuple[list[Case], dict[str, str]]:
    cases = [
        Case.model_validate_json(line)
        for line in (directory / "cases.jsonl").read_bytes().splitlines()
    ]
    replies = [
        Replay.model_validate_json(line)
        for line in (directory / "replay.jsonl").read_bytes().splitlines()
    ]
    ids = {case.id for case in cases}
    if len(cases) != len(ids) or len(replies) != len(ids) or {r.id for r in replies} != ids:
        raise ValueError("Each case must have a unique ID and exactly one replay")
    if len({case.content for case in cases}) != len(cases):
        raise ValueError("Repeated source sample")
    adapter = TypeAdapter(list[ModelFinding])
    return cases, {r.id: adapter.dump_json(r.response).decode() for r in replies}


@dataclass(frozen=True)
class Observation:
    case: Case
    hits: list[Finding]
    ms: float
    cost: Decimal | None


def bill(attempts: list[LLMCallLog], config: Settings) -> Decimal | None:
    if not attempts:
        return Decimal(0)
    if not config.llm_input_cost_per_1m_tokens or not config.llm_output_cost_per_1m_tokens:
        return None
    total = Decimal(0)
    for call in attempts:
        if (
            call.prompt_tokens is None
            or call.completion_tokens is None
            or call.estimated_cost is None
        ):
            return None
        total += call.estimated_cost
    return total


def measure(
    mode: Mode, case: Case, fixture: Fixture, response: str, config: Settings
) -> Observation:
    started = perf_counter_ns()
    changed = parse_diff(fixture)
    hits = [] if mode == "llm" else scan(fixture, config.scan_timeout_seconds)
    attempts = []
    if mode != "static":
        extra, attempts = asyncio.run(
            review_with_model(
                build_prompt(fixture, hits), OfflineLLMClient(response), config, fixture.pr_number
            )
        )
        if not attempts or not attempts[-1].ok:
            raise RuntimeError(f"Offline replay failed for {case.id}")
        hits.extend(extra)
    selected, _ = select_findings(hits, changed, config.max_comments_per_pr)
    elapsed = (perf_counter_ns() - started) / 1_000_000
    return Observation(case, selected, elapsed, bill(attempts, config))


def summarize(rows: list[Observation]) -> dict:
    defects = [r for r in rows if r.case.defect]
    controls = [r for r in rows if not r.case.defect]
    if not defects or not controls:
        raise ValueError("Both defect cases and clean controls are required")
    missed = [r.case.id for r in defects if not any(r.case.matches(f) for f in r.hits)]
    false_alarms = [r.case.id for r in controls if r.hits]
    extra = sum(not r.case.matches(f) for r in defects for f in r.hits)
    costs = [r.cost for r in rows if r.cost is not None]
    matched = len(defects) - len(missed)
    return dict(
        positives=len(defects),
        negative_controls=len(controls),
        matched=matched,
        recall=matched / len(defects),
        false_positive_rate=len(false_alarms) / len(controls),
        missed=missed,
        false_alarms=false_alarms,
        extra_on_defects=extra,
        p95_ms=sorted(r.ms for r in rows)[math.ceil(len(rows) * 0.95) - 1],
        usd_per_pr=str(sum(costs) / len(rows)) if len(costs) == len(rows) else None,
    )


def evaluate() -> dict:
    cases, replies = load_data()
    config = OfflineSettings(_env_file=None, database_url="sqlite:///:memory:", llm_model="replay")
    groups = sorted({c.category for c in cases})
    report = {
        "source": "offline replay",
        "utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
        "python": platform.python_version(),
        "ruff": version("ruff"),
        "bandit": version("bandit"),
        "samples": len(cases),
        "modes": {},
    }
    for mode in MODES:
        rows = [
            measure(mode, c, c.fixture(i), replies[c.id], config) for i, c in enumerate(cases, 1)
        ]
        report["modes"][mode] = {
            "overall": summarize(rows),
            "categories": {
                group: summarize([r for r in rows if r.case.category == group]) for group in groups
            },
        }
    return report


def render(report: dict) -> str:
    lines = [
        f"实测时间 {report['utc']}（UTC），环境 {report['platform']}，"
        f"Python {report['python']}，ruff {report['ruff']}，bandit {report['bandit']}。",
        "",
        f"每组都评审相同的 {report['samples']} 个 PR。括号内为命中数或误报 PR 数与对应分母。",
        "",
        "| 样本 | 模式 | 召回率 | 误报率 | 正样本额外告警 | P95 / ms | 模型 USD / PR |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    modes = report["modes"]
    for label in ["总体", *modes["static"]["categories"]]:
        for mode, name in MODES.items():
            data = modes[mode]
            s = data["overall"] if label == "总体" else data["categories"][label]
            lines.append(
                f"| {label} | {name} | {s['recall']:.3%} ({s['matched']}/{s['positives']}) "
                f"| {s['false_positive_rate']:.3%} ({len(s['false_alarms'])}/{s['negative_controls']}) "
                f"| {s['extra_on_defects']} | {s['p95_ms']:.3f} | {s['usd_per_pr'] or 'N/A'} |"
            )
    lines += ["", "### 复核清单", ""]
    for mode, name in MODES.items():
        s = modes[mode]["overall"]
        missed = "、".join(s["missed"]) or "无"
        alarms = "、".join(s["false_alarms"])
        note = f"触发误报的对照为 {alarms}。" if alarms else "干净对照均未触发告警。"
        lines.append(f"- {name}漏报 {missed}。{note}")
    static, hybrid = (modes[key]["overall"] for key in ("static", "hybrid"))
    lines += [
        "",
        f"与纯静态比较，混合回放的召回率变化为 "
        f"{(hybrid['recall'] - static['recall']) * 100:+.1f} 个百分点，"
        f"误报率变化为 {(hybrid['false_positive_rate'] - static['false_positive_rate']) * 100:+.1f} "
        "个百分点。这只反映人工回放与静态结果的合并行为。",
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-report", action="store_true")
    args = parser.parse_args()
    logger.disable("app.services.model_review")
    report = evaluate()
    if args.write_report:
        path = ROOT / "docs/eval.md"
        start, end = "<!-- benchmark:start -->", "<!-- benchmark:end -->"
        original = path.read_text(encoding="utf-8")
        if (
            original.count(start) != 1
            or original.count(end) != 1
            or original.index(end) < original.index(start)
        ):
            raise ValueError("Missing or invalid report markers")
        path.write_text(
            original.split(start)[0]
            + start
            + "\n\n"
            + render(report)
            + "\n\n"
            + end
            + original.split(end)[1],
            encoding="utf-8",
            newline="\n",
        )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
