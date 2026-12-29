from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

import httpx

from app.core.config import Settings
from app.services.context_builder import Prompt


@dataclass(frozen=True)
class ModelReply:
    content: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    estimated_cost: Decimal | None = None


class LLMClient(Protocol):
    async def complete(self, prompt: Prompt, *, model: str, budget: Decimal) -> ModelReply:
        """Stay within the remaining budget and return reported usage, if available."""


class OfflineLLMClient:
    """Replay a user-supplied response through an in-process HTTP transport only."""

    def __init__(self, response: str):
        self.response = response

    async def complete(self, prompt: Prompt, *, model: str, budget: Decimal) -> ModelReply:
        def respond(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"choices": [{"message": {"content": self.response}}]})

        messages = [
            {"role": "system", "content": prompt.system},
            {"role": "user", "content": prompt.user},
        ]
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(respond), trust_env=False
        ) as client:
            response = await client.post(
                "https://offline.invalid/v1/chat/completions",
                json={"model": model, "messages": messages},
            )
        response.raise_for_status()
        return ModelReply(
            response.json()["choices"][0]["message"]["content"], estimated_cost=Decimal(0)
        )


class OpenAICompatibleClient:
    """One HTTP client per attempt, so connections never span worker thread event loops."""

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    @staticmethod
    def _tokens(value: object) -> int | None:
        return value if type(value) is int and 0 <= value < 2**31 else None

    async def complete(self, prompt: Prompt, *, model: str, budget: Decimal) -> ModelReply:
        settings = self.settings
        if not settings.llm_configured or not settings.llm_enabled or budget <= 0:
            raise ValueError("Model disabled or missing configuration")
        base = httpx.URL(settings.llm_base_url)
        if (
            (
                base.scheme != "https"
                and not (base.scheme == "http" and base.host in {"127.0.0.1", "localhost", "::1"})
            )
            or base.userinfo
            or base.query
            or base.fragment
        ):
            raise ValueError("Invalid model endpoint")
        path = base.path.rstrip("/")
        if not path.endswith("/chat/completions"):
            path += "/chat/completions"
        input_price = settings.llm_input_cost_per_1m_tokens
        output_price = settings.llm_output_cost_per_1m_tokens
        limit = settings.llm_max_output_tokens
        # Reserve one token per UTF-8 byte plus framing before limiting generation.
        # Only provider-reported usage is recorded after a call.
        if input_price:
            reserve = len(prompt.system.encode()) + len(prompt.user.encode()) + 64
            budget -= reserve * input_price / 1_000_000
            if budget <= 0:
                raise ValueError("Insufficient input budget")
        if output_price:
            limit = min(limit, int(budget * 1_000_000 / output_price))
            if limit < 1:
                raise ValueError("Insufficient output budget")
        payload = {
            "model": model,
            "max_tokens": limit,
            "messages": [
                {"role": "system", "content": prompt.system},
                {"role": "user", "content": prompt.user},
            ],
        }
        async with httpx.AsyncClient(
            transport=self.transport,
            timeout=settings.llm_timeout_seconds,
            follow_redirects=False,
        ) as client:
            response = await client.post(
                base.copy_with(path=path),
                headers={"Authorization": "Bearer " + settings.llm_api_key.get_secret_value()},
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
        usage = data.get("usage") or {}
        n_in = self._tokens(usage.get("prompt_tokens"))
        n_out = self._tokens(usage.get("completion_tokens"))
        cost = None
        if input_price and output_price and n_in is not None and n_out is not None:
            cost = (input_price * n_in + output_price * n_out) / 1_000_000
        # Keep reported usage even when the envelope has no valid message to validate.
        try:
            content = data["choices"][0]["message"]["content"]
        except (IndexError, KeyError, TypeError):
            content = None
        return ModelReply(content if isinstance(content, str) else "", n_in, n_out, cost)
