import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from app import cli
from app.core.config import ROOT


@pytest.fixture
def offline_cli(monkeypatch, settings, session):
    monkeypatch.setattr(cli, "Settings", lambda: settings)
    monkeypatch.setattr(cli, "mysql_engine", lambda _: session.get_bind())


def test_cli_single_document(offline_cli, capsys):
    code = cli.main(["review", "--fixture", "tests/fixtures/pr_001.json"])
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert code == 0 and result["degraded"] and len(result["findings"]) == 2
    assert len(output.out.splitlines()) == 1
    assert "static_scan" in output.err and "static_only" in output.err


def test_cli_errors_are_not_json_results(offline_cli, capsys):
    assert cli.main(["review", "--fixture", "missing-fixture.json"]) != 0
    output = capsys.readouterr()
    assert not output.out and "FileNotFoundError" in output.err


def test_cli_rejects_invalid_fixture_without_logging_text(offline_cli, capsys):
    with TemporaryDirectory(dir=ROOT) as tmp:
        fixture = Path(tmp) / "invalid.json"
        fixture.write_text('{"title":"untrusted input"}', encoding="utf-8")
        assert cli.main(["review", "--fixture", str(fixture)]) != 0
    output = capsys.readouterr()
    assert (
        not output.out and "Invalid Fixture" in output.err and "untrusted input" not in output.err
    )


def test_cli_configured_offline_reply(offline_cli, settings, capsys):
    from pydantic import SecretStr

    settings.llm_model = "offline"
    settings.llm_api_key = SecretStr("dummy-only")
    settings.llm_base_url = "https://offline.invalid"
    with TemporaryDirectory(dir=ROOT) as tmp:
        reply = Path(tmp) / "response.json"
        reply.write_text("[]", encoding="utf-8")
        assert (
            cli.main(
                ["review", "--fixture", "tests/fixtures/pr_002.json", "--mock-response", str(reply)]
            )
            == 0
        )
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert not result["degraded"] and result["stats"]["llm_called"]
    assert result["findings"] == [] and "dummy-only" not in output.err
