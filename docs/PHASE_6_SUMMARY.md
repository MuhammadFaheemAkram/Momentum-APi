# Phase 6: Analytics at Scale: Read Models, 2.6M Check-ins, Cache vs Rollups, Measured

## Phase Goal

Build the numbers the apps' Dashboard, Analytics and habit-detail screens show, defined **once** on the server. Then answer with measurements, not guesses: how fast is computing them on every read when the database holds millions of check-ins, and is a cache or rollup tables worth it?

## What Was Implemented

**Three read models** (`app/services/analytics_service.py`, `app/repositories/analytics_repository.py`). Each serves a screen that exists in the apps today; a subagent surveyed both apps' code first.

| Endpoint | For | Contents |
| --- | --- | --- |
| `GET /dashboard` | the home screen | today's due/done/rate, active habits, best current streak, **consistency**, the last 7 days |
| `GET /analytics?weeks=8` | Analytics / Insights | consistency, total completions, the last 30 days, best current and longest streak, most consistent habit, this week vs last (+ top habit), this month vs last, the last 7 days, the weekly trend, by category, per-habit streak rows |
| `GET /habits/{id}/calendar?weeks=5` | the habit heatmap | every day of whole weeks (the user's week start) as DONE / PARTIAL / SKIPPED / MISSED / PENDING / NOT_DUE / BEFORE_START / FUTURE, completions per week, the all-time total |

- **One consistency score:** the mean of every active habit's 30-day completion rate (weekly habits: 5 weeks). It uses Phase 2's rules, so skips are neutral. The apps had three formulas.
- **"Due" on a day:**
  - daily habits: every day;
  - weekday habits: their weekdays (a completion on another day counts as a bonus, due and done);
  - weekly habits: a day counts only when it was used;
  - skipped days: never due.

  So done ≤ due always holds.
- **Archived habits** are left out of rates and "today", but stay in completion counts (history). **Deleted** habits count nowhere.
- **Calendars with `generate_series`**: days without check-ins still appear (0).
- The weekly and monthly "reports" from the roadmap are part of `/analytics`. No screen needs a separate endpoint.

**The read cache** (`app/services/read_cache.py`, `app/core/redis.py`; Redis 8.12 via Homebrew)
- **Cache-aside** for `/dashboard` and `/analytics`: Redis stores the JSON **bytes**, so a hit skips the queries, the Python work and the serialization.
- **Version-key invalidation:** the key contains the user's Phase 4 change-counter version and their local date: `momentum:read:v1:<user>:dashboard::<version>:<date>`.
  - Any write (online, sync push, settings) and the user's midnight lead to a new key.
  - Nothing is ever deleted by hand; old entries expire (24 h TTL).
- The version is read **before** computing, so an entry can hold newer data than its key, never older.
- **Fails open:** with Redis down (0.2 s timeouts), reads are computed and a warning is logged.
- The calendar is **not** cached; the measurement below says why.

**Scale tooling**
- `scripts/seed_scale.py` builds a separate `momentum_bench_db` inside PostgreSQL with `generate_series` + `random()`: 10,000 users, 36,033 habits, **2,638,528 check-ins** in 26 s. It refuses any database whose name lacks "bench".
- `scripts/benchmark_reads.py`: p50/p95/p99 per endpoint and user group; cold vs warm; cache miss vs hit; the cost of a rollup's read and write sides; throughput under concurrency; `--explain`.

## Measurements (2.6M check-ins, laptop, services called directly)

Users: **normal** = a random 300 of the 99% (1–6 habits, up to 8 months); **power** = the 100 users with 15–20 habits and up to 3 years.

| Read | Group | Compute p50 / p95 | Cache hit p50 / p95 |
| --- | --- | --- | --- |
| dashboard | normal | 2.4 / 4.0 ms | 0.7 / 1.0 ms |
| dashboard | power | 22.6 / 32.2 ms | 1.1 / 1.9 ms |
| analytics | normal | 4.5 / 10.5 ms | 0.9 / 1.3 ms |
| analytics | power | 32.1 / 43.2 ms | 1.4 / 1.9 ms |
| calendar | both | 0.8–0.9 / ~0.95 ms | 0.46 / 0.5 ms (a **miss** costs 1.3 ms) |

- **Throughput,** 2,000 dashboard reads with 20 at a time: normal users 1,605 → **3,546 req/s** with cache hits; power users 320 (p95 92 ms) → **4,031 req/s** (p95 4.7 ms).
- **Where the time goes** (`EXPLAIN (ANALYZE, BUFFERS)`, the heaviest user, 12,518 check-ins): ~31 ms, all index scans, every page a buffer **hit**, no sequential scan. It's CPU: the streak query rebuilds ~13,000 day periods (18 habits × up to 3 years) and runs window functions over them. **No index helps**, because the cost grows with one user's history, not with the 2.6M-row table.
- **A rollup's two sides:**
  - the streak query alone is 0.9 ms (normal) and 23 ms (power), which is what a rollup table would remove from reads;
  - recomputing one habit's stats per check-in would add 0.4 ms (normal) and 2–7 ms (power) to every write.

## The Decision

| Option | Verdict |
| --- | --- |
| Compute on read | **Kept** as the source of truth: 99% of users get answers in 2–11 ms (p95) |
| Redis cache-aside, version keys | **Kept** for dashboard and analytics: 3–25× faster for repeated reads, 2–12× more throughput, invalidation is automatic |
| Cache for the calendar | **Dropped**: computing (0.9 ms) costs about as much as looking up |
| Incremental rollup tables | **Not built.** The cache already covers repeated reads. A rollup would only speed up the first read after a write, which takes ~23–43 ms for the 1% with years of history. Its costs: work on every check-in, a per-time-zone midnight job (streak grace and rate windows change with no write), and full recomputes after schedule edits or retroactive check-ins. **Revisit when** power users' first reads pass ~100 ms; start with "longest streak up to a checkpoint", the only part that needs all history. |

## Tests

286 tests, all passing, stable over repeated runs. New in this phase:

| File | Tests | What it proves |
| --- | --- | --- |
| `test_analytics.py` | 15 | dashboard and analytics numbers worked out by hand; weekday and weekly due rules; partial days; archived vs deleted; the user's midnight; week start; 304; per user; heatmap states, weeks and FUTURE days; 404/410/422 |
| `test_read_cache.py` | 9 | a second read comes from Redis (the computation spied on); a check-in, a sync push and a settings change make the old entry unreachable; midnight changes the key; per user; the calendar isn't cached; **Redis down = still correct** (fails open, warning); can be switched off |

Mutation checks: removing the version from the key fails 3 tests (stale after writes); removing the date fails 2 (stale after midnight). Tests use Redis database 15; the benchmark uses 14; dev uses 0.

## Verified on the Running Server

Demo login:
- **Dashboard:** 1 Dec in Karachi; 5 active habits; consistency 53; best streak "Read a Book" 15. The first read took 56 ms (cold server), **the second 2.1 ms with an identical body**, under one Redis key `…dashboard::88:2026-12-01`.
- **Analytics:** 58 completions, this week 4 vs 26, by category, the same consistency.
- **Calendar:** Drink Water's last weeks: the skipped 26 Nov, `PENDING` today.
- **ETag:** `If-None-Match` → 304.
- **Version keys:** a settings write gave a new key and a fresh computation (6.6 ms). The week start was restored; no errors in the server log.

## Problems Found and Fixed During This Phase

1. **`random()` ran once instead of once per user.** Inside `generate_series(1, 1 + random() * 6)` every user got exactly 5 habits (power users 19). It was caught by checking the seeded distribution before measuring anything. The fix draws the count as a column of each user's row first.
2. **The benchmark's first version favoured whichever endpoint ran second.** With 128 MB of `shared_buffers` and 716 MB of check-ins, the first call for a user pays to bring their rows into memory. The script now reports "first read" (cold) and "compute" (warm) separately.
3. **The throughput test hammered one user.** `random.Random(1).choice(...)` inside the loop made a new generator each time, so all 2,000 requests went to the same user. The fix uses one generator. This mattered because the cache result was suspiciously uniform.
4. **Two cache tests counted keys left by earlier tests.** They passed alone and failed in the full run. Each cache test now starts with an empty Redis database 15.
5. **Caching the calendar was measured and removed:** it saved 0.4 ms on a hit and cost 0.4 ms on a miss.

## Interview Notes

- *"Your analytics are slow, what do you do?"* Measure first: p50/p95 per user group, cold vs warm, `EXPLAIN (ANALYZE, BUFFERS)`. Here every page was a hit and every access an index scan; the cost was CPU proportional to one user's history, which no index can fix.
- *"Cache invalidation?"* Version keys: put a number that changes on every write (the per-user change counter) into the key. Nothing to delete, nothing to forget; old entries expire.
- *"Race between a write and caching?"* Read the version before computing: an entry may hold newer data than its version, never older.
- *"Redis goes down?"* Fail open with short timeouts: slower, never wrong. The cache is an optimization, not a dependency.
- *"Rollups vs cache?"* A cache helps repeated reads; rollups help every read but cost on every write, need jobs for time-based changes, and must handle retroactive edits. Choose by measured read/write patterns, and write down the trigger to revisit.
- *"Generating test data at scale?"* In the database (`generate_series`, `setseed`), not row by row from Python. Check the distribution before trusting any benchmark.
- *"Percentiles, not averages."* p95/p99 show the users who wait. Throughput under concurrency shows where the database CPU runs out (power users: 320 req/s computed vs ~4,000 cached).

## Learning Checklist

- [ ] Run `pytest tests/test_analytics.py -v` and check one expected number by hand
- [ ] `redis-cli -n 15 keys 'momentum:read:*'` after a test run: read a key and name each part
- [ ] Remove `{facts.version}` from the key in `read_cache.py`, run `pytest tests/test_read_cache.py`, explain the failures (then restore it)
- [ ] Create and seed the bench DB, then run `python -m scripts.benchmark_reads --database-url … --explain` and find the WindowAgg nodes
- [ ] Run the benchmark twice and explain why "first read" and "compute" differ
- [ ] `brew services stop redis`, open `/dashboard` in Swagger, and find the warning in the log (then start Redis again)
- [ ] Explain in two sentences why rollup tables were not built, and what would change that

## Next: Phase 7

Jobs, notifications and the data lifecycle:
- **arq on Redis** (vs Evently's hand-built PostgreSQL worker);
- the 21:00 daily summary **in each user's time zone** (DST-safe) and missed-habit nudges that respect the schedule;
- retries and dead letters;
- export as a streamed job; account deletion; reset progress;
- tombstone and `sync_mutations` purges with a retention rule.
