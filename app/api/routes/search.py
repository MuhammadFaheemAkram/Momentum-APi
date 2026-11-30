"""GET /api/v1/search?q= (Phase 3): my habits, goals, routines and routine steps."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import SearchServiceDep
from app.schemas.search import SearchResult

router = APIRouter(tags=["Search"])


@router.get("/search", response_model=list[SearchResult])
async def search(
    service: SearchServiceDep,
    q: Annotated[str, Query(min_length=1, max_length=100, description="Case-insensitive; matches inside words.")],
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
):
    """Title matches first (starting with `q`, then containing it), then description-only matches."""
    text = q.strip()
    if not text:
        return []
    return await service.search(text, limit)
