"""
Achievements (Phase 3): badges defined on the SERVER, unlocked per user.

    achievement_definitions   code (PK)       title             rule_kind            threshold
                              first_completion "First Step"     TOTAL_COMPLETIONS    1
                              streak_7         "One Week Wonder" LONGEST_DAY_STREAK  7
                              ...
    user_achievements         (user_id, code) PK, unlocked_at

RULES AS DATA
The definitions are ROWS, not code. A rule kind ("total completions",
"longest streak", "consistency") is code; a badge is a kind + a threshold.
So a new "100-day streak" badge is one INSERT (a migration) and a backfill,
with no new code and no app release: the apps just render what the server
lists. Both apps had the 5 badges hard-coded, with DIFFERENT ids.

EXACTLY ONCE: the primary key (user_id, code) means a badge can only be
unlocked once, and the engine writes with INSERT ... ON CONFLICT DO NOTHING
(app/services/achievement_service.py).
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class AchievementDefinition(Base):
    __tablename__ = "achievement_definitions"

    code: Mapped[str] = mapped_column(String(50), primary_key=True)  # stable id the apps use
    title: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(300))
    icon: Mapped[str] = mapped_column(String(64))  # an icon key each app maps
    # One of app.domain.achievements.RuleKind. A plain string (not a
    # PostgreSQL ENUM) so adding a kind needs no ALTER TYPE migration.
    rule_kind: Mapped[str] = mapped_column(String(40))
    threshold: Mapped[int] = mapped_column(Integer)
    sort_order: Mapped[int] = mapped_column(Integer)


class UserAchievement(Base):
    __tablename__ = "user_achievements"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    code: Mapped[str] = mapped_column(
        ForeignKey("achievement_definitions.code", ondelete="CASCADE"), primary_key=True
    )
    unlocked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
