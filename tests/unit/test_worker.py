import asyncio
import json
import threading

import pytest
from arq import Retry
from pydantic import SecretStr
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.models import Base, FindingRow, LLMCallLog, ReviewRun, WebhookDelivery
from app.integrations.llm_client import ModelReply
from app.services.review_engine import review
from app.workers import tasks


class RecordingGitHub:
    def __init__(self, fixture):
        self.fixture = fixture
        self.sha = fixture.head_sha
        self.inline = []
        self.summary = []
        self.lose_reply = None
        self.requests = 0
        self.change_at = None

    def get_pr(self, repo, number):
        self.requests += 1
        if self.change_at == self.requests:
            self.sha = "f" * 40
        return {"head": {"sha": self.sha, "repo": {"full_name": repo}}, "title": self.fixture.title}

    def list_files(self, repo, number):
        return [f.model_dump(exclude={"content"}) for f in self.fixture.files]

    def get_content(self, repo, path, sha):
        assert sha == self.fixture.head_sha
        return next(f.content for f in self.fixture.files if f.filename == path)

    def list_review_comments(self, repo, number):
        return self.inline

    def list_issue_comments(self, repo, number):
        return self.summary

    def _post(self, target, **params):
        comment_id = 5_000_000_000 + len(target)
        target.append({"id": comment_id, **params})
        if self.lose_reply is target:
            self.lose_reply = None
            raise TimeoutError("sensitive remote response")
        return comment_id

    def create_review_comment(self, repo, number, **params):
        return self._post(self.inline, **params)

    def create_issue_comment(self, repo, number, *, body):
        return self._post(self.summary, body=body)


class FakeLLM:
    def __init__(self, response):
        self.response = response
        self.calls = 0

    async def complete(self, prompt, *, model, budget):
        self.calls += 1
        if isinstance(self.response, Exception):
            raise self.response
        return ModelReply(self.response, prompt_tokens=35, completion_tokens=12)


def enqueue(ctx, delivery_id):
    f = ctx["github"].fixture
    with ctx["sessions"].begin() as db:
        db.add(
            WebhookDelivery(
                delivery_id=delivery_id,
                request_id="req-" + delivery_id,
                action="opened",
                event="pull_request",
                repo_full_name=f.repo_full_name,
                pr_number=f.pr_number,
                head_sha=f.head_sha,
                installation_id=86,
                status="queued",
            )
        )


@pytest.fixture
def ctx(settings, defective):
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    settings.github_installation_id = 86
    context = {
        "settings": settings,
        "sessions": sessionmaker(engine),
        "github": RecordingGitHub(defective),
    }
    enqueue(context, "first")
    yield context
    engine.dispose()


def enable_fake(ctx, reply):
    settings = ctx["settings"]
    settings.llm_model = "test-model"
    settings.llm_base_url = "https://offline.invalid"
    settings.llm_api_key = SecretStr("unit-only-key")
    ctx["llm"] = FakeLLM(reply)


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def test_static_worker_inside_running_loop_and_published_replay(ctx, monkeypatch):
    caller = threading.get_ident()
    original = tasks.review

    def checked(*args, **kwargs):
        assert threading.get_ident() != caller
        return original(*args, **kwargs)

    monkeypatch.setattr(tasks, "review", checked)

    async def jobs():
        assert await tasks.review_pr(ctx, "first") == "completed"
        assert await tasks.review_pr(ctx, "first") == "completed"
        enqueue(ctx, "second")
        assert await tasks.review_pr(ctx, "second") == "completed"

    asyncio.run(jobs())
    github = ctx["github"]
    assert len(github.inline) == 2 and len(github.summary) == 1
    assert [c["line"] for c in github.inline] == [5, 1]
    for comment in github.inline:
        assert comment["side"] == "RIGHT" and comment["commit_id"] == github.sha
        assert comment["path"] == "src/parser.py"
        assert all(
            s in comment["body"] for s in ("问题", "建议", "置信度", "<!-- pr-review-agent:")
        )
    summary = github.summary[0]["body"]
    assert all(
        s in summary
        for s in ("degraded=true", "major 1", "minor 1", "blocker 0", "ms", "truncated_count=0")
    )
    with ctx["sessions"]() as db:
        result = review(github.fixture, ctx["settings"], db)
        run = db.scalars(select(ReviewRun)).one()
        assert run.status == "completed" and run.published_at and run.installation_id == 86
        assert result["stats"]["run_id"] == run.id
        assert run.summary_comment_id == github.summary[0]["id"]
        assert count(db, FindingRow) == 2 and count(db, LLMCallLog) == 0
        assert set(db.scalars(select(FindingRow.github_comment_id))) == {
            c["id"] for c in github.inline
        }
        assert list(db.scalars(select(WebhookDelivery.status))) == ["completed", "completed"]


def test_empty_run_still_summarized(ctx, clean):
    github = ctx["github"]
    github.fixture.files = clean.files
    asyncio.run(tasks.review_pr(ctx, "first"))
    assert not github.inline and len(github.summary) == 1
    assert "保留 0" in github.summary[0]["body"]


def test_model_merge_cap_summary_and_untrusted_text(ctx):
    hit = dict(
        file_path="src/parser.py",
        line=4,
        severity="blocker",
        category="bug",
        title="bad @user <script>",
        body="unit-only-key",
        suggestion="validate input",
        confidence=0.9,
    )
    enable_fake(ctx, json.dumps([hit, {**hit, "line": 27, "title": "summary-only"}]))
    ctx["settings"].max_comments_per_pr = 1
    asyncio.run(tasks.review_pr(ctx, "first"))
    github = ctx["github"]
    [comment] = github.inline
    assert comment["line"] == 4 and "blocker" in comment["body"]
    [summary] = github.summary
    assert "truncated_count=2" in summary["body"] and "degraded=false" in summary["body"]
    assert "summary-only" in summary["body"] and "summary-only" not in comment["body"]
    for text in (comment["body"], summary["body"]):
        assert all(x not in text for x in ("unit-only-key", "@user", "<script>"))
    with ctx["sessions"]() as db:
        log = db.scalars(select(LLMCallLog)).one()
        assert log.ok and log.prompt_tokens == 35 and log.completion_tokens == 12


@pytest.mark.parametrize("response", [TimeoutError(), "invalid-json", '[{"severity":"urgent"}]'])
def test_bad_model_still_publishes_static(ctx, response):
    enable_fake(ctx, response)
    asyncio.run(tasks.review_pr(ctx, "first"))
    github = ctx["github"]
    assert len(github.inline) == 2 and "degraded=true" in github.summary[0]["body"]
    assert ctx["llm"].calls == 2
    with ctx["sessions"]() as db:
        assert list(db.scalars(select(LLMCallLog.ok))) == [False, False]


@pytest.mark.parametrize("target", ["inline", "summary"])
def test_post_succeeded_but_response_was_lost(ctx, target):
    github = ctx["github"]
    github.lose_reply = getattr(github, target)
    with pytest.raises(Retry):
        asyncio.run(tasks.review_pr(ctx, "first"))
    with ctx["sessions"]() as db:
        run = db.scalars(select(ReviewRun)).one()
        assert run.status == "completed" and run.published_at is None
        job = db.scalars(select(WebhookDelivery)).one()
        assert job.status == "retrying" and job.error == "TimeoutError"
        if target == "summary":
            assert all(db.scalars(select(FindingRow.github_comment_id)))
    ctx["job_try"] = 2
    assert asyncio.run(tasks.review_pr(ctx, "first")) == "completed"
    assert len(github.inline) == 2 and len(github.summary) == 1
    with ctx["sessions"]() as db:
        assert count(db, FindingRow) == 2
        assert db.scalars(select(ReviewRun)).one().published_at is not None
        assert all(db.scalars(select(FindingRow.github_comment_id)))


@pytest.mark.parametrize("change_at", [1, 2, 3])
def test_stale_at_fetch_or_before_publication(ctx, change_at):
    github = ctx["github"]
    github.change_at = change_at
    assert asyncio.run(tasks.review_pr(ctx, "first")) == "stale"
    assert not github.inline and not github.summary
    with ctx["sessions"]() as db:
        assert db.scalars(select(WebhookDelivery.status)).one() == "stale"
        if change_at == 1:
            assert not count(db, ReviewRun)


def test_installation_mismatch_never_fetches(ctx):
    ctx["settings"].github_installation_id = 87
    ctx["job_try"] = ctx["settings"].worker_max_tries
    with pytest.raises(RuntimeError, match="ValueError"):
        asyncio.run(tasks.review_pr(ctx, "first"))
    assert ctx["github"].requests == 0
    with ctx["sessions"]() as db:
        assert db.scalars(select(WebhookDelivery.status)).one() == "failed"


def test_worker_refuses_missing_credentials(monkeypatch, settings):
    monkeypatch.setattr(tasks, "Settings", lambda: settings)
    with pytest.raises(RuntimeError, match="GitHub App"):
        asyncio.run(tasks.startup({}))


def test_inherited_environment_cannot_enable_paid_requests(ctx, monkeypatch):
    enable_fake(ctx, "[]")
    settings = ctx["settings"]
    monkeypatch.setattr(tasks, "dotenv_values", lambda *a, **k: {})
    settings.llm_enabled = True
    assert not tasks._authorized_model(settings)


def test_offline_snapshot_never_posted(ctx):
    with ctx["sessions"]() as db:
        review(ctx["github"].fixture, ctx["settings"], db)
    with pytest.raises(Retry):
        asyncio.run(tasks.review_pr(ctx, "first"))
    assert not ctx["github"].inline and not ctx["github"].summary


def test_cancellation_stops_before_first_post(ctx, monkeypatch):
    github = ctx["github"]
    started = threading.Event()
    release = threading.Event()

    def pause(*args):
        started.set()
        assert release.wait(5)
        return []

    monkeypatch.setattr(github, "list_review_comments", pause)

    async def cancel():
        task = asyncio.create_task(tasks.review_pr(ctx, "first"))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    assert not github.inline and not github.summary
    with ctx["sessions"]() as db:
        assert db.scalars(select(WebhookDelivery.status)).one() == "failed"
        assert db.scalars(select(ReviewRun)).one().published_at is None


def test_publish_error_keeps_status_without_exposing_http_details(ctx, monkeypatch):
    from app.integrations.github_client import GitHubError

    def deny(*args, **kwargs):
        raise GitHubError(403)

    monkeypatch.setattr(ctx["github"], "create_issue_comment", deny)
    with pytest.raises(Retry):
        asyncio.run(tasks.review_pr(ctx, "first"))
    with ctx["sessions"]() as db:
        assert db.scalars(select(WebhookDelivery.error)).one() == "GitHubError(403)"
        assert not db.scalars(select(ReviewRun.published_at)).one()
        assert all(db.scalars(select(FindingRow.github_comment_id)))


@pytest.mark.parametrize(
    ("limit", "expected_lines", "truncated"),
    [(0, [], 3), (1, [5], 2), (2, [5, 4], 1), (5, [5, 4, 4], 0)],
)
def test_publish_deduplicates_before_cap_and_excludes_context(
    ctx, limit, expected_lines, truncated
):
    github = ctx["github"]
    file = github.fixture.files[0]
    file.status = "modified"
    file.patch = (
        "@@ -1,5 +1,5 @@\n import os\n \n \n-def parse(raw):\n-    return raw\n"
        "+def parse_value(raw):\n+    return eval(raw)\n"
    )

    def hit(line, category, severity, title):
        return dict(
            file_path=file.filename,
            line=line,
            category=category,
            severity=severity,
            title=title,
            body="check",
            suggestion="revise",
            confidence=0.9,
        )

    replies = [
        hit(4, "style", "minor", "style note"),
        hit(4, "bug", "major", "guard"),
        hit(4, "bug", "minor", "duplicate"),
        hit(5, "security", "minor", "weaker"),
        hit(5, "security", "blocker", "critical"),
        hit(1, "maintainability", "major", "context only"),
    ]
    enable_fake(ctx, json.dumps(replies))
    ctx["settings"].max_comments_per_pr = limit
    assert asyncio.run(tasks.review_pr(ctx, "first")) == "completed"
    assert [comment["line"] for comment in github.inline] == expected_lines
    assert all(c["side"] == "RIGHT" and c["path"] == file.filename for c in github.inline)
    for comment, expected in zip(
        github.inline, ["critical", "guard", "style note"][:limit], strict=True
    ):
        assert expected in comment["body"]
    [summary] = github.summary
    assert "context only" in summary["body"] and f"truncated_count={truncated}" in summary["body"]
    with ctx["sessions"]() as db:
        run = db.scalars(select(ReviewRun)).one()
        rows = db.scalars(select(FindingRow).order_by(FindingRow.id)).all()
        assert run.truncated_count == truncated
        assert len(rows) == len(expected_lines) + 1
        assert [row.title for row in rows if not row.in_diff] == ["context only"]
        assert all(bool(row.github_comment_id) == row.in_diff for row in rows)
        assert [row.severity for row in rows if row.in_diff] == ["blocker", "major", "minor"][
            :limit
        ]
