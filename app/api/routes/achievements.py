"""
GET /api/v1/achievements (Phase 3): every badge, with my progress and unlocks.

Badges unlock by themselves during check-ins (the check-in's answer lists
new ones in `newAchievements`); this endpoint is for the Achievements screen.
"""

from fastapi import APIRouter

from app.api.deps import AchievementServiceDep
from app.schemas.achievement import AchievementResponse

router = APIRouter(prefix="/achievements", tags=["Achievements"])


@router.get("", response_model=list[AchievementResponse])
async def list_achievements(service: AchievementServiceDep):
    return await service.list()
