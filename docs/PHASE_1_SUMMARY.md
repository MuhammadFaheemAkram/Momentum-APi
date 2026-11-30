# Phase 1: Foundation, Auth, Habits with Client Ids, and the Time Lab

## Phase Goal

Start the Momentum API:
- port Evently's async core;
- add settings that know the user's **time zone**;
- make habits with ids generated **on the phone** (`PUT` = create or replace);
- define the **schedule** once for both apps;
- reproduce both apps' date bugs in a **time lab**, so the fix rests on evidence.

Decisions confirmed at the plan review (2026-11-30), all as recommended:
1. Install Redis and Colima when their phases come (6–8).
2. A skipped day is **neutral** (Phase 2).
3. "Weekly" = **N times per week**, streaks counted in weeks (Phase 2). The schedule model already has it.
4. Habit conflicts merge **field by field** (Phase 5).
5. Backend first, then Android, then iOS.

## What Was Implemented

**Project and database**
- Same layout as Evently. Port **8004**.
- PostgreSQL role `momentum_api_user`, databases `momentum_db` and `momentum_test_db`.
- Python 3.15, the same pinned packages as Evently. Git repository with the local author set.

**Ported from Evently** (comments updated, Evently-only parts removed)
- Config, async database, the one error shape + request ids, logging, middleware.
- Argon2 off the event loop, JWT, rotating refresh tokens with reuse detection.
- Login rate limits (20/min per IP, 5/min per email, committed before the password check).
- New error codes: **409 `ID_TAKEN`**, **410 `DELETED`**.

**New core**
- `app/core/clock.py`: the only "now" in the server; every test runs at a frozen instant.
- `app/core/local_time.py`:
  - `local_date_of(instant, zone)` and `local_today(zone)`;
  - `local_moment(date, time, zone)` with DST: a **gap** moves forward, a **fold** takes the first;
  - `day_length()`: 23, 24 or 25 hours.

**Tables** (one migration; tested upgrade → downgrade → upgrade; `alembic check` clean)
- `users` (no roles: everyone owns only their own data).
- `user_settings`: one row per user, created with the user. Time zone, ISO week start, notification and daily-summary settings, a version.
- `habits`:
  - the **client's UUID** as primary key (no default);
  - the schedule as three columns + a `schedule_shape` CHECK;
  - `target_per_day`, colour, icon, reminder (`TIME`), `start_date` (`DATE`), `archived_at`;
  - the **sync columns** `version` + `deleted_at` (`SyncColumnsMixin`).
- `refresh_tokens`, `rate_limit_counters` (from Evently).
- No stored streaks or rates: they're derived from check-ins (Phase 2).

**Endpoints**

| Method | Path | Notes |
| --- | --- | --- |
| POST | `/api/v1/auth/register` | + `timeZone` (IANA), which goes into the settings row |
| POST | `/api/v1/auth/login`, `/refresh`, `/logout` | as in Evently |
| GET / PATCH | `/api/v1/auth/me` | the name only |
| GET / PATCH | `/api/v1/settings` | `timeZone`, `weekStart` (1–7), `notificationsEnabled`, `dailySummaryEnabled`, `dailySummaryTime` ("21:00"). The version moves only on a real change |
| GET | `/api/v1/habits?archived=` | live habits (active, or the archive), oldest first |
| GET | `/api/v1/habits/{id}` | 404 not mine · 410 deleted |
| PUT | `/api/v1/habits/{id}` | 201 created + `Location` · 200 replaced · 409 `ID_TAKEN` · 410 |
| PATCH | `/api/v1/habits/{id}` | only the sent fields; the **result** is validated as a whole habit |
| DELETE | `/api/v1/habits/{id}` | a tombstone; 204 again on repeat |
| GET | `/health` | as in Evently |
| GET | `/lab/time/check-in`, `/reminder`, `/day-length` | only with `LAB_ENABLED=true` |

**The schedule** (one definition for both apps)

```json
{"kind": "DAILY"}
{"kind": "WEEKDAYS", "weekdays": [1, 3, 5]}        ISO: 1 = Monday
{"kind": "WEEKLY_TARGET", "timesPerWeek": 3}
```

A Pydantic discriminated union, like Android's sealed `HabitFrequency`. Weekdays are sorted and de-duplicated.

**Demo data:** `python -m scripts.seed_demo_data` creates `demo@momentum.app` (Asia/Karachi) with the apps' 5 demo habits. The ids are `uuid5` (fixed), so a second run changes nothing.

## How a PUT Flows

```text
PUT /habits/7c9e... {"title": "Drink water", ...}
  HabitPut validates the body (schedule variant, reminder needs a time, normalization)
  start date within [2000-01-01, the USER's today + 365]        ← local_today(settings.time_zone)
  SELECT ... WHERE id = 7c9e... FOR UPDATE   (any owner)
    none        → INSERT ... ON CONFLICT (id) DO NOTHING RETURNING *
                    a row → commit → 201
                    no row (another request just made it) → lock that row, continue below
    someone else's → 409 ID_TAKEN
    deleted     → 410 DELETED
    mine        → copy the values that differ; version + 1 only if any did → commit → 200
```

## Tests

94 tests, all passing, stable over repeated runs:

| File | Tests | What it proves |
| --- | --- | --- |
| `test_auth.py` | 13 | register creates the settings row in the same transaction; IANA names only (`+05:00` refused); login; rate limits count failed logins; 20 concurrent attempts → exactly 10 through |
| `test_refresh_tokens.py` | 7 | rotation, reuse revokes the family, two refreshes at the same moment |
| `test_errors.py` | 5 | the error shape, request ids (a fake one is replaced), a safe 500 |
| `test_settings.py` | 7 | defaults, partial updates, the version only on a real change, validation |
| `test_habits.py` | 38 | create/replace, idempotent retries, the concurrent-create race, ownership, every schedule shape, PATCH validates the result, archive, tombstones, the lost-update gap |
| `test_local_time.py` | 8 | local dates across zones, DST gaps and folds, 23/25-hour days |
| `test_time_lab.py` | 16 | each app bug reproduced, plus the lab endpoints |

## Verified on the Running Server

With the server on 8004 and the seeded demo login (curl):
- `/health` ok; `/settings` shows Asia/Karachi and `"21:00"`; the 5 demo habits list with their schedules.
- A new habit: `PUT` → 201; the same `PUT` → 200, version still 1, weekdays `[7, 1]` stored as `[1, 7]`.
- `PATCH {"reminderEnabled": true, "reminderTime": null}` → 422 with the reason.
- `DELETE` → 204, then `GET` → 410 `DELETED`.
- `/lab/time/check-in` for 03:00 on 1 Dec in Karachi: Android's day 30 Nov, iOS in London 30 Nov, the API 1 Dec.
- `/openapi.json` builds (12 paths); `/docs` loads; no errors in the server log.

That test habit ("Meditate") stays in `momentum_db` as a tombstone.

## Problems Found and Fixed During This Phase

1. **A CHECK that let a broken row in.** "WEEKDAYS with no days" was stored although the CHECK looked right. `cardinality(NULL)` is NULL, and a CHECK only rejects FALSE. Fixed with `weekdays IS NOT NULL` (LEARNING_NOTES §9). Found by the test that writes the row directly, skipping the API.
2. **`model_dump()` returned a string for a time.** Our "HH:MM" serializer ran inside `model_dump()`, so the settings service tried to store `"21:30"` in a `TIME` column (500). The fix reads the validated values with `model_fields_set` + `getattr` (§11).
3. **Lab query parameters ignored.** `laterZone` in the URL didn't reach `later_zone`: query parameters aren't camelCased like JSON bodies. Fixed with `Query(alias="laterZone")` (and `offsetTakenOn`).
4. **My own assumption about iOS was wrong.** I expected a flight to Dubai to keep the right day and break only the lookup. In fact any move **west** shows the previous day; the "right day, lookup fails" case needs a move **east** (Tokyo). The tests now cover both.
5. **Checked that the race test proves something:** with `ON CONFLICT` removed, it fails with `[201, 409]`.
6. **Postgres.app wasn't running.** Started with `open -a Postgres`.

## Interview Notes

- *"How do you store a habit day?"* A `DATE` in the user's zone, never a timestamp. "Today" = now in UTC + the user's IANA zone.
- *"Why an IANA zone and not an offset?"* An offset is right for half the year; the zone name knows the DST rules for every date.
- *"A reminder at 02:30 on the night clocks spring forward?"* That time doesn't exist; move forward (03:30). On the fall-back night 02:30 happens twice; take the first. Same as iOS and java.time.
- *"Why let the client choose ids?"* Offline creation needs an id before the server exists in the picture. UUID v4 makes collisions practically impossible; a clash with another account is refused (409), never overwritten.
- *"Is your PUT idempotent? What about two at once?"* Yes: same body, same state, same version. Two at once: `INSERT ... ON CONFLICT DO NOTHING` makes the second wait and become a no-op replace.
- *"Why tombstones?"* A missing row can't tell an offline device "this was deleted". A tombstone is a change that syncs like any other.
- *"What's a lost update and how do you stop it?"* A write based on stale data silently overwrites a newer one. A row lock doesn't help; a precondition (`If-Match` → 412) or a merge does.
- *"Why does a CHECK constraint let NULL through?"* SQL's three-valued logic: CHECK fails only on FALSE.

## Learning Checklist

- [ ] In Swagger, run the three examples of `/lab/time/check-in` and explain each `correct: false`
- [ ] Explain why a Karachi user loses exactly 5 hours a day on Android, and which hours a New York user loses
- [ ] Remove `weekdays IS NOT NULL` from the CHECK in a scratch database, insert a WEEKDAYS habit without days, and watch it succeed
- [ ] Remove `.on_conflict_do_nothing(...)`, run `pytest -k same_moment`, and explain the `[201, 409]`
- [ ] PUT the same habit twice in Swagger and compare `version` and `updatedAt`
- [ ] Explain why `test_the_lost_update_known_gap` passes, and what Phase 4 will change in it
- [ ] Explain why `clock.utc_now()` must be called through the module

## Next: Phase 2

Check-ins and streaks:
- `habit_entries` keyed by `(habit, local_date)`: done / skipped / count, undo;
- "due today" in the user's zone;
- streaks that follow the schedule (weekdays, N per week counted in weeks, skip neutral, today's grace);
- gaps-and-islands in SQL vs a Python reference, compared on random calendars with **Hypothesis**;
- DST and travel tests.
