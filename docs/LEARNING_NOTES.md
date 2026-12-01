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

---

## Phase 4: Sync I

### 30. A change feed: one cursor per device

Every synced row carries `version` and `deleted_at` (Phase 1). In Phase 4 the version becomes **one growing number per user, across all tables**. A phone then needs to remember one value:

```text
GET /sync/changes?since=0     → everything (a new device), page by page
GET /sync/changes?since=549   → only what changed after 549, deletions included
```

The phone applies the changes to its local database (Room / SwiftData) and stores `nextSince`. Records are **stored facts** only; derived numbers (streaks, goal progress) are computed or fetched separately.

### 31. The commit-order gap

A global sequence (or a timestamp) gives numbers when a transaction **asks** for one, but rows become visible when it **commits**:

```text
A: nextval → 41 (slow)     B: nextval → 42, commit     phone: sees 42, remembers 42
A: commit 41               phone: "since 42" → 41 never arrives
```

`tests/test_commit_order_gap.py` reproduces it with two real transactions. It's a classic bug in hand-made sync and in "updated_at > last_sync" APIs.

### 32. The fix: a counter row locked until commit

```sql
INSERT INTO user_change_counters (user_id, last_version) VALUES (:u, 1)
ON CONFLICT (user_id) DO UPDATE SET last_version = user_change_counters.last_version + 1
RETURNING last_version
```

The UPDATE locks the user's counter row until the transaction ends, so the next writer of the same user **waits** and gets the next number only after the first one committed. Versions are therefore given out in commit order. The test shows the second writer still waiting 0.3 s later.

- Cost: one user's writes take turns (milliseconds; fine for one person's devices). Different users never wait.
- Gaps (a rolled-back transaction "used" a number) are harmless; out-of-order commits are not.
- Alternatives you'll meet: a global lock (simple, slow), or reading only up to the oldest still-open transaction (what PostgreSQL's logical replication effectively does).

### 33. One rule, applied automatically: `before_flush`

SQLAlchemy calls a `before_flush` hook just before it writes. `stamp_versions` gives every new row and every **really changed** row (`session.is_modified`) its next version. Services no longer touch `version`, so nobody can forget it. Core `INSERT ... ON CONFLICT` statements skip the flush and call `next_version()` explicitly.

Kotlin analogy: an OkHttp interceptor or a Room `@TypeConverter`: one place that applies a rule to everything passing through.

### 34. A data migration that renumbers

Old rows had per-row versions (many rows at "1"). Paging with `version > since LIMIT n` breaks on ties (a page border inside a group of equal versions skips rows). The migration renumbers each user's rows 1..N with `row_number() OVER (PARTITION BY user_id ORDER BY updated_at, table, key)`, deterministic thanks to the tie-breakers, then starts each counter after the maximum.

### 35. Isolation levels: READ COMMITTED vs REPEATABLE READ

- **READ COMMITTED** (PostgreSQL's default): each **statement** sees the latest commits.
- **REPEATABLE READ**: the whole **transaction** sees one snapshot.

The feed runs 9 queries (counter + 8 tables). Under READ COMMITTED, a commit between them could put a version into the counter that the table queries ran too early to see. `nextSince` would then jump over it. One snapshot makes them agree.

`SET TRANSACTION ISOLATION LEVEL ...` must be the first statement of a transaction, so the service commits the login check's transaction first.

### 36. Merging pages from several tables

Take `LIMIT n + 1` from **each** table (one table alone may fill the page), merge, sort by version, cut to n. If anything was left over, `hasMore` is true. Because versions are unique per user, "the last version in this page" is an exact keyset cursor. When nothing is left, `nextSince` = the counter, so trailing unused numbers aren't asked about again.

`since` above the counter means the phone knows versions this server never gave out (a restored backup): **409 `SYNC_RESET_REQUIRED`**, start over from 0.

### 37. Two kinds of ETag

| | Read caching | Write precondition |
| --- | --- | --- |
| Header | `ETag: W/"5d1c…"`, request `If-None-Match` | request `If-Match: "12"` |
| Tag | **weak**, a hash of the response body | **strong**, the row's version |
| Result | **304 Not Modified**, no body | **412 Precondition Failed** if it changed |
| Why | our reads include derived data (streaks change at midnight with no write) | "only if nobody changed it since I read it" |

RFC 9110: `If-Match` uses strong comparison, so a weak tag can never satisfy it (a malformed or weak `If-Match` fails safely).

OkHttp's cache and URLSession send `If-None-Match` by themselves; `If-Match` is something the app sends on purpose (Retrofit `@Header("If-Match")`).

### 38. Optimistic concurrency closes the lost update

Phase 1's tablet overwrote the phone's rename. With `If-Match: "<version it edited>"` the tablet gets 412 and the current version in `ETag`. It reloads, then retries (Phase 5 will merge automatically).

The check runs **under the row lock** (`SELECT ... FOR UPDATE`), so nothing can change the row between the check and the write. A retried DELETE of an already-deleted row stays 204: the retry's goal is already reached.

## Phase 5: Sync II

### 39. Pushing offline changes: a queue of mutations

The phone records every offline edit as a **mutation** in a local table (Room / SwiftData) and sends the queue, oldest first, to `POST /sync/push`:

```json
{"mutationId": "0b7e…", "entity": "HABIT", "op": "UPSERT",
 "key": {"id": "7c9e…"}, "base": {"title": "Walk"}, "fields": {"title": "Run"}}
```

A sync is **push, then pull**. The pull also brings back the merged result of the phone's own changes. Each mutation gets its own answer (APPLIED, MERGED, CONFLICT or REJECTED) together with the row as the server now has it, so the phone can replace its optimistic copy right away.

### 40. Exactly once: a claim per mutation, in the same transaction

Answers get lost (tunnels, timeouts), so the phone **must** resend. Every mutation carries a client UUID. The server claims it with `INSERT INTO sync_mutations ... ON CONFLICT DO NOTHING RETURNING`:
- **Claimed:** apply the mutation and store the answer in the same row.
- **Already there:** return the stored answer (`replayed: true`) and apply nothing.

The claim, the effect and the answer commit **together**, so "applied but not recorded" can't happen. A retry that arrives while the original is still running waits on the primary key until the original commits, then finds it.

This is Evently's Idempotency-Key per *change* instead of per request. It matters most for counters: "+2 books" applied twice counts 4.

### 41. Who commits? The unit of work

Until Phase 4 every service method ended with `commit()`. A push applies up to 200 changes and must commit them, plus their stored answers, **once**. So services now call `save(db)`:
- normally it commits;
- inside a push (`outer_transaction(db)`) it only flushes.

The **outermost caller owns the transaction** (Room: DAO calls inside `withTransaction { }`). The online endpoints and the push run the same service code and follow the same rules.

### 42. Savepoints: one bad change doesn't sink the batch

`async with db.begin_nested():` opens a **SAVEPOINT** inside the transaction. If a mutation is rejected (invalid, not found, someone else's id), only its own work is rolled back; the others still count. Without savepoints, one REJECTED mutation would force rolling back all 200, and the phone would retry the same poisoned batch forever.

### 43. The three-way merge (base, mine, theirs)

For each field the phone **really** changed:

| Who changed it | Result |
| --- | --- |
| only the phone (`theirs == base`) | mine |
| neither (sent along unchanged: `mine == base`) | theirs, no conflict |
| both | the entity's **resolver** |

Fields the phone didn't change are never sent, so they never overwrite another device's edits: the phone renames, the tablet recolours, and **both** survive. This is the same three-way merge git does with lines.

**Why base values and not a `baseVersion`?** A version says *that* the row changed, not *which field*; the server keeps only the latest row. Worse, two offline edits on one phone (Walk → Run → Sprint) would both carry the same base version, so the second would conflict with the first. With base values the second says "Run → Sprint", the server has "Run", and the edit applies.

**Order matters.** Ask "who changed it" *before* "are the values equal". Two increments 2 → 4 and 2 → 4 are equal values but two changes. Writing the convergence harness's counter property exposed the version of the function that checked equality first, and the harness fails if it is put back.

### 44. Resolvers: rules per type, never phone clocks

- **Default (`keep_theirs`):** the first device to sync wins. The other gets CONFLICT with the server's value.
- **Check-ins (`done_beats_skip`):** DONE beats SKIPPED (a done is a fact; a skip only means "not today"); the larger count wins; a written note beats an empty one. Changing DONE → SKIPPED *after seeing* the done is an ordinary edit, not a conflict.
- **Counters (`add_increments`):** theirs + (mine − base). +1 and +2 from base 2 give 5. A counter is a tiny CRDT: increments commute.
- **Ranks:** just a field. Moving *different* items merges, because each move is one row (Phase 3's fractional indexing).

**Deletes win.** An edit of a deleted habit is dropped; a delete applies even over edits the phone never saw. An **undo** of a check-in is different: it's a quick toggle, so a stale undo (the entry changed since the phone saw it) loses with CHANGED_SINCE. A **new** check-in (base null) on an undone day records the day again: day-keyed rows have no identity to "resurrect".

Nothing looks at a phone's clock. "Last edited at 10:02 on the phone" can't be trusted (a phone set to 2030 would win everything), so the order in which the **server** receives changes decides.

### 45. The answer always describes the row at the key

Every answer includes the server's current row for the mutation's key, including REJECTED and CONFLICT answers. Two cases show why:
- **A rejected new row:** without the answer's `deleted: true`, the phone would keep its optimistic copy forever. The next pull doesn't mention a row the server never had.
- **An edit of a check-in whose habit was deleted:** the conflict is about the habit, but the *entry* still exists, so the answer is that entry (`deleted: false`). Answering "deleted" would make one phone drop a row every other device still has, and the devices would diverge silently.

### 46. Convergence testing: a model of the client

`tests/test_convergence.py` simulates two phones the way the apps will work:
- local edits with base values;
- a pending queue;
- lost answers;
- push, then pull.

Hypothesis draws random histories. At the end it checks five properties:
1. both phones and a fresh one are identical;
2. a field changed by only one phone keeps that phone's value;
3. deletes win;
4. the counter equals the sum of all increments;
5. DONE beats a stale skip.

**Test the test:** plant bugs on purpose and check the harness catches them. The first version spread the phones over 2 habits × 2 days and caught 1 of 5 planted bugs, because the phones rarely touched the same row. With one day and 150 examples it catches all 5. A small world means many collisions, and collisions are where sync bugs live.

**Two races, two mechanisms:**
- A retry racing the original waits on the claim's **primary key**.
- Two pushes with the same mutations in **opposite orders** would deadlock: each holds one claim and waits for the other's. Locking the user's change counter **first** in every push makes them take turns. The test forces the bad interleaving with a short sleep and gets a 500 without the lock.

## Phase 6: Analytics at Scale

### 47. Read models: define each number once, on the server

Before writing a query, look at what the screens actually show. Both apps were surveyed; they had three consistency formulas and two "today" denominators. The API now defines:
- **consistency** = the mean of each active habit's 30-day rate;
- **due** = per the schedule, with skips neutral;
- **archived habits** = no rates, but kept in history counts.

The apps display these numbers instead of computing their own. Kotlin analogy: one shared `UseCase` instead of one per screen.

### 48. Calendars with `generate_series` + `LEFT JOIN`

A day without check-ins has no row, yet the chart needs "0". `generate_series(:start, :end, '1 day')` makes every day, and `LEFT JOIN habit_entries` keeps the empty ones. `count(c.day)` counts only real matches (`count(*)` would count the empty row as 1).

Weeks work the same way with `'7 days'`, starting from the user's week start.

### 49. Measure first: what grows with what?

`EXPLAIN (ANALYZE, BUFFERS)` shows, for each node, the actual time, the rows, and `shared hit` (the page was in memory) vs `read` (it came from disk).

For the heaviest user everything was an index scan and a hit, yet it took ~31 ms. The time went to CPU: ~13,000 generated day periods plus window functions.

The lesson: the table holds 2.6M rows, but **the work grows with one user's history**. An index finds rows fast; it can't make a 3-year streak calculation smaller. The fixes that can are caching the result, or storing partial results (a rollup).

### 50. Big test data inside the database

`INSERT ... SELECT` with `generate_series` and `random()` made 2.6M rows in 26 s; row by row from Python would take hours. `setseed()` makes `random()` repeat between runs.

**The trap:** in `generate_series(1, 1 + random() * 6)` inside a `LATERAL` join, PostgreSQL evaluated `random()` **once** for the whole query, so every user got 5 habits. Draw per-row randoms as columns of that row first.

**Always check the distribution** (`avg`, `min`, `max`, percentiles) before trusting a benchmark.

### 51. Benchmarks that don't lie

- **Percentiles, not averages:** p95/p99 are the users who wait.
- **Cold vs warm:** with 128 MB of `shared_buffers` and 716 MB of data, the first touch of a user's rows is slower. Report both, or the endpoint you measure first looks worse.
- **Group the users by what drives the cost:** normal vs power users.
- **Check that the load is what you think:** `random.Random(1).choice(...)` inside a loop made a new generator each time and picked the same user 2,000 times.
- **Measure throughput with concurrency:** latency alone hides where the database CPU runs out (320 vs 4,000 req/s).

### 52. Cache-aside with version keys

1. Build the key.
2. `GET` it; on a hit, return it.
3. On a miss: compute, `SET` with a TTL, return.

Invalidation is the hard part of caching. Here it's free: the key contains the user's **change-counter version** (Phase 4) and their **local date**. Every write path (online, sync push, scripts, settings) moves the counter, so the next read builds a new key. No `DELETE` anywhere, nothing to forget, and old keys expire.

**Order:** read the version **before** computing. The other way round, old data could be stored under the new version.

**Fail open:** short timeouts, catch `RedisError`, compute instead, log a warning. A cache must never be needed for correctness.

**Store the bytes**, not objects: a hit then skips the queries, the Python work and the serialization.

### 53. What not to cache, and when rollups pay

The calendar costs 0.9 ms to compute; a hit saved 0.4 ms and a miss added 0.4 ms. A cache only pays when computing costs clearly more than a round trip to Redis.

**Rollup tables** (stored partial results, updated on writes) speed up **every** read, including the first after a write, which a cache can't. They cost:
- work on every check-in;
- jobs for changes that come from time alone (midnight, grace periods, rate windows);
- full recomputes after retroactive edits (a schedule change, a check-in for last month).

Here that buys ~25 ms for 1% of users, so they weren't built. The written trigger to revisit: power users' first reads pass ~100 ms.

### 54. Redis in a Python app

- `redis.asyncio` is the async client: `await r.get(key)`.
- Create **one** client per process (it holds a connection pool) and close it at shutdown (`lifespan`).
- Use separate logical databases so data never mixes: dev 0, benchmark 14, tests 15.
- `SCAN` (`scan_iter`) walks keys without blocking Redis; `KEYS` blocks it, so use `KEYS` only in a quick check at the terminal.

Kotlin analogy: one shared `OkHttpClient`, never one per call.

## Phase 7: Jobs, Notifications and the Data Lifecycle

### 55. A job queue library: what arq gives you

Evently built a worker by hand (poll, `SKIP LOCKED`, a semaphore, graceful stop). arq is that, as a library on Redis:
- **a queue** (`enqueue_job("build_export", id)`, any worker picks it up);
- **cron jobs** (with a lock, so several workers don't all run them);
- **concurrency** (`max_jobs`) and **timeouts** per job;
- **shutdown** on SIGTERM (by default arq CANCELS running jobs and retries them later; Phase 8 adds a wait: section 67);
- **job ids** for de-duplication.

A job is just `async def job(ctx, ...)`, and `ctx` carries shared resources set up once in `on_startup`. That makes jobs easy to test: call them with your own `ctx`.

Kotlin analogy: WorkManager, but for a server, with cron.

### 56. A queue is not a transaction: keep the outbox

"Commit the badge, then enqueue the push" loses the push if the process dies in between, or if Redis loses its data. What must not be lost is a **row**, committed with the change. Redis only says "do it now".

A dispatcher (every 10 s) re-hands anything still PENDING, so a lost queue entry costs seconds, never a notification. The same goes for export and deletion requests: commit the row, enqueue as best effort, and the dispatcher catches stragglers.

### 57. "9 pm local" for every user: one query, not a timer each

`now AT TIME ZONE user.time_zone` gives each user's wall clock. Due = `local date + summary time`; send if `due <= wall clock < due + 3 h`, checking today and yesterday.

| Case | What happens |
| --- | --- |
| A late worker | it still sends within 3 h, never at 4 am |
| DST gap (02:30 doesn't exist) | 03:00 is past it, so it goes at 03:00 |
| DST fold (01:30 twice) | the dedupe key per local date keeps it to once |

Moving or changing the time needs nothing rescheduled: the next minute's query simply sees it.

### 58. Exactly-once effects = at-least-once + idempotency

Delivery across systems is at least once. Exactly once is built from:
- **dedupe keys** on creation (`summary:<user>:<date>` + `ON CONFLICT DO NOTHING`);
- **job ids** (`deliver:<id>:<attempt>`);
- an **Idempotency-Key** to the push provider;
- a **status check** at the start of every job ("not pending" → do nothing).

### 59. Retries, backoff, dead letters, all on the row

Keep retry state in PostgreSQL (attempts, `available_at`), not only in the queue:
- **exponential backoff** (30 s × 2^(n−1)) with **jitter**, so retries don't all arrive at the same second;
- after the maximum: **FAILED**, a dead letter kept with its error for someone to inspect.

Decide **at send time** whether it's still true: a nudge about habits done meanwhile becomes SKIPPED.

### 60. Streaming big files

- **Export:** `stream_scalars(... .execution_options(yield_per=1000))` uses a server-side cursor (1,000 rows per round trip); each row is written as it arrives. Memory stays flat whatever the history.
- **No half files:** write to `.partial`, then `os.replace()` (atomic).
- **Download:** `FileResponse` reads in chunks.

Kotlin analogy: a `Flow` collected into a file, not `toList()`.

### 61. Deleting and resetting, the careful way

**Account deletion:**
- close the account **at once** (inactive, sessions revoked);
- delete in the background in **batches** (short transactions, children before parents, the user last);
- make the job safe to re-run, and refuse to delete an account that didn't ask.

**Reset progress** is a synced change, so it tombstones rows. One bulk UPDATE skips the ORM's version hook, so it takes a **range** of versions from the counter (`allocate_versions`) and numbers rows with `row_number()`.

### 62. Purging tombstones in a sync system

Tombstones exist so devices learn about deletions; purge them after 90 days, but:
- **record the horizon** (`purged_version`). A phone whose `since` is below it gets 409 `SYNC_RESET_REQUIRED` instead of silently keeping deleted rows;
- **keep tombstones that something references.** Deleting them would CASCADE into child rows without new versions.

Other data has simpler retention: handled sync mutations after 30 days, old notifications after 90, export files after 24 h.

### 63. Test the real start-up too

The tests imported `app.main` first, so they never hit a circular import that broke `arq app.jobs.worker.WorkerSettings`, which imports the worker first. A test that runs `python -c "import app.jobs.worker"` in a fresh process reproduces the real start.

Similar check: after `pip install`, run `pip check` and re-run the tests. Installing arq silently downgraded redis-py.

## Phase 8: Production

### 64. Containers: one image, several services

**One image, several entry points:**
- `Dockerfile` packages the code once.
- `docker-compose.yml` starts that image as `migrate` (runs and exits), `api`, `worker` and `push`, next to `postgres` and `redis`.

Kotlin analogy: one APK, several activities.

**What matters in practice:**
- **Layer order:** copy `requirements.txt` and `pip install` *before* copying the code. A code change then reuses the cached dependency layer.
- **`exec` in the start command:** `sh -c "... && exec uvicorn ..."` makes Uvicorn PID 1, so it receives Docker's SIGTERM. Without `exec`, the shell receives it and ignores it, and Docker kills everything 10 s later.
- **A non-root user**, plus a directory created and owned by that user in the image. A named volume mounted there copies that ownership, so the worker can write exports and the API can read them (**one shared volume**, two containers).
- **Start-up order with conditions:**
  - `migrate` waits for `db: service_healthy`;
  - `api` and `worker` wait for `migrate: service_completed_successfully`.
  - No "sleep 5 and hope".
- **The connection budget:** every process has its own pool, so processes × (pool + overflow) must stay under PostgreSQL's `max_connections` (100).
- **Secrets:** come from `.env` through `${VAR:?message}`. Compose refuses to start without them. `.dockerignore` keeps `.env` out of the image.

### 65. Liveness vs readiness

- **`/health` (liveness):** "is the process alive?". Failing it makes the orchestrator **restart** the container. Never fail it because a dependency is down: a restart doesn't fix the database.
- **`/ready` (readiness):** "should this instance get traffic?". It returns 503 when PostgreSQL is unreachable, and the load balancer stops sending requests here.
- **A dependency the app can live without** (Redis: the cache and enqueue fail open) gives **200 "degraded"**, not 503. Otherwise one Redis outage takes every API instance out at once and turns a slowdown into a full outage.

### 66. Prometheus metrics

- **The server exposes numbers; Prometheus pulls them** every ~15 s.
- **Counter:** only goes up (requests, push results); Prometheus computes the rate.
- **Histogram:** counts observations into buckets. p95 is estimated from the buckets across all instances. That's the reason for a histogram and not a "p95" computed in one process.
- **Gauge:** a value right now (queue depth, the oldest due notification's lag). Here it's measured at scrape time.
- **Cardinality:** each label combination is a separate series.
  - Label by route **template** (`/api/v1/habits/{habit_id}`), never the real path, user id or email.
  - 404s go to one `unmatched` label (scanners try thousands of paths).
- **Several processes:** each Uvicorn worker has its own counters, and a scrape reaches one at random.
  - The fix is the multiprocess mode: `PROMETHEUS_MULTIPROC_DIR`, where each process writes files and `/metrics` adds them up.
  - Set it only where `/metrics` is served (the API), and empty the directory at start.
- **Alert on symptoms:**
  - p95 latency;
  - 5xx rate;
  - `momentum_notifications_lag_seconds` growing: the worker is down or stuck.

### 67. Graceful shutdown of a job worker

What `docker stop` (or a deploy) sends: **SIGTERM, then SIGKILL** after `stop_grace_period`.

A worker should:
1. stop taking new jobs;
2. let the running ones finish, within a limit;
3. only then cancel.

**arq's default cancels at once** (`job_completion_wait = 0`) and retries later. Phase 7 claimed otherwise, and its live stop had nothing running.

Now:
- `job_completion_wait = 25 s`;
- `stop_grace_period: 40s`, so the grace period is longer than the wait.

A job may still be cancelled, so every job must be **safe to run again**:
- `asyncio.CancelledError` is a `BaseException`, **not** an `Exception`, so `except Exception` doesn't see it;
- put the work back to a re-runnable state (an export goes back to PENDING), then re-raise;
- `asyncio.shield()` makes sure that clean-up write isn't itself cancelled.

### 68. Load testing a sync API

**A useful load test checks correctness, not just speed:**
- many simulated devices (3 per account, editing the same habits) push and pull concurrently against the real stack;
- at the end, each device's copy must equal a fresh download.

**Measure from the client:**
- p50/p95/p99 per kind of request;
- errors by status;
- the push results: how often conflicts happen under contention.

**Tokens:** load tests usually **pre-issue tokens** rather than log in, because login is rate-limited by IP and every simulated device shares one IP.

**What this one found: the keep-alive race.**
- 1–2 pushes per run lost their connection, and the server logged **nothing**.
- Uvicorn closes idle connections after 5 s by default. A client that reuses one at that moment gets no answer.
- Reproduced: 8 of 200 at ~5 s idle. With `--timeout-keep-alive 75`: 0.
- **Rule:** the server's idle timeout must be longer than every client's (OkHttp: 5 min) and load balancer's (an ALB: 60 s).
- **Clients should retry** a request whose connection dropped, which is safe only for idempotent requests. Here push is idempotent by `mutationId`.

### 69. Backups you have restored

**`pg_dump -Fc`:**
- a consistent snapshot (one transaction) while the app keeps writing;
- compressed;
- `pg_restore` can pick tables from it.

**A drill** proves the backup works:
1. restore into a new database;
2. compare every table's row count and the migration version;
3. time it.

**RPO and RTO:**
- **RPO** (how much you can lose) = the time since the last dump. Continuous WAL archiving (point-in-time recovery) shrinks it to seconds.
- **RTO** (how long you're down) = the restore time.

### 70. A restore is a sync event

After a restore, the server forgot everything after the backup, but the **phones didn't**:
- their `since` cursors point into a lost history;
- the restored counters **reuse version numbers** the phones already saw, so a phone would silently skip new changes;
- Phase 6's version-keyed cache could serve old answers.

**The fix (`scripts/after_restore.py`)** jumps every counter a billion ahead and puts the purge horizon there. Then:
- every old cursor gets 409, and each phone downloads everything again (then pushes what it still has queued);
- new versions are never reused.

**Bonus bug found while designing it:** a new device paging its first download after a purge got 409 on page 2, because its cursor was below the horizon. The fix: continuation pages of a bootstrap send `bootstrap=true`.
