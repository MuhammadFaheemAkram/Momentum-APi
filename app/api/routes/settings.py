"""
GET / PATCH /api/v1/settings: the account settings every device shares.

    timeZone              IANA name; what "today" means for this user
    weekStart             1 = Monday ... 7 = Sunday (ISO)
    notificationsEnabled  false = no pushes from the server (Phase 7)
    dailySummaryEnabled   the evening summary (Phase 7)
    dailySummaryTime      "21:00": a LOCAL time, in timeZone

Theme stays on the phone, as in Evently.
"""

from fastapi import APIRouter

from app.api.deps import SettingsServiceDep
from app.schemas import SettingsResponse, SettingsUpdate

router = APIRouter(prefix="/settings", tags=["Settings"])


@router.get("", response_model=SettingsResponse)
async def get_settings(service: SettingsServiceDep):
    return await service.get()


@router.patch("", response_model=SettingsResponse)
async def update_settings(body: SettingsUpdate, service: SettingsServiceDep):
    """Only the fields sent change. `version` goes up only when a value really changes."""
    return await service.update(body)
