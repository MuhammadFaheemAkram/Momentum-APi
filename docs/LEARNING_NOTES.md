# Learning Notes

Concepts collected across all phases, like SpendWise's and Evently's notes. Each section says which phase introduced it.
Async itself (the event loop, `await`, `AsyncSession`) is explained in Evently's notes and isn't repeated here.

---

## Phase 1: Time, Ids and Versions

### 1. An instant is not a day

Two kinds of time, stored in two different column types:

| | Example | Python | PostgreSQL | Kotlin (java.time) |
| --- | --- | --- | --- | --- |
| An **instant**: when something happened | `2026-11-30T19:30:00Z` | aware `datetime` | `TIMESTAMPTZ` | `Instant` |
| A **local date**: which day of my life | `2026-12-01` | `date` | `DATE` | `LocalDate` |
| A **wall-clock time**: "07:30 wherever I am" | `07:30` | `time` | `TIME` | `LocalTime` |

The same instant is a different day in different places:

```text
2026-11-30T19:30Z   Karachi (UTC+5)    00:30 on 1 December
                    London (UTC+0)     19:30 on 30 November
                    New York (UTC-5)   14:30 on 30 November
```

A habit day is a **local date**. "I meditated on 1 December" stays true when I fly to London, when the clocks change, and when the server is in Virginia. So the API's rule is:
- the client sends days as `"YYYY-MM-DD"`, never as an instant;
- when the server needs "today", it takes **now (UTC) + the user's IANA zone** (`local_today()` in `app/core/local_time.py`).

### 2. Both apps get the day wrong (the time lab)

`app/lab/time_lab.py` reproduces each bug; `tests/test_time_lab.py` proves it.

**Android** stores `currentTimeMillis() / 86_400_000`: the number of **UTC** days since 1970.
- A Karachi user's check-in between 00:00 and 04:59 lands on yesterday (a test checks all 24 hours: exactly 5 are wrong).
- A New York user's check-in after 19:00 lands on tomorrow.

**iOS** stores `calendar.startOfDay(for: date)`: an **instant**, "midnight in the phone's zone", and compares it with `==`.
- Fine while the phone stays in one zone.
- Fly **west** (even Dubai, one hour from Karachi): the stored midnight falls on the previous day there, so the check-in moves back a day.
- Fly **east** (Tokyo): the day still looks right, but "did I do it today?" compares with Tokyo's midnight, a different instant, and answers no.

**Counting days in seconds** (`seconds // 86_400`): the night the clocks jump forward lasts 23 hours, so it counts as zero days. Subtracting **dates** counts calendar days and is always right (iOS's `Calendar.dateComponents([.day])` does this correctly).

**A fixed offset for a reminder**: "07:30 at +01:00", saved in winter, fires at 08:30 all summer. Store the wall-clock time and the **zone name**; convert per day.

Try them in Swagger (`/lab/time/check-in`, `/reminder`, `/day-length`); each description has examples.

### 3. Daylight saving: gaps and folds

In Europe/Berlin:
- **28 March 2027**: at 02:00 the clocks jump to 03:00. **02:30 never happens** (a gap).
- **31 October 2027**: at 03:00 the clocks go back to 02:00. **02:30 happens twice** (a fold).

A daily reminder at 02:30 must still fire exactly once on both nights. `local_moment()` decides:
- gap → move **forward** by the gap (fires at 03:30);
- fold → the **first** of the two (summer time).

That's the same choice as iOS's `Calendar` and java.time's `ZonedDateTime`, so the server and the phones agree.

How Python tells them apart: `datetime` has a `fold` flag (PEP 495, 0 = first, 1 = second).
- In a **fold**, `fold=0` and `fold=1` give different UTC offsets.
- In a **gap**, converting to UTC and back gives a different wall-clock time than the one you asked for.

And: an **IANA name** (`Europe/Berlin`), never an offset (`+01:00`). The name knows the rules for every date; the offset is only right for half the year. `timeZone: "+05:00"` is rejected (422).

### 4. One clock for the whole server

Everything that asks "what time is it?" calls `clock.utc_now()` (`app/core/clock.py`). Tests freeze it:

```python
frozen_clock.set("2026-11-30T20:00:00Z")   # 01:00 on 1 December in Karachi
```

Without this, a test about "today" passes or fails depending on the hour it runs (Evently's rate-limit test failed 1 run in 8 at the turn of a minute).

Python detail: call it as `clock.utc_now()`, a module attribute. `from app.core.clock import utc_now` copies the original function into your module, and the test's replacement never reaches it.

Android: the apps already do this (`AppClock` on Android, `clock.now()` on iOS).

### 5. Ids made by the phone

In SpendWise and Evently the **server** chose every id (`POST /accounts` → "your id is 3f2b..."). That can't work offline: a habit created in a tunnel needs an id before the server has heard of it.

So the phone generates a **UUID v4** (122 random bits) and sends it in the URL:

```text
PUT /api/v1/habits/7c9e6679-7425-40de-944b-e07fc1f90ae7      "make the habit with THIS id look like this"
```

- New id → **201 Created** (+ `Location`).
- Known id → **200**, replaced.
- Another account's id → **409 `ID_TAKEN`**. Two phones never pick the same UUID by accident, so this is someone guessing or copying. We never overwrite or reveal another user's row.

**Idempotent by design.** Evently needed an Idempotency-Key table to make `POST /rsvp` safe to retry, because each POST made a new ticket. A PUT with a client id is naturally safe: the second one finds the habit and writes the same values. And since the version only moves on a **real** change, a retry doesn't even look like an edit to other devices.

**The race a retry causes.** The same PUT can arrive twice at the same moment. Both SELECTs find nothing; a plain INSERT would make the second fail with 409. `INSERT ... ON CONFLICT (id) DO NOTHING RETURNING` makes the second INSERT **wait** for the first to commit, insert nothing, and report "no row". The service then locks the existing row and continues as a replace: 201 + 200, one row, version 1.

The test forces both requests to read "nothing" first (a 0.2 s pause after the SELECT, Evently's trick). Checked: without `ON CONFLICT`, the same test gets `[201, 409]`.

Android analogy: `UUID.randomUUID().toString()` in the ViewModel instead of Room's `autoGenerate = true`, and `@Insert(onConflict = IGNORE)`.

### 6. Versions and tombstones (the start of sync)

Every synced row gets two columns (`SyncColumnsMixin` in `app/models/base.py`):

- **`version`**: goes up on every real change. Phase 4 uses it for "give me everything since 57" and for `If-Match`.
- **`deleted_at`**: a **tombstone**. DELETE sets it (and bumps the version) instead of removing the row.

Why not a real `DELETE`? A phone that was offline asks "what changed since my last sync?". A deleted row is simply **absent**: the phone can't tell "deleted" from "unchanged" and shows it forever. A tombstone is a change like any other, so it reaches every device.

Rules in Phase 1:
- `GET` on a deleted habit → **410 `DELETED`** (the phone can drop its copy). Another user's habit → 404.
- `PUT`/`PATCH` on a deleted habit → 410. An old phone mustn't resurrect it. (Phase 5 turns "edit vs delete" into a real conflict rule.)
- `DELETE` twice → 204 both times, no new version.

### 7. The lost update (a known gap until Phase 4)

```text
phone   loads v1 "Walk"   → renames to "Run"            → v2 "Run"
tablet  loads v1 "Walk"   → changes the colour, PUTs its
                            whole copy, title still "Walk" → v3 "Walk"   ("Run" is gone, no error)
```

Nothing in the tablet's request says "I'm replacing version 1". `tests/test_habits.py::test_the_lost_update_known_gap` shows it.
- **Phase 4:** `If-Match: "1"` → the server answers **412 Precondition Failed** because the habit is at v2.
- **Phase 5:** the sync merges the two edits **field by field** (title from the phone, colour from the tablet).

Different from what the row lock (`FOR UPDATE`) prevents: the lock stops two requests from both turning v3 into v4. It can't know that a request was **based** on old data.

### 8. A sealed type in JSON (discriminated unions)

Android already models the schedule as a sealed interface. The API does the same with a `kind` field:

```json
{"kind": "DAILY"}
{"kind": "WEEKDAYS", "weekdays": [1, 3, 5]}
{"kind": "WEEKLY_TARGET", "timesPerWeek": 3}
```

```python
Schedule = Annotated[DailySchedule | WeekdaysSchedule | WeeklyTargetSchedule, Field(discriminator="kind")]
```

Pydantic reads `kind` first and validates against **that variant only**. So:
- errors point at the real field (`schedule.WEEKDAYS.weekdays`), instead of three failed attempts;
- a field from another variant (`{"kind": "DAILY", "weekdays": [1]}`) is rejected (`extra="forbid"`), not silently ignored.

Kotlin: `kotlinx.serialization` with a `classDiscriminator`.

In the database it's three columns (`schedule_kind`, `weekdays`, `weekly_target`). `HabitResponse.of()` turns them back into the one object.

Weekdays are **ISO**: 1 = Monday ... 7 = Sunday (Python's `isoweekday()`, java.time's `DayOfWeek`). iOS's Calendar uses 1 = Sunday, so the iOS app maps.

### 9. A CHECK that says NULL passes

The `schedule_shape` CHECK let "WEEKDAYS with no days" in, and the test caught it:

```sql
... OR (schedule_kind = 'WEEKDAYS' AND cardinality(weekdays) BETWEEN 1 AND 7 ...)
```

- `cardinality(NULL)` is NULL, so that branch was **NULL**, not FALSE.
- A CHECK rejects a row only when the result is **FALSE**. NULL counts as passing.

The fix adds `weekdays IS NOT NULL`. The rule: in a CHECK, any expression on a nullable column needs an explicit `IS NOT NULL` (or `COALESCE`). Kotlin's `null` checks are enforced by the compiler; SQL's three-valued logic isn't.

### 10. PUT replaces, PATCH changes, and PATCH validates the RESULT

- **PUT** = the whole habit. Fields left out get their **defaults** (`description` back to `""`).
- **PATCH** = only the fields sent (`model_fields_set`). `null` clears a nullable field (`reminderTime`).

`{"reminderEnabled": true}` is a fine patch on its own, but a habit with no reminder time would become invalid. So the service merges the patch into the stored habit and validates the **merged** result with the same `HabitPut` rules. One set of rules, no second copy to keep in sync.

### 11. `model_dump()` serializes (a bug found in this phase)

`LocalTime` outputs `"21:30"` instead of Pydantic's `"21:30:00"` (a `PlainSerializer`). But `model_dump()` runs serializers too, so the settings service got the **string** `"21:30"` and asyncpg refused to write it into a `TIME` column (500).

- `getattr(model, field)` gives the validated Python value (`datetime.time`).
- `model_dump()` gives the **output** form.

Use `model_fields_set` + `getattr` when the values go to the database.

### 12. Normalize so "the same" compares equal

`[5, 1, 3, 1]` → `[1, 3, 5]`, `#4caf50` → `#4CAF50`, `"  Read  "` → `"Read"`. Two devices writing the same habit in slightly different spellings must not look like an edit (a new version that every other device then downloads).

---

## Phase 2: Check-ins and Streaks

### 13. A natural key for a check-in

Habits get a random UUID from the phone. Check-ins don't: their key is **`(habit_id, local_date)`**.

"Drink water on 1 December" exists once. If each phone invented a UUID for its offline tick, syncing would produce **two** entries for one day. With the natural key, both phones talk about the same row, and the server can merge them (Phase 5).

The rule: when the real-world thing already has an identity, make it the key. Android: Room's `primaryKeys = ["habitId", "localDate"]`.

Undo is a tombstone, and because the key is the day, checking in again **revives the same row** with a new version.

### 14. Streak rules, written once

`app/domain/streaks.py` turns a habit's history into **periods** with an outcome: DONE, MISSED or NEUTRAL.

| | Period | DONE | NEUTRAL | MISSED |
| --- | --- | --- | --- | --- |
| Daily / weekdays | a due day | count ≥ targetPerDay | skipped; today not done yet | anything else |
| N per week | a week | done days ≥ target (capped, minus skips) | whole target skipped; the current week not met yet | anything else |

Then: drop NEUTRAL, longest run of DONE = `longestStreak`, the run at the end = `currentStreak`.

Why a "grace" for today: at 09:00 you haven't missed today's run yet. Without it, every streak would show 0 each morning (Android's bug: "0 unless today is done").

### 15. Gaps and islands in SQL

The classic pattern for "runs in a row". Number the rows twice and subtract:

```text
period  outcome  row_number() over all  row_number() per outcome  difference
Mon     DONE     1                      1                         0   ┐ island: 2
Tue     DONE     2                      2                         0   ┘
Wed     MISSED   3                      1                         2
Thu     DONE     4                      3                         1   ┐ island: 2
Fri     DONE     5                      4                         1   ┘
```

Inside a run both numbers rise together, so the difference is constant; `GROUP BY habit, difference` gives one group per run.

New SQL in `app/repositories/stats_repository.py`:
- **Window functions** (`row_number() OVER (PARTITION BY ... ORDER BY ...)`): number rows per group without collapsing them.
- **`generate_series(start, end, '1 day')`** over dates: a calendar as rows.
- **`CROSS JOIN LATERAL`**: a series per habit, using that habit's own start date.
- **`count(*) FILTER (WHERE ...)`**: several counts in one pass.
- **`DISTINCT ON (habit_id) ... ORDER BY habit_id, period DESC`**: the last row of each habit.
- **CTEs** (`WITH a AS (...), b AS (...)`): a long query as named steps, like local `val`s in Kotlin.

### 16. Property-based testing (Hypothesis)

Instead of examples I thought of, Hypothesis **generates** hundreds: random schedules, start dates, week starts, histories (done, partly done, skipped, undone, before the start, tomorrow). Each one runs through the SQL and the Python reference, and every number must match.

When they differ, Hypothesis **shrinks** the case to the smallest one that still fails. For a planted bug it reported: *2× a week, started on a Sunday, today = that Sunday, Monday weeks, no entries*. That's the bug described in one line.

Two habits that make it trustworthy:
1. **A reference simple enough to believe** (plain loops, no cleverness).
2. **Mutation checks**: plant bugs in the code under test and confirm the test fails. Five SQL mutations, five failures. A test that has never failed might not test anything.

Each example runs in a transaction that's rolled back, so 400 examples take about 2 seconds. Kotlin: kotest's `checkAll`, or jqwik.

### 17. Lock the parent

Every check-in locks the **habit** row (`FOR UPDATE`) before touching its entries. One lock then covers:
- two check-ins for the same habit (they take turns, so the entry upsert can't hit a duplicate key);
- a check-in during a delete of the habit.

The cost: one habit's writes are serialized. Fine for a person ticking habits; wrong for a hot shared row (Evently's seat counter used an atomic `UPDATE` instead).

And the usual race-test warning: the first version of the test passed **with the lock removed**. Only a forced overlap (a 0.2 s pause after the read) made it prove something.

### 18. Which "today"?

- The **user's today** (now + their settings' zone) decides streaks, grace, "due today", the rate window.
- Check-ins are accepted up to the **latest date on Earth** (today in UTC+14). A traveller's phone can be a day ahead of the server's idea of their zone, and an offline phone's sync must not be refused forever.
- An entry for the user's "tomorrow" isn't counted until that day comes; it's stored, not lost or moved (the iOS bug from §2, fixed).

### 19. No N+1

Every habit response carries stats. Computing them per habit would be 1 query for the list + 1 per habit ("N+1": 30 habits, 31 queries). `HabitService.respond()` sends **one** stats query for all the habits in the response.

### 20. A `domain` package breaks an import cycle

`schemas/habit.py` needed the streak types, which lived in `services/`. Importing anything in `services` runs `services/__init__.py`, which imports the habit service, which imports `schemas/habit.py`: a cycle. Pure rules now live in `app/domain/`, which imports nothing from schemas or services. Android: the `domain` module that doesn't depend on `data` or `ui`.

---

## Phase 3: Routines, Goals, Achievements, Search

### 21. Fractional indexing

Integer positions (`sortOrder` 0, 1, 2, 3) make a move rewrite every item in between. Two offline devices moving different items rewrite overlapping rows, and one move is partly lost.

A **rank** is a string that sorts between its neighbours ("between 1 and 2 there's 1.5"):

```text
V Bed   l Water   t Stretch           move Stretch to the top: rank_between(None, "V") = "G"
G Stretch   V Bed   l Water           one row changed
```

- Digits are base 62 (`0-9A-Za-z`, already in ASCII order). No trailing `0` ("V" and "V0" are the same fraction).
- When neighbouring digits leave no room (`V`, `W`), go one level deeper: `VV`.
- Ranks grow slowly when you keep inserting in the same gap; real apps rebalance once in a while.
- The phones compute ranks themselves offline, so the algorithm must give **identical** results in Python, Kotlin and Swift. Python's `round()` rounds halves to even (`round(2.5) == 2`), the others round up: hence the integer formula `(low + high + 1) // 2` and a shared test vector in `tests/test_ranks.py`.
- Ties can happen (two offline phones picked the same rank): order by `(rank, id)` so every device agrees.

### 22. Collation: how a database compares text

PostgreSQL's default collation here is `en_US.UTF-8`: dictionary order, "a" before "Z", case ignored at first. Ranks need **byte order** ("Z" = 90 < "a" = 97), so the column is `String(64, collation="C")`. Without it even a plain append list (V, l, t) comes back as l, t, V: six tests failed when I removed it.

Kotlin: `compareTo` on Strings is already code-point order; SQL isn't unless you say so.

### 23. Period windows instead of reset jobs

A goal's progress belongs to a **window**: `(goal_id, period_start)` is the key. When a new week begins, its row doesn't exist yet, so the count is 0. Old windows stay as history.

A "reset at midnight" job has to answer *whose* midnight (users live in every zone), what if it didn't run, and what about a phone that was offline over the weekend. The window design has none of those questions.

HABIT and ALL_HABITS goals store nothing: they count completed check-ins inside the window on read, like streaks.

### 24. Rules as data

A badge is a **row**: a rule kind + a threshold. The kinds are code (`app/domain/achievements.py`); the badges are data. A new "100-day streak" is one migration row and a backfill, with no app release. Both apps had the 5 badges hard-coded, with different ids.

`rule_kind` is a plain string column, not a PostgreSQL ENUM: adding a kind then needs no `ALTER TYPE` migration.

A **data migration** inserts the initial rows. It copies the list instead of importing it: a migration must do the same thing forever, even after the app's list changes.

### 25. Side effects in the same transaction

The engine runs inside the check-in's transaction, after a `flush()` (so its queries see the new entry) and before the single `commit()`:
- instant feedback: the 7th tick returns `newAchievements: [streak_7]`;
- all-or-nothing: never a badge without its check-in.

A background job would be the choice if the check were slow; Phase 7 has jobs for things like the daily summary.

### 26. Exactly once with `ON CONFLICT DO NOTHING RETURNING`

Two check-ins of **different** habits hold different habit locks, so they can run the engine at the same moment and both decide "first completion is earned". Both INSERT `(user, code)`:
- the first gets a row back from `RETURNING` → it reports the badge;
- the second **waits** for the first transaction, conflicts, does nothing, and `RETURNING` gives nothing → it reports nothing.

A plain INSERT would fail the second **check-in** with a 409. The test forces the overlap (a 0.2 s pause inside the engine), and I checked that it fails without `ON CONFLICT`.

### 27. Backfills

A new badge must reach users who **already** earned it. `scripts/backfill_achievements.py` runs the same `evaluate()` for every user:
- keyset paging (`WHERE id > last ORDER BY id LIMIT n`), never OFFSET;
- one transaction per user (a crash halfway keeps the work done; no long locks);
- repeat-safe, even while users are checking in (the same `ON CONFLICT` rule).

### 28. Search with LIKE: escape the wildcards

`ILIKE '%run%'` over a user's few hundred rows is microseconds; full-text search (Evently) pays off on a big shared catalogue, and `pg_trgm` only if one user had huge data. Measure before adding indexes.

The value is a bound parameter, so there's no SQL injection. But `%` and `_` are still **wildcards** inside the pattern: a search for `my_habit` would match "my habit", and `100%` would match "1000 steps". `like_pattern()` escapes `\`, `%` and `_` first, and the query says `ESCAPE '\'`.

### 29. A generic repository

Phase 1's create-or-replace (lock, insert-if-absent, ownership, tombstone, version bump on real change) now exists once, as `SyncedRepository[Model]` (`app/repositories/synced_repository.py`), for routines, items and goals. Kotlin: `class SyncedDao<T : SyncedEntity>`.
