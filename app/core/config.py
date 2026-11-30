"""
Application settings, loaded from environment variables or the `.env` file.
(Carried over from Evently; the Evently-only settings are gone.)

Android analogy: BuildConfig / local.properties. Values that change per
environment (dev, test, production) live here, never hard-coded in the code.
"""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# app/core/config.py -> go up 3 levels to reach the project root.
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    """Each attribute is read from the env variable with the same (upper-case) name."""

    app_name: str = "Momentum API"

    # Log every SQL statement. Turn on while learning to SEE what the ORM sends.
    sql_echo: bool = False

    # Required (no default): the app refuses to start without it.
    # postgresql+asyncpg://... = PostgreSQL through the ASYNC driver.
    database_url: str

    # Only needed by the test suite.
    test_database_url: str | None = None

    # Connection pool: in an async app, THE limit on concurrent database work
    # (see app/core/database.py).
    db_pool_size: int = 10
    db_max_overflow: int = 10
    # How long a request may WAIT for a free connection before giving up (503).
    db_pool_timeout_seconds: float = 10

    # All business endpoints live under this prefix, e.g. /api/v1/habits.
    api_v1_prefix: str = "/api/v1"

    # --- Authentication (as in SpendWise and Evently) -----------------------
    # Signs the access tokens. Required, at least 32 characters.
    jwt_secret_key: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 30

    # How many Argon2 hashes may run at the same time (Evently Phase 2's
    # measurement: about CPU cores / 4).
    password_hash_concurrency: int = Field(default=2, ge=1)

    # Only used by scripts/seed_demo_data.py for the demo login.
    demo_user_password: str | None = None

    # --- Rate limits, requests per minute (Evently Phase 7) -----------------
    rate_limit_enabled: bool = True
    login_limit_per_ip_per_minute: int = Field(default=20, ge=1)
    login_limit_per_email_per_minute: int = Field(default=5, ge=1)

    # Logging: LOG_JSON=true for servers (one JSON object per line).
    log_level: str = "INFO"
    log_json: bool = False

    # --- Redis (Phase 6: the read cache; Phase 7: the job queue) -----------
    redis_url: str = "redis://localhost:6379/0"
    # Cache the read models (dashboard, analytics, habit calendar) in Redis.
    # Keys contain the user's change-counter version, so a write makes the old
    # entry unreachable by itself (app/services/read_cache.py).
    read_cache_enabled: bool = True
    read_cache_ttl_seconds: int = Field(default=24 * 3600, ge=1)

    # The TIME LAB (/lab/time/...): reproduces the apps' date bugs.
    # Development only: never switch it on in production.
    lab_enabled: bool = False

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
    )


# One shared instance: `from app.core.config import settings`
settings = Settings()
