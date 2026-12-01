"""
FastAPI dependencies (dependency injection), carried over from Evently
without roles: in Momentum every user only ever touches their own rows.

    Authorization: Bearer <token>
        -> get_current_user()   401 no/bad token · 403 disabled account

ASYNC: every dependency here is `async def`. A plain `def` dependency would
be sent to the thread pool on every request, a hop we don't need.

Android analogy: Hilt. A route asks for `HabitServiceDep` and FastAPI builds
the chain (database session -> current user -> service) for each request.
"""

from typing import Annotated

from fastapi import Depends, Header
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.http_cache import IfMatch, parse_if_match
from app.core.security import InvalidTokenError, decode_access_token
from app.models import User
from app.repositories import UserRepository
from app.services import (
    AchievementService,
    AuthService,
    EntryService,
    GoalService,
    HabitService,
    RoutineService,
    SearchService,
    SettingsService,
    AnalyticsService,
    MeService,
    PushService,
    SyncService,
)

# "An AsyncSession, created by get_db()".
DbSession = Annotated[AsyncSession, Depends(get_db)]

# Reads "Authorization: Bearer <token>". tokenUrl adds Swagger's "Authorize"
# button. auto_error=False: we raise OUR 401 (the one error shape).
oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.api_v1_prefix}/auth/login", auto_error=False)

INVALID_TOKEN_MESSAGE = "Invalid or expired token. Please log in again."


async def get_current_user(
    db: DbSession,
    token: Annotated[str | None, Depends(oauth2_scheme)],
) -> User:
    """The bearer token -> the logged-in User (loaded fresh on every request)."""
    if token is None:
        raise UnauthorizedError("Not authenticated. Log in and send 'Authorization: Bearer <token>'.")

    try:
        user_id = decode_access_token(token)  # microseconds of CPU: fine on the loop
    except InvalidTokenError:
        raise UnauthorizedError(INVALID_TOKEN_MESSAGE)

    user = await UserRepository(db).get_by_id(user_id)
    if user is None:
        raise UnauthorizedError(INVALID_TOKEN_MESSAGE)
    if not user.is_active:
        raise ForbiddenError("This account is disabled.")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


async def get_if_match(
    if_match: Annotated[
        str | None,
        Header(
            alias="If-Match",
            description='Phase 4: the `version` you edited, quoted ("12"). Stale -> 412. "*" = must exist.',
        ),
    ] = None,
) -> IfMatch | None:
    """The If-Match header, parsed (app/core/http_cache.py). None = no check."""
    return parse_if_match(if_match)


IfMatchHeader = Annotated[IfMatch | None, Depends(get_if_match)]


# ------------------------------------------------------------------ services


async def get_auth_service(db: DbSession) -> AuthService:
    return AuthService(db)


async def get_settings_service(db: DbSession, user: CurrentUser) -> SettingsService:
    return SettingsService(db, user)


async def get_habit_service(db: DbSession, user: CurrentUser) -> HabitService:
    return HabitService(db, user)


async def get_entry_service(db: DbSession, user: CurrentUser) -> EntryService:
    return EntryService(db, user)


async def get_routine_service(db: DbSession, user: CurrentUser) -> RoutineService:
    return RoutineService(db, user)


async def get_goal_service(db: DbSession, user: CurrentUser) -> GoalService:
    return GoalService(db, user)


async def get_achievement_service(db: DbSession, user: CurrentUser) -> AchievementService:
    return AchievementService(db, user)


async def get_search_service(db: DbSession, user: CurrentUser) -> SearchService:
    return SearchService(db, user)


async def get_sync_service(db: DbSession, user: CurrentUser) -> SyncService:
    return SyncService(db, user)


async def get_push_service(db: DbSession, user: CurrentUser) -> PushService:
    return PushService(db, user)


async def get_analytics_service(db: DbSession, user: CurrentUser) -> AnalyticsService:
    return AnalyticsService(db, user)


async def get_me_service(db: DbSession, user: CurrentUser) -> MeService:
    return MeService(db, user)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
SettingsServiceDep = Annotated[SettingsService, Depends(get_settings_service)]
HabitServiceDep = Annotated[HabitService, Depends(get_habit_service)]
EntryServiceDep = Annotated[EntryService, Depends(get_entry_service)]
RoutineServiceDep = Annotated[RoutineService, Depends(get_routine_service)]
GoalServiceDep = Annotated[GoalService, Depends(get_goal_service)]
AchievementServiceDep = Annotated[AchievementService, Depends(get_achievement_service)]
SearchServiceDep = Annotated[SearchService, Depends(get_search_service)]
SyncServiceDep = Annotated[SyncService, Depends(get_sync_service)]
PushServiceDep = Annotated[PushService, Depends(get_push_service)]
AnalyticsServiceDep = Annotated[AnalyticsService, Depends(get_analytics_service)]
MeServiceDep = Annotated[MeService, Depends(get_me_service)]
