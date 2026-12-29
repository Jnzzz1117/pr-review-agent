import asyncio
from time import perf_counter

from loguru import logger
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import FindingRow, ReviewRun
from app.integrations.llm_client import LLMClient
from app.schemas.review import Finding, Fixture
from app.services.context_builder import build_prompt
from app.services.dedupe import ORDER, select_findings
from app.services.diff_parser import parse_diff
from app.services.model_review import review_with_model
from app.services.static_scanner import scan


def _result(db: Session, run: ReviewRun) -> dict:
    rows = db.scalars(
        select(FindingRow).where(FindingRow.review_run_id == run.id).order_by(FindingRow.id)
    )
    findings = [Finding.model_validate(row, from_attributes=True) for row in rows]
    return {
        "findings": [hit.model_dump() for hit in findings],
        "degraded": run.degraded,
        "stats": {
            "run_id": run.id,
            "repo_full_name": run.repo_full_name,
            "pr_number": run.pr_number,
            "head_sha": run.head_sha,
            "finding_count": len(findings),
            "by_severity": {
                level: sum(hit.severity == level for hit in findings) for level in ORDER
            },
            "static_count": sum(hit.source == "static" for hit in findings),
            "llm_count": sum(hit.source == "llm" for hit in findings),
            "truncated_count": run.truncated_count,
            "duration_ms": run.duration_ms,
            "llm_called": run.model is not None,
        },
    }


def _evaluate(
    db: Session, run: ReviewRun, fixture: Fixture, settings: Settings, client: LLMClient | None
) -> None:
    changed = parse_diff(fixture)
    static = scan(fixture, settings.scan_timeout_seconds)
    logger.bind(run_id=run.id, count=len(static)).info("static_scan")
    prompt = build_prompt(fixture, static)
    model_hits, attempts = [], []
    if client is not None and settings.llm_configured and settings.llm_max_cost_per_pr > 0:
        model_hits, attempts = asyncio.run(review_with_model(prompt, client, settings, run.id))
    if attempts:
        db.add_all(attempts)
        run.model = settings.llm_model
    run.degraded = not attempts or not attempts[-1].ok
    if run.degraded:
        logger.bind(run_id=run.id, attempts=len(attempts)).warning("static_only")
    kept, run.truncated_count = select_findings(
        static + model_hits, changed, settings.max_comments_per_pr
    )
    db.add_all([FindingRow(review_run_id=run.id, **item.model_dump()) for item in kept])
    run.status = "completed"


def review(
    fixture: Fixture,
    settings: Settings,
    db: Session,
    client: LLMClient | None = None,
    *,
    installation_id: int | None = None,
) -> dict:
    """Use one transaction per head, publishing only complete snapshots to readers."""
    started = perf_counter()
    key = {
        "repo_full_name": fixture.repo_full_name,
        "pr_number": fixture.pr_number,
        "head_sha": fixture.head_sha,
    }
    lookup = select(ReviewRun).filter_by(**key, status="completed")
    try:
        with db.begin():
            existing = db.scalar(lookup)
            if existing is not None:
                logger.bind(run_id=existing.id).info("replay")
                return _result(db, existing)
            run = ReviewRun(**key, installation_id=installation_id)
            db.add(run)
            db.flush()  # Claim the unique head before starting any scan or model call.
            _evaluate(db, run, fixture, settings, client)
            db.flush()
            run.duration_ms = int((perf_counter() - started) * 1000)
            return _result(db, run)
    except IntegrityError:
        # A concurrent first run may have won the unique key while we waited.
        with db.begin():
            winner = db.scalar(lookup)
            if winner is None:
                raise
            return _result(db, winner)
