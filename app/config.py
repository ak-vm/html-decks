"""Application configuration loaded from environment variables / .env file.

Centralising configuration here keeps secrets out of code and makes the
project easy to deploy on any VM (the operator only edits `.env`).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- App ---
    app_env: str = Field(default="production")
    app_host: str = Field(default="0.0.0.0")
    app_port: int = Field(default=8000)
    app_base_url: str = Field(default="http://localhost:8000")

    # --- Security ---
    secret_key: str = Field(default="change-me-to-a-long-random-string")
    cookie_secure: bool = Field(default=False)
    admin_session_minutes: int = Field(default=120)
    folder_unlock_minutes: int = Field(default=240)

    # --- Admin bootstrap ---
    admin_username: str = Field(default="admin")
    admin_password: str = Field(default="change-me-on-first-run")

    # --- Storage ---
    decks_dir: str = Field(default="data/decks")
    max_upload_mb: int = Field(default=25)

    # --- Database ---
    database_url: str = Field(default="sqlite:///db/html_decks.sqlite")

    # --- Google Analytics 4 (optional) ---
    # If empty, no GA snippet is injected into served decks AND the
    # admin Analytics page renders a "not configured" placeholder.
    # See ANALYTICS.md for the full setup walkthrough.
    ga_measurement_id: str = Field(default="")     # e.g. "G-XXXXXXXXXX"
    ga_property_id: str = Field(default="")        # numeric, e.g. "123456789"
    ga_credentials_file: str = Field(default="")   # path to service-account JSON

    # ----- Derived helpers -----
    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def decks_path(self) -> Path:
        p = (PROJECT_ROOT / self.decks_dir).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def ga_enabled_for_injection(self) -> bool:
        """True if we should inject the gtag snippet into served decks."""
        return bool(self.ga_measurement_id.strip())

    @property
    def ga_enabled_for_reporting(self) -> bool:
        """True if the admin Analytics page can call the Data API."""
        return bool(
            self.ga_property_id.strip()
            and self.ga_credentials_file.strip()
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached accessor so we don't re-parse env on every request."""
    return Settings()
