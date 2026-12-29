from decimal import Decimal
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    database_url: SecretStr
    llm_base_url: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = Field(default="", max_length=128)
    llm_timeout_seconds: float = Field(default=60, gt=0, allow_inf_nan=False)
    llm_max_retries: int = Field(default=1, ge=0, le=1)
    llm_max_cost_per_pr: Decimal = Field(default=Decimal("0.10"), ge=0)
    max_comments_per_pr: int = Field(default=5, ge=0)
    scan_timeout_seconds: float = Field(default=30, gt=0, allow_inf_nan=False)

    @property
    def llm_configured(self) -> bool:
        return all(
            part.strip()
            for part in (self.llm_base_url, self.llm_api_key.get_secret_value(), self.llm_model)
        )
