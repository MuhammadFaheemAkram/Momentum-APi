"""
GET /health: is the API up, and can it reach PostgreSQL?

Outside /api/v1 on purpose: load balancers and Docker health checks call it
without a token. Phase 8 adds /ready (PostgreSQL AND Redis) and /metrics.
"""

from fastapi import APIRouter
from sqlalchemy import text

from app.api.deps import DbSession
from app.schemas import HealthResponse

router = APIRouter(tags=["Health"])


@router.get("/health", response_model=HealthResponse)
async def health_check(db: DbSession):
    try:
        await db.execute(text("SELECT 1"))
        database_status = "ok"
    except Exception:
        database_status = "unavailable"
    return HealthResponse(status="ok", database=database_status)
