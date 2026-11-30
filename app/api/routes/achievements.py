"""
GET /api/v1/achievements (Phase 3): every badge, with my progress and unlocks.

Badges unlock by themselves during check-ins (the check-in's answer lists
new ones in `newAchievements`); this endpoint is for the Achievements screen.
"""

from fastapi import APIRouter, Request
from pydantic import TypeAdapter

from app.api.deps import AchievementServiceDep
from app.core.http_cache import conditional_json
from app.schemas.achievement import AchievementResponse

router = APIRouter(prefix="/achievements", tags=["Achievements"])

ACHIEVEMENT_LIST = TypeAdapter(list[AchievementResponse])


@router.get("", response_model=list[AchievementResponse])
async def list_achievements(request: Request, service: AchievementServiceDep):
    """Supports If-None-Match (304)."""
    return conditional_json(request, await service.list(), ACHIEVEMENT_LIST)
