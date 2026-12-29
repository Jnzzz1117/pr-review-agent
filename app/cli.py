import argparse
import json
import sys
from pathlib import Path
from uuid import uuid4

from loguru import logger
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.session import mysql_engine
from app.integrations.llm_client import OfflineLLMClient
from app.schemas.review import Fixture
from app.services.review_engine import review
from app.services.static_scanner import ScanError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(required=True)
    local = commands.add_parser("review", help="Review a local PR fixture")
    local.add_argument("--fixture", required=True, type=Path)
    local.add_argument("--mock-response", type=Path, help="Local model response file, offline only")
    args = parser.parse_args(argv)

    logger.remove()
    logger.add(lambda msg: sys.stderr.write(msg), serialize=True, diagnose=False)
    logger.configure(extra={"request_id": uuid4().hex, "delivery_id": None, "run_id": None})
    try:
        fixture = Fixture.model_validate_json(args.fixture.read_bytes())
        settings = Settings()
        client = None
        if args.mock_response and settings.llm_configured:
            client = OfflineLLMClient(args.mock_response.read_text(encoding="utf-8"))
        engine = mysql_engine(settings)
        try:
            with Session(engine) as db:
                result = review(fixture, settings, db, client)
        finally:
            engine.dispose()
    except ValidationError as exc:
        issue = exc.errors(include_input=False, include_context=False)[0]
        logger.error("Invalid {}: {} ({})", exc.title, issue["loc"], issue["type"])
        return 1
    except OSError as exc:
        logger.error(
            "Cannot read fixture, mock response or temporary file ({})", type(exc).__name__
        )
        return 1
    except SQLAlchemyError as exc:
        logger.error(
            "Database error ({}). Check DATABASE_URL, MySQL and alembic upgrade head.",
            type(exc).__name__,
        )
        return 1
    except ScanError as exc:
        logger.error("Static scan failed: {}", exc)
        return 1
    except UnicodeError:
        logger.error("Expected UTF-8 input")
        return 1
    except ValueError as exc:
        logger.error("Invalid configuration or fixture: {}", exc)
        return 1
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
