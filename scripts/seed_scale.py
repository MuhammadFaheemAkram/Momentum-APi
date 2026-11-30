"""
Phase 6: a BIG database for measuring the read models. Generated INSIDE
PostgreSQL with generate_series + random(), so a few million rows take
about a minute (row-by-row INSERTs from Python would take an hour).

    psql -h localhost -d postgres -c "CREATE DATABASE momentum_bench_db OWNER momentum_api_user"
    DATABASE_URL=postgresql+asyncpg://.../momentum_bench_db alembic upgrade head
    python -m scripts.seed_scale --database-url postgresql+asyncpg://.../momentum_bench_db

What it makes (with --users 10000):
  - 10,000 users in 5 time zones; 30% start their week on Sunday
  - 99% "normal" users: 1-6 habits, started 2 weeks to 8 months ago
  - 1% "power" users: 15-20 habits, started 1 to 3 years ago
  - habits: 60% daily, 25% weekdays, 15% "N per week"; some need several
    times a day; 8% archived
  - check-ins on every due day with the user's own diligence (20-95%),
    3% skips, a few partial days, bonus days, weekly habits' chosen days
  => about 36,000 habits and 2.6 million habit_entries (~26 s on a laptop)

Versions follow Phase 4's rule (unique and increasing per user, counter
after the last), so the cache's version keys work as in production.

SAFETY: refuses any database whose name doesn't contain "bench", so it can
never fill your dev database (or the demo account) with fake users.
"""

import argparse
import asyncio
import time
from datetime import date

from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.core.database import create_db_engine

STEPS = [
    (
        "users",
        """
        CREATE TEMP TABLE bench_users AS
        SELECT gen_random_uuid() AS id, n,
               n % 100 = 0 AS power,
               0.2 + random() * 0.75 AS diligence,
               (ARRAY['Asia/Karachi', 'Europe/London', 'America/New_York', 'Asia/Tokyo', 'UTC'])[1 + floor(random() * 5)::int] AS tz,
               CASE WHEN random() < 0.3 THEN 7 ELSE 1 END AS week_start,
               -- Drawn HERE, one per user row. Written inside generate_series(1, ...)
               -- below, random() ran ONCE for the whole query: every user got 5.
               CASE WHEN n % 100 = 0 THEN 15 + floor(random() * 6)::int ELSE 1 + floor(random() * 6)::int END AS habit_count
        FROM generate_series(1, :users) AS n;

        INSERT INTO users (id, email, full_name, hashed_password)
        SELECT id, 'bench' || n || '@example.com', 'Bench user ' || n, 'not-a-real-hash' FROM bench_users;

        INSERT INTO user_settings (user_id, time_zone, week_start, version)
        SELECT id, tz, week_start, 1 FROM bench_users;
        """,
    ),
    (
        "habits",
        """
        CREATE TEMP TABLE bench_habits AS
        SELECT id, user_id, diligence, h_n, kind,
               CASE WHEN kind = 'WEEKDAYS'
                    THEN (ARRAY['{1,3,5}', '{1,2,3,4,5}', '{2,4}', '{6,7}', '{1,2,4,6}'])[1 + floor(r_days * 5)::int]::smallint[]
               END AS weekdays,
               CASE WHEN kind = 'WEEKLY_TARGET' THEN 2 + floor(r_days * 4)::int END AS weekly_target,
               CASE WHEN r_target < 0.8 THEN 1 ELSE 2 + floor(r_target * 10)::int % 7 END AS target_per_day,
               CAST(:today AS date) - CASE WHEN power THEN 365 + floor(r_start * 730)::int
                                           ELSE 14 + floor(r_start * 226)::int END AS start_date,
               r_archived < 0.08 AS archived,
               (ARRAY['HEALTH', 'FITNESS', 'LEARNING', 'PRODUCTIVITY', 'READING', 'FINANCE', 'PERSONAL'])[1 + floor(r_category * 7)::int] AS category
        FROM (
            SELECT gen_random_uuid() AS id, u.id AS user_id, u.diligence, u.power, h_n,
                   CASE WHEN r_kind < 0.6 THEN 'DAILY' WHEN r_kind < 0.85 THEN 'WEEKDAYS' ELSE 'WEEKLY_TARGET' END AS kind,
                   r_days, r_target, r_start, r_archived, r_category
            FROM bench_users u
            CROSS JOIN LATERAL generate_series(1, u.habit_count) AS h_n
            CROSS JOIN LATERAL (SELECT random() AS r_kind, random() AS r_days, random() AS r_target,
                                       random() AS r_start, random() AS r_archived, random() AS r_category
                                WHERE h_n IS NOT NULL) AS r
        ) AS drawn;

        INSERT INTO habits (id, user_id, title, category, schedule_kind, weekdays, weekly_target,
                            target_per_day, start_date, archived_at, version)
        SELECT id, user_id, 'Habit ' || h_n, category::habit_category, kind::schedule_kind, weekdays,
               weekly_target, target_per_day, start_date,
               CASE WHEN archived THEN now() END,
               1 + row_number() OVER (PARTITION BY user_id ORDER BY h_n)
        FROM bench_habits;
        """,
    ),
    (
        "check-ins",
        """
        INSERT INTO habit_entries (habit_id, local_date, user_id, status, count, version)
        SELECT habit_id, day, user_id, status::entry_status,
               CASE WHEN status = 'SKIPPED' THEN 0
                    WHEN target_per_day > 1 AND r_count < 0.1 THEN 1 + floor(r_count * 10 * (target_per_day - 1))::int
                    ELSE target_per_day END,
               100 + row_number() OVER (PARTITION BY user_id ORDER BY day, habit_id)
        FROM (
            SELECT h.id AS habit_id, h.user_id, d::date AS day, h.target_per_day, r.r_count,
                   CASE
                       WHEN h.kind = 'DAILY' OR (h.kind = 'WEEKDAYS' AND CAST(extract(isodow FROM d) AS int) = ANY(h.weekdays)) THEN
                           CASE WHEN r.r_status < 0.03 THEN 'SKIPPED'
                                WHEN r.r_status < 0.03 + h.diligence * 0.97 THEN 'DONE' END
                       WHEN h.kind = 'WEEKLY_TARGET' THEN
                           CASE WHEN r.r_status < h.diligence * h.weekly_target / 7.0 THEN 'DONE' END
                       ELSE CASE WHEN r.r_status < 0.02 THEN 'DONE' END   -- a bonus day
                   END AS status
            FROM bench_habits h
            CROSS JOIN LATERAL generate_series(h.start_date, CAST(:today AS date), interval '1 day') AS d
            CROSS JOIN LATERAL (SELECT random() AS r_status, random() AS r_count WHERE d IS NOT NULL) AS r
        ) AS days
        WHERE status IS NOT NULL;
        """,
    ),
    (
        "counters",
        """
        INSERT INTO user_change_counters (user_id, last_version)
        SELECT u.id, greatest(1, coalesce((SELECT max(version) FROM habits WHERE user_id = u.id), 0),
                                 coalesce((SELECT max(version) FROM habit_entries WHERE user_id = u.id), 0))
        FROM bench_users u;
        """,
    ),
    ("analyze", "ANALYZE"),
]


async def seed(database_url: str, users: int, today: date) -> None:
    engine = create_db_engine(database_url)
    async with engine.begin() as connection:
        if await connection.scalar(text("SELECT count(*) FROM users WHERE email LIKE 'bench%@example.com'")):
            raise SystemExit("This database already has bench users. Recreate it to seed again.")
        await connection.execute(text("SELECT setseed(0.42)"))  # the same random numbers on every run
        for name, sql in STEPS:
            started = time.perf_counter()
            for statement in [part for part in sql.split(";") if part.strip()]:
                await connection.execute(text(statement), {"users": users, "today": today})
            print(f"{name:<10} {time.perf_counter() - started:6.1f} s")
    async with engine.connect() as connection:
        for table in ("users", "habits", "habit_entries"):
            count = await connection.scalar(text(f"SELECT count(*) FROM {table}"))  # noqa: S608 (fixed names)
            print(f"{table:<14} {count:>10,}")
    await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--users", type=int, default=10_000)
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    args = parser.parse_args()
    if "bench" not in (make_url(args.database_url).database or ""):
        raise SystemExit("Refusing: the database name must contain 'bench' (this script adds thousands of fake users).")
    asyncio.run(seed(args.database_url, args.users, args.today))


if __name__ == "__main__":
    main()
