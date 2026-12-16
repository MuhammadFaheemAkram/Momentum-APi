"""
Phase 7: the notification inbox and the data lifecycle.

    GET  /api/v1/notifications              the pushes I was sent, newest first
    POST /api/v1/me/exports                 start an export (202); one at a time
    GET  /api/v1/me/exports/{id}            its status
    GET  /api/v1/me/exports/{id}/file       the JSON file (READY only), streamed
    POST /api/v1/me/delete-account          {"password"}: close the account now, delete its data in the background
    POST /api/v1/me/reset-progress          {"password"}: check-ins, ticks, goal counts and badges gone

Why POST for the account deletion and not DELETE /me: it needs a body (the
password), and DELETE with a body is awkward for some clients (Retrofit
needs @HTTP(method = "DELETE", hasBody = true)).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import FileResponse

from app.api.deps import MeServiceDep
from app.schemas.me import (
    AccountDeletionResponse,
    DataExportResponse,
    NotificationResponse,
    PasswordConfirmation,
    ResetProgressResponse,
)

router = APIRouter(tags=["Me"])


def _with_root_path(export: DataExportResponse, request: Request) -> DataExportResponse:
    """
    downloadPath starts at the host's root ("/api/v1/..."). Behind a path
    prefix (EC2: https://<domain>/momentum/, uvicorn --root-path /momentum)
    the file is at "/momentum/api/v1/...", so add the prefix the app is
    served under. Without a prefix (local, Docker) nothing changes.
    """
    root_path = request.scope.get("root_path", "").rstrip("/")
    if root_path and export.download_path:
        export.download_path = root_path + export.download_path
    return export


@router.get("/notifications", response_model=list[NotificationResponse], tags=["Notifications"])
async def list_notifications(service: MeServiceDep, limit: Annotated[int, Query(ge=1, le=100)] = 50):
    """Pushes that were actually SENT, with the exact text the phone showed."""
    return await service.notifications(limit)


@router.post("/me/exports", response_model=DataExportResponse, status_code=status.HTTP_202_ACCEPTED)
async def request_export(service: MeServiceDep, request: Request):
    """
    Starts building a JSON file with all my data. **202**: poll
    `GET /me/exports/{id}` until READY, then download `downloadPath`.
    Asking again while one is under way returns that one.
    """
    return _with_root_path(await service.request_export(), request)


@router.get("/me/exports/{export_id}", response_model=DataExportResponse)
async def get_export(export_id: uuid.UUID, service: MeServiceDep, request: Request):
    return _with_root_path(await service.get_export(export_id), request)


@router.get("/me/exports/{export_id}/file", response_class=FileResponse)
async def download_export(export_id: uuid.UUID, service: MeServiceDep):
    """FileResponse sends the file in chunks: the server never holds it all in memory."""
    path = await service.export_file(export_id)
    return FileResponse(path, media_type="application/json", filename="momentum-export.json")


@router.post("/me/delete-account", response_model=AccountDeletionResponse, status_code=status.HTTP_202_ACCEPTED)
async def delete_account(body: PasswordConfirmation, service: MeServiceDep):
    """
    Closes the account AT ONCE (no more logins, every session ends) and
    deletes all its data in the background. **403** `WRONG_PASSWORD`.
    """
    return await service.request_deletion(body.password)


@router.post("/me/reset-progress", response_model=ResetProgressResponse)
async def reset_progress(body: PasswordConfirmation, service: MeServiceDep):
    """
    Start fresh: every check-in, routine tick, goal count and badge is
    removed (and the removals sync to every device). Habits, routines and
    goals themselves stay. **403** `WRONG_PASSWORD`.
    """
    return await service.reset_progress(body.password)
