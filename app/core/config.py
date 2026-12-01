"""
Application settings, loaded from environment variables or the `.env` file.
(Carried over from Evently; the Evently-only settings are gone.)

Android analogy: BuildConfig / local.properties. Values that change per
environment (dev, test, production) live here, never hard-coded in the code.
"""

from datetime import time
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

    # --- Background jobs (Phase 7: arq on Redis, app/jobs/) -----------------
    # How many jobs one worker process runs at the same time.
    worker_max_jobs: int = Field(default=20, ge=1)
    # The push provider (a FAKE one: app/fakes/push_provider.py, port 8005).
    push_provider_url: str = "http://127.0.0.1:8005"
    push_timeout_seconds: float = Field(default=5.0, gt=0)
    # A failed push is retried after base x 2^(attempt - 1) seconds (+ jitter),
    # and becomes FAILED (the dead letter) after this many attempts.
    notification_max_attempts: int = Field(default=5, ge=1)
    notification_retry_base_seconds: float = Field(default=30, ge=0)
    # Once handed to a job, a notification isn't handed out again for this long.
    notification_lease_seconds: float = Field(default=120, gt=0)
    # The missed-habit nudge: this LOCAL time in every user's zone.
    nudge_local_time: time = time(18, 0)  # NUDGE_LOCAL_TIME=18:00 in .env
    # A summary or nudge that couldn't go at its time (worker down) is still sent
    # up to this many hours late; after that it's dropped (a 21:00 summary at 04:00 is noise).
    schedule_window_hours: int = Field(default=3, ge=1, le=23)
    # Data exports: where files go, and how long they stay downloadable.
    export_dir: str = str(PROJECT_ROOT / "var" / "exports")
    export_ttl_hours: int = Field(default=24, ge=1)
    # Retention (the nightly purge): tombstones, handled sync mutations, old notifications.
    tombstone_retention_days: int = Field(default=90, ge=1)
    sync_mutation_retention_days: int = Field(default=30, ge=1)
    notification_retention_days: int = Field(default=90, ge=1)

    # --- Production (Phase 8) ------------------------------------------------
    # On SIGTERM (docker stop, a deploy), the worker stops taking jobs and gives
    # the running ones this long to finish; then it cancels them (arq retries a
    # cancelled job later). Docker's stop_grace_period must be LONGER.
    worker_shutdown_wait_seconds: int = Field(default=25, ge=0)
    # GET /metrics: if set, Prometheus must send "Authorization: Bearer <token>".
    # Unset = open (fine on a private network; NOT on a public port).
    metrics_token: str | None = None
    # Read by docker-compose.yml (the database container's password), not by the
    # app: declared so the shared .env passes validation (unknown keys are errors).
    postgres_password: str | None = None

    # The TIME LAB (/lab/time/...): reproduces the apps' date bugs.
    # Development only: never switch it on in production.
    lab_enabled: bool = False

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
    )


# One shared instance: `from app.core.config import settings`
settings = Settings()
