# Phase 5: Sync II: Push, Exactly-Once Mutations, Merge Rules, the Convergence Harness

## Phase Goal

The second half of offline-first sync: the phone sends the changes it made offline, possibly hours later, possibly after another device edited the same rows. The goals:
- the server **merges** them by clear rules per type;
- a retried push **applies nothing twice**;
- every device **ends identical**.

Phase 4 built the way down (`GET /sync/changes`). This is the way up (`POST /sync/push`).

## What Was Implemented

**`POST /api/v1/sync/push`** (`app/services/push_service.py`)
- Up to 200 mutations, applied in order, in **one transaction**. Each runs in its own **savepoint**, so a rejected one doesn't undo the others.
- A mutation: `{mutationId, entity, op: UPSERT|DELETE, key, base, fields}`. The key is the same as in the change feed. `base` holds the values of the changed fields before the edit (null for a new row). `fields` holds the new values.
- Always 200. Each mutation gets its own result:
  - **APPLIED**, **MERGED**, **CONFLICT** (reason `FIELDS`, `DELETED` or `CHANGED_SINCE`, plus `conflicts`), or **REJECTED** (`error`);
  - always with the server's current row for that key (`record`, `version`, `deleted`).
- All 8 entities: settings, habits, check-ins, routines, routine items, routine ticks, goals, goal counts. One small handler per entity, and the **existing services do the writing**, so validation, parent locks, stats and achievements are exactly the same as online.

**Exactly once** (`app/models/sync_mutation.py`, migration `4fbec28eb3ca`)
- `sync_mutations (user_id, mutation_id) PK, result JSONB`.
- Each mutation is claimed with `INSERT ... ON CONFLICT DO NOTHING RETURNING`. A known id gets its **stored answer** (`replayed: true`) and nothing is applied again.
- Claim, effect and answer commit together.

**Who commits** (`app/core/database.py`)
- Services call `save(db)` instead of `db.commit()`. Inside a push (`outer_transaction`) it only flushes; the push commits once.
- `lock_counter()` (`app/core/versions.py`) locks the user's change counter at the start of every push. Pushes of one user take turns (no deadlocks), and the rows being merged can't change mid-push.

**The merge rules** (`app/domain/merge.py`, pure Python)
- **Three-way merge** per field: base / mine / theirs. Only the phone changed it → mine. Sent unchanged → theirs, no conflict. Both changed it → the entity's resolver.
- **Resolvers:**
  - `keep_theirs` (default: the first device to sync wins);
  - `done_beats_skip` for check-ins (DONE > SKIPPED, the larger count, a written note > an empty one);
  - `add_increments` for goal counts (theirs + mine − base).
- **Deletes win** for habits, routines, items and goals: an edit of a deleted row is dropped, and a delete applies even over unseen edits.
- **A stale undo loses** for check-ins (`CHANGED_SINCE`). A **new** check-in on an undone day records it again.
- **An edit needs a live row.** An edit of a row whose creation was dropped is `CONFLICT/DELETED`.
- No timestamps or versions are accepted from phones (`updatedAt`, `version` → REJECTED). The server's order decides.

## Changed From the Plan

The roadmap sketched `baseVersion`. Phase 5 sends **base values** instead:
- A version can't tell which field changed (the server keeps only the latest row).
- Two offline edits on one phone ("Walk" → "Run" → "Sprint") would both say "from version 41", so the second would conflict with the first.

With base values the server sees "Run → Sprint", has "Run", and simply applies it.

## How a Sync Looks

```text
both:    v41  habit "Walk", blue
tablet:  PATCH color=orange                                   <- v42
phone:   POST /sync/push  [{title: Walk→Run}]                 <- APPLIED: "Run", orange (v43)
phone:   POST /sync/push  (same mutationId: answer was lost)  <- APPLIED, replayed: true (nothing written)
tablet:  POST /sync/push  [{title: Walk→Jog}]  (offline copy) <- CONFLICT FIELDS ["title"]: "Run" stays
phone:   GET /sync/changes?since=41                           <- [HABIT v43]
```

## Tests

262 tests, all passing, stable over repeated runs. New in this phase:

| File | Tests | What it proves |
| --- | --- | --- |
| `test_merge.py` | 17 | the merge rules by example (field-level merge, two offline edits in a row, done beats skip, counters add up, equal increments still add up, unchanged fields aren't conflicts) + 3 Hypothesis properties (no one else changed it → mine; unsent fields untouched; merging twice changes nothing) |
| `test_push.py` | 29 | every rule through the API; retries (stored answer word for word, no new version); the same id twice in one push; ids per user; savepoints; deletes win both ways; a check-in's answer describes the entry, not its deleted habit; stale undo; revive; goal counts add up; two devices reordering; settings; someone else's id; bad keys; **a retry racing the original**; **two pushes in opposite orders** (a deadlock without the counter lock: forced with a sleep, 500 without the lock) |
| `test_convergence.py` | 1 (150 random histories) | two simulated phones with queues, lost answers and push-then-pull; afterwards: identical to each other and to a fresh phone, single-writer fields kept, deletes win, counter = sum of increments, done beats a stale skip |

**Testing the harness itself.** Five bugs were planted one at a time:
1. the equal-values shortcut;
2. no exactly-once;
3. edits resurrecting deleted habits;
4. answers describing the parent;
5. `keep_theirs` for check-ins.

The first harness (2 habits × 2 days, 60 examples) caught **1 of 5**. Concentrated (1 day, 150 examples), it catches **all 5**, and the clean code passes. A deep run is `SYNC_EXAMPLES=2000 pytest tests/test_convergence.py`.

## Verified on the Running Server

Demo login (script; the password is read from `.env`):
- **Merge.** The tablet recoloured "Drink Water" online; the phone pushed a rename with its base: **APPLIED**, `title="Phone rename"`, `color="#FF5722"`, v84.
- **Retry.** The same push again: **APPLIED, replayed: true**, still v84.
- **Conflict.** A stale rename of the same field: **CONFLICT**, `FIELDS ["title"]`. No new version was used.
- **Counters.** Manual goal at 4: the tablet pushed +2 (**APPLIED**, 6), then the phone +1 from the same base (**MERGED**, **7**).
- **Pull.** `since=82` returned exactly `[HABIT v84, GOAL_PROGRESS v86]`.
- Title, colour and the goal count were restored afterwards. No errors in the server log.

## Problems Found and Fixed During This Phase

1. **Two equal increments lost one.** `three_way()` first said "mine == theirs: nothing to decide". For a counter, 2 → 4 on both devices is +2 twice, so the total must be 6, not 4. Now "who changed it" is decided first, and equality is left to the resolver. Found by thinking through the harness's counter property; pinned by `test_two_equal_increments_still_add_up`.
2. **An edit of a dropped check-in was REJECTED.** Found by the harness (shrunk to 4 steps):
   - A deleted a habit.
   - B checked in on it, then added a note.
   - The check-in was rightly dropped. The note edit was then taken as a new check-in without a status.

   Now an edit (base present) of a row that doesn't exist is `CONFLICT/DELETED`. Pinned by `test_an_edit_of_a_check_in_whose_creation_was_dropped`.
3. **The harness was too weak at first:** 1 of 5 planted bugs caught. Fixed by making the world smaller (more collisions) and running more examples.
4. **The first race test proved nothing about the lock.** It passed with the lock removed, because the claim's primary key already serializes a retry. Its explanation now says so, and a second test forces the interleaving where the lock matters (opposite orders → deadlock).

## Interview Notes

- *"How do offline clients push changes?"* A queue of mutations with client ids, sent in order. Push then pull. Each mutation gets its own result plus the server's row.
- *"How is a retried push made safe?"* An idempotency record per mutation id, written in the same transaction as the effect. A replay returns the stored answer.
- *"How do you merge concurrent edits?"* A three-way merge per field against the client's base values, then a resolver per type when both sides changed the same field. Never by client timestamps.
- *"Last-writer-wins?"* Only as the default for true same-field conflicts, with "last" = the server's arrival order, and the loser is told (CONFLICT + the server copy). Counters use increments (a CRDT idea); check-ins use domain rules (done beats skip).
- *"Delete vs edit?"* Deletes win for deliberate deletes. A quick toggle (undo) loses if stale. Day-keyed rows can be recorded again.
- *"How do you test that devices converge?"* A model-based property test: simulated clients, random operations, lost responses, random sync orders, then invariants. Plant bugs to check that it catches them.
- *"Deadlocks?"* Take locks in a consistent order. Every push locks the user's counter first, so pushes queue up instead of each holding a claim the other needs.

## Learning Checklist

- [ ] Read `app/domain/merge.py`, then explain the four outcomes for the field `title` with base "Walk" and theirs/mine values of your choice
- [ ] In `test_push.py`, follow `test_a_retried_push_applies_nothing_twice` and explain why `changes == []`
- [ ] Put the old "mine == theirs" shortcut back into `three_way()` and run `pytest tests/test_merge.py tests/test_convergence.py` (then restore it)
- [ ] Run `pytest tests/test_convergence.py --hypothesis-show-statistics` and read how many histories it tried
- [ ] Remove `await lock_counter(...)` from `PushService.push` and run `pytest tests/test_push.py -k opposite`; explain the 500 (then put it back)
- [ ] In Swagger, push a habit rename with a wrong `base` and read the CONFLICT answer
- [ ] Explain why the answer for a check-in of a deleted habit says `deleted: false`

## Next: Phase 6

Analytics at scale: 1M rows of check-ins, `EXPLAIN ANALYZE`, the dashboard and analytics read models, and **rollup tables vs a Redis cache**, chosen by measurement. Redis is installed here (`brew install redis`).
