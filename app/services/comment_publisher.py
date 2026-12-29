"""Publish under the run's row lock; recover remote writes even after a lost response."""

import re
from collections import Counter
from threading import Event

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import FindingRow, ReviewRun, utc_now
from app.integrations.github_client import GitHubClient
from app.services.github_fixture import ensure_current

# Format external strings as code. No clickable Markdown, user mentions or forged markers.
_SENSITIVE = re.compile(
    r"(?i)-----BEGIN [^-]*PRIVATE KEY|(?:github_pat_|gh[pousr]_|sk-)[\w-]{8,}"
    r"|(?:password|api[_-]?key|authorization|secret|token)\s*[:=]"
    r"|<[/]?UNTRUSTED_|你只评审 Python 变更|\bbearer\s+\S+"
    r"|\beyJ[\w-]+\.[\w-]+\.[\w-]+|(?:mysql\+pymysql|redis|rediss)://"
)


def _text(value: str, settings: Settings, limit: int = 600) -> str:
    if _SENSITIVE.search(value) or any(
        secret.get_secret_value() and secret.get_secret_value() in value
        for secret in (settings.llm_api_key, settings.github_webhook_secret, settings.database_url)
    ):
        return "[已隐藏敏感内容]"
    clean = " ".join(value.split()).translate(str.maketrans("`@<>", "ˋ＠＜＞"))
    return clean[:limit] + ("…" if len(clean) > limit else "")


def _inline(hit: FindingRow, settings: Settings) -> str:
    return (
        f"**{hit.severity} · {hit.category}**　`{_text(hit.title, settings)}`\n\n"
        f"问题　`{_text(hit.body, settings)}`\n\n"
        f"建议　`{_text(hit.suggestion, settings)}`\n\n"
        f"置信度 {hit.confidence:.0%}"
    )


def _summary(run: ReviewRun, hits: list[FindingRow], settings: Settings) -> str:
    counts = Counter(hit.severity for hit in hits)
    other = [hit for hit in hits if not hit.in_diff]
    parts = [
        "## PR 医生 · 评审汇总",
        f"保留 {len(hits)} 条发现，blocker {counts['blocker']} · major {counts['major']} · minor {counts['minor']}",
        f"degraded={str(run.degraded).lower()} · 耗时 {run.duration_ms} ms · "
        f"行内上限截断 {run.truncated_count} 条（truncated_count={run.truncated_count}）",
    ]
    if run.degraded:
        parts.append("本次仅使用静态检查结果。")
    if other:
        parts.append("### 无法在变更行定位的发现")
        for hit in other:
            parts.append(
                f"- {hit.severity} · {hit.category}　`{_text(hit.file_path, settings, 160)}:{hit.line}` "
                f"`{_text(hit.title, settings, 120)}` — `{_text(hit.body, settings, 180)}`"
            )
    return "\n\n".join(parts)


def _remote_ids(comments: list[dict]) -> dict[str, int]:
    # The GitHub client only exposes comments by this installation's App.
    return {
        comment["body"].rstrip().splitlines()[-1]: comment["id"]
        for comment in comments
        if (comment.get("body") or "").strip()
    }


def publish(
    db: Session,
    run_id: int,
    github: GitHubClient,
    installation_id: int,
    settings: Settings,
    cancelled: Event,
) -> None:
    """Serialize workers with FOR UPDATE and commit any confirmed IDs even on partial failure."""
    run = db.get(ReviewRun, run_id, with_for_update=True, populate_existing=True)
    if run is None or run.status != "completed":
        raise ValueError("No completed review")
    if run.installation_id != installation_id:
        raise ValueError("Installation mismatch")
    if run.published_at is not None:
        db.commit()
        return
    repo, number, head = run.repo_full_name, run.pr_number, run.head_sha
    hits = list(
        db.scalars(select(FindingRow).filter_by(review_run_id=run.id).order_by(FindingRow.id))
    )
    try:
        inline_ids = _remote_ids(github.list_review_comments(repo, number))
        summary_ids = _remote_ids(github.list_issue_comments(repo, number))
        for hit in hits:
            if not hit.in_diff or hit.github_comment_id is not None:
                continue
            marker = f"<!-- pr-review-agent:run:{run.id}:finding:{hit.id}:head:{head} -->"
            comment_id = inline_ids.get(marker)
            if comment_id is None:
                ensure_current(github, repo, number, head)
                if cancelled.is_set():
                    raise InterruptedError("Job cancelled")
                comment_id = github.create_review_comment(
                    repo,
                    number,
                    body=_inline(hit, settings) + "\n\n" + marker,
                    commit_id=head,
                    path=hit.file_path,
                    line=hit.line,
                    side="RIGHT",
                )
            hit.github_comment_id = comment_id
            logger.bind(finding_id=hit.id, comment_id=comment_id).info("inline_confirmed")
        marker = f"<!-- pr-review-agent:run:{run.id}:summary -->"
        run.summary_comment_id = run.summary_comment_id or summary_ids.get(marker)
        if run.summary_comment_id is None:
            ensure_current(github, repo, number, head)
            if cancelled.is_set():
                raise InterruptedError("Job cancelled")
            run.summary_comment_id = github.create_issue_comment(
                repo, number, body=_summary(run, hits, settings) + "\n\n" + marker
            )
        run.published_at = utc_now()
        logger.bind(comment_id=run.summary_comment_id).info("summary_confirmed")
    finally:
        # On an ambiguous POST failure, the missing ID is reconciled by marker on retry.
        db.commit()
