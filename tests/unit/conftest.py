import socket
from pathlib import Path

import pymysql
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Base
from app.schemas.review import Fixture

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("Tests must not connect to MySQL or the network")

    # On Windows asyncio uses a private loopback socket pair for its own wakeup pipe.
    socketpair, connect = socket.socketpair, socket.socket.connect

    def wakeup_pair(*args, **kwargs):
        with monkeypatch.context() as local:
            local.setattr(socket.socket, "connect", connect)
            return socketpair(*args, **kwargs)

    monkeypatch.setattr(socket, "socketpair", wakeup_pair)
    monkeypatch.setattr(pymysql, "connect", reject)
    monkeypatch.setattr(socket, "create_connection", reject)
    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setattr(socket.socket, "connect_ex", reject)
    for field in Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)
        monkeypatch.delenv(field, raising=False)
    monkeypatch.setitem(Settings.model_config, "env_file", None)


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


@pytest.fixture
def settings():
    return Settings(_env_file=None, database_url="sqlite:///:memory:")


@pytest.fixture
def defective():
    return Fixture.model_validate_json((FIXTURES / "pr_001.json").read_bytes())


@pytest.fixture
def clean():
    return Fixture.model_validate_json((FIXTURES / "pr_002.json").read_bytes())
