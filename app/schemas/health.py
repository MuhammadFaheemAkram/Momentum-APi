"""Response of GET /health."""

from app.schemas.common import CamelModel


class HealthResponse(CamelModel):
    """Example: {"status": "ok", "database": "ok"}"""

    status: str
    database: str


class ReadyResponse(CamelModel):
    """
    Example: {"status": "ready", "postgres": "ok", "redis": "ok"}

    status: ready     everything answers
            degraded  Redis is down: the API still works (cache off, jobs
                      queued later by the dispatcher), so it stays in the pool
            not_ready PostgreSQL is down: 503, take this instance out
    """

    status: str
    postgres: str
    redis: str
