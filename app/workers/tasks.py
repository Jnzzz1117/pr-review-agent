"""Arq entrypoint. Only the delivery ID crosses Redis, never credentials or file contents."""

import asyncio
import sys
from threading import Event

from arq import Retry
from dotenv import dotenv_values
from loguru import logger
from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker

from app.core.config import ROOT, QueueConfig, Settings
from app.core.logging import configure_logging
from app.core.queue import redis_settings
from app.db.models import ReviewRun, WebhookDelivery
from app.db.session import mysql_engine
from app.integrations.github_client import GitHubError, HttpGitHubClient
from app.integrations.llm_client import OpenAICompatibleClient
from app.services.comment_publisher import publish
from app.services.github_fixture import StaleHead, build_fixture, ensure_current
from app.services.review_engine import review


def _mark(sessions, delivery_id: str, status: str, error: str | None = None) -> None:
    with sessions.begin() as db:
        db.execute(
            update(WebhookDelivery)
            .where(
                WebhookDelivery.delivery_id == delivery_id,
                WebhookDelivery.status.not_in(("completed", "stale")),
            )
            .values(status=status, error=error)
        )


def _process(ctx: dict, delivery_id: str, cancelled: Event, trace: dict) -> str:
    sessions = ctx["sessions"]
    settings = ctx["settings"]
    if settings.compose_demo:
        raise RuntimeError("GitHub is disabled in the Compose demo")
    github = ctx["github"]
    with sessions() as db:
        job = db.scalar(select(WebhookDelivery).filter_by(delivery_id=delivery_id))
        if job is None:
            raise LookupError("Unknown delivery")
        if job.status in ("completed", "stale"):
            logger.bind(delivery_id=delivery_id, status=job.status).info("delivery_replay")
            return job.status
        key = dict(
            repo_full_name=job.repo_full_name, pr_number=job.pr_number, head_sha=job.head_sha
        )
        existing = db.scalar(select(ReviewRun).filter_by(**key, status="completed"))

    trace.update(request_id=job.request_id, **key)
    with logger.contextualize(**trace):
        logger.info("job_started")
        if settings.github_installation_id != job.installation_id:
            raise ValueError("Unexpected installation")
        if existing is not None and existing.installation_id != job.installation_id:
            raise ValueError("Cannot publish offline or unrelated review")
        _mark(sessions, delivery_id, "running")
        try:
            if existing is None:
                logger.info("fetch_pr")
                fixture = build_fixture(
                    github, job.repo_full_name, job.pr_number, job.head_sha, settings
                )
                if cancelled.is_set():
                    raise InterruptedError("Job cancelled")
                with sessions() as db:
                    result = review(
                        fixture, settings, db, ctx.get("llm"), installation_id=job.installation_id
                    )
                run_id = result["stats"]["run_id"]
            else:
                run_id = existing.id
                if existing.published_at is None:
                    ensure_current(github, job.repo_full_name, job.pr_number, job.head_sha)
            trace.update(run_id=run_id)
            if cancelled.is_set():
                raise InterruptedError("Job cancelled")
            with logger.contextualize(run_id=run_id):
                if existing is None or existing.published_at is None:
                    logger.info("publish_started")
                    with sessions() as db:
                        publish(db, run_id, github, job.installation_id, settings, cancelled)
                else:
                    logger.info("already_published")
                _mark(sessions, delivery_id, "completed")
                logger.info("job_completed")
                return "completed"
        except StaleHead:
            _mark(sessions, delivery_id, "stale")
            logger.info("stale_head")
            return "stale"


async def review_pr(ctx: dict, delivery_id: str) -> str:
    # Both SQLAlchemy and scanners are synchronous. review() may start its own event loop.
    cancelled = Event()
    trace = {"delivery_id": delivery_id, "request_id": None, "run_id": None}
    task = asyncio.create_task(asyncio.to_thread(_process, ctx, delivery_id, cancelled, trace))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Cancelling an await does not stop a synchronous thread. Drain before closing clients.
        cancelled.set()
        await asyncio.gather(task, return_exceptions=True)
        logger.bind(**trace).warning("job_cancelled")
        await asyncio.to_thread(_mark, ctx["sessions"], delivery_id, "failed", "CancelledError")
        raise
    except Exception as exc:
        error = type(exc).__name__
        if isinstance(exc, GitHubError):
            error += f"({exc.status})"
        settings = ctx["settings"]
        retry = ctx.get("job_try", 1) < settings.worker_max_tries
        logger.bind(**trace, error=error, retry=retry).error("job_failed")
        try:
            await asyncio.to_thread(
                _mark, ctx["sessions"], delivery_id, "retrying" if retry else "failed", error
            )
        except Exception as mark_error:
            logger.bind(delivery_id=delivery_id, error=type(mark_error).__name__).error(
                "status_write_failed"
            )
        if retry:
            raise Retry(defer=settings.worker_retry_seconds) from None
        raise RuntimeError(f"Review failed ({error})") from None


def _authorized_model(settings: Settings) -> bool:
    if not settings.llm_enabled or not settings.llm_configured:
        return False
    local = dotenv_values(ROOT / ".env", interpolate=False)
    return (
        str(local.get("LLM_ENABLED")).lower() in {"true", "1", "on", "yes"}
        and local.get("LLM_BASE_URL") == settings.llm_base_url
        and local.get("LLM_API_KEY") == settings.llm_api_key.get_secret_value()
        and local.get("LLM_MODEL") == settings.llm_model
    )


async def startup(ctx: dict) -> None:
    configure_logging()
    settings = Settings()
    if not settings.compose_demo and not (
        settings.github_app_id
        and settings.github_installation_id
        and settings.github_private_key_path
        and settings.github_webhook_secret.get_secret_value()
    ):
        raise RuntimeError("Missing GitHub App configuration. Check GITHUB_* in the project .env.")
    github = None if settings.compose_demo else HttpGitHubClient(settings)
    engine = mysql_engine(settings)
    ctx.update(
        settings=settings,
        github=github,
        engine=engine,
        sessions=sessionmaker(engine),
        llm=(
            OpenAICompatibleClient(settings)
            if not settings.compose_demo and _authorized_model(settings)
            else None
        ),
    )
    logger.bind(model_enabled=ctx["llm"] is not None).info("worker_started")


async def shutdown(ctx: dict) -> None:
    if ctx.get("github") is not None:
        ctx["github"].close()
    if "engine" in ctx:
        ctx["engine"].dispose()


class WorkerSettings:
    _queue = QueueConfig()
    redis_settings = redis_settings(_queue)
    queue_name = _queue.arq_queue_name
    functions = [review_pr]
    on_startup = startup
    on_shutdown = shutdown
    max_tries = _queue.worker_max_tries
    job_timeout = _queue.worker_timeout_seconds
    handle_signals = sys.platform != "win32"
    log_results = False
    keep_result = 0
