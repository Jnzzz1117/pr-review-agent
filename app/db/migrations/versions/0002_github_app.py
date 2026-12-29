"""Persist GitHub deliveries separately from review and publication state."""

import sqlalchemy as sa
from alembic import op

revision = "0002_github_app"
down_revision = "0001_local_review"


def upgrade() -> None:
    op.create_table(
        "webhook_delivery",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("delivery_id", sa.String(128), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("event", sa.String(64), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("repo_full_name", sa.String(256), nullable=False),
        sa.Column("pr_number", sa.Integer, nullable=False),
        sa.Column("head_sha", sa.String(64), nullable=False),
        sa.Column("installation_id", sa.BigInteger, nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("received_at", sa.DateTime, nullable=False),
        sa.Column("error", sa.String(128)),
        sa.UniqueConstraint("delivery_id", name="uq_webhook_delivery_id"),
    )
    op.add_column("review_run", sa.Column("installation_id", sa.BigInteger))
    op.add_column("review_run", sa.Column("published_at", sa.DateTime))
    op.add_column("review_run", sa.Column("summary_comment_id", sa.BigInteger))
    op.add_column("finding", sa.Column("github_comment_id", sa.BigInteger))


def downgrade() -> None:
    op.drop_column("finding", "github_comment_id")
    for column in ("summary_comment_id", "published_at", "installation_id"):
        op.drop_column("review_run", column)
    op.drop_table("webhook_delivery")
