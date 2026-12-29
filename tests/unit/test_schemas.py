import pytest
from pydantic import ValidationError

from app.db.session import mysql_engine
from app.schemas.review import ModelFinding

VALID = dict(
    file_path="x.py",
    line=2,
    severity="major",
    category="bug",
    title="null value",
    body="Unchecked input",
    suggestion="Check for None",
    confidence=0.8,
)


def test_model_finding_is_strict():
    assert ModelFinding(**VALID).model_dump() == VALID


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("line", 0),
        ("line", "1"),
        ("line", True),
        ("file_path", ""),
        ("severity", "warning"),
        ("category", "arbitrary"),
        ("title", "   "),
        ("body", ""),
        ("suggestion", None),
        ("confidence", -0.1),
        ("confidence", 1.1),
        ("confidence", "0.5"),
        ("confidence", float("nan")),
        ("source", "static"),
        ("in_diff", True),
    ],
)
def test_invalid_field(field, value):
    with pytest.raises(ValidationError):
        ModelFinding.model_validate({**VALID, field: value})


def test_missing_field():
    with pytest.raises(ValidationError):
        ModelFinding.model_validate({k: v for k, v in VALID.items() if k != "line"})


@pytest.mark.parametrize(
    "url",
    [
        "sqlite:///wrong.db",
        "mysql+pymysql://127.0.0.1/other",
        "mysql+pymysql://remote/pr_review",
        "mysql+pymysql://127.0.0.1/pr_review?database=other",
    ],
)
def test_cli_rejects_other_databases_before_connecting(settings, url):
    from pydantic import SecretStr

    settings.database_url = SecretStr(url)
    with pytest.raises(ValueError, match="pr_review"):
        mysql_engine(settings)
