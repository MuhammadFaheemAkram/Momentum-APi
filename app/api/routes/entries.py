"""
Check-ins (Phase 2), under /api/v1. The day is a LOCAL date in the URL.

    PUT    /habits/{id}/entries/{date}         record the day      201 new · 200 changed
    DELETE /habits/{id}/entries/{date}         undo                204 (again: 204)
    GET    /habits/{id}/entries?from=&to=      the history (default: the last 30 days)
"""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query, Response, status

from app.api.deps import EntryServiceDep
from app.schemas import CheckInResponse, EntryPut, EntryResponse

router = APIRouter(prefix="/habits/{habit_id}/entries", tags=["Check-ins"])


@router.put(
    "/{local_date}",
    response_model=CheckInResponse,
    responses={201: {"description": "Recorded", "model": CheckInResponse}},
)
async def put_entry(
    habit_id: uuid.UUID, local_date: date, body: EntryPut, response: Response, service: EntryServiceDep
):
    """
    `{"status": "DONE"}` ticks the day (count = the habit's targetPerDay).
    `{"status": "DONE", "count": 3}` = 3 of 8 glasses (not complete yet).
    `{"status": "SKIPPED", "note": "ill"}` = a neutral day.

    The answer includes the habit with fresh `stats` (the streak after this check-in).
    **422** before the start date, or a date that hasn't begun anywhere on Earth yet.
    """
    result, created = await service.put(habit_id, local_date, body)
    if created:
        response.status_code = status.HTTP_201_CREATED
    return result


@router.delete("/{local_date}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_entry(habit_id: uuid.UUID, local_date: date, service: EntryServiceDep):
    """Undo the day (a tombstone). **404** if nothing was ever recorded that day."""
    await service.delete(habit_id, local_date)


@router.get("", response_model=list[EntryResponse])
async def list_entries(
    habit_id: uuid.UUID,
    service: EntryServiceDep,
    # `from` is a Python keyword, so the parameter has another name and an alias.
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
):
    """Live entries, oldest first. At most 366 days per request."""
    return await service.list(habit_id, start, end)
