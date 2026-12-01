"""
Shared test setup (pytest fixtures), carried over from Evently.

  - a SEPARATE test database (TEST_DATABASE_URL), never your real data
  - tables created once from the models, emptied after every test
  - the app's get_db dependency swapped for one using the test database
  - httpx.AsyncClient sends requests straight into the app on the TEST's
    event loop, so tests can fire requests AT THE SAME TIME (asyncio.gather)

NEW IN MOMENTUM: `frozen_clock`. Most of this API depends on "today in the
user's zone", so tests set the clock to an exact instant:

    def test_x(frozen_clock):
        frozen_clock.set("2026-11-30T20:00:00Z")   # 01:00 on 1 Dec in Karachi

Clients:
  client          anonymous
  user_client     sara@example.com, time zone Asia/Karachi
  other_client    omar@example.com, time zone UTC (a second account)
"""

from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import settings

# The lab router is registered only when LAB_ENABLED is true, and main.py
# reads the setting at IMPORT time, so switch it on BEFORE importing the app.
settings.lab_enabled = True
# Phase 6: the tests' read cache lives in Redis database 15, never next to dev data (0).
settings.redis_url = "redis://localhost:6379/15"

import app.core.clock as clock_module  # noqa: E402
import app.core.rate_limit as rate_limit_module  # noqa: E402  (an alias: `app` is the FastAPI app here)
from app.core.database import create_db_engine, get_db  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.main import app  # noqa: E402
from app.domain.achievements import DEFAULT_ACHIEVEMENTS  # noqa: E402
from app.models import AchievementDefinition, Base, User, UserSettings  # noqa: E402

if settings.test_database_url is None:
    raise RuntimeError("Set TEST_DATABASE_URL in .env before running the tests.")

test_engine = create_db_engine(settings.test_database_url)
TestSessionLocal = async_sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)

TEST_PASSWORD = "a-long-test-password"
# Argon2 is slow on purpose (~40 ms). Hash the test password ONCE per run.
_test_password_hash: str | None = None


async def test_password_hash() -> str:
    global _test_password_hash
    if _test_password_hash is None:
        _test_password_hash = await hash_password(TEST_PASSWORD)
    return _test_password_hash


@pytest.fixture(scope="session", autouse=True)
async def create_test_tables():
    """Once per test run: fresh tables built from the models (sync DDL via run_sync)."""
    async with test_engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
        # Phase 3: the badges. The migration inserts them in real databases;
        # create_all() makes empty tables, so the tests insert the same list.
        # (achievement_definitions is NOT truncated after each test.)
        await connection.execute(insert(AchievementDefinition), DEFAULT_ACHIEVEMENTS)
    await flush_test_redis()
    yield
    async with test_engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
    await test_engine.dispose()


async def flush_test_redis() -> None:
    """Empty Redis database 15 (the tests' own). Without Redis the tests still pass: the cache fails open."""
    from redis.exceptions import RedisError

    from app.core.redis import get_redis

    try:
        await get_redis().flushdb()
    except RedisError:
        pass


@pytest.fixture(autouse=True)
def frozen_rate_limit_clock(monkeypatch):
    """The login limiter counts per MINUTE: freeze it mid-minute (Evently's flaky-test lesson)."""
    monkeypatch.setattr(rate_limit_module, "utc_now", lambda: datetime(2026, 11, 25, 12, 0, 30, tzinfo=UTC))


class FrozenClock:
    """Replaces app.core.clock.utc_now with a fixed instant that a test can move."""

    def __init__(self, instant: datetime):
        self.instant = instant

    def set(self, iso: str) -> None:
        self.instant = datetime.fromisoformat(iso)
        assert self.instant.tzinfo is not None, "give the instant an offset or Z"

    def now(self) -> datetime:
        return self.instant


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch) -> FrozenClock:
    """
    EVERY test runs at 2026-11-30 12:00 UTC unless it says otherwise, so no
    test depends on the day (or the hour) it happens to run.
    """
    frozen = FrozenClock(datetime(2026, 11, 30, 12, 0, tzinfo=UTC))
    monkeypatch.setattr(clock_module, "utc_now", frozen.now)
    return frozen


@pytest.fixture(autouse=True)
async def clean_tables():
    """After EVERY test: remove all rows."""
    yield
    async with test_engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE users, user_settings, refresh_tokens, habits, habit_entries, routines, routine_items, "
                "routine_checks, goals, goal_progress, user_achievements, user_change_counters, sync_mutations, notifications, data_exports, rate_limit_counters CASCADE"
            )
        )


async def override_get_db():
    """Same as app.core.database.get_db, but connected to the TEST database."""
    async with TestSessionLocal() as session:
        yield session


@pytest.fixture
async def client():
    """
    Calls the app in memory. raise_app_exceptions=False: when the app crashes,
    give us the 500 response (as a real client would get).
    """
    app.dependency_overrides[get_db] = override_get_db
    async with make_client() as test_client:
        yield test_client
    app.dependency_overrides.clear()


def make_client(headers: dict | None = None) -> AsyncClient:
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    return AsyncClient(transport=transport, base_url="http://test", headers=headers)


async def create_user(email: str, time_zone: str = "UTC", full_name: str = "Test User") -> User:
    """Insert a user AND their settings row directly, with TEST_PASSWORD."""
    async with TestSessionLocal() as session:
        user = User(email=email, full_name=full_name, hashed_password=await test_password_hash())
        session.add(user)
        await session.flush()
        session.add(UserSettings(user_id=user.id, time_zone=time_zone))
        await session.commit()
        return user


async def login(client: AsyncClient, email: str) -> dict:
    """Log in through the API; returns the token response."""
    response = await client.post("/api/v1/auth/login", data={"username": email, "password": TEST_PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()


def bearer(tokens: dict) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


@pytest.fixture
async def user_client(client):
    """Sara, who lives in Karachi (UTC+5, no daylight saving)."""
    await create_user("sara@example.com", time_zone="Asia/Karachi", full_name="Sara Ahmed")
    tokens = await login(client, "sara@example.com")
    async with make_client(bearer(tokens)) as logged_in:
        yield logged_in


@pytest.fixture
async def other_client(client):
    """Omar, a second account (UTC)."""
    await create_user("omar@example.com", time_zone="UTC", full_name="Omar Khan")
    tokens = await login(client, "omar@example.com")
    async with make_client(bearer(tokens)) as logged_in:
        yield logged_in


@pytest.fixture
async def db():
    """A session on the test database, for tests that look at rows directly."""
    async with TestSessionLocal() as session:
        yield session


# ---------------------------------------------------------------------------
# Phase 7: running background jobs in tests
# ---------------------------------------------------------------------------
# A job is a plain async function taking `ctx`. Tests call it directly with a
# ctx like the worker's (app/jobs/worker.py): the TEST database, a push client
# talking to a fake provider IN MEMORY, and a queue that only records.
# tests/test_worker.py runs the real arq worker once, end to end.


class RecordingQueue:
    """Stands in for arq's ArqRedis: records enqueue_job() calls; a repeated job id is ignored, as in arq."""

    def __init__(self):
        self.jobs: list[tuple[str, tuple, str | None]] = []
        self._ids: set[str] = set()

    async def enqueue_job(self, function: str, *args, _job_id: str | None = None):
        if _job_id is not None and _job_id in self._ids:
            return None
        if _job_id is not None:
            self._ids.add(_job_id)
        self.jobs.append((function, args, _job_id))
        return object()

    def args_of(self, function: str) -> list[tuple]:
        return [args for name, args, _ in self.jobs if name == function]


@pytest.fixture
def push_provider():
    """A fresh fake FCM/APNs (app/fakes/push_provider.py): instant, reliable, unless a test changes it."""
    from app.fakes.push_provider import create_push_provider

    return create_push_provider(latency_seconds=0, failure_rate=0, seed=1)


@pytest.fixture
async def job_ctx(push_provider):
    from app.core.push import PushClient, create_push_http_client

    http = create_push_http_client("http://push", 5, transport=ASGITransport(app=push_provider))
    ctx = {"sessions": TestSessionLocal, "push": PushClient(http), "redis": RecordingQueue()}
    yield ctx
    await http.aclose()
