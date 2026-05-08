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

    # Reporting-credentials option A: GCP service-account JSON.
    # Use this when the GA4 property accepts the service-account
    # email under its access management.
    ga_credentials_file: str = Field(default="")   # path to service-account JSON

    # Reporting-credentials option B: OAuth 2.0 user credentials.
    # Use this when the GA4 property is owned by a personal Google
    # account that won't accept a service-account email (common when
    # the property is not on a Google Workspace domain). The admin
    # one-clicks "Connect Google Analytics" and consents with their
    # own Google identity; we cache the refresh token.
    ga_oauth_client_id: str = Field(default="")
    ga_oauth_client_secret: str = Field(default="")
    ga_oauth_token_file: str = Field(default="data/ga_oauth_token.json")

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
    def ga_oauth_configured(self) -> bool:
        """True if the OAuth client_id+secret are present (token file
        may or may not exist yet — that's a runtime check)."""
        return bool(
            self.ga_oauth_client_id.strip()
            and self.ga_oauth_client_secret.strip()
        )

    @property
    def ga_service_account_configured(self) -> bool:
        return bool(self.ga_credentials_file.strip())

    @property
    def ga_enabled_for_reporting(self) -> bool:
        """True if the admin Analytics page has SOME credentials path
        defined (service account OR OAuth client). The OAuth path
        also needs a saved refresh token to actually work — that's
        checked separately in :func:`ga_oauth_token_present`."""
        if not self.ga_property_id.strip():
            return False
        return self.ga_service_account_configured or self.ga_oauth_configured

    def ga_oauth_token_present(self) -> bool:
        """True if a cached OAuth refresh token file exists on disk.

        This is a method (not a property) so callers know it touches
        the filesystem.
        """
        from pathlib import Path
        path = self.ga_oauth_token_file.strip()
        return bool(path) and Path(path).is_file()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached accessor so we don't re-parse env on every request."""
    return Settings()
