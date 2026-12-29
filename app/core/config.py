from decimal import Decimal
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class QueueConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    arq_queue_name: str = Field(default="pr-review:queue", min_length=1)
    redis_timeout_seconds: float = Field(default=2, gt=0)
    worker_max_tries: int = Field(default=3, ge=1)
    worker_retry_seconds: int = Field(default=5, ge=1)
    worker_timeout_seconds: int = Field(default=300, gt=0)


class Settings(QueueConfig):
    compose_demo: bool = False
    database_url: SecretStr
    github_app_id: str = ""
    github_private_key_path: str = ""
    github_webhook_secret: SecretStr = SecretStr("")
    github_installation_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    github_api_base_url: str = "https://api.github.com"
    github_timeout_seconds: float = Field(default=10, gt=0)
    github_max_file_bytes: int = Field(default=512 * 1024, gt=0)
    webhook_max_body_bytes: int = Field(default=2 * 1024 * 1024, gt=0)
    llm_enabled: bool = False
    llm_input_cost_per_1m_tokens: Decimal | None = Field(default=None, ge=0)
    llm_output_cost_per_1m_tokens: Decimal | None = Field(default=None, ge=0)
    llm_max_output_tokens: int = Field(default=2048, gt=0)
    llm_base_url: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = Field(default="", max_length=128)
    llm_timeout_seconds: float = Field(default=60, gt=0, allow_inf_nan=False)
    llm_max_retries: int = Field(default=1, ge=0, le=1)
    llm_max_cost_per_pr: Decimal = Field(default=Decimal("0.10"), ge=0)
    max_comments_per_pr: int = Field(default=5, ge=0)
    scan_timeout_seconds: float = Field(default=30, gt=0, allow_inf_nan=False)

    @field_validator(
        "github_installation_id",
        "llm_input_cost_per_1m_tokens",
        "llm_output_cost_per_1m_tokens",
        mode="before",
    )
    @classmethod
    def blank_optional_number(cls, value):
        return None if value == "" else value

    @property
    def llm_configured(self) -> bool:
        return all(
            part.strip()
            for part in (self.llm_base_url, self.llm_api_key.get_secret_value(), self.llm_model)
        )
