"""Application settings.

Everything is read from environment variables (or Docker secrets files via the
*_FILE variants). Development defaults let the stack start with no credentials;
production mode refuses to start while any default secret is still in place.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_DB_URL = "postgresql+psycopg://verify_app:dev_app_password@localhost:5432/verify"
DEV_OWNER_DB_URL = "postgresql+psycopg://verify_owner:dev_owner_password@localhost:5432/verify"
# 32 zero bytes, hex. Only ever valid in development.
DEV_FIELD_KEY_HEX = "00" * 32
DEV_SESSION_SECRET = "dev-session-secret-change-me"


def _read_secret_file(path: str | None) -> str | None:
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    return p.read_text().strip()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    app_env: str = "development"  # development | test | production

    database_url: str = DEV_DB_URL
    database_url_file: str | None = None
    # Owner role: used only by migrations and the seed command.
    owner_database_url: str = DEV_OWNER_DB_URL
    owner_database_url_file: str | None = None

    # AES-256-GCM key for member IDs, subscriber IDs and DOBs. Hex, 64 chars.
    # In production this must come from a root-only file.
    field_key_file: str | None = None
    field_key_hex: str | None = None

    session_secret: str = DEV_SESSION_SECRET
    session_secret_file: str | None = None
    session_idle_minutes: int = 15
    session_absolute_hours: int = 12
    lockout_threshold: int = 5
    lockout_minutes: int = 15

    data_dir: str = "./data"  # uploads and PDFs; outside the web root
    max_upload_bytes: int = 10 * 1024 * 1024

    # --- adapters -----------------------------------------------------
    pms_adapter: str = "mock"  # mock | csv | opendental
    csv_import_dir: str = "./imports"
    opendental_base_url: str = "http://127.0.0.1:30223/api/v1"
    opendental_developer_key: str | None = None
    opendental_customer_key: str | None = None
    opendental_keys_file: str | None = None  # "developer/customer" on one line
    # Phase 4. Nothing is written to Open Dental unless this is true AND a
    # person approved the run.
    od_write_enabled: bool = False

    eligibility_adapter: str = "mock"  # mock | stedi
    eligibility_fallback: str = "none"  # none | opendental_stored
    stedi_api_key: str | None = None
    stedi_api_key_file: str | None = None
    stedi_base_url: str = "https://healthcare.us.stedi.com/2026-06-01"
    stedi_timeout_seconds: float = 120.0
    provider_npi: str = "1999999984"
    provider_name: str = "Leesburg Bright Dental"

    extractor: str = "mock"  # mock | claude (Phase 3)
    anthropic_api_key_file: str | None = None

    # --- timing (all overridable per practice in practices.settings) ---
    primary_days_min: int = 7
    primary_days_max: int = 10
    nightly_hour: int = 1  # local hour the nightly jobs are queued
    plan_cache_ttl_days: int = 90
    retention_days: int = 365
    preauth_reminder_days: int = 7
    yearend_min_remaining: float = 300.0
    timezone: str = "America/New_York"

    log_level: str = "INFO"

    # ------------------------------------------------------------------
    def resolved_database_url(self) -> str:
        return _read_secret_file(self.database_url_file) or self.database_url

    def resolved_owner_database_url(self) -> str:
        return _read_secret_file(self.owner_database_url_file) or self.owner_database_url

    def resolved_session_secret(self) -> str:
        return _read_secret_file(self.session_secret_file) or self.session_secret

    def resolved_stedi_key(self) -> str | None:
        return _read_secret_file(self.stedi_api_key_file) or self.stedi_api_key

    def resolved_field_key(self) -> bytes:
        raw = _read_secret_file(self.field_key_file) or self.field_key_hex
        if raw is None:
            if self.app_env == "production":
                raise RuntimeError("FIELD_KEY_FILE is required in production")
            raw = DEV_FIELD_KEY_HEX
        key = bytes.fromhex(raw)
        if len(key) != 32:
            raise RuntimeError("field key must be 32 bytes (64 hex characters)")
        return key

    def resolved_od_keys(self) -> tuple[str, str] | None:
        raw = _read_secret_file(self.opendental_keys_file)
        if raw and "/" in raw:
            dev, cust = raw.split("/", 1)
            return dev, cust
        if self.opendental_developer_key and self.opendental_customer_key:
            return self.opendental_developer_key, self.opendental_customer_key
        return None

    def production_problems(self) -> list[str]:
        """Reasons this configuration must not run in production."""
        problems: list[str] = []
        if "dev_app_password" in self.resolved_database_url():
            problems.append("DATABASE_URL still uses the development password")
        if "dev_owner_password" in self.resolved_owner_database_url():
            problems.append("OWNER_DATABASE_URL still uses the development password")
        if self.resolved_session_secret() == DEV_SESSION_SECRET:
            problems.append("SESSION_SECRET is the development default")
        if not self.field_key_file:
            problems.append("FIELD_KEY_FILE is not set (key must come from a root-only file)")
        elif self.resolved_field_key() == bytes.fromhex(DEV_FIELD_KEY_HEX):
            problems.append("field encryption key is the development default")
        return problems

    def assert_safe_to_start(self) -> None:
        if self.app_env != "production":
            return
        problems = self.production_problems()
        if problems:
            raise RuntimeError(
                "Refusing to start in production mode: " + "; ".join(problems)
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
    os.environ.setdefault("APP_ENV", "development")
