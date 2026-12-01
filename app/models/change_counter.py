"""
The `user_change_counters` table (Phase 4): ONE row per user, counting that
user's changes.

    user_id    last_version
    9f1c...    57              Sara's 57th change got version 57

Every synced row (habits, entries, routines, items, checks, goals, progress,
settings) takes its `version` from here when it changes
(app/core/versions.py). So a user's versions are unique and increasing
across ALL their tables, and "give me everything since 57" is one simple
question per table: `WHERE user_id = me AND version > 57`.

WHY A ROW PER USER, NOT ONE GLOBAL SEQUENCE? See app/core/versions.py
("the commit-order gap") and tests/test_commit_order_gap.py.
"""

import uuid

from sqlalchemy import BigInteger, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class UserChangeCounter(Base):
    __tablename__ = "user_change_counters"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    last_version: Mapped[int] = mapped_column(BigInteger)
    # Phase 7: the highest version of a tombstone the purge job has DELETED for
    # good. A phone whose `since` is below it may have missed a deletion, so the
    # change feed asks it to start over (app/services/sync_service.py).
    purged_version: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
