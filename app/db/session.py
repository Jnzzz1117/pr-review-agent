from sqlalchemy import Engine, create_engine, make_url
from sqlalchemy.exc import ArgumentError

from app.core.config import Settings


def mysql_engine(settings: Settings) -> Engine:
    try:
        url = make_url(settings.database_url.get_secret_value())
        valid = (
            url.drivername == "mysql+pymysql"
            and url.host == ("mysql" if settings.compose_demo else "127.0.0.1")
            and url.port in (None, 3306)
            and url.database == "pr_review"
            and dict(url.query) in ({}, {"charset": "utf8mb4"})
        )
    except (ArgumentError, ValueError):
        valid = False
    if not valid:
        raise ValueError("DATABASE_URL 必须指向当前环境指定的 MySQL 主机与 pr_review 库")
    return create_engine(url, hide_parameters=True, connect_args={"charset": "utf8mb4"})
