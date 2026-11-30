# Phase 3: Routines, Goals, Achievements and Search

## Phase Goal

Everything else the apps show, built so it will sync cleanly in Phases 4–5:
- **routines** ordered with **fractional indexing**, so a move changes one row;
- per-day **routine checks** that reset by themselves;
- **goals** counted in **period windows** (no reset job), manual or derived from check-ins;
- an **achievement rules engine**: badges as data, run inside the check-in's transaction, unlocked **exactly once**, with a **backfill** for badges added later;
- **search** across habits, goals, routines and routine steps.

## What Was Implemented

**Pure rules** (`app/domain/`)
- `ranks.py`: `rank_between(before, after)` over base-62 digits (the midpoint of rocicorp's fractional-indexing, without its integer prefix). Halves round **up** in integer maths, so the Kotlin and Swift ports will compute the same ranks.
- `periods.py`: the day / week (user's `weekStart`) / month window around a date.
- `achievements.py`: three rule kinds (TOTAL_COMPLETIONS, LONGEST_DAY_STREAK, CONSISTENCY_PERCENT), the facts they read, and the 5 shipped badges (iOS's codes).

**Tables** (one migration, round-tripped; `alembic check` clean)
- `routines` (client UUID, period MORNING/EVENING/CUSTOM), `routine_items` (client UUID, `rank` with **`COLLATE "C"`** and a format CHECK, optional linked habit), `routine_checks` (key `(item, local_date)`).
- `goals` (client UUID, period DAILY/WEEKLY/MONTHLY, target, mode MANUAL/HABIT/ALL_HABITS, CHECK `(mode = 'HABIT') = (habit_id IS NOT NULL)`), `goal_progress` (key `(goal, period_start)`).
- `achievement_definitions` (global rows) and `user_achievements` (key `(user, code)`).
- A **data migration** inserts the 5 badges from a copied list (migrations never import app code).
- Every synced row has `version` + `deleted_at`. A generic `SyncedRepository` (`app/repositories/synced_repository.py`) does Phase 1's create-or-replace for any table.

**Endpoints**

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/v1/routines`, `/routines/{id}` | items in order (rank, then id) + `today: {date, checked, total}` |
| PUT / DELETE | `/api/v1/routines/{id}` | create (201) / replace (200); tombstone |
| PUT / DELETE | `/api/v1/routines/{id}/items/{itemId}` | `rank` optional: new items go last, existing ones keep their place |
| POST | `/api/v1/routines/{id}/items/{itemId}/move` | `{"afterItemId": … \| null}`: only the moved item changes |
| PUT / DELETE | `/api/v1/routines/{id}/items/{itemId}/checks/{date}` | tick / untick a local day |
| GET | `/api/v1/goals`, `/goals/{id}` | with the current window's `progress` |
| PUT / DELETE | `/api/v1/goals/{id}` | create / replace; tombstone |
| PUT | `/api/v1/goals/{id}/progress` | MANUAL only: `{"count", "date"?}` (absolute, so repeat-safe) |
| GET | `/api/v1/achievements` | all badges with `progress` (e.g. 15 of 30) and unlocks |
| GET | `/api/v1/search?q=&limit=` | HABIT / GOAL / ROUTINE / ROUTINE_ITEM, ranked |
| PUT | `/api/v1/habits/{id}/entries/{date}` | now also returns `newAchievements` |

**The engine in the check-in:** `EntryService.put` writes the entry, flushes, runs `AchievementService.evaluate()`, then commits once. It first lists the still-locked badges; a user with every badge costs one small query.

**Scripts:** `python -m scripts.backfill_achievements` (keyset paging over users, one transaction per user, repeat-safe). The demo seed adds the apps' 2 routines and 3 goals.

## How a Check-In Unlocks a Badge

```text
PUT /habits/{id}/entries/2026-12-01 {"status": "DONE"}
  lock the habit · write the entry · FLUSH (the engine must see it)
  locked badges for me?  none → done
  facts: stats of all habits (Phase 2 SQL) + total completions
  for each earned badge:  INSERT INTO user_achievements ... ON CONFLICT DO NOTHING RETURNING unlocked_at
      a row → report it        nothing → someone else's request just unlocked it
  COMMIT (entry + unlocks together) → {entry, habit, newAchievements}
```

## Tests

188 tests, all passing, stable over repeated runs. New in this phase:

| File | Tests | What it proves |
| --- | --- | --- |
| `test_ranks.py` | 12 | a shared test vector for the app ports; invalid ranks; **Hypothesis**: any sequence of inserts keeps the order |
| `test_routines.py` | 16 | append order, a move changes one row, two offline moves both survive, `COLLATE "C"`, ties, checks reset daily |
| `test_goals.py` | 11 | windows (month, week start), no reset job, HABIT and ALL_HABITS counts, validation, the DB CHECK |
| `test_achievements.py` | 9 | first check-in, 7th day, consistency needs 14 days, undo keeps badges, **exactly once under a forced race**, backfill |
| `test_search.py` | 6 | ranking across kinds, `%` and `_` as plain text, only my live rows |

Proving the tests can fail (code broken on purpose, then restored):
- `COLLATE "C"` removed → **6 routine tests fail**: even plain appends (V, l, t) come back as l, t, V under en_US.
- `ON CONFLICT DO NOTHING` removed from the unlock → the concurrent check-ins give `[201, 409]`.
- LIKE escaping removed → "100%" also finds "1000 steps".

## Verified on the Running Server

Demo login, 1 Dec in Karachi (curl):
- Badges: First Step and One Week Wonder unlocked (by the seed's own check-ins); Unstoppable 15/30, Centurion 58/100, Consistency 51/90.
- Routines: Morning (V, l, t, x) and Evening (V, l, t), `today 0/4`.
- Goals: "5 habits today" 0/5 (window 1 Dec), "Work out 4×" 1/4 (window 30 Nov – 6 Dec), "12 books" 4/12 (December).
- Move "Plan the day" to the top → rank G, version 2; the other items unchanged (version 1). Moved back afterwards (rank x).
- Tick → 201, `today 1/4`; untick → 204. Search "read" → the goal, the routine step and the habit.
- No errors in the server log.

## Problems Found and Fixed During This Phase

1. **Python's `round()` rounds halves to even.** `round(2.5) == 2`, while Kotlin, Swift and JavaScript give 3. The apps will compute ranks offline, so a mismatch would give different ranks on different devices. The midpoint now uses `(low + high + 1) // 2`, and `test_ranks.py` pins the expected ranks as a shared test vector.
2. **A field named `date` with the type `date`.** Inside a class body, `date: date` makes the name point at the field. Fixed with `import datetime as dt` and `date: dt.date` in the goal and routine schemas (pyflakes flagged one of them).
3. **My curl script, not the API:** zsh doesn't split `$VAR` into words like bash, so `set -- $R` produced a bad URL and a "000". Re-run with explicit variables.
4. A leftover placeholder function slipped into `goal_service.py` while writing it; removed before the tests ran.

## Interview Notes

- *"How do you store a user-ordered list that syncs?"* Fractional indexing: a string rank between the neighbours; a move updates one row, so concurrent moves of different items merge. Sort with a byte-order collation.
- *"Why COLLATE "C"?"* Locale collations sort like a dictionary ("a" before "Z"); ranks need byte order.
- *"How do weekly goals reset?"* They don't: progress is keyed by the window's start date, so a new window has no row yet (0). No cron, no timezone question about "when is midnight".
- *"How do you award a badge exactly once under concurrency?"* A primary key on (user, badge) + `INSERT ... ON CONFLICT DO NOTHING RETURNING`; only the request that got a row back reports it.
- *"In the same transaction or in a background job?"* Same transaction: instant feedback, all-or-nothing. A job only when the check is too slow for the request.
- *"You added a new badge. What about existing users?"* A migration inserts the definition; a repeat-safe backfill (keyset paging, one transaction per user) unlocks it for everyone who already earned it.
- *"LIKE with user input?"* Bind it as a parameter (injection) AND escape `%`, `_` and the escape character (wildcards).

## Learning Checklist

- [ ] Work out `rank_between("V", "W5")` by hand and check it against the test vector
- [ ] Remove `collation="C"` from `routine_items.rank`, run `pytest tests/test_routines.py`, and explain the first failure
- [ ] Explain why a new month needs no job, for a user in any time zone
- [ ] Remove `.on_conflict_do_nothing(...)` from the unlock, run `pytest -k exactly_once`, and explain the 409
- [ ] Add a badge "Marathon: 500 completions" as a migration, then run the backfill
- [ ] Search for `_` in Swagger and explain why it doesn't match everything
- [ ] Explain why `EntryService.put` calls `flush()` before the engine

## Next: Phase 4

Sync I: the per-user change counter replaces the per-row 1, 2, 3 versions; `GET /sync/changes?since=` across all these tables (tombstones included); the **commit-order gap** reproduced and fixed; a new device's bootstrap; `ETag`/`304` and `If-Match`/`412` (which closes Phase 1's lost-update gap).
