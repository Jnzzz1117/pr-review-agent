import asyncio

import pytest
from pydantic import SecretStr

from app.db.session import mysql_engine
from app.workers import tasks


@pytest.mark.parametrize(
    ("demo", "host", "database"),
    [
        (True, "127.0.0.1", "pr_review"),
        (True, "mysql", "other"),
        (True, "mysql:3307", "pr_review"),
        (True, "remote", "pr_review"),
        (False, "mysql", "pr_review"),
    ],
)
def test_database_boundary(settings, demo, host, database):
    settings.compose_demo = demo
    settings.database_url = SecretStr(f"mysql+pymysql://{host}/{database}")
    with pytest.raises(ValueError, match="pr_review"):
        mysql_engine(settings)


def test_demo_worker_never_authenticates(settings, monkeypatch):
    settings.compose_demo = True
    settings.database_url = SecretStr("mysql+pymysql://mysql:3306/pr_review")
    monkeypatch.setattr(tasks, "Settings", lambda: settings)
    monkeypatch.setattr(tasks, "_authorized_model", lambda *_: pytest.fail("read real .env"))
    ctx = {}
    asyncio.run(tasks.startup(ctx))
    try:
        assert ctx["engine"].url.host == "mysql"
        assert ctx["github"] is None and ctx["llm"] is None
    finally:
        asyncio.run(tasks.shutdown(ctx))
