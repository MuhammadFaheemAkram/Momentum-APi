"""
Unlock every badge that users have already earned.

    python -m scripts.backfill_achievements

Run it after a migration adds a new badge (a new row in
achievement_definitions). Safe to repeat: already-unlocked badges are skipped
(app/services/achievement_service.py, backfill()).
"""

import asyncio

from app.core.database import SessionLocal, engine
from app.services.achievement_service import backfill


async def main() -> None:
    unlocked = await backfill(SessionLocal)
    print(f"New unlocks: {unlocked}")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
