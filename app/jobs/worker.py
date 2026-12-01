"""
THE WORKER (Phase 7): a separate process that runs background jobs, with arq.

    arq app.jobs.worker.WorkerSettings          (next to the API: `fastapi dev` / uvicorn)

EVENTLY BUILT THIS BY HAND; MOMENTUM USES A LIBRARY
---------------------------------------------------
Evently's notification worker was a loop inside the API process: poll the
outbox table, claim with SKIP LOCKED, fan out with a Semaphore, stop
gracefully. Everything a job queue does, written out to learn it.

arq (by the author of Pydantic) is that, as a library, on Redis:
  - a QUEUE: the API enqueues "build_export(<id>)"; any worker picks it up
  - CRON: "dispatch every 10 s", "schedule every minute", "purge at 03:17"
    (with a lock in Redis, so several worker processes don't all run them)
  - CONCURRENCY: up to max_jobs jobs at once in one process (asyncio, like
    Evently's Semaphore)
  - TIMEOUTS per job, and SHUTDOWN on Ctrl+C or SIGTERM (see below)
  - job ids for de-duplication, deferred jobs, results kept for a while

What arq does NOT give: a transaction with PostgreSQL. So what must never
be lost (notifications, export requests, deletion requests) is still a ROW;
Redis only says "work on this now" (app/models/notification.py).

GRACEFUL SHUTDOWN (Phase 8 correction)
--------------------------------------
Phase 7's notes said running jobs "finish first" on SIGTERM. Wrong: by
default arq CANCELS them at once (job_completion_wait = 0) and runs them
again later. Phase 7's live stop happened to have nothing running. Now:
job_completion_wait = WORKER_SHUTDOWN_WAIT_SECONDS (25): on SIGTERM the
worker takes no new jobs, gives the running ones 25 s, and only then cancels.
docker-compose.yml's stop_grace_period (40 s) is longer, or Docker would
SIGKILL it in the middle. A job still cancelled must be safe to run again:
deliver (lease + idempotency key), delete_account (batches, re-runnable),
build_export (back to PENDING, app/jobs/lifecycle.py).

`ctx` is the dict arq passes to every job (Kotlin: like a DI container
handed to each worker). startup() puts the shared things in it once: the
database session factory and the push client. arq adds `redis` (to enqueue
more jobs) and `job_try`.
"""

import logging

from arq import cron

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logging import setup_logging
from app.core.push import PushClient, create_push_http_client
from app.core.queue import redis_settings
from app.jobs.lifecycle import build_export, delete_account, purge
from app.jobs.notifications import deliver, dispatch, schedule_notifications


async def startup(ctx: dict) -> None:
    setup_logging(settings.log_level, settings.log_json)
    # arq's CLI gives its own logger a handler; without this, each of its lines
    # would ALSO reach ours (the root logger) and be printed twice.
    logging.getLogger("arq").propagate = False
    ctx["sessions"] = SessionLocal
    ctx["push_http"] = create_push_http_client(settings.push_provider_url, settings.push_timeout_seconds)
    ctx["push"] = PushClient(ctx["push_http"])


async def shutdown(ctx: dict) -> None:
    await ctx["push_http"].aclose()
    from app.core.database import engine

    await engine.dispose()


class WorkerSettings:
    """What `arq app.jobs.worker.WorkerSettings` reads."""

    functions = [deliver, build_export, delete_account]
    cron_jobs = [
        cron(dispatch, second={0, 10, 20, 30, 40, 50}, run_at_startup=True),
        cron(schedule_notifications, second=5),  # every minute, at :05
        cron(purge, hour=3, minute=17, second=0),  # nightly, UTC
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = redis_settings()
    max_jobs = settings.worker_max_jobs
    job_completion_wait = settings.worker_shutdown_wait_seconds  # see GRACEFUL SHUTDOWN above
    job_timeout = 600  # seconds; an export of years of history fits easily
    keep_result = 3600  # job results (and their ids) stay an hour: repeats of the same id are ignored
