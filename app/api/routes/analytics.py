"""
Read models (Phase 6), computed from the stored facts on every read:

    GET /api/v1/dashboard                    the home screen
    GET /api/v1/analytics?weeks=8            the Analytics screen
    GET /api/v1/habits/{id}/calendar?weeks=5 one habit's heatmap

The rules (what's "due", one consistency score, archived habits) are in
app/services/analytics_service.py and app/repositories/analytics_repository.py.
All three support If-None-Match (304), like every read since Phase 4.
The dashboard and analytics are served from the Redis read cache when
nothing changed since the last read (app/services/read_cache.py). The
calendar is NOT cached: it costs ~0.9 ms to compute, and a cache lookup
saved 0.4 ms on a hit while a miss cost 0.4 ms more (measured on 2.6M
check-ins, docs/PHASE_6_SUMMARY.md).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.api.deps import AnalyticsServiceDep
from app.core.http_cache import conditional_json
from app.schemas.analytics import AnalyticsResponse, DashboardResponse, HabitCalendarResponse
from app.services.analytics_service import MAX_CALENDAR_WEEKS, MAX_TREND_WEEKS

router = APIRouter(tags=["Analytics"])


@router.get("/dashboard", response_model=DashboardResponse)
async def get_dashboard(request: Request, service: AnalyticsServiceDep):
    """Today's progress, the best streak, the consistency score and the last 7 days."""
    return conditional_json(request, await service.cache.json("dashboard", (), service.dashboard))


@router.get("/analytics", response_model=AnalyticsResponse)
async def get_analytics(
    request: Request,
    service: AnalyticsServiceDep,
    weeks: Annotated[int, Query(ge=1, le=MAX_TREND_WEEKS, description="How many weeks the trend chart shows.")] = 8,
):
    body = await service.cache.json("analytics", (weeks,), lambda: service.analytics_for(weeks))
    return conditional_json(request, body)


@router.get("/habits/{habit_id}/calendar", response_model=HabitCalendarResponse)
async def get_habit_calendar(
    habit_id: uuid.UUID,
    request: Request,
    service: AnalyticsServiceDep,
    weeks: Annotated[int, Query(ge=1, le=MAX_CALENDAR_WEEKS, description="Whole weeks, ending with this one.")] = 5,
):
    """Every day of the last `weeks` weeks with its state: DONE, PARTIAL, SKIPPED, MISSED, PENDING, NOT_DUE..."""
    return conditional_json(request, await service.habit_calendar(habit_id, weeks))
