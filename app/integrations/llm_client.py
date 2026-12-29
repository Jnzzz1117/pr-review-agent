from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

import httpx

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
