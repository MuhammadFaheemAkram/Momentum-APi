"""
Phase 7: the REAL arq worker, once, end to end. Everywhere else the tests
call the job functions directly; this proves the wiring between them:

    API: POST /me/exports -> row committed -> enqueue_job("build_export") in Redis (db 15)
    arq Worker (burst mode: run what's queued, then stop) -> build_export -> READY
"""

import asyncio
import contextlib
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from arq.worker import Worker

from app.core.queue import redis_settings
from app.jobs.worker import WorkerSettings
from tests.conftest import TestSessionLocal, flush_test_redis


async def test_the_real_worker_runs_a_job_the_api_enqueued(user_client):
    await flush_test_redis()  # only this test's job in the queue
    export_id = (await user_client.post("/api/v1/me/exports")).json()["id"]

    async def startup(ctx):
        ctx["sessions"] = TestSessionLocal  # the TEST database instead of the real one

    worker = Worker(
        functions=WorkerSettings.functions,
        redis_settings=redis_settings(),
        on_startup=startup,
        burst=True,  # stop when the queue is empty
        handle_signals=False,  # pytest owns the process
        poll_delay=0.05,
    )
    try:
        await worker.main()
    finally:
        await worker.close()

    assert (worker.jobs_complete, worker.jobs_failed) == (1, 0)
    assert (await user_client.get(f"/api/v1/me/exports/{export_id}")).json()["status"] == "READY"


def test_the_worker_definition():
    """What `arq app.jobs.worker.WorkerSettings` will run."""
    assert [function.__name__ for function in WorkerSettings.functions] == ["deliver", "build_export", "delete_account"]
    assert [job.name for job in WorkerSettings.cron_jobs] == [
        "cron:dispatch",
        "cron:schedule_notifications",
        "cron:purge",
    ]


# Every way this code is STARTED, each importing its own module FIRST.
ENTRY_POINTS = [
    "app.main",  # uvicorn / fastapi
    "app.jobs.worker",  # arq app.jobs.worker.WorkerSettings
    "app.fakes.push_provider",
    *(f"scripts.{path.stem}" for path in sorted(Path("scripts").glob("*.py")) if path.stem != "__init__"),
]


@pytest.mark.parametrize("module", ENTRY_POINTS)
def test_every_entry_point_imports_on_its_own(module):
    """
    `arq app.jobs.worker.WorkerSettings` imports the worker FIRST, in a fresh
    process. Found live in Phase 7: that order hit a circular import
    (jobs -> services -> jobs) that the tests never saw, because they import
    app.main first. Found AGAIN in Phase 8, in scripts/after_restore.py
    (core.versions -> models -> core.versions), so now EVERY entry point is
    imported first in a fresh interpreter, as its real start-up does.
    """
    result = subprocess.run([sys.executable, "-c", f"import {module}"], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


# ------------------------------------------------------------ shutdown (Phase 8)


async def slow_write_export(seconds: float):
    """write_export, but it first takes `seconds`: a big export, still running when the worker is told to stop."""
    from app.jobs import lifecycle

    real = lifecycle.write_export

    async def slow(*args):
        await asyncio.sleep(seconds)
        return await real(*args)

    return slow


async def test_a_cancelled_export_goes_back_to_pending_and_runs_again(user_client, job_ctx, monkeypatch):
    """Cancelled mid-way (shutdown): before Phase 8 it stayed RUNNING, and arq's retry found it "not pending"."""
    from app.jobs import lifecycle

    export_id = (await user_client.post("/api/v1/me/exports")).json()["id"]
    monkeypatch.setattr(lifecycle, "write_export", await slow_write_export(5))
    job = asyncio.create_task(lifecycle.build_export(job_ctx, export_id))
    await asyncio.sleep(0.2)  # it's RUNNING, inside the slow write
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job

    assert (await user_client.get(f"/api/v1/me/exports/{export_id}")).json()["status"] == "PENDING"
    monkeypatch.undo()
    assert await lifecycle.build_export(job_ctx, export_id) == "ready"  # what arq's retry does


async def test_sigterm_lets_the_running_job_finish(user_client, monkeypatch):
    """
    The real worker, NOT in burst mode, with job_completion_wait as in
    WorkerSettings. SIGTERM arrives while an export is running: the worker
    stops taking jobs, waits, and the export finishes READY. (With arq's
    default, 0, it would be cancelled at once.)
    """
    from app.jobs import lifecycle

    await flush_test_redis()
    monkeypatch.setattr(lifecycle, "write_export", await slow_write_export(1))
    export_id = (await user_client.post("/api/v1/me/exports")).json()["id"]

    async def startup(ctx):
        ctx["sessions"] = TestSessionLocal

    worker = Worker(
        functions=WorkerSettings.functions,
        redis_settings=redis_settings(),
        on_startup=startup,
        handle_signals=False,
        job_completion_wait=WorkerSettings.job_completion_wait,
        poll_delay=0.05,
    )
    running = asyncio.create_task(worker.async_run())  # as the `arq` command runs it (sets main_task)
    for _ in range(100):  # wait until the job is RUNNING
        await asyncio.sleep(0.05)
        if (await user_client.get(f"/api/v1/me/exports/{export_id}")).json()["status"] == "RUNNING":
            break

    worker.handle_sig_wait_for_completion(signal.SIGTERM)  # what `docker stop` sends
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(running, 10)
    await worker.close()

    assert (worker.jobs_complete, worker.jobs_failed, worker.jobs_retried) == (1, 0, 0)
    assert (await user_client.get(f"/api/v1/me/exports/{export_id}")).json()["status"] == "READY"
    assert WorkerSettings.job_completion_wait == 25
