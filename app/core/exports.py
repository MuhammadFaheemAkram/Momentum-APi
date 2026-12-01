"""
Where export files live (Phase 7). Its own tiny module because both the API
(app/services/me_service.py, the download) and the worker
(app/jobs/lifecycle.py, writing it) need it, and importing one from the
other made a circle: jobs -> services -> jobs. That circle only broke when
the WORKER was the first to import (`arq app.jobs.worker.WorkerSettings`);
tests/test_worker.py now checks exactly that, in a fresh process.
"""

import uuid
from pathlib import Path

from app.core.config import settings


def export_path(export_id: uuid.UUID) -> Path:
    return Path(settings.export_dir) / f"{export_id}.json"
