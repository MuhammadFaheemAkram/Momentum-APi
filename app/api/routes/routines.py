"""
Routines (Phase 3), under /api/v1. Ids come from the client (UUIDs).

    GET    /routines                                       mine, each with its items in order + today's progress
    GET    /routines/{id}
    PUT    /routines/{id}                                  create (201) or replace (200)
    DELETE /routines/{id}                                  tombstone, 204
    PUT    /routines/{id}/items/{itemId}                   create (201) or replace (200) an item
    DELETE /routines/{id}/items/{itemId}
    POST   /routines/{id}/items/{itemId}/move              {"afterItemId": "..." | null}
    PUT    /routines/{id}/items/{itemId}/checks/{date}     tick the item for that local day
    DELETE /routines/{id}/items/{itemId}/checks/{date}     untick
"""

import uuid
from datetime import date

from fastapi import APIRouter, Request, Response, status
from pydantic import TypeAdapter

from app.api.deps import IfMatchHeader, RoutineServiceDep
from app.core.http_cache import conditional_json, version_etag
from app.schemas.routine import RoutineItemMove, RoutineItemPut, RoutinePut, RoutineResponse

router = APIRouter(prefix="/routines", tags=["Routines"])

CREATED = {201: {"description": "Created", "model": RoutineResponse}}
ROUTINE_LIST = TypeAdapter(list[RoutineResponse])


def _created(response: Response, created: bool) -> None:
    if created:
        response.status_code = status.HTTP_201_CREATED


@router.get("", response_model=list[RoutineResponse])
async def list_routines(request: Request, service: RoutineServiceDep):
    return conditional_json(request, await service.list(), ROUTINE_LIST)


@router.get("/{routine_id}", response_model=RoutineResponse)
async def get_routine(routine_id: uuid.UUID, request: Request, service: RoutineServiceDep):
    return conditional_json(request, await service.get(routine_id))


@router.put("/{routine_id}", response_model=RoutineResponse, responses=CREATED)
async def put_routine(
    routine_id: uuid.UUID, body: RoutinePut, response: Response, service: RoutineServiceDep, if_match: IfMatchHeader
):
    """**412** if `If-Match` names an old version of the routine."""
    result, created = await service.put(routine_id, body, if_match)
    _created(response, created)
    response.headers["ETag"] = version_etag(result.version)
    return result


@router.delete("/{routine_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_routine(routine_id: uuid.UUID, service: RoutineServiceDep, if_match: IfMatchHeader):
    await service.delete(routine_id, if_match)


@router.put("/{routine_id}/items/{item_id}", response_model=RoutineResponse, responses=CREATED)
async def put_item(
    routine_id: uuid.UUID,
    item_id: uuid.UUID,
    body: RoutineItemPut,
    response: Response,
    service: RoutineServiceDep,
    if_match: IfMatchHeader,
):
    """
    `rank` (optional) places the item; without it a new item goes LAST and
    an existing one stays where it is. Answers with the whole routine.
    `If-Match` is the ITEM's version (412 if stale).
    """
    result, created = await service.put_item(routine_id, item_id, body, if_match)
    _created(response, created)
    return result


@router.delete("/{routine_id}/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_item(routine_id: uuid.UUID, item_id: uuid.UUID, service: RoutineServiceDep):
    await service.delete_item(routine_id, item_id)


@router.post("/{routine_id}/items/{item_id}/move", response_model=RoutineResponse)
async def move_item(routine_id: uuid.UUID, item_id: uuid.UUID, body: RoutineItemMove, service: RoutineServiceDep):
    """Only this item's `rank` changes (fractional indexing), so moves from two devices merge."""
    return await service.move_item(routine_id, item_id, body)


@router.put("/{routine_id}/items/{item_id}/checks/{local_date}", response_model=RoutineResponse, responses=CREATED)
async def check_item(
    routine_id: uuid.UUID, item_id: uuid.UUID, local_date: date, response: Response, service: RoutineServiceDep
):
    result, created = await service.check(routine_id, item_id, local_date)
    _created(response, created)
    return result


@router.delete("/{routine_id}/items/{item_id}/checks/{local_date}", status_code=status.HTTP_204_NO_CONTENT)
async def uncheck_item(routine_id: uuid.UUID, item_id: uuid.UUID, local_date: date, service: RoutineServiceDep):
    await service.uncheck(routine_id, item_id, local_date)
