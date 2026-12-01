"""
Collects all versioned routers. main.py mounts this under /api/v1.
New feature later? Add its router file and one include_router line here.
"""

from fastapi import APIRouter

from app.api.routes import achievements, analytics, auth, me, entries, goals, habits, routines, search, settings, sync, today

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(settings.router)
api_router.include_router(habits.router)
api_router.include_router(entries.router)
api_router.include_router(today.router)
api_router.include_router(analytics.router)
api_router.include_router(routines.router)
api_router.include_router(goals.router)
api_router.include_router(achievements.router)
api_router.include_router(search.router)
api_router.include_router(sync.router)
api_router.include_router(me.router)
