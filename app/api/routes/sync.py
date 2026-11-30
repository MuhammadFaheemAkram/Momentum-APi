"""
GET /api/v1/sync/changes (Phase 4): the change feed for offline-first apps.

The phone stores ONE number (nextSince) and asks for everything after it.
Explained in app/services/sync_service.py. Phase 5 adds the other direction
(POST /sync/push).
"""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import SyncServiceDep
from app.schemas.sync import ChangesPage

router = APIRouter(prefix="/sync", tags=["Sync"])


@router.get("/changes", response_model=ChangesPage)
async def get_changes(
    service: SyncServiceDep,
    since: Annotated[int, Query(ge=0, description="The last nextSince you got; 0 = everything (a new device).")] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
):
    """
    My changes after `since`, oldest first, all types, deletions included
    (except when `since` is 0). Keep calling with `nextSince` while `hasMore`.

    **409** `SYNC_RESET_REQUIRED`: `since` is ahead of the server: start again from 0.
    """
    return await service.changes(since, limit)
