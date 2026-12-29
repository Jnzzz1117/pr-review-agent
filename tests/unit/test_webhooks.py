import asyncio
import hashlib
import hmac
import json

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.models import Base, WebhookDelivery
from app.main import create_app


class Queue:
    def __init__(self):
        self.calls = []
        self.closed = False
        self.offline = False

    async def connect(self, redis):
        return self

    async def enqueue_job(self, name, *args, **kwargs):
        if self.offline:
            raise ConnectionError("private redis endpoint")
        if kwargs["_job_id"] in [call[2]["_job_id"] for call in self.calls]:
            return None
        self.calls.append((name, args, kwargs))
        return object()

    async def aclose(self):
        self.closed = True


@pytest.fixture
def api(settings):
    settings.github_webhook_secret = SecretStr("local-signature-test")
    settings.github_installation_id = 123
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    queue = Queue()
    sessions = sessionmaker(engine)
    app = create_app(settings, sessions=sessions, pool_factory=queue.connect)
    yield app, queue, sessions
    engine.dispose()


def payload(action="opened"):
    return {
        "action": action,
        "number": 3,
        "repository": {"full_name": "org/repo"},
        "pull_request": {"head": {"sha": "a" * 40}},
        "installation": {"id": 123},
    }


def send(
    api,
    *,
    data=None,
    event="pull_request",
    delivery="abc",
    raw=None,
    secret="local-signature-test",
    signature=None,
):
    app, queue, _ = api
    body = raw if raw is not None else json.dumps(payload() if data is None else data).encode()
    headers = {"X-GitHub-Event": event}
    if delivery:
        headers["X-GitHub-Delivery"] = delivery
    if signature is not None:
        headers["X-Hub-Signature-256"] = signature
    elif secret:
        headers["X-Hub-Signature-256"] = (
            "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        )

    async def call():
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://offline.invalid",
                trust_env=False,
            ) as client,
        ):
            if event == "health":
                return await client.get("/api/v1/health")
            return await client.post("/webhooks/github", content=body, headers=headers)

    reply = asyncio.run(call())
    assert queue.closed
    return reply


def test_health(api):
    reply = send(api, event="health")
    assert reply.status_code == 200 and reply.json() == {"status": "ok"}


@pytest.mark.parametrize("action", ["opened", "reopened", "synchronize"])
def test_signed_once_and_durable_deduplication(api, action):
    _, queue, sessions = api
    for _ in range(2):
        assert send(api, data=payload(action)).status_code == 202
    [(name, args, kwargs)] = queue.calls
    assert name == "review_pr" and args == ("abc",) and kwargs["_queue_name"] == "pr-review:queue"
    with sessions() as db:
        job = db.scalars(select(WebhookDelivery)).one()
        assert job.status == "queued" and job.action == action and job.delivery_id == "abc"
        assert job.installation_id == 123 and job.pr_number == 3 and job.received_at


@pytest.mark.parametrize(
    "options",
    [
        {"secret": None},
        {"secret": "wrong"},
        {"signature": "sha256=bad"},
        {"signature": "sha1=" + "0" * 40},
        {"signature": "sha256=" + "0" * 64},
        {
            "raw": b'{"zen": 1}',
            "signature": "sha256="
            + hmac.new(b"local-signature-test", b'{"zen":1}', hashlib.sha256).hexdigest(),
        },
    ],
)
def test_bad_signature_never_queues(api, options):
    reply = send(api, **options)
    assert reply.status_code == 403 and not api[1].calls
    assert "signature-test" not in reply.text and "sha256=" not in reply.text


@pytest.mark.parametrize(
    ("event", "data"), [("ping", {}), ("push", {}), ("pull_request", payload("closed"))]
)
def test_ignored(api, event, data):
    assert send(api, event=event, data=data).status_code == 200 and not api[1].calls


@pytest.mark.parametrize(
    "options",
    [
        {"raw": b"{"},
        {"delivery": None},
        {"data": {}},
        {"data": {"action": "opened"}},
        {"data": {**payload(), "number": True}},
        {"data": {**payload(), "pull_request": {"head": {"sha": "x"}}}},
    ],
)
def test_invalid_signed_delivery(api, options):
    assert send(api, **options).status_code == 400 and not api[1].calls


def test_limits_and_missing_settings(api, settings):
    assert send(api, data={**payload(), "installation": {"id": 321}}).status_code == 403
    settings.webhook_max_body_bytes = 2
    assert send(api).status_code == 413
    settings.github_webhook_secret = SecretStr("")
    assert send(api).status_code == 503 and not api[1].calls


def test_redis_failure_recoverable_with_same_id(api, capsys):
    _, queue, sessions = api
    queue.offline = True
    assert send(api).status_code == 503
    with sessions() as db:
        row = db.scalars(select(WebhookDelivery)).one()
        assert row.status == "enqueue_failed" and row.error == "ConnectionError"
    queue.offline = False
    assert send(api).status_code == 202 and len(queue.calls) == 1
    with sessions() as db:
        row = db.scalars(select(WebhookDelivery)).one()
        assert row.status == "queued" and not row.error
    logs = capsys.readouterr().err
    assert all(
        item in logs
        for item in (
            "request_id",
            "delivery_id",
            "repo_full_name",
            "head_sha",
            "action",
            "pr_number",
            "event",
        )
    )
    assert "private redis endpoint" not in logs and "local-signature-test" not in logs


def test_different_delivery_same_version_coalesces_while_queued(api):
    assert send(api).json()["status"] == "queued"
    assert send(api, delivery="second").json()["status"] == "coalesced"
    assert len(api[1].calls) == 1


def test_compose_demo_refuses_even_signed_webhooks(api, settings):
    settings.compose_demo = True
    assert send(api, event="health").status_code == 200
    assert send(api).status_code == 503
    assert not api[1].calls
