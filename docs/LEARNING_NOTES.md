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
