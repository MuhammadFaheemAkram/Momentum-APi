# Phase 8: Production (Docker Compose for Real, Metrics, Load, Backups)

## Phase Goal

Run the backend the way it would run on a server, and prove it holds up:
- everything in containers, **run for real** on Colima (Evently's Compose file was never run);
- readiness and Prometheus metrics;
- a worker that shuts down without losing work;
- a **sync load test** that checks correctness under real concurrency;
- a backup that has actually been **restored**.

## What Was Implemented

**Containers** (`Dockerfile`, `.dockerignore`, `docker-compose.yml`)

| Service | What it runs |
| --- | --- |
| `db` | PostgreSQL 18, no published port |
| `redis` | Redis 8 with AOF (the queue survives a restart) |
| `migrate` | `alembic upgrade head`, then exits; `api` and `worker` wait for it (`service_completed_successfully`) |
| `api` | Uvicorn, **2 processes**, port 8004; its healthcheck calls `/ready` |
| `worker` | `arq app.jobs.worker.WorkerSettings`, a smaller pool (5 + 5) |
| `push` | the fake push provider, port 8005 |

How it's set up:
- **One image** for all four app services; only `migrate` builds it.
- **One shared volume** for exports: the worker writes, the API serves.
- `exec uvicorn`, so Uvicorn is PID 1 and gets SIGTERM.
- A non-root user.
- **Connection budget:** 2 × 20 + 10 = 50 of PostgreSQL's 100.
- **Secrets** come from `.env` (`${VAR:?}` refuses to start without them); `.env` stays out of the image.

**Operations endpoints** (`app/api/routes/health.py`)

| Endpoint | Answers |
| --- | --- |
| `GET /health` | **liveness**: always 200, so the container is never restarted for a database outage |
| `GET /ready` | **readiness**: 200 `ready`; 200 `degraded` if Redis is down (everything Redis does fails open); **503 `not_ready`** if PostgreSQL is down |
| `GET /metrics` | Prometheus text; optional `METRICS_TOKEN` (Bearer) |

**Metrics** (`app/core/metrics.py`)
- **HTTP:** `momentum_http_requests_total{method,route,status}` and the latency histogram `momentum_http_request_duration_seconds`. The label is the route **template**; 404s are labelled `unmatched`.
- **Sync:** `momentum_sync_push_mutations` (batch size), `momentum_sync_push_results_total{status,replayed}`, `momentum_sync_pull_changes`.
- **Cache:** `momentum_read_cache_total{result=hit|miss|error}`.
- **Live gauges, measured at scrape time:**
  - `momentum_queue_jobs` (arq's queue in Redis);
  - `momentum_notifications_due`;
  - `momentum_notifications_lag_seconds` (alert on it: the worker is down or stuck);
  - `momentum_exports{status}`.
- **Multiprocess mode** (`PROMETHEUS_MULTIPROC_DIR`, API only): the counts of both Uvicorn processes are added up.

**Graceful worker shutdown** (`app/jobs/worker.py`, `app/jobs/lifecycle.py`)
- `job_completion_wait = WORKER_SHUTDOWN_WAIT_SECONDS` (25 s). On SIGTERM the worker takes no new jobs, lets the running ones finish, and only then cancels.
- Compose's `stop_grace_period: 40s` is longer than that wait.
- `build_export` catches `CancelledError`: it puts the export back to PENDING (`asyncio.shield`) and removes the partial file, so arq's retry starts it again.

**Sync fix: `GET /sync/changes?bootstrap=true`.** A new device sends it on the next pages of its first download (see Problems, 1).

**Restore step** (`app/core/versions.py: start_new_sync_epoch`, `scripts/after_restore.py`):
- every counter jumps 1,000,000,000 ahead, and the purge horizon is placed there;
- so every phone's old cursor gets 409 and the phone re-downloads;
- no version number is ever reused.

**Scripts:**
- `load_sync.py`: the load test;
- `keepalive_race.py`: the race the load test found;
- `backup_drill.sh`: backup and restore drill;
- `after_restore.py`: the last step of any restore.

**Other:**
- `prometheus-client==0.26.0`;
- `pull_everything` in the tests now sends `bootstrap=true` like the apps will.
- No migration was needed.

## Tests

343 tests, all passing, twice in a row. New in this phase:

| File | Tests | What it proves |
| --- | --- | --- |
| `test_ops.py` | 10 | `/ready`: ready, Redis down → degraded 200, PostgreSQL down → 503 (and `/health` still 200); metrics by route template, never ids, scanners → `unmatched`; push sizes/results incl. replays; live gauges (due notifications, lag, exports, queue); the metrics token; after a restore every old cursor (older, equal, **ahead**) → 409; a paged re-download works and new versions are never reused; **without the new epoch a restore silently loses changes** (the reason for the step) |
| `test_worker.py` | +2 (and 1 → 10) | a cancelled export goes back to PENDING and re-runs; **SIGTERM lets the running job finish** (with arq's default the same test gives `(0, 0, 1)`: cancelled and retried); **every entry point imports first in a fresh process** (app, worker, push provider, all 7 scripts) |
| `test_lifecycle.py` | +1 | a new device pages its first download after a purge (409 on page 2 before the fix) |

## Measured on Colima (4 CPUs, 6 GB)

**Metrics with 2 processes:** 100 requests, each on a new connection, then 8 scrapes.

| | Every scrape showed |
| --- | --- |
| Without multiprocess mode | **87**: the scrapes kept reaching one process, so the other's 13 were invisible |
| With it | **100** |

**Sync load test:** 30 accounts × 3 devices, each device editing the same 3 habits; 60 s; think time 0–0.2 s.

| Run | Requests/s | Push p50 / p95 / p99 (client) | Errors | Converged |
| --- | --- | --- | --- | --- |
| From the Mac, through Colima's port forwarding | 155 | 366 / 1,803 / 2,726 ms | 1 dropped connection | 90 of 90 |
| Inside the Docker network | 323 | 205 / 660 / 1,118 ms | 1 dropped | 90 of 90 |
| Inside, 4 API processes | 277 | 236 / 854 / 1,371 ms | 2 dropped (retried) | 90 of 90 |
| **Inside, 2 processes, keep-alive fixed** | **345** | **214 / 476 / 871 ms** | **none** | **90 of 90** |

What the numbers say:
- **Final run:**
  - 20,847 requests and 24,861 mutations;
  - server-side push p50 188 ms / p95 462 ms;
  - 3,216 conflicts resolved by the merge rules (FIELDS 1,836, CHANGED_SINCE 723, DELETED 657).
- **Two thirds of the first run's latency was outside the API.** The server measured push p95 469 ms while the client saw 1,803 ms. The rest was Colima's port forwarding and the client.
- **The limit is API CPU:**
  - the API sat at 209% (both processes busy) while PostgreSQL used 57%;
  - **4 processes did not help**, because the load generator needed a full core (92%) on the same 4 CPUs.
  - So the default stays 2 (`API_WORKERS=4 docker compose up -d` to try more).
- **Every run converged:** each device's copy equals a fresh download. That's the commit-order gap fix (Phase 4) and the merge (Phase 5) under real concurrency, across 2 processes.

**Shutdown:** `docker compose stop` took 0.8 s for `api` and 0.3 s for `worker`, both exit 0 (no 10 s SIGKILL). The worker logged "wait complete … 0 ongoing to cancel".

**Across containers:**
- an export was READY in 0.3 s: written by the worker, downloaded from the API (13,178 bytes);
- the demo's summary push went worker → `push` container in about a minute (then removed again);
- all 120 load-test accounts were deleted by the worker.

## Backup and Restore

**The drill** (`./scripts/backup_drill.sh`): `pg_dump -Fc` (48 KB, under 1 s), then a restore into `momentum_restore` (1 s), then:
- 18 tables with identical row counts;
- the same migration (`44a2fae21e3b`);
- the new sync epoch applied to the copy;
- the copy dropped.

**The real thing,** run on the live Compose database:

1. A phone synced (`since=65`).
2. A habit was created **after** the backup, and the phone synced again.
3. The live database was restored. End to end: **9 s**.

```bash
docker compose stop api worker
docker compose exec -T db dropdb -U momentum_api_user --force momentum_db
docker compose exec -T db createdb -U momentum_api_user momentum_db
docker compose exec -T db pg_restore -U momentum_api_user -d momentum_db --no-owner --exit-on-error < backups/<file>.dump
docker compose run --rm --no-deps migrate alembic upgrade head          # if the backup is older than the code
docker compose run --rm --no-deps migrate python -m scripts.after_restore
docker compose up -d --wait api worker
```

4. **What the phone saw:**
   - its next sync got **409 SYNC_RESET_REQUIRED**;
   - the re-download (pages of 20 with `bootstrap=true`) had 64 rows, `nextSince=1000000064`, and the lost habit was **gone**;
   - a new write got version **1,000,000,065**.

**What a restore loses:**
- **everything after the dump** (RPO = the time since the last backup). WAL archiving (point-in-time recovery) would shrink it to seconds; not built here;
- **refresh tokens issued after the dump:** those users log in again.

## Problems Found and Fixed During This Phase

1. **Phase 7 bug: a new device couldn't page its first download after a purge.**
   - **Cause:** purged tombstones have higher versions than old live rows, so the cursor after page 1 was below `purged_version`. Page 2 got 409, the device restarted at 0, and looped forever.
   - **Found** while designing the restore step, which would have triggered it for every account with more than one page.
   - **Fix:** `bootstrap=true` on continuation pages skips the horizon check. A device that started at 0 after the purge can't hold purged rows.
2. **Restores reuse version numbers.**
   - The restored counters go back, so new writes get versions the phones already saw, and a phone silently skips them. A test shows `200 []` for a change made after the "restore".
   - **Fix:** `after_restore.py` (a new sync epoch). It also makes old Redis cache keys unreachable.
3. **Phase 7's notes were wrong about shutdown.**
   - arq **cancels** running jobs on SIGTERM by default. Phase 7's live stop happened to have nothing running.
   - **Fix:** `job_completion_wait` = 25 s.
   - **Also:** a cancelled export stayed RUNNING, because `CancelledError` isn't an `Exception`, so arq's retry skipped it for 15 minutes. It now goes back to PENDING.
4. **The keep-alive race**, found by the load test: 1–2 pushes per run lost their connection while the server logged **no** error.
   - **Reproduced** (`scripts/keepalive_race.py`): connections reused at ~5 s idle, Uvicorn's default `--timeout-keep-alive`, failed **8 of 200**. With **75 s, 0 of 200**, and the next load test had no drops.
   - Phones are exactly this kind of client: OkHttp keeps idle connections 5 minutes.
   - The load test also **retries a dropped connection once**: safe, because a pull is a GET and a push is idempotent by `mutationId`.
5. **The same kind of circular import as Phase 7, in `scripts/after_restore.py`.**
   - **Cause:** `core.versions` → `models` → `core.versions`. The tests import `app.main` first, so they couldn't see it; the drill did.
   - **Fixed** at the source (a deferred import in `stamp_versions`).
   - **Generalized:** now **every** entry point is imported first in a fresh process. Checked: the test fails with the old import.
6. **Metric labels were missing `/api/v1`.**
   - FastAPI 0.165 gives the route without its router prefix (`/habits/{habit_id}`). Found by the first metrics test.
   - **Fix:** rebuild the full template from the real path.
7. **Compose built the same image 4 times in parallel**, and the builds raced for the tag.
   - **Fix:** only `migrate` builds.
   - A `pull_policy: build` then rebuilt on every `docker compose run`; removed.
8. **Smaller fixes:**
   - **Setup:** Colima's first VM download timed out (network); the retry worked.
   - **Settings:** `.env` gained `POSTGRES_PASSWORD`, so it is declared (unknown keys are errors).
   - **Metrics mode:** checked the same way as prometheus_client (`in os.environ`). An empty value would otherwise mean "multiprocess" to the library but not to us.
   - **Measurement mistakes of mine:**
     - one keep-alive connection sent every request to one process, so the first multiprocess comparison proved nothing;
     - a too-wide time window first hid the race;
     - my push check read the wrong key.

## Interview Notes

- *"Liveness vs readiness?"*
  - Liveness says restart me; readiness says don't send me traffic.
  - Never fail liveness on a dependency.
  - A dependency you can degrade without (a cache) shouldn't fail readiness either, or one cache outage empties the load balancer.
- *"Metrics with several worker processes?"* Each process has its own counters and a scrape hits one. Use the multiprocess mode, or one process per container. Measured: an undercount of 13% without it.
- *"What labels?"* Bounded ones only. Use the route template, never ids. Put scanners' 404s in one bucket.
- *"Graceful shutdown of a worker?"*
  - Stop taking jobs, wait with a limit (shorter than the orchestrator's grace period), then cancel.
  - Jobs must be safe to re-run.
  - `CancelledError` isn't an `Exception`.
- *"How do you load test a sync API?"*
  - Simulate devices of the **same** accounts, so conflicts happen.
  - Check convergence at the end, not just latency.
  - Measure server-side too, to separate the network from the app.
- *"Intermittent connection resets with no server error?"* The keep-alive race. The server's idle timeout must be longer than every client's and load balancer's.
- *"Is your backup good?"* Only if restored: a drill that compares row counts and versions, timed (RTO), with a known RPO.
- *"Restoring a database behind offline-first clients?"*
  - The clients are ahead of the server.
  - Start a new sync epoch, so every cursor is refused and devices re-download.
  - Never let version numbers be reused.

## Learning Checklist

- [ ] `docker compose up --build -d`, then `docker compose ps`: why does `api` wait for `migrate`?
- [ ] `docker compose stop worker` while an export runs: what does the worker log?
- [ ] Remove `exec` from the Dockerfile's CMD, rebuild, and time `docker compose stop api` (expect ~10 s, then put it back)
- [ ] Run `scripts/keepalive_race.py` against Uvicorn's default, then with `--timeout-keep-alive 75`
- [ ] Run the load test from the Mac and from inside the network; compare client vs server p95 (`/metrics`)
- [ ] `./scripts/backup_drill.sh`; then explain the 409 a phone gets after a real restore
- [ ] Explain why `GET /sync/changes?since=500&bootstrap=true` is safe and `since=500` alone isn't, after a purge

## Next: Phase 9 (Android app 8A)

The backend is complete. Next, Momentum Android on `feature/api-binding`:
- Retrofit/OkHttp/auth from Evently Android;
- Room v2 with versions and tombstones;
- a pending-mutation outbox;
- a WorkManager **SyncWorker** (push, then pull; `bootstrap=true` on later pages of a first download; on 409 wipe and re-download);
- the UTC-day and REPLACE/CASCADE bugs fixed.
