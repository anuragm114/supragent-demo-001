"""Application configuration loaded from environment and .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Runtime settings sourced from .env and environment variables."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_host: str = "127.0.0.1"
    app_port: int = 8005

    llm_provider: Literal["gemini", "grok"] = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    grok_api_key: str = ""
    grok_model: str = "grok-3-mini"
    grok_base_url: str = "https://api.x.ai/v1"

    session_secret: str = "local-dev-session-secret-key"
    test_password: str = "tamarind123"
    admin_email: str = "admin@tamarindhome.local"
    admin_password: str = "admin123"

    database_path: str = "data/superagent.db"
    orders_seed_path: str = "orders.json"
    base_config_path: str = "app/policy_config.yaml"
    base_policy_doc_path: str = "refund-policy.md"
    evals_report_dir: str = "evals-report"

    def resolve_path(self, raw_path: str) -> Path:
        """Resolve a relative path against the repository root."""
        path = Path(raw_path)
        return path if path.is_absolute() else BASE_DIR / path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
