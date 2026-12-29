import sys

from loguru import logger


def configure_logging() -> None:
    logger.remove()
    logger.add(
        lambda message: sys.stderr.write(message), serialize=True, diagnose=False, backtrace=False
    )
    logger.configure(extra={"request_id": None, "delivery_id": None, "run_id": None})
