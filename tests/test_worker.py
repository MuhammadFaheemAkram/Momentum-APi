"""
Phase 7: the REAL arq worker, once, end to end. Everywhere else the tests
call the job functions directly; this proves the wiring between them:

    API: POST /me/exports -> row committed -> enqueue_job("build_export") in Redis (db 15)
    arq Worker (burst mode: run what's queued, then stop) -> build_export -> READY
"""

import subprocess
import sys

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


def test_the_worker_imports_on_its_own():
    """
    `arq app.jobs.worker.WorkerSettings` imports the worker FIRST, in a fresh
    process. Found live in Phase 7: that order hit a circular import
    (jobs -> services -> jobs) that the tests never saw, because they import
    app.main first. A fresh interpreter reproduces the real start-up.
    """
    result = subprocess.run(
        [sys.executable, "-c", "import app.jobs.worker"], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
