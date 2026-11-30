"""
GET /api/v1/today (Phase 2): the Today screen.

The date is the user's LOCAL date right now (their settings' time zone),
never the server's. The habits are the ones due that day, each with its
stats (completed today?, streak, the week's progress for "3x a week").
"""

from fastapi import APIRouter

from app.api.deps import EntryServiceDep
from app.schemas import TodayResponse

router = APIRouter(tags=["Today"])


@router.get("/today", response_model=TodayResponse)
async def get_today(service: EntryServiceDep):
    return await service.today()
