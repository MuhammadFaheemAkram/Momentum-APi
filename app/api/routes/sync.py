"""
Sync for offline-first apps.

    GET  /api/v1/sync/changes   (Phase 4) down: everything after `since`
                                (app/services/sync_service.py)
    POST /api/v1/sync/push      (Phase 5) up: the phone's queued offline
                                changes, merged (app/services/push_service.py)

A sync = push first, then pull: the pull brings back the merged result of
the phone's own changes too.
"""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import PushServiceDep, SyncServiceDep
from app.core.metrics import SYNC_PULL_CHANGES, SYNC_PUSH_MUTATIONS, SYNC_PUSH_RESULTS
from app.schemas.sync import ChangesPage, PushRequest, PushResponse

router = APIRouter(prefix="/sync", tags=["Sync"])


@router.get("/changes", response_model=ChangesPage)
async def get_changes(
    service: SyncServiceDep,
    since: Annotated[int, Query(ge=0, description="The last nextSince you got; 0 = everything (a new device).")] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
    bootstrap: Annotated[
        bool, Query(description="true on the NEXT pages of a download that started at since=0 (Phase 8).")
    ] = False,
):
    """
    My changes after `since`, oldest first, all types, deletions included
    (except when `since` is 0). Keep calling with `nextSince` while `hasMore`.

    A new device starts at `since=0`; while it pages through that first
    download, it sends `bootstrap=true` with each next page.

    **409** `SYNC_RESET_REQUIRED`: `since` is ahead of the server, or older than
    the purge horizon: start again from 0.
    """
    page = await service.changes(since, limit, bootstrap)
    SYNC_PULL_CHANGES.observe(len(page.changes))
    return page


@router.post("/push", response_model=PushResponse)
async def push(body: PushRequest, service: PushServiceDep):
    """
    Apply up to 200 offline changes, in order, in one transaction. Always
    **200**: each mutation has its own result (APPLIED, MERGED, CONFLICT or
    REJECTED) with the row as the server now has it.

    Safe to retry: a `mutationId` the server has seen gets its stored result
    back (`replayed: true`) and is not applied again.

    Each mutation sends `base` (the values before the edit) and `fields` (the
    new values) for the fields it changed: the server merges field by field.
    """
    answer = await service.push(body.mutations)
    SYNC_PUSH_MUTATIONS.observe(len(body.mutations))
    for result in answer.results:
        SYNC_PUSH_RESULTS.labels(result.status, str(result.replayed).lower()).inc()
    return answer
