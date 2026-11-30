"""
Phase 6: how fast are the read models on the big database, and what would a
cache or rollup tables buy? Measured, p50 / p95 / p99.

    python -m scripts.benchmark_reads --database-url postgresql+asyncpg://.../momentum_bench_db
    python -m scripts.benchmark_reads --database-url ... --throughput   (many requests at once)
    python -m scripts.benchmark_reads --database-url ... --explain      (EXPLAIN ANALYZE, heaviest user)

It calls the SERVICES directly (one fresh session per call, like one
request), not HTTP, so the numbers are the work a cache or a rollup could
save, without the web framework's constant cost. Redis database 14 is used
(and emptied): never the dev (0) or test (15) data.

Users are measured in two groups, because the work grows with ONE user's
history, not with the size of the table:
    normal   a random sample of the 99%
    power    the 1% with 15-20 habits and up to 3 years of check-ins

WHAT EACH LINE MEANS
    compute          no cache: PostgreSQL computes it (warm: the user's rows already in memory)
    first read       the same, but the first time this user's rows are touched (cold)
    cache miss       the key query + compute + Redis SET (the first read after a write)
    cache hit        the key query + Redis GET (nothing changed since the last read)
    stats query      Phase 2's streak query alone: what a rollup table would replace
    rollup write     recomputing ONE habit's stats: the extra work a rollup adds to every check-in
"""

import argparse
import asyncio
import random
import statistics
import time
from datetime import date

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import settings
from app.core.database import create_db_engine
from app.core.redis import close_redis, get_redis
from app.models import Habit, User
from app.repositories.stats_repository import StatsQuery, StatsRepository
from app.services.analytics_service import AnalyticsService
from app.services.settings_service import SettingsService

BENCH_REDIS = "redis://localhost:6379/14"


def percentiles(samples_ms: list[float]) -> str:
    ordered = sorted(samples_ms)
    pick = lambda q: ordered[min(len(ordered) - 1, int(q * len(ordered)))]  # noqa: E731
    return f"p50 {statistics.median(ordered):6.2f}  p95 {pick(0.95):6.2f}  p99 {pick(0.99):6.2f}  max {ordered[-1]:6.2f} ms"


# ---------------------------------------------------------------- the calls


async def first_habit(db, user: User):
    statement = select(Habit.id).where(Habit.user_id == user.id, Habit.deleted_at.is_(None)).order_by(Habit.id).limit(1)
    return await db.scalar(statement)


async def read(endpoint: str, db, user: User, habit_id=None) -> bytes:
    """One read through the ReadCache (which computes directly when the cache is off)."""
    service = AnalyticsService(db, user)
    if endpoint == "dashboard":
        return await service.cache.json("dashboard", (), service.dashboard)
    if endpoint == "analytics":
        return await service.cache.json("analytics", (8,), lambda: service.analytics_for(8))
    return await service.cache.json("calendar", (habit_id, 5), lambda: service.habit_calendar(habit_id, 5))


async def timed(sessions, call) -> float:
    async with sessions() as db:
        started = time.perf_counter()
        await call(db)
        return (time.perf_counter() - started) * 1000


# ---------------------------------------------------------------- latency


async def latency(sessions, groups: dict[str, list[User]]) -> None:
    habits = {}
    async with sessions() as db:
        for users in groups.values():
            for user in users:
                habits[user.id] = await first_habit(db, user)

    rows: list[tuple[str, str, list[float]]] = []
    for endpoint in ("dashboard", "analytics", "calendar"):
        for group, users in groups.items():
            first, compute, miss, hit = [], [], [], []
            for user in users:
                call = lambda db, u=user: read(endpoint, db, u, habits[u.id])  # noqa: E731
                settings.read_cache_enabled = False
                first.append(await timed(sessions, call))  # cold: first touch of this user's rows
                compute.append(await timed(sessions, call))  # warm
                settings.read_cache_enabled = True
                miss.append(await timed(sessions, call))  # nothing in Redis yet for this version
                hit.append(await timed(sessions, call))
            rows += [
                (f"{endpoint} {group}", "first read", first),
                (f"{endpoint} {group}", "compute", compute),
                (f"{endpoint} {group}", "cache miss", miss),
                (f"{endpoint} {group}", "cache hit", hit),
            ]

    # What a rollup table would replace, and what it would cost per check-in.
    for group, users in groups.items():
        stats_all, stats_one = [], []
        for user in users:
            async with sessions() as db:
                calendar = await SettingsService(db, user).calendar()
                query = StatsQuery(user_id=user.id, today=calendar.today, week_start=calendar.week_start)
                repository = StatsRepository(db)
                started = time.perf_counter()
                await repository.stats_for(query)
                stats_all.append((time.perf_counter() - started) * 1000)
                started = time.perf_counter()
                await repository.stats_for(query, [habits[user.id]])
                stats_one.append((time.perf_counter() - started) * 1000)
        rows += [(f"rollup {group}", "stats query", stats_all), (f"rollup {group}", "rollup write", stats_one)]

    for what, how, samples in rows:
        print(f"{what:<20} {how:<13} {percentiles(samples)}")


# ---------------------------------------------------------------- throughput


async def throughput(sessions, users: list[User], requests: int, concurrency: int) -> None:
    """Many dashboard reads at once (like a morning peak): requests per second, compute vs cache hits."""
    for cached in (False, True):
        settings.read_cache_enabled = cached
        if cached:  # fill the cache first: this run measures hits only
            for user in users:
                await timed(sessions, lambda db, u=user: read("dashboard", db, u))
        rng = random.Random(1)  # ONE generator: a new Random(1) per request would pick the same user 2,000 times
        queue = [rng.choice(users) for _ in range(requests)]
        latencies: list[float] = []

        async def worker():
            while queue:
                user = queue.pop()
                latencies.append(await timed(sessions, lambda db, u=user: read("dashboard", db, u)))

        started = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(concurrency)))
        elapsed = time.perf_counter() - started
        label = "cache hits" if cached else "compute"
        print(f"dashboard x{requests}, {concurrency} at once, {label:<10} {requests / elapsed:7.0f} req/s   {percentiles(latencies)}")


# ---------------------------------------------------------------- setup


async def pick_users(sessions, sample: int) -> dict[str, list[User]]:
    async with sessions() as db:
        counts = (await db.execute(text("SELECT user_id, count(*) AS n FROM habits GROUP BY user_id ORDER BY user_id"))).all()
        power_ids = [row.user_id for row in counts if row.n >= 15]
        normal_ids = [row.user_id for row in counts if row.n < 15]
        chosen = {"normal": random.Random(7).sample(normal_ids, min(sample, len(normal_ids))), "power": power_ids}
        found = await db.scalars(select(User).where(User.id.in_(chosen["normal"] + power_ids)))
        users = {user.id: user for user in found}
    return {group: [users[user_id] for user_id in ids] for group, ids in chosen.items()}


async def run(args) -> None:
    settings.redis_url = BENCH_REDIS
    await get_redis().flushdb()
    engine = create_db_engine(args.database_url)
    sessions = async_sessionmaker(bind=engine, expire_on_commit=False)
    groups = await pick_users(sessions, args.sample)
    if args.throughput:
        for group, users in groups.items():
            print(f"--- {group} users")
            await throughput(sessions, users, args.requests, args.concurrency)
    else:
        await latency(sessions, groups)
    await close_redis()
    await engine.dispose()


async def explain(database_url: str) -> None:
    """EXPLAIN (ANALYZE, BUFFERS) of the stats query for the user with the most check-ins."""
    from app.domain.streaks import RATE_WINDOW_DAYS, RATE_WINDOW_EXTRA_WEEKS, week_begin
    from app.repositories.stats_repository import STATS_SQL

    engine = create_db_engine(database_url)
    async with engine.connect() as connection:
        heaviest = await connection.scalar(
            text("SELECT user_id FROM habit_entries GROUP BY user_id ORDER BY count(*) DESC LIMIT 1")
        )
        today = date(2026, 12, 1)
        params = {
            "user_id": heaviest, "today": today, "this_week": week_begin(today, 1), "week_start": 1,
            "habit_ids": None, "rate_days": RATE_WINDOW_DAYS, "rate_extra_weeks": RATE_WINDOW_EXTRA_WEEKS,
        }  # fmt: skip
        for (line,) in await connection.execute(text("EXPLAIN (ANALYZE, BUFFERS) " + STATS_SQL.text), params):
            print(line)
    await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--sample", type=int, default=300, help="How many normal users to measure.")
    parser.add_argument("--explain", action="store_true")
    parser.add_argument("--throughput", action="store_true")
    parser.add_argument("--requests", type=int, default=2000)
    parser.add_argument("--concurrency", type=int, default=20)
    args = parser.parse_args()
    asyncio.run(explain(args.database_url) if args.explain else run(args))


if __name__ == "__main__":
    main()
