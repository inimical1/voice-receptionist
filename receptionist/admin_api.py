"""Self-hosted Admin UI API router (zero secrets exposed)."""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from pathlib import Path
from typing import Any

import httpx
import psycopg
from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel

from receptionist.settings_store import (
    AVAILABLE_MODELS,
    AVAILABLE_SPEAKERS,
    PIPELINES_CATALOG,
    cancel_appointment_by_id,
    get_active_business_config_path,
    list_appointments,
    list_backups,
    list_business_contexts,
    load_settings,
    restore_backup,
    save_settings,
    save_business_config_dict,
    save_business_config_yaml,
)
from receptionist.config import load_business_config
from receptionist.db import get_connection
from receptionist.livekit_service import LIVEKIT_URL
from receptionist.secrets_store import get_or_create_secret
from receptionist.telemetry import telemetry
from receptionist.tools import get_tool_definitions

router = APIRouter()
WEB_DIR = Path(__file__).parent / "web"
SESSION_COOKIE = "admin_session"
_SESSION_SECRET = get_or_create_secret("admin_session", ("ADMIN_SESSION_SECRET",))


class LoginPayload(BaseModel):
    password: str


class RawYamlPayload(BaseModel):
    yaml_text: str


def _make_session_token() -> str:
    # Builds a signed session token valid for 24 hours.
    exp = str(int(time.time()) + 86400)
    sig = hmac.new(_SESSION_SECRET.encode("utf-8"), exp.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def _verify_session_token(token: str | None) -> bool:
    # Validates an HMAC-signed admin session token without raising.
    if not token or "." not in token:
        return False
    exp_str, sig = token.split(".", 1)
    try:
        if int(exp_str) < int(time.time()):
            return False
    except ValueError:
        return False
    expected = hmac.new(_SESSION_SECRET.encode("utf-8"), exp_str.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def require_admin(admin_session: str | None = Cookie(default=None, alias=SESSION_COOKIE)) -> None:
    # Enforces ADMIN_PASSWORD cookie auth when configured; open in localhost dev mode otherwise.
    admin_password = os.environ.get("ADMIN_PASSWORD", "").strip()
    if not admin_password:
        return
    if not _verify_session_token(admin_session):
        raise HTTPException(status_code=401, detail="Admin authentication required.")


def _check_postgres_health() -> dict[str, Any]:
    # Checks Postgres connectivity and whether call_history table exists.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM appointments WHERE status = 'booked';")
                booked = int(cur.fetchone()[0])
                cur.execute("SELECT to_regclass('public.call_history');")
                has_history = cur.fetchone()[0] is not None
        return {"ok": True, "booked_appointments": booked, "call_history_table": has_history}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__, "booked_appointments": 0, "call_history_table": False}


def _check_livekit_health() -> dict[str, Any]:
    # Checks if LiveKit HTTP signaling port responds.
    http_url = LIVEKIT_URL.replace("wss://", "https://").replace("ws://", "http://")
    try:
        resp = httpx.get(http_url, timeout=1.5)
        return {"ok": resp.status_code < 500, "url": LIVEKIT_URL}
    except Exception:
        return {"ok": False, "url": LIVEKIT_URL}


@router.get("/admin")
async def get_admin_page() -> FileResponse:
    # Serves the self-hosted Admin Control Plane UI.
    return FileResponse(WEB_DIR / "admin.html")


@router.get("/admin.css")
async def get_admin_css() -> FileResponse:
    # Serves the Admin UI stylesheet.
    return FileResponse(WEB_DIR / "admin.css", media_type="text/css")


@router.get("/admin.js")
async def get_admin_js() -> FileResponse:
    # Serves the Admin UI client script.
    return FileResponse(WEB_DIR / "admin.js", media_type="application/javascript")


@router.get("/api/admin/auth/status")
async def auth_status(admin_session: str | None = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
    # Reports whether admin login is enabled and whether the current browser is authenticated.
    required = bool(os.environ.get("ADMIN_PASSWORD", "").strip())
    return {
        "auth_required": required,
        "authenticated": (not required) or _verify_session_token(admin_session),
        "local_dev_mode": not required,
    }


@router.post("/api/admin/auth/login")
async def admin_login(payload: LoginPayload, response: Response) -> dict[str, Any]:
    # Validates ADMIN_PASSWORD and sets an HttpOnly session cookie.
    expected = os.environ.get("ADMIN_PASSWORD", "").strip()
    if not expected:
        return {"ok": True, "local_dev_mode": True}
    if not hmac.compare_digest(payload.password, expected):
        raise HTTPException(status_code=401, detail="Invalid password.")
    response.set_cookie(SESSION_COOKIE, _make_session_token(), httponly=True, samesite="lax", max_age=86400)
    return {"ok": True}


@router.post("/api/admin/auth/logout")
async def admin_logout(response: Response) -> dict[str, Any]:
    # Clears the admin session cookie.
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@router.get("/api/admin/status", dependencies=[Depends(require_admin)])
async def admin_status() -> dict[str, Any]:
    # Returns system dashboard metrics, component health, and active call summary (no secrets).
    settings = load_settings()
    db_health = _check_postgres_health()
    lk_health = _check_livekit_health()
    calls = telemetry.list_calls(limit=50)
    latencies = [c["avg_response_ms"] for c in calls if isinstance(c.get("avg_response_ms"), (int, float))]
    avg_latency = round(sum(latencies) / len(latencies), 1) if latencies else None

    return {
        "setup_completed": bool(settings.get("setup_completed", True)),
        "active_context": settings.get("active_context", "salon"),
        "active_pipeline": settings.get("active_pipeline"),
        "active_agent": settings.get("active_agent"),
        "llm_model": settings.get("llm_model"),
        "tts_speaker": settings.get("tts_speaker"),
        "gemini_key_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "deepgram_key_configured": bool(os.environ.get("DEEPGRAM_API_KEY", "").strip()),
        "sarvam_key_configured": bool(os.environ.get("SARVAM_API_KEY", "").strip()),
        "audiosocket_enabled": os.environ.get("AUDIOSOCKET_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"},
        "audiosocket_port": int(settings.get("audiosocket_port", 9092)),
        "postgres": db_health,
        "livekit": lk_health,
        "counts": {
            "active_calls": len(telemetry.list_active_calls()),
            "total_calls": len(calls),
            "booked_appointments": db_health["booked_appointments"],
            "backups": len(list_backups()),
        },
        "avg_response_ms": avg_latency,
        "available_contexts": list_business_contexts(),
        "available_models": AVAILABLE_MODELS,
        "available_speakers": AVAILABLE_SPEAKERS,
    }


@router.get("/api/admin/contexts", dependencies=[Depends(require_admin)])
async def get_contexts() -> dict[str, Any]:
    # Lists all universal business YAML contexts (salon, clinic, restaurant, helpdesk, etc.).
    return {
        "active_context": load_settings().get("active_context", "salon"),
        "contexts": list_business_contexts(),
    }


@router.get("/api/admin/config", dependencies=[Depends(require_admin)])
async def get_config() -> dict[str, Any]:
    # Returns the validated configuration for the currently active business context.
    cfg = load_business_config(get_active_business_config_path())
    return cfg.model_dump()


@router.put("/api/admin/config", dependencies=[Depends(require_admin)])
async def update_config(payload: dict[str, Any]) -> dict[str, Any]:
    # Validates and saves the active business config with an automatic timestamped backup.
    try:
        data, backup = save_business_config_dict(payload, path=get_active_business_config_path())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "config": data, "backup": backup}


@router.get("/api/admin/config/yaml", dependencies=[Depends(require_admin)])
async def get_config_yaml() -> dict[str, Any]:
    # Returns raw YAML text for the active business context.
    active_path = get_active_business_config_path()
    text = active_path.read_text(encoding="utf-8") if active_path.exists() else ""
    return {"yaml_text": text, "file": active_path.name}


@router.put("/api/admin/config/yaml", dependencies=[Depends(require_admin)])
async def update_config_yaml(payload: RawYamlPayload) -> dict[str, Any]:
    # Validates and persists raw YAML edits for the active business context with backup.
    try:
        data, backup = save_business_config_yaml(payload.yaml_text, path=get_active_business_config_path())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "config": data, "backup": backup}


@router.get("/api/admin/settings", dependencies=[Depends(require_admin)])
async def get_settings() -> dict[str, Any]:
    # Returns engine settings (pipeline, agent voice, VAD, AudioSocket).
    return load_settings()


@router.put("/api/admin/settings", dependencies=[Depends(require_admin)])
async def update_settings(payload: dict[str, Any]) -> dict[str, Any]:
    # Saves engine settings with a timestamped backup and updates live env defaults.
    saved, backup = save_settings(payload)
    return {"ok": True, "settings": saved, "backup": backup}


@router.get("/api/admin/backups", dependencies=[Depends(require_admin)])
async def get_backups() -> dict[str, Any]:
    # Lists timestamped configuration backups available for rollback.
    return {"backups": list_backups()}


@router.post("/api/admin/backups/{name}/restore", dependencies=[Depends(require_admin)])
async def restore_config_backup(name: str) -> dict[str, Any]:
    # Restores a selected YAML backup cleanly.
    try:
        restored = restore_backup(name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, "restored_file": restored}


@router.get("/api/admin/appointments", dependencies=[Depends(require_admin)])
async def get_appointments() -> dict[str, Any]:
    # Returns recent appointments stored in Postgres.
    return {"appointments": list_appointments(limit=100)}


@router.post("/api/admin/appointments/{appointment_id}/cancel", dependencies=[Depends(require_admin)])
async def cancel_appointment_route(appointment_id: int) -> dict[str, Any]:
    # Cancels a booked appointment in Postgres, immediately freeing the slot.
    try:
        ok = cancel_appointment_by_id(appointment_id)
    except psycopg.Error as exc:
        raise HTTPException(status_code=500, detail=f"Database error: {type(exc).__name__}") from exc
    if not ok:
        raise HTTPException(status_code=404, detail="Booked appointment not found.")
    return {"ok": True, "appointment_id": appointment_id}


@router.get("/api/admin/calls", dependencies=[Depends(require_admin)])
async def get_calls() -> dict[str, Any]:
    # Lists active and historical call records with transcripts and tool usage.
    return {"calls": telemetry.list_calls(limit=50)}


@router.get("/api/admin/calls/{call_id}", dependencies=[Depends(require_admin)])
async def get_single_call(call_id: str) -> dict[str, Any]:
    # Returns full details for one call record.
    call = telemetry.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found.")
    return call


@router.get("/api/admin/logs", dependencies=[Depends(require_admin)])
async def get_logs(level: str | None = None, limit: int = 120) -> dict[str, Any]:
    # Returns recent structured engine logs for the live log console.
    return {"logs": telemetry.log_handler.get_entries(level=level, limit=limit)}


@router.get("/api/admin/tools", dependencies=[Depends(require_admin)])
async def get_tools_inventory() -> dict[str, Any]:
    # Lists registered LLM tool definitions and schemas.
    return {"tools": get_tool_definitions()}


@router.get("/api/admin/pipelines", dependencies=[Depends(require_admin)])
async def get_pipelines_inventory() -> dict[str, Any]:
    # Returns available voice pipelines and transport options.
    return {"pipelines": PIPELINES_CATALOG}
