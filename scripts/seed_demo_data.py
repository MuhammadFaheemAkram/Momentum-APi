"""
Demo data: one login with the habits both apps show in their fake data.

    python -m scripts.seed_demo_data

Login: demo@momentum.app / DEMO_USER_PASSWORD from .env (Asia/Karachi).

SAFE TO RUN AGAIN: the habit ids are FIXED (uuid5 = a UUID derived from a
name), and habits go through the same create-or-replace PUT logic as the
API. A second run finds them and changes nothing, exactly like a phone
retrying its PUTs. (uuid4 here would add five new habits on every run.)

Phase 2: also about two weeks of check-ins, ending YESTERDAY in the demo
user's zone (so today is still open on the Today screen). Entries are keyed
by (habit, day) and go through the same PUT logic, so re-running on the same
day changes nothing; on a later day it fills in the newer days.
"""

import asyncio
import uuid
from datetime import date, time, timedelta

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.security import hash_password
from app.models import User, UserSettings
from app.repositories import UserRepository
from app.core.local_time import local_today
from app.models import EntryStatus
from app.schemas import EntryPut, HabitPut
from app.services import EntryService, HabitService

DEMO_EMAIL = "demo@momentum.app"
# A fixed namespace: uuid5(namespace, "Drink Water") is the same on every run and every machine.
DEMO_NAMESPACE = uuid.UUID("6f1c3e0a-8b52-4a3e-9c1d-2a7b5e4f9d10")

DEMO_HABITS = [
    {
        "title": "Drink Water",
        "category": "HEALTH",
        "schedule": {"kind": "DAILY"},
        "target_per_day": 8,
        "color": "#2196F3",
        "icon": "water_drop",
        "reminder_enabled": True,
        "reminder_time": time(9, 0),
    },
    {
        "title": "Morning Run",
        "category": "FITNESS",
        "schedule": {"kind": "WEEKDAYS", "weekdays": [1, 3, 5]},
        "color": "#FF5722",
        "icon": "directions_run",
        "reminder_enabled": True,
        "reminder_time": time(6, 30),
    },
    {
        "title": "Read a Book",
        "category": "READING",
        "schedule": {"kind": "DAILY"},
        "color": "#9C27B0",
        "icon": "menu_book",
        "reminder_enabled": True,
        "reminder_time": time(22, 0),
    },
    {
        "title": "Study Swift",
        "category": "LEARNING",
        "schedule": {"kind": "WEEKLY_TARGET", "times_per_week": 3},
        "color": "#FF9800",
        "icon": "school",
    },
    {
        "title": "Review Budget",
        "category": "FINANCE",
        "schedule": {"kind": "WEEKLY_TARGET", "times_per_week": 1},
        "color": "#4CAF50",
        "icon": "account_balance_wallet",
    },
]


# One character per day, oldest first, ending YESTERDAY:
#   D = done   S = skipped   . = nothing recorded
# (Days that aren't due, like a Tuesday for a Mon/Wed/Fri habit, are ignored.)
DEMO_HISTORY = {
    "Drink Water": "DDDDD.DDDSDDDD",
    "Morning Run": "DDDDDDDDDDDDDD",
    "Read a Book": "D.DD.DDD.DDDDD",
    "Study Swift": "D.D..D.D.D....",
    "Review Budget": "......D......D",
}


async def seed() -> None:
    if not settings.demo_user_password:
        raise SystemExit("Set DEMO_USER_PASSWORD in .env first.")

    async with SessionLocal() as db:
        user = await UserRepository(db).get_by_email(DEMO_EMAIL)
        if user is None:
            user = User(
                email=DEMO_EMAIL,
                full_name="Demo User",
                hashed_password=await hash_password(settings.demo_user_password),
            )
            await UserRepository(db).add(user)
            db.add(UserSettings(user_id=user.id, time_zone="Asia/Karachi"))
            await db.commit()
            print(f"Created {DEMO_EMAIL}")
        else:
            print(f"{DEMO_EMAIL} already exists")

        service = HabitService(db, user)
        for values in DEMO_HABITS:
            habit_id = uuid.uuid5(DEMO_NAMESPACE, values["title"])
            body = HabitPut.model_validate({**values, "start_date": date(2026, 11, 1)})
            habit, created = await service.put(habit_id, body)
            print(f"  {'created ' if created else 'unchanged'} {habit.title} (v{habit.version})")

        yesterday = local_today("Asia/Karachi") - timedelta(days=1)
        entries = EntryService(db, user)
        for values in DEMO_HABITS:
            habit_id = uuid.uuid5(DEMO_NAMESPACE, values["title"])
            pattern = DEMO_HISTORY[values["title"]]
            for offset, symbol in enumerate(reversed(pattern)):
                day = yesterday - timedelta(days=offset)
                if symbol == "D":
                    await entries.put(habit_id, day, EntryPut(status=EntryStatus.DONE))
                elif symbol == "S":
                    await entries.put(habit_id, day, EntryPut(status=EntryStatus.SKIPPED, note="Travelling"))
        for habit in await HabitService(db, user).list(archived=False):
            stats = habit.stats
            print(f"  {habit.title}: streak {stats.current_streak} {stats.streak_unit.lower()}, rate {stats.completion_rate}")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
