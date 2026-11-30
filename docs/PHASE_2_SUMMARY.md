# Phase 2: Check-ins and Streaks

## Phase Goal

Record what happened each day, and compute streaks that respect each habit's schedule:
- check-ins keyed by **(habit, local date)**: done (with a count), skipped, undo;
- "due today" in the user's own zone;
- streaks for daily, weekday and "N times a week" habits, with skip as a neutral day and a grace for today;
- the streaks in **SQL** (gaps and islands), checked against a plain **Python reference** on random calendars with **Hypothesis**;
- travel and DST tests.

## What Was Implemented

**Table** `habit_entries` (one migration, tested upgrade → downgrade → upgrade)
- Primary key **`(habit_id, local_date)`**: a natural key, so two phones ticking the same day offline talk about the same row.
- `status` DONE / SKIPPED, `count` (CHECK: DONE 1–1000, SKIPPED 0), `note`.
- `user_id` stored (for Phase 4's per-user change feed), plus the sync columns `version` + `deleted_at`.

**The rules** (`app/domain/streaks.py`, the readable reference)
- DAILY / WEEKDAYS: one period per due day. Done = count ≥ `targetPerDay`; SKIPPED = neutral; today not done yet = neutral (grace); anything else = missed. Off-schedule days are ignored.
- WEEKLY_TARGET: one period per week (weeks begin on the user's `weekStart`); the streak counts **weeks**.
  - The week's target is capped by the days available (a habit started on Saturday needs at most 2 days that week).
  - Each skipped day lowers the week's target by one. Skipping the whole target makes the week neutral.
  - The current week has grace until it ends.
- Streaks: NEUTRAL periods are removed, then `longest` = the longest run of DONE, `current` = the run at the end.
- Completion rate: DONE / (DONE + MISSED) over the last 30 days (weekly: this week + 4 before); `null` when nothing was due yet.

**The SQL** (`app/repositories/stats_repository.py`)
- One query for **all** of a user's habits (or a chosen few): `generate_series` over dates, window functions, gaps and islands, `DISTINCT ON`, `FILTER`.
- Used by every habit response: one stats query per request, however many habits (no N+1).

**Endpoints**

| Method | Path | Notes |
| --- | --- | --- |
| PUT | `/api/v1/habits/{id}/entries/{date}` | `{"status": "DONE", "count"?, "note"?}` or `{"status": "SKIPPED"}`. 201 when the day had no live entry, else 200. Answers with the entry **and the habit with fresh stats** |
| DELETE | `/api/v1/habits/{id}/entries/{date}` | undo = a tombstone; 204 again on repeat; 404 if nothing was recorded |
| GET | `/api/v1/habits/{id}/entries?from=&to=` | live entries; default the last 30 days; at most 366 |
| GET | `/api/v1/today` | the user's local date and zone, and the habits due today |
| GET/PUT/PATCH | `/api/v1/habits...` | every habit now has `stats` |

`stats`: `asOf`, `streakUnit` (DAYS/WEEKS), `currentStreak`, `longestStreak`, `completionRate`, `dueToday`, `completedToday`, `todayStatus`, `todayCount`, `weekDone` / `weekTarget` (weekly habits).

**Which dates may be checked in:** from the habit's start date up to the **latest date anywhere on Earth** (today in UTC+14, Kiribati). A traveller whose phone is a day ahead of their settings isn't refused; an entry for the user's "tomorrow" simply counts once that day arrives.

**One lock per habit:** every check-in locks the habit row first, so two writes to one habit take turns. The entry upsert needs no `ON CONFLICT`, and a check-in can't slip in during a delete.

**Code moved:** the rules live in a new `app/domain/` package (pure Python, imports nothing from schemas or services). Under `app/services/` they caused a circular import.

**Demo data:** the seed script adds ~2 weeks of check-ins ending yesterday (Karachi). Re-running it on the same day changes nothing.

## How a Check-In Flows

```text
PUT /habits/7c9e.../entries/2026-12-01  {"status": "DONE"}
  EntryPut: count fits the status
  SELECT habit FOR UPDATE           ← 404 not mine · 410 deleted · now the habit's writes take turns
  start_date <= 2026-12-01 <= today in UTC+14
  entry (habit, day): none → INSERT (201) · tombstone → revive, version+1 (201) · live → change if different (200)
  COMMIT
  stats query for this habit (user's today + week start from /settings) → {entry, habit + stats}
```

## Tests

134 tests, all passing, stable over repeated runs. New in this phase:

| File | Tests | What it proves |
| --- | --- | --- |
| `test_streak_rules.py` | 17 | one readable example per rule: grace, skip, partial counts, weekdays, weeks, first-week cap, week start |
| `test_streak_equivalence.py` | 2 | **400 random calendars**: SQL == Python on every number; many habits in one query |
| `test_entries.py` | 21 | the endpoints, stats on every response, `/today`, the habit lock under a forced race, travel west, a DST weekend |

Proving the tests can fail:
- **Five deliberate bugs** put into the SQL one at a time (no today's grace, no first-week cap, NEUTRAL not removed, no week grace, tombstones counted): Hypothesis caught every one.
- Its shrunk example for the missing first-week cap: *"2× a week, started on a Sunday, today is that Sunday, Monday weeks, no entries"*. SQL said 2 days needed, Python 1.
- The concurrent check-in test, with the habit lock removed: first it still **passed** (3 of 3), proving nothing. With a forced 0.2 s overlap it now fails without the lock (`[201, 409]`) and passes with it.

## Verified on the Running Server

With the seeded demo login (curl):
- `/today` (30 Nov, Asia/Karachi): Drink Water streak 7 days, Morning Run 6 (a Monday, so due), Read a Book 5, Study Swift 0 weeks (0 of 3 this week), Review Budget 2 weeks.
- Drink Water: `count: 3` → 201, not complete, streak still 7. Then `{"status": "DONE"}` → 200, count 8, complete, streak **8**.
- Undo → 204. History from 25 Nov shows the skip and the done days.
- A check-in for 2030-01-01 → 422 "hasn't started anywhere yet".
- `/openapi.json` builds; no errors in the server log.

The demo user's today entry for Drink Water stays in `momentum_db` as a tombstone (my test).

## Problems Found and Fixed During This Phase

1. **Circular import.** `app/schemas/habit.py` needed the streak types from `app/services/streaks.py`, and importing anything under `app/services` runs its `__init__`, which imports the habit service, which imports the schemas. Fixed by moving the pure rules to `app/domain/`.
2. **A race test that proved nothing** (Evently's lesson again): see above. Forced with a pause after reading the entry.
3. **A green test I didn't trust yet.** The SQL-vs-Python test passed on its very first run. A test that has never failed might not be testing anything, so I planted the five SQL bugs above before believing it.

## Interview Notes

- *"How do you compute a streak in SQL?"* Gaps and islands: number the rows twice (all, and per outcome) with `row_number()`; the difference is constant inside a run, so `GROUP BY` it. Remove neutral rows before numbering.
- *"How do you know your SQL is right?"* A simple reference implementation plus property-based tests on random inputs, and mutation checks that the tests catch planted bugs.
- *"Natural or surrogate key for a check-in?"* Natural `(habit, date)`: the real-world thing exists once per day, and two offline devices must converge on one row.
- *"What does `generate_series` over dates avoid?"* DST: stepping dates by `1 day` is always one calendar day; stepping a TIMESTAMPTZ in a DST zone isn't.
- *"Where do you put 'today'?"* On the server: now (UTC) + the user's zone. But accept check-ins up to the latest date on Earth, so travellers and offline phones aren't refused.
- *"Why lock the parent row?"* It serializes all writes to one habit and its entries with a single lock, so the child upsert can't race, and a delete can't interleave.
- *"Why not store the streak?"* It changes when nothing is written (midnight passes). Store facts, derive the rest; cache later only if measurements say so (Phase 6).

## Learning Checklist

- [ ] Read the `STATS_SQL` CTEs in order and say what each one adds
- [ ] Run `pytest tests/test_streak_equivalence.py --hypothesis-show-statistics` and read the numbers
- [ ] Plant one of the five SQL bugs yourself and read Hypothesis's shrunk example
- [ ] Explain why a skipped day lowers a weekly target instead of counting as done
- [ ] Explain why 2 December is accepted at 12:00 UTC on 30 November but 3 December isn't
- [ ] Turn on `SQL_ECHO=true`, call `GET /api/v1/habits`, and count the queries
- [ ] Explain why the race test needed the 0.2 s pause

## Next: Phase 3

Routines (ordered with fractional indexing), per-day routine checks, goals counted in period windows (manual or linked to a habit), the achievement rules engine (run inside the check-in's transaction, unlocked exactly once with `ON CONFLICT DO NOTHING`, plus a backfill script), and `GET /search`.
