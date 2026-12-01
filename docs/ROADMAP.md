# Momentum API Roadmap

Backend for the **Momentum** habit and productivity app:
- Android: `~/AndroidStudioProjects/Momentum`
- iOS: `~/BitFuse/iOS/Momentum`

Built phase by phase like SpendWise and Evently. Each phase ends with:
- passing tests;
- a `docs/PHASE_N_SUMMARY.md`;
- an updated README and LEARNING_NOTES;
- a review, then a commit.

After the backend come the **Android** integration and then the **iOS** integration, on each app's `feature/api-binding` branch.

**Status:**
- Plan approved on 2026-11-30 with the recommended answers to all five review decisions (see the end of this file).
- **Phase 1 done** ([summary](PHASE_1_SUMMARY.md)).
- **Phase 2 done** ([summary](PHASE_2_SUMMARY.md)).
- **Phase 3 done** ([summary](PHASE_3_SUMMARY.md)).
- **Phase 4 done** ([summary](PHASE_4_SUMMARY.md)).
- **Phase 5 done** ([summary](PHASE_5_SUMMARY.md)). Changed from this plan: mutations carry the **base values** of the fields they change instead of a `baseVersion` (a version can't tell which field changed, and two offline edits on one phone would conflict with each other). See PHASE_5_SUMMARY.
- **Phase 6 done** ([summary](PHASE_6_SUMMARY.md)). Measured on 2.6M check-ins: compute on read + a Redis cache with version keys were kept; rollup tables were **not** built (the trigger to revisit is in the summary). The weekly/monthly reports are part of `GET /analytics`, and the habit view is `GET /habits/{id}/calendar`.
- **Phase 7 done** ([summary](PHASE_7_SUMMARY.md)). arq on Redis for jobs and cron, with the notification **outbox kept** in PostgreSQL. The export is `POST /me/exports`; account deletion is `POST /me/delete-account` (a body with the password); a **sync horizon** (409) after tombstone purges.
- **Phase 8 done** ([summary](PHASE_8_SUMMARY.md)). Docker Compose ran for real on Colima. Additions to this plan: `GET /sync/changes?bootstrap=true` for the next pages of a first download (a Phase 7 bug), `scripts/after_restore.py` (a restore starts a new sync epoch), and Uvicorn's keep-alive raised to 75 s (a race the load test found). The backend is complete; next is the Android app.
- **Phase 9 (Android 8A) done**: `~/AndroidStudioProjects/Momentum`, branch `feature/api-binding`, `docs/PHASE_8A_SUMMARY.md`. An **outbox table** was chosen (not a dirty flag): each edit's mutation, with base values, in the same transaction as the row. No server change was needed; `scripts/compare_phone.py` checks the phone against the server.
- **Phase 10 (Android 8B) done** (`docs/PHASE_8B_SUMMARY.md` in the app): the read endpoints are cached on the phone with their ETags (refreshed after every sync that moved data: 304s otherwise). No server change was needed. Android + iOS on one account waits for the iOS integration (steps 11–12); 8B checked a second device through the API instead.
- **Phase 11 (iOS 8A) done**: `~/BitFuse/iOS/Momentum`, branch `feature/api-binding`, `docs/PHASE_8A_SUMMARY.md`. The same outbox design as Android, sharing its recorded API fixtures. The sync engine is a `@MainActor` class rather than an actor: SwiftData's `mainContext` belongs to the main actor, and one context saves the row and its mutation together. No server change was needed; `scripts/compare_ios.py` checks the simulator's SwiftData store against the server.
- **Phase 12 (iOS 8B) done**, in review (`docs/PHASE_8B_SUMMARY.md` in the app): the read endpoints cached in SwiftData with their ETags, as on Android. No server change was needed. Live: an 8A → 8B update kept an unsent edit; refreshes were 304s; an iPhone and a second device (through the API) both added to one goal offline and the server merged them (8 + 1 + 2 = 11). The Android emulator leg of the three-device check wasn't run (its automated login is unsafe; a manual login is needed).

---

## Why Momentum, and What It Teaches

The 4th backend. The goal is **backend expertise**; AI waits for NoteMind.

| Project | What it taught |
| --- | --- |
| SpendWise (sync) | Auth and refresh tokens; data owned by one user; money; SQL aggregation; a scheduler; production basics |
| Evently (async) | The event loop; races on shared rows; idempotency keys; outbox + worker; rate limits; SSE + LISTEN/NOTIFY |
| **Momentum** (async) | **Offline-first two-way sync**: the phone works for days without a network, two devices edit the same data, and everything converges |

Only the first theme is new territory for the earlier apps:

1. **Two-way sync.** SpendWise and Evently both used "read offline, write online": a write needs the server.
   - Momentum must accept writes made OFFLINE, hours ago, on two devices, and merge them.
   - That needs: client-generated ids, versions, tombstones, a change feed, batched pushes, conflict rules, and proof that devices converge.
   - This is how Notion, Todoist, Linear and every serious offline-first app work.
2. **Calendar correctness.** A habit day is a *local* date in the user's time zone, not a UTC timestamp.
   - Streaks must respect the schedule (Mon/Wed/Fri, 3× a week).
   - Time zones, DST and travel all have to work.
   - Both apps get this wrong today (details below). Expertise here is rare and valued.
3. **Derived data at scale.** Streaks, rates and analytics are computed from many check-ins. We compare three ways, on a million seeded rows, measured:
   - compute on read;
   - incremental rollup tables;
   - a cache.
4. **A real job queue and a cache (Redis).** Evently's worker was hand-built on PostgreSQL. Momentum uses the industry tools:
   - **arq** on Redis for jobs: daily summaries at 21:00 *in each user's zone*, missed-habit nudges, data export, account deletion;
   - Redis as a cache, with invalidation.
5. **HTTP done properly.**
   - `ETag` / `If-None-Match` → `304 Not Modified` (don't resend unchanged analytics);
   - `If-Match` → `412 Precondition Failed` (don't overwrite someone else's newer edit).
6. **Data lifecycle.** Export my data (streamed), delete my account (a background job), reset progress, and purge old tombstones.
7. **Operations for real.** Docker Compose actually run this time (Colima), Prometheus metrics, a load test of sync, a backup-and-restore drill.

---

## What the Apps Have Today (from their code, 2026-11-30)

Neither app has a backend; both seed from fake data. They also disagree with each other, so the API defines the rules once.

| Topic | Android | iOS | API decision |
| --- | --- | --- | --- |
| Ids | Strings like `habit_<uuid>`, `${habitId}_${epochDay}` | UUIDs; achievements use string keys | **UUID**, generated **on the device** (needed for offline creation). Android drops its prefixes |
| A habit day | `epochDay` of the **UTC** day: a check-in near midnight lands on the wrong day | `startOfDay` as an instant: breaks when the zone changes | **`local_date` (`YYYY-MM-DD`)** + the user's IANA time zone |
| Weekday numbers | 1 = Monday (ISO) | 1 = Sunday (Foundation) | **ISO, 1 = Monday** on the wire; iOS maps |
| "Weekly" | Ignored: streaks count calendar days | Treated as daily | **N times per week** (`weeklyTarget`); its streak counts **weeks** |
| Skip | A row with `skipped=true`, but it breaks the streak | Deletes the check-in (an undo) | **Skipped = a neutral day**: no break, no credit, not in the rate. Undo = delete |
| Streak rule | Frequency ignored; 0 unless today is done | Respects custom days; today has a grace | **Server computes**, respecting the schedule, with today's grace |
| Stored streak/rate | Written on the habit row, goes stale | The same | **Derived, read-only** in the API |
| Consistency score | Two different formulas | Mean of 30-day rates | **One definition** (Phase 6) |
| Goals | Manual counter, no reset per period | The same | Manual **or** linked to a habit; counted **per period window**, so a daily goal resets by itself |
| Routines | Items with `sortOrder`, `isCompleted` that never resets | Ordered list, no check-off | Ordered items + **per-day check-offs** |
| Achievements | 5 badges in fake data, ids `achievement_*` | 5 badges in seed.json, other ids | **Definitions on the server**; per-user unlocks; checked **right after each check-in** |
| Reminders | A `reminders` table + habit fields, half wired | Habit `reminderTime`; ignores custom days | Habit `reminderTime` + its schedule; the phone schedules them (offline). The server sends the daily summary and missed-habit nudges |
| Sync | Read-only fake, REPLACE overwrites user data | Seed only | **The real thing (Phases 4–5)** |
| Search | Habits screen only; Search screen is a static mock | Habits tab only | `GET /search?q=` across habits, goals, routines |

Two bugs found while reading Android, to fix in its integration (8A):
- the UTC-day check-in;
- Room's `REPLACE` + `ON DELETE CASCADE`, which probably wipes a habit's check-ins whenever the habit is re-saved (read in code, not yet run).

---

## Technical Decisions

Carried over from Evently:
- async FastAPI;
- SQLAlchemy 2 `AsyncSession` + asyncpg;
- async Alembic;
- pytest + `httpx.AsyncClient`;
- JWT + rotating refresh tokens;
- Argon2id;
- UUIDs;
- `TIMESTAMPTZ` in UTC;
- camelCase JSON;
- the error shape `{detail, code, requestId, errors?}`;
- request ids;
- rate limits;
- simple, heavily commented code.

New or different:

| Decision | Choice | Why |
| --- | --- | --- |
| Port | **8004** | 8000 Movie, 8001 SpendWise, 8002 Evently, 8003 Evently's fake push provider |
| Who creates ids | The **client** (UUID v4), the server validates | A habit made in a tunnel needs its id before the server ever sees it |
| Dates | `DATE` for habit days, `TIME` for reminder times, `TIMESTAMPTZ` for "when it happened" | A day is a calendar fact, not an instant |
| Change tracking | `version BIGINT` + `deleted_at` (tombstone) on every syncable row, from a **per-user change counter** | Makes "give me everything since X" possible and safe (Phase 4 explains why a global sequence is NOT safe) |
| Derived values | Never stored on the habit; computed or kept in rollup tables owned by the server | The apps' stale-streak bug |
| Redis | `brew install redis`: job queue (**arq**) + cache | Industry standard; contrasts with Evently's hand-made worker |
| Docker | **Colima** (`brew install colima docker docker-compose`), so Compose finally runs | Two projects have shipped untested Docker files |
| Property-based tests | **Hypothesis** for streaks and sync | Random calendars and random offline histories find edge cases hand-written tests miss |

---

## Data Model (first sketch)

```text
users              id, email, password_hash, full_name, created_at
refresh_tokens     as in Evently
user_settings      user_id PK, time_zone (IANA), week_start (1=Mon), notifications_enabled,
                   default_reminder_time, daily_summary_enabled, daily_summary_time, version, updated_at

habits             id (client UUID), user_id, title, description, category (7 values),
                   schedule_kind (daily | weekdays | weekly_target), weekdays smallint[] (ISO),
                   weekly_target smallint, target_per_day smallint (= Android goalCount, default 1),
                   color, icon, reminder_time TIME, start_date DATE, archived_at,
                   created_at, updated_at, version, deleted_at
habit_entries      id, habit_id, user_id, local_date DATE, status (done | skipped), count smallint, note,
                   updated_at, version, deleted_at          UNIQUE (habit_id, local_date)
routines           id, user_id, title, description, period (morning | evening | custom), …sync columns
routine_items      id, routine_id, title, rank TEXT (fractional index), linked_habit_id, …sync columns
routine_checks     item_id, local_date, …sync columns        (per-day check-off)
goals              id, user_id, title, description, period (daily | weekly | monthly), target_count,
                   mode (manual | habit), habit_id, …sync columns
goal_progress      goal_id, period_start DATE, count        (manual goals; one row per period)
achievement_definitions  code PK, title, description, icon, rule_kind, threshold, sort_order   (global)
user_achievements  user_id, code, unlocked_at                PK (user_id, code)
user_change_counters  user_id PK, last_version BIGINT       (Phase 4)
sync_mutations     user_id, mutation_id, result JSONB, created_at  PK (user_id, mutation_id)   (Phase 5)
habit_rollups      (Phase 6: measured and NOT built; see PHASE_6_SUMMARY for the numbers and the trigger to revisit)
notifications      outbox + inbox, as in Evently (Phase 7, now sent by arq); data_exports (Phase 7)
```

---

## API (first sketch)

```text
Auth and settings (ported)   POST /auth/register|login|refresh|logout · GET/PATCH /auth/me · GET/PATCH /settings

Online CRUD (works without the sync engine; used by Swagger, tests, simple clients)
  PUT    /habits/{id}                 create-or-replace with a client id · If-Match → 412 on a stale version
  PATCH  /habits/{id} · DELETE /habits/{id} (tombstone) · GET /habits?archived=
  GET    /habits/{id}                 + derived: currentStreak, longestStreak, completionRate, dueToday
  PUT    /habits/{id}/entries/{date}  {status, count, note} → done or skipped · DELETE = undo
  GET    /habits/{id}/entries?from=&to=
  GET    /today                       what's due today in MY zone, with progress
  routines, routine items (move = new rank), routine checks · goals, goal progress
  GET    /achievements                definitions + my unlocks

Sync (Phases 4–5)
  GET    /sync/changes?since=<version>&limit=    every changed row (all types, tombstones included) + nextSince
  POST   /sync/push                    {mutations:[{mutationId, entity, op, key, base, fields}]}   (Phase 5: base VALUES, not baseVersion)
                                       → per mutation: applied | merged | conflict | rejected (+ server copy)

Read models (Phase 6)          GET /dashboard · /analytics?weeks= · /habits/{id}/calendar?weeks=   (reports folded into /analytics)
                               ETag + If-None-Match → 304
Search                         GET /search?q=   (habits, goals, routines)
Lifecycle (Phase 7)            POST /me/exports → job → GET /me/exports/{id}/file (streamed JSON) · POST /me/delete-account · POST /me/reset-progress · GET /notifications
                               POST /me/reset-progress · DELETE /me (job) · GET /me/notifications
Ops (Phase 8)                  GET /health, /ready, /metrics (Prometheus)
```

---

## Phases

### Backend

| # | Phase | Main new concepts |
| --- | --- | --- |
| 1 | **Foundation, auth, habits** | <ul><li>Evently's async core ported (errors, request ids, rate limits, auth, refresh tokens)</li><li>settings with time zone and week start</li><li>habits with **client-generated ids** (`PUT` = create-or-replace, idempotent by design)</li><li>the schedule model and its validation</li><li>a **time lab** reproducing both apps' date bugs (UTC day, zone change, DST)</li></ul> |
| 2 | **Check-ins and streaks** | <ul><li>`habit_entries` keyed by `(habit, local_date)`: done / skipped / count; undo</li><li>"due today" in the user's zone</li><li>streaks that respect the schedule: weekdays, N-per-week counted in weeks, skip neutral, today's grace</li><li>**gaps-and-islands** with window functions in SQL vs a Python reference</li><li>**Hypothesis**: random calendars must give the same answer both ways</li><li>DST and travel tests</li></ul> |
| 3 | **Routines, goals, achievements, search** | <ul><li>Ordered lists with **fractional indexing** (a move touches one row, so two devices reordering merge)</li><li>per-day routine checks</li><li>goals counted in **period windows** (no reset job needed), manual or linked to a habit</li><li>an **achievement rules engine** run in the check-in's transaction</li><li>exactly-once unlocks (`ON CONFLICT DO NOTHING`)</li><li>a backfill script for a new badge</li><li>cross-entity search</li></ul> |
| 4 | **Sync I: pull and optimistic concurrency** | <ul><li>Versions + tombstones</li><li>`GET /sync/changes`</li><li>**the commit-order gap**: with a global sequence, a slow transaction commits *after* a faster one with a higher number, so a client misses a row forever. Reproduced in a test, fixed with a per-user counter row (its lock orders a user's writes)</li><li>bootstrap for a new device</li><li>`ETag`/`304` and `If-Match`/`412`</li></ul> |
| 5 | **Sync II: push and conflicts** | <ul><li>Batched mutations, idempotent per `mutationId` (a retried push applies nothing twice)</li><li>**conflict rules per type**: entries merge by key (done beats a stale skip); habits merge **field by field** with the base version; delete vs edit; reordering merges by rank</li><li>a **convergence harness**: two simulated devices make random offline edits, sync in random orders, and must end identical (Hypothesis)</li><li>clock skew: server versions decide, never phone clocks</li></ul> |
| 6 | **Analytics at scale** | <ul><li>Dashboard, weekly/monthly reports, heatmap, one consistency-score formula, `generate_series` calendars</li><li>**seed 10,000 users / 1M+ check-ins** and measure</li><li>indexes and EXPLAIN ANALYZE</li><li>compute-on-read vs **incremental rollups** vs **Redis cache-aside** with version-key invalidation</li><li>p50/p95 measured, the winner kept</li></ul> |
| 7 | **Jobs, notifications and data lifecycle** | <ul><li>**arq on Redis** vs Evently's PostgreSQL worker</li><li>**per-time-zone scheduling**: the 21:00 daily summary in each user's zone, DST-safe; missed-habit nudges that respect the schedule</li><li>retries, dead letters, achievement pushes (fake push provider, as in Evently)</li><li>export as a streamed job; account deletion; reset progress</li><li>tombstone purge with a retention rule</li></ul> |
| 8 | **Production** | <ul><li>Docker Compose **run for real** (api, worker, postgres, redis, migrate) on Colima</li><li>Prometheus `/metrics` (request latency, sync batch sizes, queue depth)</li><li>graceful shutdown of the worker</li><li>a **sync load test** (many devices pushing and pulling)</li><li>`pg_dump` backup and restore drill</li><li>`/ready` checks Redis too</li></ul> |

### Android integration (Momentum Android, branch `feature/api-binding`)

| # | Phase | What changes |
| --- | --- | --- |
| 9 → app 8A | **Auth and the sync engine** | <ul><li>Retrofit/OkHttp/auth ported from Evently Android</li><li>**Room v2**: UUID ids, `localDate`, `version`, `deletedAt`, a `dirty` flag (or an outbox table of pending mutations)</li><li>a **SyncWorker** (WorkManager): push pending mutations, then pull changes; runs on app start, after edits (debounced), and periodically</li><li>fixes for the UTC-day and REPLACE/CASCADE bugs</li><li>the fake API and demo seeder removed</li><li>contract tests on recorded JSON</li></ul> |
| 10 → app 8B | **Server read models and multi-device** | <ul><li>Dashboard, analytics, habit stats and achievements from the API (cached for offline)</li><li>settings synced</li><li>the server's notifications screen</li><li>Search on the API</li><li>**Android and iOS on the same account: edit offline on both, then sync**</li></ul> |

### iOS integration (Momentum iOS, branch `feature/api-binding`)

| # | Phase | What changes |
| --- | --- | --- |
| 11 → app 8A | **Auth and the sync engine** | <ul><li>`APIClient`/Keychain/session gate ported from Evently iOS</li><li>SwiftData: `localDate`, ISO weekdays, version, tombstones, pending mutations</li><li>a sync engine (an actor) triggered on launch, after edits and from `BGAppRefreshTask`</li><li>skip as a real record; reminders respect custom days</li><li>fake service and seed removed</li></ul> |
| 12 → app 8B | **Read models and the final multi-device check** | <ul><li>Server analytics and achievements</li><li>settings</li><li>notifications list</li><li>search</li><li>three devices converge: Android emulator + iOS simulator + Swagger</li></ul> |

Each app phase gets its own summary in that app's `docs/`, as Evently did.

---

## Decisions for the Plan Review (all approved as recommended, 2026-11-30)

1. **Installs:** `brew install redis` (Phases 6–7) and `brew install colima docker docker-compose` (Phase 8). Without them, Phase 7 falls back to a PostgreSQL queue and Phase 8 stays untested.
2. **Skip rule:** a skipped day is neutral (no break, no credit) — or should a skip break the streak, as Android does today?
3. **"Weekly" habits:** "N times per week", with streaks counted in weeks — or keep "every day" as iOS does?
4. **Conflicts on habit fields:** merge field by field (recommended) — or "server wins, show the user a conflict"?
5. **Order of the app work:** Android fully first, then iOS (as you asked) — confirmed.
