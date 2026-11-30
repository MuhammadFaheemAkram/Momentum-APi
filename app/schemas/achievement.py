"""Response shapes for achievements (Phase 3)."""

from datetime import datetime

from pydantic import Field

from app.schemas.common import CamelModel


class AchievementResponse(CamelModel):
    code: str = Field(examples=["streak_7"])
    title: str
    description: str
    icon: str
    threshold: int
    progress: int = Field(description="The user's current number for this rule, at most `threshold` (e.g. 4 of 7).")
    unlocked: bool
    unlocked_at: datetime | None
