# Phase 7: Jobs, Notifications and the Data Lifecycle (arq on Redis)

## Phase Goal

Move everything that shouldn't happen inside a request into **background jobs** with a real queue (**arq** on Redis), instead of Evently's hand-built PostgreSQL worker:
- pushes at the right **local** time in every user's zone (DST-safe);
- retries and dead letters;
- data export as a streamed file;
- account deletion in the background; resetting progress;
- purging old data without breaking sync.

## What Was Implemented

**The worker** (`app/jobs/worker.py`): `arq app.jobs.worker.WorkerSettings`, a separate process.

| Job | When | Does |
| --- | --- | --- |
| `dispatch` | cron, every 10 s | hands PENDING notifications out as `deliver` jobs (`FOR UPDATE SKIP LOCKED` + a 120 s lease); re-enqueues lost export/deletion jobs |
| `schedule_notifications` | cron, every minute | inserts the daily summaries and nudges whose **local** time has come |
| `deliver` | per notification | still true? → render → push (no DB connection held) → SENT / retry with backoff / FAILED |
| `build_export` | on request | writes the user's data as JSON **row by row** (server-side cursor), atomic rename |
| `delete_account` | on request | deletes everything in 2,000-row batches, children first, the user last |
| `purge` | nightly 03:17 UTC | tombstones > 90 days (with the sync horizon), sync mutations > 30 days, notifications > 90 days, expired exports |

**Notifications** (`app/models/notification.py`, `app/jobs/notifications.py`)
- **The outbox stays.** Redis isn't transactional with PostgreSQL, so every notification is a **row** first and Redis only says "work on it now". A badge's push is inserted in the **check-in's transaction**.
- **Exactly once per thing:** `dedupe_key` (`summary:<user>:<local date>`, `nudge:…`, `achievement:<user>:<code>`) + `ON CONFLICT DO NOTHING`.
- **Per-time-zone scheduling in one query:**
  - each user's local time is `now AT TIME ZONE user's zone`;
  - a notification is due when `local date + time <= wall clock < … + 3 h`, checking today and yesterday;
  - DST gap: a 02:30 that doesn't exist goes at 03:00; DST fold: a repeated 01:30 sends once.
- **Kinds:**
  - `DAILY_SUMMARY` at the user's `dailySummaryTime`;
  - `MISSED_HABITS` at 18:00 local, listing only habits still open by Phase 2's rules;
  - `ACHIEVEMENT` when a badge unlocks (not for the backfill or the demo seed).
- **Text decided at send time:** a nudge about habits done meanwhile is SKIPPED; turning notifications off skips what's queued.
- **Retries live in PostgreSQL** (attempts, `available_at` = now + 30 s × 2^(n−1) + jitter). After 5 attempts the notification is **FAILED**, the dead letter kept with its error. The arq job id includes the attempt (`deliver:<id>:<n>`), so a re-dispatch of the same attempt is ignored.
- The **fake push provider** (from Evently) runs on port 8005. Every push carries the row id as its `Idempotency-Key`, because delivery is at least once.
- `GET /notifications`: the inbox, SENT only, newest first.

**Data lifecycle** (`app/services/me_service.py`, `app/jobs/lifecycle.py`)

| Endpoint | Behaviour |
| --- | --- |
| `POST /me/exports` → `GET /me/exports/{id}` → `GET …/file` | 202 at once; one export at a time; the download is streamed (`FileResponse`); files expire after 24 h |
| `POST /me/delete-account {password}` | the account is closed **at once** (every request 403, every session revoked); the job deletes the data |
| `POST /me/reset-progress {password}` | check-ins, ticks and goal counts are **tombstoned** with fresh versions from `allocate_versions()` (one bulk UPDATE, synced to every device); badges are removed; habits, routines and goals stay |

- **The sync horizon:** the purge records `purged_version` per user. `GET /sync/changes` with a `since` below it answers **409 `SYNC_RESET_REQUIRED`**, because that phone may have missed a deletion that no longer exists.
- A tombstone that something still references (a deleted habit with check-ins, a routine with items) is **kept**: deleting it would change child rows behind the phones' backs.
- **Best-effort enqueue** (`app/core/queue.py`): the API commits the row, then enqueues. If Redis is down, the dispatcher re-enqueues stale exports and deletions a minute later.

**Other**
- Redis-py is pinned to **5.3.1**: installing arq 0.28 downgraded 8.2 by itself (it needs `<6`). Everything Phase 6 uses exists in 5.x.
- Migration `44a2fae21e3b` (round-tripped); its downgrade also drops the three new ENUM types.

## Tests

321 tests, all passing, stable over repeated runs. New in this phase:

| File | Tests | What it proves |
| --- | --- | --- |
| `test_scheduling.py` | 8 | each user's own 21:00; one instant = Karachi due, Kathmandu (+05:45) due, London not yet, Tokyo past its window; late worker within 3 h but not after; after midnight for 23:30; **DST spring forward** (02:30 → sent at 03:00, New York 8 Mar 2026); **DST fall back** (01:30 twice → once, 1 Nov 2026); who gets nothing; the 18:00 nudge |
| `test_delivery.py` | 12 | summary to phone and inbox; idempotency key = row id; one hand-out per lease and the same job id ignored; nudge lists only open habits; done meanwhile → SKIPPED; notifications off → SKIPPED; badge push in the check-in's transaction; backoff; **dead letter after 5**; recovery; deliver twice is safe; inbox per user |
| `test_lifecycle.py` | 12 | export end to end (file contents, size); one at a time; mine only; deleted rows not exported; lost enqueue re-picked; account deletion (403 at once, sessions revoked, everything gone, the other user untouched, re-run safe); a deletion nobody asked for is refused; reset progress synced as tombstones with unique versions; purge + **sync horizon 409**; referenced parents kept; mutations, notifications, expired exports |
| `test_worker.py` | 3 | the **real arq worker** (burst mode, Redis db 15) runs a job the API enqueued; the worker's functions and cron jobs; **the worker imports on its own in a fresh process** |

**Planted bugs, all caught:**
1. the server's UTC instead of the user's zone (4 tests fail);
2. no "yesterday" check;
3. no "still true?" check;
4. no lease;
5. purging referenced parents;
6. no sync horizon;
7. no dead letter.

## Verified With All Three Processes Running

API (8004) + fake push provider (8005) + `arq app.jobs.worker.WorkerSettings`:
1. **Summary:** the demo's summary time was moved to the next Karachi minute. **34 s later** the provider had the push ("Your day | 0 of 2 habits done today.") and the inbox showed it. The time was restored.
2. **Export:** READY after ~1 s, a 15.5 KB file (5 habits, 59 check-ins, 2 routines, 7 items, 3 goals, 2 badges).
3. **Account deletion:** a throwaway account got **202**, then 403 on its next request; ~1 s later the worker had deleted it (login 401).
4. **Shutdown:** on SIGTERM the worker reported "13 jobs complete, 0 failed, 0 ongoing to cancel". No errors in any log.
5. **Cleanup:** the test summary row was deleted from the demo account, so tonight's real 21:00 summary isn't suppressed by the dedupe key. The demo's export expires by itself.

## Problems Found and Fixed During This Phase

1. **A circular import that only the real start-up hit.** `arq app.jobs.worker.WorkerSettings` imports the worker first, and jobs → services → jobs broke. The tests import `app.main` first, so they never saw it. Fixed with a neutral `app/core/exports.py`. A new test imports the worker in a fresh process, and it fails on the original layout (checked).
2. **A string time where asyncpg needs `time`.** `NUDGE_LOCAL_TIME` is now typed as `time` in the settings, parsed once at start.
3. **Every arq log line printed twice** (arq's handler + ours): `logging.getLogger("arq").propagate = False`.
4. **arq downgraded redis-py 8.2 → 5.3.1** silently. Caught with `pip check` plus a re-run of the Phase 6 tests; now pinned with the reason.
5. **The autogenerated downgrade forgot the ENUM types.** Added, round-tripped.
6. **Test mistakes:**
   - expecting 401 for a closed account: the existing rule says **403**, and it's kept;
   - check-ins also unlock a badge, so its push must be expected;
   - one nonsense line;
   - a zsh word-splitting slip in the bug-planting script that made a run test nothing.

## Interview Notes

- *"Queue or outbox?"* Both. A queue (Redis) isn't in your database's transaction, so durable intent goes in a table and the queue triggers work. A periodic dispatcher re-hands anything left pending.
- *"Scheduling at 9 pm in every time zone?"* One query per minute: `now AT TIME ZONE zone` per user, a window, a dedupe key per local date. Not a timer per user. Check the DST gap and fold explicitly.
- *"Exactly once?"* Exactly-once *effects* = at-least-once delivery + idempotency: dedupe keys for creation, `Idempotency-Key` to the provider, job ids for de-duplication.
- *"Retries?"* Durable state on the row, exponential backoff with jitter, a max, then a dead letter you can inspect.
- *"Big exports?"* Server-side cursor + write as you go + atomic rename + streamed download. Memory stays flat.
- *"Deleting a user?"* Close the account at once, delete in batches in the background, children first; make the job re-runnable and refuse to run for users who didn't ask.
- *"Purging soft-deleted rows in a sync system?"* Keep a horizon. Clients older than it must re-bootstrap, or they keep rows deleted elsewhere forever.

## Learning Checklist

- [ ] Run the three processes (README "Run the worker") and watch `cron:dispatch` in the worker log
- [ ] Set your `dailySummaryTime` to the next minute and watch `GET http://127.0.0.1:8005/v1/messages`
- [ ] `POST http://127.0.0.1:8005/v1/config {"latencySeconds": 0.2, "failureRate": 1}`, then watch `attempts` and `available_at` grow in `notifications` until FAILED
- [ ] Explain why `test_dst_fall_back_sends_a_repeated_time_once` sends once
- [ ] Replace `s.time_zone` with `'UTC'` in `SCHEDULE_SQL`, run `pytest tests/test_scheduling.py`, explain the failures (then restore it)
- [ ] Explain why reset-progress tombstones rows instead of deleting them
- [ ] Explain the 409 a phone gets after a purge, and what it must do

## Next: Phase 8

Production:
- Docker Compose **run for real** on Colima: api, worker, postgres, redis, migrate;
- Prometheus `/metrics` (latency, sync batch sizes, queue depth);
- a **sync load test**;
- a `pg_dump` backup and restore drill;
- `/ready` checks Redis.

This needs `brew install colima docker docker-compose` (approved in the plan).
