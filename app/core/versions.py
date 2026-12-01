"""
VERSIONS FROM A PER-USER CHANGE COUNTER (Phase 4).

In Phases 1-3 each row counted its own versions: 1, 2, 3. That was enough
for "did this row change?", but a phone that syncs needs something else:

    "Give me EVERYTHING of mine that changed since my last sync."

For that, every change of a user needs ONE number that grows across all
their tables, so the phone can remember one value ("I have everything up
to 57") and ask for `version > 57` in every table.

THE OBVIOUS ANSWER IS WRONG: ONE GLOBAL SEQUENCE
------------------------------------------------
A PostgreSQL SEQUENCE (nextval) hands out increasing numbers instantly and
never blocks. But numbers are handed out when a transaction ASKS, and rows
become visible when a transaction COMMITS, and those two orders differ:

    10:00:00.000  request A: nextval -> 41, starts writing (slow: big check-in)
    10:00:00.010  request B: nextval -> 42, writes, COMMITS
    10:00:00.020  the phone syncs: sees 42 (41 isn't committed: invisible).
                  It remembers "I have everything up to 42".
    10:00:00.050  request A COMMITS row 41.
    later         the phone asks "since 42": row 41 is never sent. Lost, forever.

That's the COMMIT-ORDER GAP. tests/test_commit_order_gap.py reproduces it.

THE FIX: A COUNTER ROW PER USER, LOCKED UNTIL COMMIT
----------------------------------------------------
    UPDATE user_change_counters SET last_version = last_version + 1
    WHERE user_id = :me RETURNING last_version

An UPDATE locks the row until the transaction ends. So when request A takes
version 41, request B's UPDATE WAITS until A commits (or rolls back), and
only then gets 42. A user's versions are therefore handed out in COMMIT
ORDER: whoever can see 42 can already see 41.

The price: one user's writes take turns from their first change to their
commit (a few milliseconds each). For one person's phone and tablet that's
nothing; for a shared, hot counter (Evently's seats) it would be a
bottleneck. Different users never wait for each other.

Gaps in the numbers (a rolled-back transaction "used" 43) are harmless:
the phone only needs "nothing below what I've seen can still appear".

ONE PLACE, AUTOMATIC: THE before_flush HOOK
-------------------------------------------
Services no longer touch `version`. SQLAlchemy calls `stamp_versions` just
before it sends a flush to the database; it gives every NEW synced row,
and every synced row with a REAL change (session.is_modified), the next
counter value. Nobody can forget it, and "nothing changed = no new version"
from Phase 1 still holds. (Kotlin: like a Room TypeConverter or an
interceptor: the rule lives in one place, not in every DAO call.)

A hook runs inside the (sync) flush, so it uses the sync connection:
session.connection().execute(...). Inside an AsyncSession that's the same
greenlet bridge Alembic uses (run_sync). Rows written with Core statements
(INSERT ... ON CONFLICT in the repositories) skip the flush, so they call
next_version() themselves.
"""

import uuid

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

# An UPSERT: a user's first change creates their counter row at 1.
NEXT_VERSION_SQL = text(
    """
    INSERT INTO user_change_counters (user_id, last_version) VALUES (:user_id, 1)
    ON CONFLICT (user_id) DO UPDATE SET last_version = user_change_counters.last_version + 1
    RETURNING last_version
    """
)


def next_version_sync(session: Session, user_id: uuid.UUID) -> int:
    """The user's next version. Locks their counter row until this transaction ends."""
    return session.connection().execute(NEXT_VERSION_SQL, {"user_id": user_id}).scalar_one()


async def next_version(db: AsyncSession, user_id: uuid.UUID) -> int:
    """The same, for async code (Core INSERTs that bypass the flush)."""
    return (await db.execute(NEXT_VERSION_SQL, {"user_id": user_id})).scalar_one()


# Phase 5: lock the counter WITHOUT taking a number. A no-op DO UPDATE still
# locks the row (and creates it at 0 for a user who never changed anything).
LOCK_COUNTER_SQL = text(
    """
    INSERT INTO user_change_counters (user_id, last_version) VALUES (:user_id, 0)
    ON CONFLICT (user_id) DO UPDATE SET last_version = user_change_counters.last_version
    RETURNING last_version
    """
)


async def lock_counter(db: AsyncSession, user_id: uuid.UUID) -> int:
    """
    Phase 5: hold the user's counter row from the START of a sync push.

    Every write of this user needs this row to take a version, so while a
    push holds it, no other change of this user can be flushed or committed:
    the push reads and merges against data that can't move under it, and two
    pushes of the same user simply take turns (no deadlocks between them).
    Returns the current version.
    """
    return (await db.execute(LOCK_COUNTER_SQL, {"user_id": user_id})).scalar_one()


async def current_version(db: AsyncSession, user_id: uuid.UUID) -> int:
    """The user's latest version (0 before their first change). Doesn't lock."""
    value = await db.scalar(
        text("SELECT last_version FROM user_change_counters WHERE user_id = :user_id"), {"user_id": user_id}
    )
    return value or 0


# Phase 7: take N numbers at once, for bulk UPDATEs that skip the flush hook
# (POST /me/reset-progress tombstones thousands of rows in one statement).
ALLOCATE_VERSIONS_SQL = text(
    """
    INSERT INTO user_change_counters (user_id, last_version) VALUES (:user_id, :count)
    ON CONFLICT (user_id) DO UPDATE SET last_version = user_change_counters.last_version + :count
    RETURNING last_version - :count
    """
)


async def allocate_versions(db: AsyncSession, user_id: uuid.UUID, count: int) -> int:
    """
    Reserve `count` versions; returns the number BEFORE the first one, so the
    rows get base + 1 ... base + count (row_number() in the UPDATE). Locks the
    counter until commit, exactly like next_version().
    """
    return (await db.execute(ALLOCATE_VERSIONS_SQL, {"user_id": user_id, "count": count})).scalar_one()


# ---------------------------------------------------------------------------
# AFTER A RESTORE FROM BACKUP (Phase 8): a new sync "epoch" for everyone.
#
# A backup is the database at some moment T. Restoring it throws away every
# change after T, but the PHONES still have them, and their `since` cursors
# point into a history the server no longer has. Worse, the counters went
# back too, so new writes REUSE version numbers the phones already saw for
# other rows: a phone at since=900 would silently skip the restored server's
# new versions 851..900. And Phase 6's read cache is keyed by the version, so
# old cached answers would come back for the reused numbers.
#
# The fix reuses Phase 7's purge horizon. Jump every counter far ahead and
# put the horizon at the new value V, so EVERY existing cursor is refused:
#     since < V  -> 409 SYNC_RESET_REQUIRED ("older than the horizon")
#     since > V  -> 409 ("ahead of the server")
#     since = V  -> impossible: V is a billion versions past anything issued
# Each phone downloads everything again from 0 (and then pushes what it has
# that the server lost: its pending mutations). New versions are > V, so no
# number is ever reused and no cached answer is reachable.
# Run by scripts/after_restore.py, as the LAST step of every restore.
# ---------------------------------------------------------------------------
RESTORE_GAP = 1_000_000_000

NEW_SYNC_EPOCH_SQL = text(
    """
    UPDATE user_change_counters
    SET last_version = last_version + :gap, purged_version = last_version + :gap
    """
)


async def start_new_sync_epoch(db: AsyncSession) -> int:
    """Every user's cursors become invalid. Returns how many users. The caller commits."""
    result = await db.execute(NEW_SYNC_EPOCH_SQL, {"gap": RESTORE_GAP})
    return result.rowcount


def stamp_versions(session: Session, flush_context, instances) -> None:
    """Give every new or really-changed synced row its next version (see above)."""
    # Imported HERE, not at the top: app.models imports THIS module (to register
    # the hook), so a top-level import made a cycle whenever versions was imported
    # FIRST, as scripts/after_restore.py does (Phase 8; the tests import app.main
    # first and never saw it). Python caches imports: this is a dict lookup per flush.
    from app.models.base import SyncColumnsMixin

    for row in list(session.new) + list(session.dirty):
        if not isinstance(row, SyncColumnsMixin):
            continue
        if row not in session.new and not session.is_modified(row, include_collections=False):
            continue  # attributes were "set" but nothing actually differs
        row.version = next_version_sync(session, row.user_id)


def register_version_hook() -> None:
    """
    Attach stamp_versions to EVERY SQLAlchemy Session (an AsyncSession runs a
    sync Session inside). Called once from app/models/__init__.py, which every
    part of the app (API, scripts, tests) imports. Safe to call twice.
    """
    if not event.contains(Session, "before_flush", stamp_versions):
        event.listen(Session, "before_flush", stamp_versions)
