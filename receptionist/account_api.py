"""User authentication, custom receptionist builder, and personal dashboard API."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel

from receptionist.auth import (
    SESSION_TTL_SECONDS,
    USER_SESSION_COOKIE,
    create_user_token,
    verify_user_token,
)
from receptionist.telephony import list_owned_numbers, provision_phone_number
from receptionist.workspaces import (
    authenticate_account,
    cancel_appointment_for_business,
    create_account,
    create_workspace,
    delete_workspace,
    get_account_by_id,
    get_workspace_by_id,
    list_appointments_for_business,
    list_calls_for_business,
    list_workspaces_for_owner,
    update_workspace,
)

router = APIRouter()
WEB_DIR = Path(__file__).parent / "web"


class RegisterPayload(BaseModel):
    email: str
    full_name: str
    password: str


class LoginPayload(BaseModel):
    email: str
    password: str


class WorkspacePayload(BaseModel):
    config: dict[str, Any]
    voice_settings: dict[str, Any] | None = None


def get_optional_user(
    user_session: str | None = Cookie(default=None, alias=USER_SESSION_COOKIE),
) -> dict[str, Any] | None:
    # Returns the signed-in user dict or None for guests.
    user_id = verify_user_token(user_session)
    if not user_id:
        return None
    return get_account_by_id(user_id)


def require_user(
    user: dict[str, Any] | None = Depends(get_optional_user),
) -> dict[str, Any]:
    # Enforces authenticated account access for builder and personal dashboard APIs.
    if not user:
        raise HTTPException(status_code=401, detail="Please sign in to access your dashboard.")
    return user


def _require_owned_workspace(workspace_id: str, user: dict[str, Any]) -> dict[str, Any]:
    # Verifies the workspace exists and belongs to the signed-in user.
    ws = get_workspace_by_id(workspace_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Receptionist workspace not found.")
    if ws["owner_id"] != user["id"]:
        raise HTTPException(status_code=403, detail="You do not own this receptionist workspace.")
    return ws


@router.get("/auth")
async def get_auth_page() -> FileResponse:
    # Serves the sign-in / create account page.
    return FileResponse(WEB_DIR / "auth.html")


@router.get("/auth.js")
async def get_auth_js() -> FileResponse:
    # Serves the authentication page client script.
    return FileResponse(WEB_DIR / "auth.js", media_type="application/javascript")


@router.get("/dashboard")
async def get_dashboard_page() -> FileResponse:
    # Serves the personal business receptionist builder and owner dashboard.
    return FileResponse(WEB_DIR / "dashboard.html")


@router.get("/dashboard.js")
async def get_dashboard_js() -> FileResponse:
    # Serves the personal dashboard client script.
    return FileResponse(WEB_DIR / "dashboard.js", media_type="application/javascript")


@router.get("/api/auth/me")
async def auth_me(user: dict[str, Any] | None = Depends(get_optional_user)) -> dict[str, Any]:
    # Reports current guest or authenticated account status.
    return {"authenticated": user is not None, "user": user}


@router.post("/api/auth/register")
async def register(payload: RegisterPayload, response: Response) -> dict[str, Any]:
    # Creates a user account and sets a signed HttpOnly session cookie.
    try:
        user = create_account(payload.email, payload.full_name, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    token = create_user_token(user["id"], user["email"], user["full_name"])
    response.set_cookie(
        USER_SESSION_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        max_age=SESSION_TTL_SECONDS,
    )
    return {"ok": True, "user": user}


@router.post("/api/auth/login")
async def login(payload: LoginPayload, response: Response) -> dict[str, Any]:
    # Authenticates an existing user and sets a signed HttpOnly session cookie.
    user = authenticate_account(payload.email, payload.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    token = create_user_token(user["id"], user["email"], user["full_name"])
    response.set_cookie(
        USER_SESSION_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        max_age=SESSION_TTL_SECONDS,
    )
    return {"ok": True, "user": user}


@router.post("/api/auth/logout")
async def logout(response: Response) -> dict[str, Any]:
    # Clears the user session cookie.
    response.delete_cookie(USER_SESSION_COOKIE)
    return {"ok": True}


@router.get("/api/workspaces")
async def list_my_workspaces(user: dict[str, Any] = Depends(require_user)) -> dict[str, Any]:
    # Returns all custom voice receptionists created by the signed-in owner.
    return {"workspaces": list_workspaces_for_owner(user["id"])}


@router.post("/api/workspaces")
async def create_my_workspace(
    payload: WorkspacePayload,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    # Validates and saves a new business-specific voice receptionist workspace.
    try:
        ws = create_workspace(user["id"], payload.config, payload.voice_settings)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "workspace": ws}


@router.get("/api/workspaces/{workspace_id}")
async def get_my_workspace(
    workspace_id: str,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    # Returns one owned receptionist workspace.
    return {"workspace": _require_owned_workspace(workspace_id, user)}


@router.put("/api/workspaces/{workspace_id}")
async def update_my_workspace(
    workspace_id: str,
    payload: WorkspacePayload,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    # Updates an owned receptionist workspace's business data and voice settings.
    _require_owned_workspace(workspace_id, user)
    try:
        ws = update_workspace(workspace_id, user["id"], payload.config, payload.voice_settings)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    return {"ok": True, "workspace": ws}


@router.delete("/api/workspaces/{workspace_id}")
async def delete_my_workspace(
    workspace_id: str,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    # Deletes an owned receptionist workspace.
    _require_owned_workspace(workspace_id, user)
    delete_workspace(workspace_id, user["id"])
    return {"ok": True}


@router.get("/api/workspaces/{workspace_id}/appointments")
async def get_workspace_appointments(
    workspace_id: str,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    # Returns appointments booked exclusively for this owner's workspace.
    _require_owned_workspace(workspace_id, user)
    return {"appointments": list_appointments_for_business(workspace_id, limit=100)}


@router.post("/api/workspaces/{workspace_id}/appointments/{appointment_id}/cancel")
async def cancel_workspace_appointment(
    workspace_id: str,
    appointment_id: int,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    # Cancels a booked appointment inside this owner's workspace.
    _require_owned_workspace(workspace_id, user)
    try:
        ok = cancel_appointment_for_business(appointment_id, workspace_id)
    except psycopg.Error as exc:
        raise HTTPException(status_code=500, detail=f"Database error: {type(exc).__name__}") from exc
    if not ok:
        raise HTTPException(status_code=404, detail="Booked appointment not found.")
    return {"ok": True, "appointment_id": appointment_id}


@router.get("/api/workspaces/{workspace_id}/calls")
async def get_workspace_calls(
    workspace_id: str,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    # Returns call history scoped strictly to this owner's workspace.
    _require_owned_workspace(workspace_id, user)
    return {"calls": list_calls_for_business(workspace_id, limit=50)}


@router.get("/api/workspaces/{workspace_id}/phone")
async def get_workspace_phone(
    workspace_id: str,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    # Lists real phone numbers provisioned for this owner's workspace.
    _require_owned_workspace(workspace_id, user)
    return {"numbers": list_owned_numbers(workspace_id)}


@router.post("/api/workspaces/{workspace_id}/phone")
async def create_workspace_phone(
    workspace_id: str,
    payload: dict[str, Any] | None = None,
    user: dict[str, Any] = Depends(require_user),
) -> dict[str, Any]:
    # Buys and attaches a real Twilio number to this workspace's receptionist.
    _require_owned_workspace(workspace_id, user)
    area_code = (payload or {}).get("area_code")
    try:
        number = await provision_phone_number(workspace_id, area_code=area_code)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "number": number}
