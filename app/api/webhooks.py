import asyncio
import hashlib
import json
import re
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core.security import valid_signature
from app.schemas.webhook import PullRequestEvent
from app.services.deliveries import claim, handed_off

router = APIRouter()


async def _body(request: Request, limit: int) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit:
            raise HTTPException(413, "Request too large")
        data.extend(chunk)
    return bytes(data)


@router.post("/webhooks/github")
async def webhook(request: Request):
    state = request.app.state
    settings = state.settings
    if settings.compose_demo:
        raise HTTPException(503, "GitHub is disabled in the Compose demo")
    secret = settings.github_webhook_secret.get_secret_value()
    if not secret:
        raise HTTPException(503, "Webhook secret is not configured")
    body = await _body(request, settings.webhook_max_body_bytes)
    if not valid_signature(secret, body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(403, "Invalid signature")
    delivery = request.headers.get("X-GitHub-Delivery", "")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", delivery):
        raise HTTPException(400, "Missing or invalid delivery id")
    event = request.headers.get("X-GitHub-Event", "")
    rid = uuid4().hex
    log = logger.bind(request_id=rid, delivery_id=delivery, event=event[:64])
    if event != "pull_request":
        log.info("event_ignored")
        return {"status": "ignored"}
    try:
        data = json.loads(body)
        if not isinstance(data, dict) or not isinstance(data.get("action"), str):
            raise ValueError("Invalid event")
        if data["action"] not in {"opened", "reopened", "synchronize"}:
            log.info("action_ignored")
            return {"status": "ignored"}
        payload = PullRequestEvent.model_validate(data)
    except (ValueError, ValidationError, RecursionError):
        raise HTTPException(400, "Invalid pull request payload") from None
    if not settings.github_installation_id:
        raise HTTPException(503, "GitHub installation not configured")
    if payload.installation_id != settings.github_installation_id:
        raise HTTPException(403, "Unexpected installation")
    log = log.bind(**payload.model_dump())
    log.info("webhook_received")
    try:
        claimed = await asyncio.to_thread(
            claim, state.sessions, delivery, rid, payload, 2 * settings.redis_timeout_seconds
        )
        if not claimed:
            log.info("duplicate_delivery")
            return JSONResponse({"status": "duplicate"}, status_code=202)
        key = f"{payload.repo_full_name.lower()}:{payload.pr_number}:{payload.head_sha}"
        job_id = "pr-review:" + hashlib.sha256(key.encode()).hexdigest()
        try:
            async with asyncio.timeout(settings.redis_timeout_seconds):
                pool = await state.get_pool()
                job = await pool.enqueue_job(
                    "review_pr", delivery, _job_id=job_id, _queue_name=settings.arq_queue_name
                )
        except Exception as exc:
            log.bind(error=type(exc).__name__).error("enqueue_failed")
            await asyncio.to_thread(
                handed_off, state.sessions, delivery, rid, "enqueue_failed", type(exc).__name__
            )
            raise HTTPException(503, "Queue unavailable") from None
        status = "queued" if job is not None else "coalesced"
        await asyncio.to_thread(handed_off, state.sessions, delivery, rid, status, None)
        log.bind(status=status).info("webhook_accepted")
        return JSONResponse({"status": status}, status_code=202)
    except SQLAlchemyError as exc:
        log.bind(error=type(exc).__name__).error("delivery_storage_failed")
        raise HTTPException(503, "Delivery storage unavailable") from None
