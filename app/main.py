import asyncio
from contextlib import asynccontextmanager

from arq import create_pool
from fastapi import FastAPI
from loguru import logger
from sqlalchemy.orm import sessionmaker

from app.api import health, webhooks
from app.core.config import Settings
from app.core.logging import configure_logging
from app.core.queue import redis_settings
from app.db.session import mysql_engine


def create_app(
    settings: Settings | None = None, *, sessions=None, pool_factory=create_pool
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging()
        config = settings or Settings()
        engine = mysql_engine(config) if sessions is None else None
        app.state.settings = config
        app.state.sessions = sessions if sessions is not None else sessionmaker(engine)
        lock = asyncio.Lock()
        pool = None

        async def get_pool():
            nonlocal pool
            async with lock:
                if pool is None:
                    pool = await pool_factory(redis_settings(config))
                return pool

        app.state.get_pool = get_pool
        try:
            async with asyncio.timeout(config.redis_timeout_seconds):
                await get_pool()
        except Exception as exc:
            logger.bind(error=type(exc).__name__).error("redis_unavailable")
        if not config.github_webhook_secret.get_secret_value():
            logger.warning("missing_webhook_secret")
        try:
            yield
        finally:
            if pool is not None:
                await pool.aclose()
            if engine is not None:
                engine.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(health.router)
    app.include_router(webhooks.router)
    return app


app = create_app()
