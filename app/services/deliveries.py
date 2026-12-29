from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db.models import WebhookDelivery, utc_now
from app.schemas.webhook import PullRequestEvent


def claim(
    sessions: sessionmaker,
    delivery_id: str,
    request_id: str,
    payload: PullRequestEvent,
    lease_seconds: float,
) -> bool:
    """Claim by unique ID. A failed Redis handoff may be retried by the same delivery."""
    values = payload.model_dump()
    try:
        with sessions.begin() as db:
            db.add(
                WebhookDelivery(
                    delivery_id=delivery_id,
                    request_id=request_id,
                    event="pull_request",
                    status="received",
                    **values,
                )
            )
        return True
    except IntegrityError:
        with sessions.begin() as db:
            row = db.scalar(
                select(WebhookDelivery).filter_by(delivery_id=delivery_id).with_for_update()
            )
            if row is None:
                raise
            if any(getattr(row, k) != v for k, v in values.items()):
                return False
            expired = row.status == "received" and row.received_at < utc_now() - timedelta(
                seconds=lease_seconds
            )
            if row.status != "enqueue_failed" and not expired:
                return False
            row.status = "received"
            row.request_id = request_id
            row.received_at = utc_now()
            row.error = None
            return True


def handed_off(
    sessions: sessionmaker, delivery_id: str, request_id: str, status: str, error: str | None
) -> None:
    with sessions.begin() as db:
        # A fast worker may already have advanced the delivery past 'received'.
        db.execute(
            update(WebhookDelivery)
            .filter_by(delivery_id=delivery_id, request_id=request_id, status="received")
            .values(status=status, error=error)
        )
