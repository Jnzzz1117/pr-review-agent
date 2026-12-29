from arq.connections import RedisSettings

from app.core.config import QueueConfig


def redis_settings(settings: QueueConfig) -> RedisSettings:
    redis = RedisSettings.from_dsn(settings.redis_url.get_secret_value())
    redis.conn_timeout = settings.redis_timeout_seconds
    redis.conn_retries = 0
    return redis
