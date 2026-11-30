"""
GET /api/v1/today (Phase 2): the Today screen.

The date is the user's LOCAL date right now (their settings' time zone),
never the server's. The habits are the ones due that day, each with its
stats (completed today?, streak, the week's progress for "3x a week").
"""

from fastapi import APIRouter, Request

from app.api.deps import EntryServiceDep
from app.core.http_cache import conditional_json
from app.schemas import TodayResponse

router = APIRouter(tags=["Today"])


@router.get("/today", response_model=TodayResponse)
async def get_today(request: Request, service: EntryServiceDep):
    """Supports If-None-Match (304): the app can poll it cheaply."""
    return conditional_json(request, await service.today())
