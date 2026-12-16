# Momentum API

Backend for the **Momentum** habit and productivity apps:
- Android: `~/AndroidStudioProjects/Momentum`
- iOS: `~/BitFuse/iOS/Momentum`

This is the fourth backend in the learning path:
- **Movie Explorer:** first FastAPI app.
- **SpendWise:** sync FastAPI.
- **Evently:** async FastAPI: the event loop, races on shared rows, idempotency keys, an outbox, SSE.
- **Momentum:** async again, built around **offline-first two-way sync**. The phone works for days without a network, two devices edit the same habits, and everything has to converge. Also: calendar correctness (local dates, time zones, DST), analytics on a million rows, Redis + arq, and Docker run for real.

## Status

| Phase | | |
| --- | --- | --- |
| 1 | Foundation, auth, settings with time zone, habits with **client-generated ids**, the schedule model, the **time lab** | ✅ Done ([summary](docs/PHASE_1_SUMMARY.md)) |
| 2 | Check-ins and streaks: schedule-aware rules, **gaps-and-islands SQL** checked against Python with **Hypothesis**, `/today` | ✅ Done ([summary](docs/PHASE_2_SUMMARY.md)) |
| 3 | Routines with **fractional indexing**, goals in **period windows**, an **achievement rules engine** (exactly-once unlocks, backfill), search | ✅ Done ([summary](docs/PHASE_3_SUMMARY.md)) |
| 4 | Sync I: per-user change counter, **the commit-order gap**, `GET /sync/changes`, ETag/304 and If-Match/412 | ✅ Done ([summary](docs/PHASE_4_SUMMARY.md)) |
| 5 | Sync II: `POST /sync/push`, **exactly-once mutations**, a **three-way field merge** with rules per type, the **convergence harness** | ✅ Done ([summary](docs/PHASE_5_SUMMARY.md)) |
| 6 | Analytics at scale: dashboard, analytics, heatmap; **2.6M seeded check-ins**, EXPLAIN, **Redis cache with version keys** vs rollups, measured | ✅ Done ([summary](docs/PHASE_6_SUMMARY.md)) |
| 7 | Jobs with **arq on Redis**: 21:00 **in each user's zone** (DST-safe), nudges, badge pushes, retries and dead letters; streamed export, account deletion, reset, purges with a **sync horizon** | ✅ Done ([summary](docs/PHASE_7_SUMMARY.md)) |
| 8 | Production: **Docker Compose run for real** on Colima, `/ready`, **Prometheus metrics** (multiprocess), graceful worker shutdown, a **sync load test** (90 devices, all converge), a **backup and restore drill** with a new sync epoch | ✅ Done ([summary](docs/PHASE_8_SUMMARY.md)) |
| 9 | Android app 8A: auth, Room v2 + **outbox**, the **sync engine** in WorkManager; two devices offline converge (verified live) | ✅ Done (Android `docs/PHASE_8A_SUMMARY.md`, branch `feature/api-binding`) |
| 10 | Android app 8B: this API's read models cached with **ETags** (304s), settings synced, notifications, search, another device's edits on app open; the first real Room migration, verified by a live 8A → 8B update | ✅ Done (Android `docs/PHASE_8B_SUMMARY.md`) |
| 11 | iOS app 8A: auth (Keychain), SwiftData v2 + **outbox**, the **sync engine**; login download, offline edit and another device's edit verified live (`compare_ios` CONVERGED) | ✅ Done (iOS `docs/PHASE_8A_SUMMARY.md`, branch `feature/api-binding`) |
| 12 | iOS app 8B: this API's read models cached with **ETags** (304s), account settings synced, the inbox, search; a real 8A → 8B update with an unsent edit; two devices' offline goal increments merged (8 + 1 + 2 = 11) | ✅ Done, in review (iOS `docs/PHASE_8B_SUMMARY.md`) |

The full plan, with the reasons for each decision: [docs/ROADMAP.md](docs/ROADMAP.md).
Concepts explained: [docs/LEARNING_NOTES.md](docs/LEARNING_NOTES.md).

## Tech Stack

The same as Evently: FastAPI (`async def`), SQLAlchemy 2 `AsyncSession` + asyncpg, async Alembic, Pydantic v2 (camelCase JSON), pytest + pytest-asyncio + `httpx.AsyncClient`, Argon2id, JWT + rotating refresh tokens.

Phase 2 added Hypothesis (property-based tests), Phase 6 Redis (`redis.asyncio`, the read cache), Phase 7 **arq** (jobs and cron on Redis), Phase 8 **prometheus-client** and **Docker Compose on Colima**.

## Project Structure

```text
momentum-api/
├── app/
│   ├── main.py                 ← app, lifespan, routers (lab only when LAB_ENABLED)
│   ├── core/
│   │   ├── clock.py            ← THE clock: every "now" comes from here (tests freeze it)
│   │   ├── local_time.py       ← instants ↔ local dates, DST gaps and folds
│   │   ├── versions.py         ← per-user change counter + the before_flush hook (Phase 4); lock_counter (Phase 5)
│   │   ├── http_cache.py       ← ETag/304 and If-Match/412 (Phase 4)
│   │   ├── redis.py            ← one shared Redis client, short timeouts (Phase 6)
│   │   ├── queue.py            ← the API's best-effort enqueue (arq) (Phase 7)
│   │   ├── push.py             ← the push client (from Evently) (Phase 7)
│   │   ├── metrics.py          ← Prometheus counters/histograms, multiprocess mode (Phase 8)
│   │   └── ...                 ← config, async database (+ save(): who commits, Phase 5), errors, logging, middleware, security, rate limits (from Evently)
│   ├── domain/                 ← pure rules: streaks, ranks (fractional indexing), goal windows, achievements, the three-way merge
│   ├── models/                 ← users, settings, habits, entries, routines (+ items, checks), goals (+ progress), achievements, change counters, sync mutations
│   ├── schemas/                ← JSON shapes; the habit schedule is a discriminated union
│   ├── repositories/           ← async queries; stats_repository.py = streaks in ONE SQL query; analytics_repository.py = generate_series calendars; synced_repository.py = generic create-or-replace
│   ├── services/               ← auth, settings, habits, check-ins + today, routines, goals, achievements, search, sync (pull) + push, analytics + read_cache (Phase 6)
│   ├── jobs/                   ← Phase 7: worker.py (arq settings), notifications.py (schedule, dispatch, deliver), lifecycle.py (export, deletion, purge)
│   ├── fakes/push_provider.py  ← a fake FCM/APNs on port 8005 (from Evently)
│   ├── lab/time_lab.py         ← both apps' date bugs, reproduced
│   └── api/routes/             ← auth, settings, habits, entries, today, routines, goals, achievements, search, sync, me, lab; health.py = /health, /ready, /metrics
├── alembic/                    ← migrations (async env.py)
├── scripts/
│   ├── seed_demo_data.py       ← demo@momentum.app: 5 habits, 2 weeks of check-ins, 2 routines, 3 goals
│   ├── backfill_achievements.py ← unlock badges users already earned (after adding a badge)
│   ├── seed_scale.py           ← 10,000 users / 2.6M check-ins in a separate *bench* database (Phase 6)
│   ├── benchmark_reads.py      ← p50/p95, cold vs warm, cache miss vs hit, rollup costs, throughput, EXPLAIN
│   ├── load_sync.py            ← sync load test: many devices push + pull, then must equal a fresh download (Phase 8)
│   ├── keepalive_race.py       ← reproduces the keep-alive race the load test found (Phase 8)
│   ├── backup_drill.sh         ← pg_dump, restore into a new DB, compare every table (Phase 8)
│   ├── after_restore.py        ← the last step of any restore: a new sync epoch (Phase 8)
│   ├── compare_phone.py        ← the Android app's Room database vs a fresh download (Android 8A)
│   └── compare_ios.py          ← the iOS simulator app's SwiftData store vs a fresh download (iOS 8A)
├── tests/                      ← 343 async tests (incl. Hypothesis: streaks, merge rules, the convergence harness)
├── Dockerfile, .dockerignore   ← one image for api, worker, migrate, push (Phase 8)
├── docker-compose.yml          ← db, redis, migrate, api (2 processes), worker, push (Phase 8)
├── deploy/ec2/                  ← AWS EC2: setup_server.sh, deploy.sh, run.sh, systemd units (API + worker), Nginx files, secrets template
└── docs/                       ← ROADMAP, LEARNING_NOTES, PHASE_N_SUMMARY, DEPLOY_EC2
```

## Setup

Requirements: Python 3.11+ (3.15 used), PostgreSQL (Postgres.app), Redis (`brew install redis`, Phase 6). Start Postgres.app first (`open -a Postgres`) and Redis (`brew services start redis`; without it the API still works, only uncached).

1. Create the database user and databases in `psql -h localhost -d postgres`:

   ```sql
   CREATE ROLE momentum_api_user WITH LOGIN PASSWORD 'choose-a-password';
   CREATE DATABASE momentum_db OWNER momentum_api_user;
   CREATE DATABASE momentum_test_db OWNER momentum_api_user;
   ```

2. Create `.env` from the example and put the password in both URLs:

   ```bash
   cp .env.example .env
   ```

3. Install, migrate, seed:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements-dev.txt
   alembic upgrade head
   python -m scripts.seed_demo_data
   ```

4. Run:

   ```bash
   fastapi dev app/main.py --port 8004
   ```

   Open http://127.0.0.1:8004/docs and "Authorize" as `demo@momentum.app` with the `DEMO_USER_PASSWORD` from `.env`.

## Common Commands

| Task | Command |
| --- | --- |
| Run the API | `fastapi dev app/main.py --port 8004` |
| Run the tests | `pytest` |
| Seed the demo login (safe to repeat) | `python -m scripts.seed_demo_data` |
| A new habit id for Swagger | `python3 -c "import uuid; print(uuid.uuid4())"` |
| The time lab | http://127.0.0.1:8004/docs → "Lab" (needs `LAB_ENABLED=true`) |
| SQL vs Python streaks, with statistics | `pytest tests/test_streak_equivalence.py --hypothesis-show-statistics` |
| A deep convergence run (2,000 random histories) | `SYNC_EXAMPLES=2000 pytest tests/test_convergence.py` |
| Start Redis (the read cache and the job queue) | `brew services start redis` |
| Run the worker (jobs + cron), next to the API | `arq app.jobs.worker.WorkerSettings` |
| Run the fake push provider (port 8005) | `uvicorn app.fakes.push_provider:app --port 8005` |
| What the fake provider "delivered" | `curl http://127.0.0.1:8005/v1/messages` |
| Benchmark the read models (bench DB, see PHASE_6_SUMMARY) | `python -m scripts.benchmark_reads --database-url <bench url>` |
| Unlock already-earned badges | `python -m scripts.backfill_achievements` |
| **Everything in Docker** (once per boot: `colima start --cpu 4 --memory 6`) | `docker compose up --build -d`, then `docker compose ps` |
| Seed the demo login in Docker | `docker compose run --rm migrate python -m scripts.seed_demo_data` |
| Logs / stop | `docker compose logs -f api worker` / `docker compose down` (data stays in volumes) |
| Readiness and metrics | `curl localhost:8004/ready`, `curl localhost:8004/metrics` |
| Sync load test, inside the Docker network | `docker compose run --rm --no-deps migrate python -m scripts.load_sync --base-url http://api:8004` |
| Backup and restore drill | `./scripts/backup_drill.sh` |
| Does the emulator's app hold exactly the server's rows? (Android 8A) | `python -m scripts.compare_phone` |
| Does the iOS simulator's app hold exactly the server's rows? (iOS 8A) | `python -m scripts.compare_ios` |
| Check for unused imports | `python -m pyflakes app tests scripts` |
| New migration | `alembic revision --autogenerate -m "describe change"` (then check it, especially enum types and CHECKs) |
| Apply migrations | `alembic upgrade head` |
| Models and DB in sync? | `alembic check` |

Ports: 8000 Movie, 8001 SpendWise, 8002 Evently, 8003 Evently's fake push provider, **8004 Momentum**, **8005 Momentum's fake push provider**.

## Deployment (AWS EC2)

Runs on the same EC2 instance as SpendWise and the other APIs: one Nginx site with HTTPS, one path per API. This API lives at **`https://<domain>/momentum/`**, as the `momentum-api` systemd service on `127.0.0.1:8004`, with the arq worker as `momentum-worker` and the server's own Redis. One-time setup is `deploy/ec2/setup_server.sh`; after that every deploy is one command from your Mac:

```bash
ssh spendwise-ec2 'sudo bash /opt/momentum/momentum-api/deploy/ec2/deploy.sh'
```

Steps, the Neon URL change for asyncpg, and what runs compared with docker-compose.yml: **[docs/DEPLOY_EC2.md](docs/DEPLOY_EC2.md)**.

## Reading Order for Phase 8

1. `docs/PHASE_8_SUMMARY.md`, then `docs/LEARNING_NOTES.md` sections 64–70
2. `Dockerfile` + `docker-compose.yml`: one image, five services, start-up order, the connection budget
3. `app/api/routes/health.py` + `app/core/metrics.py` + `tests/test_ops.py`: liveness vs readiness, metrics and their labels
4. `app/jobs/worker.py` (GRACEFUL SHUTDOWN) + `app/jobs/lifecycle.py` (`build_export`) + `tests/test_worker.py`
5. `scripts/load_sync.py` and `scripts/keepalive_race.py`: what the load test checks, and the bug it found
6. `scripts/backup_drill.sh` + `app/core/versions.py` (`start_new_sync_epoch`): why a restore is a sync event

## Reading Order for Phase 7

1. `docs/PHASE_7_SUMMARY.md`, then `docs/LEARNING_NOTES.md` sections 55–63
2. `app/models/notification.py`: why the outbox stays next to a queue
3. `app/jobs/notifications.py` + `tests/test_scheduling.py`: one query for every time zone, DST
4. the same file + `tests/test_delivery.py`: dispatch, deliver, retries, the dead letter
5. `app/jobs/lifecycle.py` + `app/services/me_service.py` + `tests/test_lifecycle.py`: export, deletion, reset, purge and the sync horizon
6. `app/jobs/worker.py` + `tests/test_worker.py`: arq itself, and the real start-up

## Reading Order for Phase 6

1. `docs/PHASE_6_SUMMARY.md` (the measurements and the decision), then `docs/LEARNING_NOTES.md` sections 47–54
2. `app/repositories/analytics_repository.py`: the "due" rules and `generate_series` calendars
3. `app/services/analytics_service.py` + `tests/test_analytics.py`: one consistency score, the heatmap states
4. `app/services/read_cache.py` + `tests/test_read_cache.py`: version keys, the order, failing open
5. `scripts/seed_scale.py` and `scripts/benchmark_reads.py`: how the numbers were made

## Reading Order for Phase 5

1. `docs/PHASE_5_SUMMARY.md`, then `docs/LEARNING_NOTES.md` sections 39–46
2. `app/domain/merge.py` + `tests/test_merge.py`: base / mine / theirs, and the resolvers
3. `app/models/sync_mutation.py`: why a retried push applies nothing twice
4. `app/core/database.py` (`save`): who commits when a push wraps many changes
5. `app/services/push_service.py` + `tests/test_push.py`: one push step by step, the rules per type, the two races
6. `tests/test_convergence.py`: two simulated phones, random offline histories, five properties

## Reading Order for Phase 4

1. `docs/PHASE_4_SUMMARY.md`, then `docs/LEARNING_NOTES.md` sections 30–38
2. `tests/test_commit_order_gap.py`: the bug, then the fix, in two real transactions
3. `app/core/versions.py`: the counter and the `before_flush` hook
4. the Phase 4 migration in `alembic/versions/`: renumbering with `row_number()`
5. `app/services/sync_service.py` + `tests/test_sync.py`: the feed, snapshots, paging
6. `app/core/http_cache.py` + `tests/test_conditional.py`: 304 and 412

## Reading Order for Phase 3

1. `docs/PHASE_3_SUMMARY.md`, then `docs/LEARNING_NOTES.md` sections 21–29
2. `app/domain/ranks.py` + `tests/test_ranks.py`: fractional indexing
3. `app/models/routine.py` (`COLLATE "C"`) + `app/services/routine_service.py` (move) + `tests/test_routines.py`
4. `app/models/goal.py` + `app/domain/periods.py` + `app/services/goal_service.py`: windows instead of resets
5. `app/domain/achievements.py` + `app/services/achievement_service.py` + `tests/test_achievements.py`: the engine, exactly once, backfill
6. `app/services/search_service.py`: ILIKE and escaping

## Reading Order for Phase 2

1. `docs/PHASE_2_SUMMARY.md`, then `docs/LEARNING_NOTES.md` sections 13–20
2. `app/domain/streaks.py` + `tests/test_streak_rules.py`: the rules, with one example each
3. `app/repositories/stats_repository.py`: the same rules as gaps and islands in SQL
4. `tests/test_streak_equivalence.py`: Hypothesis comparing the two
5. `app/models/habit_entry.py`: the natural key
6. `app/services/entry_service.py` + `tests/test_entries.py`: the habit lock, "latest date on Earth", travel and DST

## Reading Order for Phase 1

1. `docs/PHASE_1_SUMMARY.md`, then `docs/LEARNING_NOTES.md` (all of Phase 1)
2. `app/core/local_time.py`: instants vs local dates, DST
3. `app/lab/time_lab.py` + `tests/test_time_lab.py`: the apps' bugs, proved
4. `app/models/base.py` (`SyncColumnsMixin`) and `app/models/habit.py`: client ids, versions, tombstones, the CHECK and its NULL trap
5. `app/schemas/habit.py`: the schedule as a sealed type; PUT vs PATCH
6. `app/repositories/habit_repository.py` + `app/services/habit_service.py`: create-or-replace and its race
7. `tests/test_habits.py`: every rule, including the known "lost update" gap
