from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utc_now() -> datetime:
    # MySQL DATETIME has no timezone. Persist a UTC wall time consistently on both DBs.
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Created:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class ReviewRun(Created, Base):
    __tablename__ = "review_run"
    __table_args__ = (
        UniqueConstraint("repo_full_name", "pr_number", "head_sha", name="uq_review_head"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_full_name: Mapped[str] = mapped_column(String(256))
    pr_number: Mapped[int]
    head_sha: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="running")
    degraded: Mapped[bool] = mapped_column(default=False)
    model: Mapped[str | None] = mapped_column(String(128))
    duration_ms: Mapped[int] = mapped_column(default=0)
    truncated_count: Mapped[int] = mapped_column(default=0)
    installation_id: Mapped[int | None] = mapped_column(BigInteger)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    summary_comment_id: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(default=utc_now, onupdate=utc_now)


class FindingRow(Created, Base):
    __tablename__ = "finding"
    __table_args__ = (
        UniqueConstraint("review_run_id", "file_path", "line", "category", name="uq_run_finding"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    review_run_id: Mapped[int] = mapped_column(ForeignKey("review_run.id"))
    file_path: Mapped[str] = mapped_column(
        String(512).with_variant(String(512, collation="utf8mb4_bin"), "mysql")
    )
    line: Mapped[int]
    severity: Mapped[str] = mapped_column(String(12))
    category: Mapped[str] = mapped_column(String(24))
    title: Mapped[str] = mapped_column(String(256))
    body: Mapped[str] = mapped_column(Text)
    suggestion: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float]
    source: Mapped[str] = mapped_column(String(8))
    in_diff: Mapped[bool]
    github_comment_id: Mapped[int | None] = mapped_column(BigInteger)


class Feedback(Created, Base):
    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(primary_key=True)
    review_run_id: Mapped[int] = mapped_column(ForeignKey("review_run.id"))
    finding_id: Mapped[int | None] = mapped_column(ForeignKey("finding.id"))
    rating: Mapped[int]
    comment: Mapped[str | None] = mapped_column(Text)


class LLMCallLog(Created, Base):
    __tablename__ = "llm_call_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    review_run_id: Mapped[int] = mapped_column(ForeignKey("review_run.id"))
    model: Mapped[str] = mapped_column(String(128))
    prompt_tokens: Mapped[int | None]
    completion_tokens: Mapped[int | None]
    latency_ms: Mapped[int]
    ok: Mapped[bool]
    error: Mapped[str | None] = mapped_column(String(128))
    estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(16, 8))


class WebhookDelivery(Base):
    __tablename__ = "webhook_delivery"
    __table_args__ = (UniqueConstraint("delivery_id", name="uq_webhook_delivery_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    delivery_id: Mapped[str] = mapped_column(String(128))
    request_id: Mapped[str] = mapped_column(String(64))
    event: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(32))
    repo_full_name: Mapped[str] = mapped_column(String(256))
    pr_number: Mapped[int]
    head_sha: Mapped[str] = mapped_column(String(64))
    installation_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(32), default="received")
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    error: Mapped[str | None] = mapped_column(String(128))
