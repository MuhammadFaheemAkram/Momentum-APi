"""
GET / PATCH /api/v1/settings: the account settings every device shares.

    timeZone              IANA name; what "today" means for this user
    weekStart             1 = Monday ... 7 = Sunday (ISO)
    notificationsEnabled  false = no pushes from the server (Phase 7)
    dailySummaryEnabled   the evening summary (Phase 7)
    dailySummaryTime      "21:00": a LOCAL time, in timeZone

Theme stays on the phone, as in Evently. Phase 4: GET supports
If-None-Match (304); PATCH accepts If-Match: "<version>" (412 if stale).
"""

from fastapi import APIRouter, Request, Response

from app.api.deps import IfMatchHeader, SettingsServiceDep
from app.core.http_cache import conditional_json, version_etag
from app.schemas import SettingsResponse, SettingsUpdate

router = APIRouter(prefix="/settings", tags=["Settings"])


@router.get("", response_model=SettingsResponse)
async def get_settings(request: Request, service: SettingsServiceDep):
    return conditional_json(request, await service.get())


@router.patch("", response_model=SettingsResponse)
async def update_settings(
    body: SettingsUpdate, response: Response, service: SettingsServiceDep, if_match: IfMatchHeader
):
    """Only the fields sent change. `version` goes up only when a value really changes."""
    result = await service.update(body, if_match)
    response.headers["ETag"] = version_etag(result.version)
    return result
