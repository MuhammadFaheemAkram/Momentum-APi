"""
Demo data: one login with the habits both apps show in their fake data.

    python -m scripts.seed_demo_data

Login: demo@momentum.app / DEMO_USER_PASSWORD from .env (Asia/Karachi).

SAFE TO RUN AGAIN: the habit ids are FIXED (uuid5 = a UUID derived from a
name), and habits go through the same create-or-replace PUT logic as the
API. A second run finds them and changes nothing, exactly like a phone
retrying its PUTs. (uuid4 here would add five new habits on every run.)
"""

import asyncio
import uuid
from datetime import date, time

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.security import hash_password
from app.models import User, UserSettings
from app.repositories import UserRepository
from app.schemas import HabitPut
from app.services import HabitService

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

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
