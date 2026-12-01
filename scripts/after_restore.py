"""
The LAST step of every restore from backup (Phase 8):

    python -m scripts.after_restore              (DATABASE_URL = the restored database)
    docker compose run --rm migrate python -m scripts.after_restore

Starts a new sync epoch: every phone's sync cursor is refused with 409
SYNC_RESET_REQUIRED, so each one downloads everything again instead of
trusting a history the server lost. Why, in app/core/versions.py
(start_new_sync_epoch). Safe to run twice (it only moves counters forward).

Jobs still queued in Redis are harmless: they carry only ids, and a job whose
row isn't in the restored database finds nothing and ends.
"""

import asyncio

from app.core.database import SessionLocal, engine
from app.core.versions import RESTORE_GAP, start_new_sync_epoch


async def main() -> None:
    async with SessionLocal() as db:
        users = await start_new_sync_epoch(db)
        await db.commit()
    print(f"New sync epoch: {users} users' counters moved {RESTORE_GAP:,} ahead; every device will re-download.")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
