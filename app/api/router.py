"""
Collects all versioned routers. main.py mounts this under /api/v1.
New feature later? Add its router file and one include_router line here.
"""

from fastapi import APIRouter

from app.api.routes import auth, entries, habits, settings, today

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(settings.router)
api_router.include_router(habits.router)
api_router.include_router(entries.router)
api_router.include_router(today.router)
