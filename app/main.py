"""
Application entry point.

Run (project root, virtual env active):
    fastapi dev app/main.py --port 8004

Docs:  http://127.0.0.1:8004/docs
(8000 Movie, 8001 SpendWise, 8002 Evently, 8003 Evently's fake push provider.)

ONE PROCESS, ONE EVENT LOOP (as in Evently): every `async def` endpoint runs
on it, taking turns at each `await`.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.router import api_router
from app.api.routes import health, lab
from app.core.config import settings
from app.core.database import engine
from app.core.exceptions import register_exception_handlers
from app.core.logging import setup_logging
from app.core.queue import close_queue
from app.core.redis import close_redis
from app.core.middleware import request_context_middleware

# Configure logging FIRST, so everything below can log.
setup_logging(settings.log_level, settings.log_json)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup before `yield`, shutdown after it. Phase 7 starts the job queue here."""
    if settings.lab_enabled:
        logger.warning("LAB endpoints are ON (/lab/...). Never enable them in production.")
    yield  # the app serves requests while we're paused here
    await close_redis()
    await close_queue()
    await engine.dispose()


app = FastAPI(
    lifespan=lifespan,
    title=settings.app_name,
    version="0.1.0",
    description=(
        "Async FastAPI backend for the Momentum habit apps (Android and iOS): "
        "habits with client-generated ids, local dates and time zones, and (later) offline two-way sync."
    ),
)

register_exception_handlers(app)
app.middleware("http")(request_context_middleware)
app.include_router(health.router)
app.include_router(api_router, prefix=settings.api_v1_prefix)

# Development only: not registered at all unless LAB_ENABLED=true, so in
# production /lab/... is a plain 404 and doesn't appear in /docs.
if settings.lab_enabled:
    app.include_router(lab.router)

# EC2, behind https://<domain>/<app>/: Swagger's Authorize posts to the login
# URL under that prefix, not the site's root (app/core/openapi_paths.py).
from app.core.openapi_paths import serve_openapi_with_prefix  # noqa: E402

serve_openapi_with_prefix(app)
