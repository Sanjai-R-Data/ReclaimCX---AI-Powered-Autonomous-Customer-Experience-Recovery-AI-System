from datetime import date
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
_PLACEHOLDER_MARKERS = ("CHANGE_ME", "REPLACE_WITH")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    database_url: SecretStr = SecretStr(
        "postgresql://postgres:CHANGE_ME@localhost:5432/customer_recovery"
    )
    test_database_url: SecretStr | None = None

    jwt_secret_key: SecretStr | None = None
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60

    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3.5:4b"
    ollama_think: bool = False
    ollama_num_ctx: int = 4096
    ollama_temperature: float = 0.0
    ollama_presence_penalty: float = 0.0
    ollama_timeout_seconds: float = 15.0

    eval_reference_date: str = "2026-12-01"
    app_today_override: str | None = Field(default=None, validation_alias="APP_TODAY")
    upload_dir: Path = Field(
        default_factory=lambda: Path(__file__).resolve().parents[2] / "uploads" / "complaints"
    )

    @field_validator("jwt_algorithm")
    @classmethod
    def _validate_jwt_algorithm(cls, value: str) -> str:
        if value != "HS256":
            raise ValueError("JWT_ALGORITHM must be 'HS256'.")
        return value

    @field_validator("jwt_expire_minutes")
    @classmethod
    def _validate_jwt_expire_minutes(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("JWT_EXPIRE_MINUTES must be a positive integer.")
        return value

    @field_validator("eval_reference_date")
    @classmethod
    def _validate_eval_reference_date(cls, value: str) -> str:
        date.fromisoformat(value)
        return value

    @field_validator("app_today_override")
    @classmethod
    def _validate_app_today_override(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            return None
        date.fromisoformat(stripped)
        return stripped

    @property
    def app_today(self) -> date:
        raw = self.app_today_override or self.eval_reference_date
        return date.fromisoformat(raw)

    def require_jwt_secret(self) -> str:
        if self.jwt_secret_key is None:
            raise RuntimeError("JWT_SECRET_KEY is not configured.")
        secret = self.jwt_secret_key.get_secret_value().strip()
        if not secret or any(marker in secret.upper() for marker in _PLACEHOLDER_MARKERS):
            raise RuntimeError("JWT_SECRET_KEY is not configured with a valid secret.")
        if len(secret) < 32:
            raise RuntimeError("JWT_SECRET_KEY must be at least 32 characters.")
        return secret


settings = Settings()
