import asyncio
from time import perf_counter

from loguru import logger

from app.core.config import Settings
from app.db.models import LLMCallLog
from app.integrations.llm_client import LLMClient
from app.schemas.review import Finding
from app.services.context_builder import MODEL_OUTPUT, Prompt


async def review_with_model(
    prompt: Prompt, client: LLMClient, settings: Settings, run_id: int
) -> tuple[list[Finding], list[LLMCallLog]]:
    attempts = []
    remaining = settings.llm_max_cost_per_pr
    for _ in range(1 + settings.llm_max_retries):
        if remaining <= 0:
            break
        log = LLMCallLog(review_run_id=run_id, model=settings.llm_model, ok=False)
        started = perf_counter()
        try:
            async with asyncio.timeout(settings.llm_timeout_seconds):
                reply = await client.complete(prompt, model=settings.llm_model, budget=remaining)
            log.prompt_tokens = reply.prompt_tokens
            log.completion_tokens = reply.completion_tokens
            log.estimated_cost = reply.estimated_cost
            if reply.estimated_cost is not None:
                remaining -= reply.estimated_cost
                if remaining < 0:
                    raise ValueError("model exceeded budget")
            parsed = MODEL_OUTPUT.validate_json(reply.content, strict=True)
            hits = [Finding(**item.model_dump(), source="llm") for item in parsed]
            log.ok = True
        except Exception as exc:
            # Exceptions and invalid responses can contain prompt fragments or credentials.
            log.error = type(exc).__name__
        finally:
            log.latency_ms = int((perf_counter() - started) * 1000)
            attempts.append(log)
            logger.bind(
                run_id=run_id,
                model=log.model,
                prompt_tokens=log.prompt_tokens,
                completion_tokens=log.completion_tokens,
                estimated_cost=log.estimated_cost,
                ok=log.ok,
                latency_ms=log.latency_ms,
                error=log.error,
            ).info("llm_attempt")
        if log.ok:
            return hits, attempts
    return [], attempts
