# Phase 4: Sync I: The Change Feed, the Commit-Order Gap, ETag and If-Match

## Phase Goal

The first half of offline-first sync: a phone can download **everything that changed since its last sync**, across all tables, deletions included, and **never miss a row**. Plus the HTTP side:
- `ETag` / `If-None-Match` → **304** (don't resend unchanged data);
- `If-Match` → **412** (don't overwrite someone else's newer edit), which closes Phase 1's lost-update gap.

## What Was Implemented

**Versions from a per-user change counter** (`app/core/versions.py`)
- New table `user_change_counters (user_id, last_version)`.
- Every change to a synced row (settings, habits, entries, routines, items, checks, goals, progress) takes the user's **next** number: `INSERT ... ON CONFLICT DO UPDATE SET last_version = last_version + 1 RETURNING`.
- The counter row stays **locked until commit**, so a user's versions are handed out in **commit order**.
- Applied automatically by a SQLAlchemy **`before_flush` hook**: new rows and rows with a real change (`session.is_modified`) get a version. All the hand-written `version + 1` lines are gone. Core `INSERT ... ON CONFLICT` statements (which skip the flush) call `next_version()` themselves.

**Migration** (round-tripped, applied to the dev database)
- The counter table.
- One `(user_id, version)` index per synced table. These replace the single-column `user_id` indexes, since the new index serves those queries too.
- A **data migration** renumbers every user's existing rows to 1..N (by `updated_at`) and starts each counter after them. Before: the demo user's 80 rows shared 4 version numbers. After: 80 distinct.

**`GET /api/v1/sync/changes?since=&limit=`** (`app/services/sync_service.py`)
- All 8 tables in one feed, oldest first: `{entity, version, deleted, key, record}`. The key is always present (composite keys too); the record is the stored row, or null for a tombstone.
- One **REPEATABLE READ** snapshot for the counter and all 8 queries.
- Each table: `version > since ORDER BY version LIMIT limit + 1`. Merge, sort, cut, then `hasMore` and `nextSince` (the last version in the page, or the counter when nothing is left).
- **Bootstrap** (`since=0`) leaves tombstones out.
- `since` above the counter → **409 `SYNC_RESET_REQUIRED`** (e.g. after a restore from backup).
- Records hold stored facts only. `HabitRecord` was split out of `HabitResponse`; responses add `stats` on top.

**Conditional requests** (`app/core/http_cache.py`)
- **Reads:** GET habits (list + one), today, settings, goals, routines and achievements send a **weak, body-hash** ETag (`W/"…"`) with `Cache-Control: private, no-cache`. A matching `If-None-Match` → **304**, no body.
- **Writes:** `If-Match: "<version>"` on PUT/PATCH/DELETE of habits, PATCH settings, PUT/DELETE goals and routines, and PUT routine items.
  - A stale version → **412 `PRECONDITION_FAILED`**, with the current version in the `ETag` header.
  - `"*"` means "must exist". Weak or malformed tags never match.
  - PUT/PATCH answers carry `ETag: "<new version>"`.
  - A retried DELETE of an already-deleted row stays 204.

## How a Sync Looks

```text
new phone:   GET /sync/changes?since=0                  <- 78 changes, nextSince 80, hasMore false
             (stores the records; habit W is at version 80; remembers 80)
tablet:      PATCH /habits/W  If-Match: "80"            <- 200, ETag: "81"
phone:       PUT /habits/W  If-Match: "80" (its copy)   <- 412, ETag: "81" → pull, then retry (Phase 5: merge)
phone:       GET /sync/changes?since=80                 <- [HABIT W v81], nextSince 81
```

## Tests

215 tests, all passing, stable over repeated runs. New in this phase:

| File | Tests | What it proves |
| --- | --- | --- |
| `test_commit_order_gap.py` | 3 | **the gap reproduced** with a global sequence (row 1 never delivered); the per-user counter makes the second writer **wait** until the first commits; other users never wait |
| `test_sync.py` | 12 | unique increasing versions across tables; no-op writes use no version; per-user counters; every entity in the feed; incremental with tombstones; bootstrap without tombstones; paging (pages of 3 == one big pull); hasMore/nextSince; 409 reset; a pull **during** concurrent writes ends identical to a fresh pull |
| `test_conditional.py` | 12 | 304 on every read; a check-in and **midnight** change the ETag; 412 on stale PUT/PATCH/DELETE (the lost update refused); retried DELETE; `*`; weak/malformed tags; settings, goals, routines, items |

Existing tests that asserted exact versions ("version == 2") now assert "unchanged" or "went up": versions are shared by all of a user's rows (the settings row takes 1 at sign-up).

## Verified on the Running Server

Demo login (curl):
- Bootstrap: **78 changes** (settings, 5 habits, 59 entries, 2 routines, 7 items, 3 goals, 1 progress), **no tombstones**, `nextSince` 80, `hasMore` false.
- `GET /habits/{id}` → `ETag: W/"1a3b…"`; again with `If-None-Match` → **304**.
- `PATCH` with `If-Match: "80"` → 200, `ETag: "81"`. The same stale `If-Match` again → **412**, `ETag: "81"`.
- `since=80` → exactly `[HABIT v81]`, `nextSince` 81. `since=99999` → `SYNC_RESET_REQUIRED`.
- The test description was restored afterwards. No errors in the server log.

## Problems Found and Fixed During This Phase

1. **Exact version numbers in 15 older tests.** Expected: versions are now per user, not per row. Rewritten as relative checks, which is also what a client may rely on.
2. **A side-effect import that pyflakes rejects.** Registering the hook with a bare `import app.core.versions` looked unused. Replaced with an explicit `register_version_hook()` call in `app/models/__init__.py` (clearer, and safe to call twice).
3. **The isolation level can't change mid-transaction.** The login check already opened a READ COMMITTED transaction in the same session. The feed commits it first, then starts the REPEATABLE READ one with `SET TRANSACTION` as its first statement.
4. A placeholder test slipped into `test_sync.py` while writing it; removed.

## Interview Notes

- *"How does an offline client know what changed?"* A monotonically increasing per-user version on every row + tombstones; the client keeps one cursor (`since`).
- *"Why not a global sequence / timestamps?"* Numbers are handed out at request time but become visible at commit time; a slow transaction commits a smaller number after the client moved past it (the commit-order gap). Timestamps have the same problem, plus clock skew.
- *"How do you fix it?"* Hand out versions in commit order: a per-user counter row whose lock is held until commit (or a global lock, or reading only up to the oldest open transaction's position, as logical replication does).
- *"Cost?"* One user's writes serialize from their first change to commit. Fine per person; never across users.
- *"Why REPEATABLE READ for the feed?"* Several queries must see the same snapshot, or the counter can include a row the table queries didn't see.
- *"How do you page a merged feed?"* `LIMIT n + 1` from each source, merge, cut to n; versions are unique, so `version > last` is an exact keyset.
- *"ETag kinds?"* Weak, body-based for caching derived reads; strong, version-based for `If-Match` on writes. `If-Match` never accepts weak tags.
- *"Optimistic concurrency?"* Read the version, write with `If-Match`; 412 means re-read and retry or merge. The check runs under the row lock.

## Learning Checklist

- [ ] Run `pytest tests/test_commit_order_gap.py -v` and explain, step by step, why row 1 is never delivered
- [ ] In `test_the_per_user_counter...`, remove `await slow_a.commit()` and predict what happens (then put it back)
- [ ] Call `/sync/changes?since=0&limit=5` in Swagger and page with `nextSince` until `hasMore` is false
- [ ] Delete a habit, then compare a pull from `since=0` and from your last `nextSince`
- [ ] Send `If-None-Match` with an ETag in Swagger's "Try it out" and get a 304
- [ ] Explain why `GET /habits/{id}`'s ETag is weak and can't be used for `If-Match`
- [ ] Explain why a no-op PUT doesn't move `nextSince`

## Next: Phase 5

Sync II: `POST /sync/push` with batched mutations, idempotent per `mutationId` (a retried push applies nothing twice); conflict rules per type (entries merge by key, done beats a stale skip; habits merge **field by field** against the base version; delete vs edit; ranks merge); a **convergence harness** where two simulated devices make random offline edits, sync in random orders, and must end identical (Hypothesis); server versions decide, never phone clocks.
