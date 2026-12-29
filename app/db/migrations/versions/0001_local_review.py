"""Persist local review runs, findings, feedback and model attempts."""

import sqlalchemy as sa
from alembic import op

revision = "0001_local_review"
down_revision = None


def _id():
    return sa.Column("id", sa.Integer, primary_key=True)


def _run_id():
    return sa.Column("review_run_id", sa.Integer, sa.ForeignKey("review_run.id"), nullable=False)


def _created():
    return sa.Column("created_at", sa.DateTime, nullable=False)


def upgrade() -> None:
    op.create_table(
        "review_run",
        _id(),
        sa.Column("repo_full_name", sa.String(256), nullable=False),
        sa.Column("pr_number", sa.Integer, nullable=False),
        sa.Column("head_sha", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("degraded", sa.Boolean, nullable=False),
        sa.Column("model", sa.String(128)),
        sa.Column("duration_ms", sa.Integer, nullable=False),
        sa.Column("truncated_count", sa.Integer, nullable=False),
        _created(),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("repo_full_name", "pr_number", "head_sha", name="uq_review_head"),
    )
    op.create_table(
        "finding",
        _id(),
        _run_id(),
        sa.Column("file_path", sa.String(512, collation="utf8mb4_bin"), nullable=False),
        sa.Column("line", sa.Integer, nullable=False),
        sa.Column("severity", sa.String(12), nullable=False),
        sa.Column("category", sa.String(24), nullable=False),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("suggestion", sa.Text, nullable=False),
        sa.Column("confidence", sa.Float, nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("in_diff", sa.Boolean, nullable=False),
        _created(),
        sa.UniqueConstraint(
            "review_run_id", "file_path", "line", "category", name="uq_run_finding"
        ),
    )
    op.create_table(
        "feedback",
        _id(),
        _run_id(),
        sa.Column("finding_id", sa.Integer, sa.ForeignKey("finding.id")),
        sa.Column("rating", sa.Integer, nullable=False),
        sa.Column("comment", sa.Text),
        _created(),
    )
    op.create_table(
        "llm_call_log",
        _id(),
        _run_id(),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("prompt_tokens", sa.Integer),
        sa.Column("completion_tokens", sa.Integer),
        sa.Column("latency_ms", sa.Integer, nullable=False),
        sa.Column("ok", sa.Boolean, nullable=False),
        sa.Column("error", sa.String(128)),
        sa.Column("estimated_cost", sa.Numeric(16, 8)),
        _created(),
    )


def downgrade() -> None:
    for table in ("llm_call_log", "feedback", "finding", "review_run"):
        op.drop_table(table)
