"""
Operations endpoints, outside /api/v1 on purpose: load balancers, Docker
health checks and Prometheus call them without a user token.

    GET /health    LIVENESS: the process answers. Always 200 (the database
                   status is shown, not enforced). A failing liveness check
                   makes the orchestrator RESTART the container, and
                   restarting the API doesn't fix a database that's down.
    GET /ready     READINESS (Phase 8): should this instance get traffic?
                   503 when PostgreSQL is unreachable (the load balancer
                   stops sending requests here until it's back).
    GET /metrics   PROMETHEUS (Phase 8): app/core/metrics.py.

WHY REDIS DOWN IS "degraded", NOT 503
-------------------------------------
Every Redis use in this API fails OPEN: the read cache computes from
PostgreSQL (Phase 6), and a job that can't be enqueued is picked up by the
worker's dispatcher later (Phase 7). If /ready said 503 for Redis, a Redis
outage would take EVERY API instance out of the load balancer at once and
turn a slowdown into a full outage. So: 200 "degraded", plus an alert.
"""

import asyncio
import hmac
import logging

from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST
from prometheus_client.core import GaugeMetricFamily
from redis.exceptions import RedisError
from sqlalchemy import text

from app.api.deps import DbSession
from app.core.config import settings
from app.core.exceptions import UnauthorizedError
from app.core.metrics import render
from app.core.redis import get_redis
from app.schemas import HealthResponse, ReadyResponse

router = APIRouter(tags=["Health"])
logger = logging.getLogger(__name__)

CHECK_TIMEOUT_SECONDS = 2  # a readiness probe must answer quickly, even when a dependency hangs
ARQ_QUEUE_KEY = "arq:queue"  # arq's default queue: a sorted set of job ids (score = when to run)


@router.get("/health", response_model=HealthResponse)
async def health_check(db: DbSession):
    try:
        await db.execute(text("SELECT 1"))
        database_status = "ok"
    except Exception:
        database_status = "unavailable"
    return HealthResponse(status="ok", database=database_status)


@router.get("/ready", response_model=ReadyResponse, responses={503: {"model": ReadyResponse}})
async def readiness(db: DbSession, response: Response):
    postgres = await _check(db.execute(text("SELECT 1")))
    redis = await _check(get_redis().ping())
    if postgres != "ok":
        response.status_code = 503
        status = "not_ready"
    elif redis != "ok":
        status = "degraded"
    else:
        status = "ready"
    return ReadyResponse(status=status, postgres=postgres, redis=redis)


async def _check(probe) -> str:
    try:
        await asyncio.wait_for(probe, CHECK_TIMEOUT_SECONDS)
        return "ok"
    except Exception as error:  # noqa: BLE001 - any failure means "not available"
        logger.warning("Readiness check failed: %s", type(error).__name__)
        return "unavailable"


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request, db: DbSession):
    if settings.metrics_token:  # unset or empty = open
        sent = request.headers.get("Authorization", "")
        # compare_digest: the comparison takes the same time whatever the input,
        # so the token can't be guessed one character at a time from timings.
        if not hmac.compare_digest(sent.encode(), f"Bearer {settings.metrics_token}".encode()):
            raise UnauthorizedError("Metrics need the metrics token.")
    return Response(render(await live_gauges(db)), media_type=CONTENT_TYPE_LATEST)


# The backlog right now. Each query uses a small partial index (status = 'PENDING'
# or a tiny table), so a scrape every 15 s costs next to nothing.
NOTIFICATIONS_DUE_SQL = text(
    """
    SELECT count(*) AS due, coalesce(extract(epoch FROM now() - min(available_at)), 0) AS lag
    FROM notifications
    WHERE status = 'PENDING' AND available_at <= now()
    """
)
EXPORTS_SQL = text("SELECT status::text, count(*) FROM data_exports WHERE status IN ('PENDING', 'RUNNING') GROUP BY status")


async def live_gauges(db) -> list[GaugeMetricFamily]:
    gauges = []
    try:
        jobs = await asyncio.wait_for(get_redis().zcard(ARQ_QUEUE_KEY), CHECK_TIMEOUT_SECONDS)
        gauges.append(GaugeMetricFamily("momentum_queue_jobs", "Jobs waiting in the arq queue.", value=jobs))
    except (RedisError, OSError, TimeoutError) as error:
        logger.warning("Metrics: queue depth unavailable (%s)", type(error).__name__)

    due = (await db.execute(NOTIFICATIONS_DUE_SQL)).one()
    gauges.append(
        GaugeMetricFamily("momentum_notifications_due", "PENDING notifications whose time has come.", value=due.due)
    )
    gauges.append(
        GaugeMetricFamily(
            "momentum_notifications_lag_seconds",
            "How long the oldest due notification has been waiting (alert if it grows: the worker is down or stuck).",
            value=float(due.lag),
        )
    )
    exports = GaugeMetricFamily("momentum_exports", "Data exports not finished yet.", labels=["status"])
    counts = dict((await db.execute(EXPORTS_SQL)).all())
    for status in ("PENDING", "RUNNING"):
        exports.add_metric([status], counts.get(status, 0))
    gauges.append(exports)
    await db.rollback()  # read-only
    return gauges
