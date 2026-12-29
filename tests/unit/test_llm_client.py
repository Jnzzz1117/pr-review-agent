import json
from decimal import Decimal

import httpx
import pytest
from loguru import logger
from pydantic import SecretStr
from sqlalchemy import select

from app.db.models import LLMCallLog
from app.integrations.llm_client import OpenAICompatibleClient
from app.services.review_engine import review


@pytest.fixture
def model(settings):
    settings.llm_enabled = True
    settings.llm_api_key = SecretStr("test-credential")
    settings.llm_model = "mock-service"
    settings.llm_base_url = "https://service.invalid/v1/"
    settings.llm_input_cost_per_1m_tokens = Decimal("1.50")
    settings.llm_output_cost_per_1m_tokens = Decimal("3.00")
    return settings


def response(content):
    return httpx.Response(
        200,
        json={
            "usage": {"prompt_tokens": 80, "completion_tokens": 20},
            "choices": [{"message": {"content": content}}],
        },
    )


def test_usage_log_and_retry_are_sanitized(model, session, clean):
    requests = []

    def handle(request):
        requests.append(request)
        return response("secret bad response" if len(requests) == 1 else "[]")

    client = OpenAICompatibleClient(model, transport=httpx.MockTransport(handle))
    records = []
    sink = logger.add(lambda msg: records.append(msg.record))
    try:
        result = review(clean, model, session, client)
    finally:
        logger.remove(sink)
    assert not result["degraded"] and result["stats"]["llm_called"]
    assert len(requests) == 2
    req = requests[0]
    assert req.url == "https://service.invalid/v1/chat/completions"
    assert req.headers["Authorization"] == "Bearer test-credential"
    assert [x["role"] for x in json.loads(req.content)["messages"]] == ["system", "user"]
    rows = session.scalars(select(LLMCallLog).order_by(LLMCallLog.id)).all()
    assert [r.ok for r in rows] == [False, True]
    assert rows[0].error == "ValidationError"
    events = [r["extra"] for r in records if r["message"] == "llm_attempt"]
    assert len(events) == 2
    for row, event in zip(rows, events, strict=True):
        assert event["prompt_tokens"] == row.prompt_tokens == 80
        assert event["completion_tokens"] == row.completion_tokens == 20
        assert event["estimated_cost"] == row.estimated_cost == Decimal("0.00018")
        assert event["model"] == row.model == "mock-service"
        assert event["run_id"] == row.review_run_id
        assert event["latency_ms"] == row.latency_ms >= 0
        assert event["ok"] == row.ok and event["error"] == row.error
    assert all(
        s not in str(records)
        for s in ("test-credential", "secret bad response", "UNTRUSTED_DIFF", clean.title)
    )


@pytest.mark.parametrize("price", [None, Decimal(0)])
def test_no_price_no_estimate(model, session, clean, price):
    model.llm_input_cost_per_1m_tokens = price
    transport = httpx.MockTransport(lambda req: response("[]"))
    review(clean, model, session, OpenAICompatibleClient(model, transport=transport))
    record = session.scalars(select(LLMCallLog)).one()
    assert record.ok and record.estimated_cost is None and record.completion_tokens == 20


@pytest.mark.parametrize("failure", ["status", "timeout", "bad-fields", "missing"])
def test_errors_do_not_discard_findings(model, session, defective, failure):
    def handle(request):
        if failure == "status":
            return httpx.Response(503, text="sensitive-server-output")
        if failure == "timeout":
            raise httpx.ReadTimeout("sensitive-server-output")
        if failure == "missing":
            return httpx.Response(200, json={"choices": []})
        return response('[{"line":0}]')

    result = review(
        defective,
        model,
        session,
        OpenAICompatibleClient(model, transport=httpx.MockTransport(handle)),
    )
    assert result["degraded"] and len(result["findings"]) == 2
    logs = session.scalars(select(LLMCallLog)).all()
    assert len(logs) == 2 and all(not r.ok and "sensitive" not in r.error for r in logs)


def test_no_usage_no_estimate(model, session, clean):
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"choices": [{"message": {"content": "[]"}}]})
    )
    review(clean, model, session, OpenAICompatibleClient(model, transport=transport))
    log = session.scalars(select(LLMCallLog)).one()
    assert log.ok and log.prompt_tokens is None and log.completion_tokens is None
    assert log.estimated_cost is None


def test_input_budget_exhaustion_prevents_request(model, session, clean):
    model.llm_max_cost_per_pr = Decimal("0.00000001")
    transport = httpx.MockTransport(lambda req: pytest.fail("budget must prevent request"))
    result = review(clean, model, session, OpenAICompatibleClient(model, transport=transport))
    assert result["degraded"]
