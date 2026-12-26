from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    database_url: SecretStr = SecretStr(
        "postgresql://postgres:CHANGE_ME@localhost:5432/customer_recovery"
    )

    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3.5:4b"
    ollama_think: bool = False
    ollama_num_ctx: int = 4096
    ollama_temperature: float = 0.0
    ollama_presence_penalty: float = 0.0
    ollama_timeout_seconds: float = 15.0

    eval_reference_date: str = "2026-12-01"


settings = Settings()
