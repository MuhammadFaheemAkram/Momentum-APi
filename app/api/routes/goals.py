"""
Goals (Phase 3), under /api/v1. Ids come from the client (UUIDs).

    GET    /goals · /goals/{id}     with the current window's progress
    PUT    /goals/{id}              create (201) or replace (200)
    DELETE /goals/{id}              tombstone, 204
    PUT    /goals/{id}/progress     MANUAL goals: {"count": 4, "date"?: "2026-12-01"}
"""

import uuid

from fastapi import APIRouter, Response, status

from app.api.deps import GoalServiceDep
from app.schemas.goal import GoalProgressPut, GoalPut, GoalResponse

router = APIRouter(prefix="/goals", tags=["Goals"])


@router.get("", response_model=list[GoalResponse])
async def list_goals(service: GoalServiceDep):
    return await service.list()


@router.get("/{goal_id}", response_model=GoalResponse)
async def get_goal(goal_id: uuid.UUID, service: GoalServiceDep):
    return await service.get(goal_id)


@router.put("/{goal_id}", response_model=GoalResponse, responses={201: {"description": "Created", "model": GoalResponse}})
async def put_goal(goal_id: uuid.UUID, body: GoalPut, response: Response, service: GoalServiceDep):
    """HABIT goals count a habit's completed days in the window; ALL_HABITS count every habit's."""
    result, created = await service.put(goal_id, body)
    if created:
        response.status_code = status.HTTP_201_CREATED
    return result


@router.delete("/{goal_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_goal(goal_id: uuid.UUID, service: GoalServiceDep):
    await service.delete(goal_id)


@router.put("/{goal_id}/progress", response_model=GoalResponse)
async def set_progress(goal_id: uuid.UUID, body: GoalProgressPut, service: GoalServiceDep):
    """MANUAL goals only (422 otherwise). The count of the window containing `date`."""
    return await service.set_progress(goal_id, body)
