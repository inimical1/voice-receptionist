"""Self-hosted Admin UI API router (zero secrets exposed)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import socket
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
    username: str | None = None


class RawYamlPayload(BaseModel):
    yaml_text: str


SESSION_TTL_SECONDS = 24 * 3600


def _make_session_token(user_id: str = "", role: str = "owner", username: str = "admin") -> str:
    # Builds a signed session token valid for 24 hours carrying the admin identity + role.
    exp = str(int(time.time()) + SESSION_TTL_SECONDS)
    payload = f"{exp}|{user_id}|{role}|{username}"
    sig = hmac.new(_SESSION_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _decode_session_token(token: str | None) -> dict[str, Any] | None:
    # Verifies signature/expiry and returns the session payload, or None when invalid.
    if not token or "." not in token:
        return None
    payload, sig = token.rsplit(".", 1)
    expected = hmac.new(_SESSION_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    parts = payload.split("|")
    if len(parts) != 4:
        return None
    exp_str, user_id, role, username = parts
    try:
        if int(exp_str) < int(time.time()):
            return None
    except ValueError:
        return None
    return {"user_id": user_id, "role": role, "username": username, "exp": int(exp_str)}


def _verify_session_token(token: str | None) -> bool:
    # Backwards-compatible boolean check for a valid admin session token.
    return _decode_session_token(token) is not None


def _named_admins_enabled() -> bool:
    # Named admins (DB backed) take precedence over the legacy ADMIN_PASSWORD login once created.
    try:
        from receptionist.admin_users import count_admin_users
        return count_admin_users() > 0
    except Exception:
        return False


def _current_admin(
    admin_session: str | None = Cookie(default=None, alias=SESSION_COOKIE),
) -> dict[str, Any] | None:
    # Resolves the signed-in administrator from the cookie (or the legacy env password when no named admins exist).
    payload = _decode_session_token(admin_session)
    if payload:
        if payload.get("user_id"):
            from receptionist.admin_users import get_admin_user_by_id
            stored = get_admin_user_by_id(payload["user_id"])
            if stored:
                return stored
        # Legacy env-password sessions carry no user row.
        return {"id": "", "username": payload.get("username", "admin"), "full_name": "Administrator", "role": payload.get("role", "owner")}

    named_enabled = _named_admins_enabled()
    legacy_password = bool(os.environ.get("ADMIN_PASSWORD", "").strip())
    if not named_enabled and not legacy_password:
        return {"id": "", "username": "local", "full_name": "Local Dev", "role": "owner", "local_dev_mode": True}
    return None


def require_admin(
    admin_session: str | None = Cookie(default=None, alias=SESSION_COOKIE),
) -> dict[str, Any]:
    # Enforces admin auth and returns the signed-in admin context; local dev mode stays open.
    admin = _current_admin(admin_session)
    if admin is None:
        raise HTTPException(status_code=401, detail="Admin authentication required.")
    return admin


def require_admin_role(minimum_role: str):
    # FastAPI dependency factory enforcing at least the given role (owner / admin / viewer).
    from receptionist.admin_users import role_at_least

    def _dependency(admin_session: str | None = Cookie(default=None, alias=SESSION_COOKIE)) -> dict[str, Any]:
        admin = _current_admin(admin_session)
        if admin is None:
            raise HTTPException(status_code=401, detail="Admin authentication required.")
        if not role_at_least(admin.get("role"), minimum_role):
            raise HTTPException(status_code=403, detail=f"This action requires the '{minimum_role}' role.")
        return admin

    return _dependency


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


def _check_audiosocket_health(port: int, enabled: bool) -> dict[str, Any]:
    # Probes the AudioSocket TCP listener with a real socket connect.
    if not enabled:
        return {"ok": False, "enabled": False, "port": port, "error": "disabled"}
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return {"ok": True, "enabled": True, "port": port}
    except OSError:
        return {"ok": False, "enabled": True, "port": port, "error": "unreachable"}


def _build_topology(
    settings: dict[str, Any],
    db_health: dict[str, Any],
    lk_health: dict[str, Any],
    ari_health: dict[str, Any],
    audiosocket_health: dict[str, Any],
    local_ai: dict[str, Any],
    providers: dict[str, Any],
    active_calls: int,
) -> dict[str, Any]:
    # Builds the infrastructure topology graph rendered by the Admin console.
    pipeline = str(settings.get("active_pipeline") or "gemini_live")
    pbx_ok = bool(ari_health.get("ok") or audiosocket_health.get("ok"))
    pbx_status = "ready" if pbx_ok else ("not_ready" if audiosocket_health.get("enabled") else "disabled")
    ari_calls = int(ari_health.get("active_calls") or 0)

    from receptionist.providers import (
        PIPELINE_PROVIDER_ID,
        provider_enabled,
        resolve_stage,
    )

    stages = {
        "stt": resolve_stage("stt", settings),
        "llm": resolve_stage("llm", settings),
        "tts": resolve_stage("tts", settings),
    }
    # Engine is healthy only when Postgres is up and the active pipeline can actually run.
    pipeline_provider = PIPELINE_PROVIDER_ID.get(pipeline)
    pipeline_runnable = True if pipeline_provider is None else provider_enabled(pipeline_provider, settings)
    if pipeline in ("stage_cloud", "modular_sarvam") or pipeline_provider is None:
        # Stage resolution always yields a usable local fallback when it is enabled.
        pipeline_runnable = any(
            provider_enabled(pid, settings)
            for pid in ("sarvam", "deepgram", "google", "openai", "local")
        )
    engine_ok = bool(db_health.get("ok")) and pipeline_runnable

    return {
        "pbx": {
            "id": "pbx",
            "name": "Asterisk",
            "subtitle": "PBX",
            "status": pbx_status,
            "ok": pbx_ok,
            "ari_connected": bool(ari_health.get("ok")),
            "ari": ari_health,
            "audiosocket": audiosocket_health,
            "calls": ari_calls,
        },
        "engine": {
            "id": "engine",
            "name": "AI Engine",
            "subtitle": "Core",
            "status": "ready" if engine_ok else "not_ready",
            "ok": engine_ok,
            "pipeline": pipeline,
            "stages": stages,
        },
        "transports": {
            "livekit": {"ok": bool(lk_health.get("ok")), "url": lk_health.get("url")},
            "postgres": {"ok": bool(db_health.get("ok"))},
            "active_calls": active_calls,
        },
        "local_ai": local_ai,
        "providers": providers["providers"],
        "models": [
            {
                "id": "stt",
                "label": "STT",
                "name": local_ai["models"]["stt"]["name"],
                "ok": local_ai["models"]["stt"]["ok"],
                "source": stages["stt"],
            },
            {
                "id": "llm",
                "label": "LLM",
                "name": local_ai["models"]["llm"]["name"],
                "ok": local_ai["models"]["llm"]["ok"],
                "source": stages["llm"],
            },
            {
                "id": "tts",
                "label": "TTS",
                "name": local_ai["models"]["tts"]["name"],
                "ok": local_ai["models"]["tts"]["ok"],
                "source": stages["tts"],
            },
        ],
        "legend": [
            {"id": "ready", "label": "Ready"},
            {"id": "disabled", "label": "Disabled"},
            {"id": "not_ready", "label": "Not Ready"},
            {"id": "default", "label": "Default"},
        ],
    }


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
    # Reports whether admin login is enabled, whether the browser is authenticated, and its role.
    named = _named_admins_enabled()
    legacy_password = bool(os.environ.get("ADMIN_PASSWORD", "").strip())
    admin = _current_admin(admin_session)
    required = named or legacy_password
    return {
        "auth_required": required,
        "authenticated": admin is not None,
        "local_dev_mode": admin is not None and bool(admin.get("local_dev_mode")),
        "named_admins": named,
        "user": admin,
    }


@router.post("/api/admin/auth/login")
async def admin_login(payload: LoginPayload, response: Response) -> dict[str, Any]:
    # Validates a named administrator (username + password) or the legacy ADMIN_PASSWORD.
    username = (payload.username or "").strip()
    named_enabled = _named_admins_enabled()

    if username:
        from receptionist.admin_users import authenticate_admin_user
        if named_enabled:
            user = authenticate_admin_user(username, payload.password)
            if not user:
                raise HTTPException(status_code=401, detail="Invalid username or password.")
            response.set_cookie(
                SESSION_COOKIE,
                _make_session_token(user["id"], user["role"], user["username"]),
                httponly=True,
                samesite="lax",
                max_age=SESSION_TTL_SECONDS,
            )
            return {"ok": True, "user": user}

    # Legacy ADMIN_PASSWORD flow (also auto-bootstraps the initial owner account when named admins are enabled).
    expected = os.environ.get("ADMIN_PASSWORD", "").strip()
    if not expected and not named_enabled:
        return {"ok": True, "local_dev_mode": True}
    if not expected or not hmac.compare_digest(payload.password, expected):
        raise HTTPException(status_code=401, detail="Invalid password.")

    # Legacy ADMIN_PASSWORD login (kept for backwards compatibility; grants the owner role).
    user = {"id": "", "username": "admin", "full_name": "Administrator", "role": "owner"}
    response.set_cookie(
        SESSION_COOKIE,
        _make_session_token(user["id"], user["role"], user["username"]),
        httponly=True,
        samesite="lax",
        max_age=SESSION_TTL_SECONDS,
    )
    return {"ok": True, "user": user}


@router.post("/api/admin/auth/logout")
async def admin_logout(response: Response) -> dict[str, Any]:
    # Clears the admin session cookie.
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@router.get("/api/admin/status", dependencies=[Depends(require_admin)])
async def admin_status() -> dict[str, Any]:
    # Returns system dashboard metrics, component health, topology, and active call summary (no secrets).
    from receptionist.ari import probe_ari
    from receptionist.local_ai import probe_local_ai
    from receptionist.providers import probe_providers

    settings = load_settings()
    db_health = _check_postgres_health()
    lk_health = _check_livekit_health()
    audiosocket_enabled = os.environ.get("AUDIOSOCKET_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}
    audiosocket_port = int(settings.get("audiosocket_port", 9092))
    audiosocket_health = _check_audiosocket_health(audiosocket_port, audiosocket_enabled)
    ari_health = probe_ari()
    local_ai = probe_local_ai()
    active_calls = len(telemetry.list_active_calls())
    providers = probe_providers(settings, local_probe=local_ai)
    topology = _build_topology(
        settings,
        db_health,
        lk_health,
        ari_health,
        audiosocket_health,
        local_ai,
        providers,
        active_calls,
    )
    calls = telemetry.list_calls(limit=50)
    latencies = [c["avg_response_ms"] for c in calls if isinstance(c.get("avg_response_ms"), (int, float))]
    avg_latency = round(sum(latencies) / len(latencies), 1) if latencies else None

    from receptionist.providers import PIPELINE_PROVIDER_ID, provider_enabled

    active_pipeline = str(settings.get("active_pipeline") or "").strip().lower()
    pipeline_provider = PIPELINE_PROVIDER_ID.get(active_pipeline)
    active_pipeline_runnable = True if pipeline_provider is None else provider_enabled(pipeline_provider, settings)

    return {
        "setup_completed": bool(settings.get("setup_completed", True)),
        "active_context": settings.get("active_context", "salon"),
        "active_pipeline": settings.get("active_pipeline"),
        "active_pipeline_runnable": active_pipeline_runnable,
        "active_agent": settings.get("active_agent"),
        "llm_model": settings.get("llm_model"),
        "tts_speaker": settings.get("tts_speaker"),
        "gemini_key_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "deepgram_key_configured": bool(os.environ.get("DEEPGRAM_API_KEY", "").strip()),
        "sarvam_key_configured": bool(os.environ.get("SARVAM_API_KEY", "").strip()),
        "audiosocket_enabled": audiosocket_enabled,
        "audiosocket_port": audiosocket_port,
        "audiosocket": audiosocket_health,
        "ari": ari_health,
        "postgres": db_health,
        "livekit": lk_health,
        "local_ai": local_ai,
        "providers": providers,
        "topology": topology,
        "system": {
            "healthy": bool(db_health.get("ok") and lk_health.get("ok") and topology["engine"]["ok"]),
            "active_calls": active_calls,
            "providers_ready": providers["ready_count"],
            "providers_total": providers["total_count"],
            "local_models_loaded": local_ai["loaded"],
            "local_models_total": local_ai["total"],
            "all_local_loaded": local_ai["connected"],
        },
        "counts": {
            "active_calls": active_calls,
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


@router.put("/api/admin/config", dependencies=[Depends(require_admin_role("admin"))])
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


@router.put("/api/admin/config/yaml", dependencies=[Depends(require_admin_role("admin"))])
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


@router.put("/api/admin/settings", dependencies=[Depends(require_admin_role("admin"))])
async def update_settings(payload: dict[str, Any]) -> dict[str, Any]:
    # Saves engine settings with a timestamped backup and updates live env defaults.
    saved, backup = save_settings(payload)
    return {"ok": True, "settings": saved, "backup": backup}


@router.get("/api/admin/backups", dependencies=[Depends(require_admin)])
async def get_backups() -> dict[str, Any]:
    # Lists timestamped configuration backups available for rollback.
    return {"backups": list_backups()}


@router.post("/api/admin/backups/{name}/restore", dependencies=[Depends(require_admin_role("admin"))])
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


@router.post("/api/admin/appointments/{appointment_id}/cancel", dependencies=[Depends(require_admin_role("admin"))])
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
async def get_calls(
    business_id: str | None = None,
    status: str | None = None,
    transport: str | None = None,
    search: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    # Lists active and historical call records with optional filters and transcript search.
    capped = max(1, min(limit, 500))
    return {
        "calls": telemetry.list_calls(
            limit=capped,
            business_id=business_id or None,
            status=status or None,
            transport=transport or None,
            search=search or None,
            date_from=date_from or None,
            date_to=date_to or None,
        )
    }


@router.get("/api/admin/calls/export", dependencies=[Depends(require_admin)])
async def export_calls(
    business_id: str | None = None,
    status: str | None = None,
    transport: str | None = None,
    search: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    format: str = "json",
) -> Response:
    # Exports filtered call history as JSON or CSV.
    import csv
    import io
    import json as _json

    calls = telemetry.list_calls(
        limit=500,
        business_id=business_id or None,
        status=status or None,
        transport=transport or None,
        search=search or None,
        date_from=date_from or None,
        date_to=date_to or None,
    )
    if format.lower() == "csv":
        buf = io.StringIO()
        fieldnames = [
            "call_id", "business_id", "transport", "started_at", "ended_at", "duration_s",
            "language", "turn_count", "barge_in_count", "avg_response_ms", "status", "handoff_summary",
        ]
        writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for c in calls:
            writer.writerow(c)
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=les-call-history.csv"},
        )
    return Response(
        content=_json.dumps({"calls": calls}, indent=2, default=str),
        media_type="application/json",
        headers={"Content-Disposition": "attachment; filename=les-call-history.json"},
    )


@router.get("/api/admin/calls/{call_id}", dependencies=[Depends(require_admin)])
async def get_single_call(call_id: str) -> dict[str, Any]:
    # Returns full details for one call record including turn traces, event markers, and handoff payload.
    call = telemetry.get_call(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found.")
    return call


@router.get("/api/admin/calls/{call_id}/audio", dependencies=[Depends(require_admin)])
async def get_call_audio(call_id: str) -> Response:
    # Streams the recorded 16 kHz mono WAV audio for post-call replay.
    call = telemetry.get_call(call_id)
    if not call or not call.get("recording_path"):
        raise HTTPException(status_code=404, detail="Call recording not available.")
    from receptionist.telemetry import RECORDINGS_DIR
    rel = Path(str(call["recording_path"])).name
    audio_path = (RECORDINGS_DIR / rel).resolve()
    if not audio_path.is_file() or RECORDINGS_DIR.resolve() not in audio_path.parents:
        raise HTTPException(status_code=404, detail="Recording file not found on disk.")
    return Response(content=audio_path.read_bytes(), media_type="audio/wav")


@router.get("/api/admin/escalations", dependencies=[Depends(require_admin)])
async def get_escalations(limit: int = 50) -> dict[str, Any]:
    # Returns recent human-handoff / fallback escalations with structured JSON payloads for agents.
    calls = telemetry.list_calls(limit=max(limit, 100))
    escalations = [
        {
            "call_id": c["call_id"],
            "business_id": c.get("business_id"),
            "started_at": c.get("started_at"),
            "transport": c.get("transport"),
            "handoff_summary": c.get("handoff_summary"),
            "handoff_payload": c.get("handoff_payload"),
            "events": c.get("events") or [],
        }
        for c in calls
        if c.get("handoff_summary") or c.get("handoff_payload")
    ][:limit]
    return {"escalations": escalations}


@router.get("/api/admin/integrations", dependencies=[Depends(require_admin)])
async def get_integrations(limit: int = 50) -> dict[str, Any]:
    # Reports configured external Calendar & CRM integrations and recent sync logs.
    from receptionist.integrations import integration_status, list_sync_logs
    return {
        "integrations": integration_status(),
        "sync_log": list_sync_logs(limit=max(1, min(limit, 200))),
    }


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


@router.post("/api/admin/providers/{provider_id}/toggle", dependencies=[Depends(require_admin_role("admin"))])
async def toggle_provider(provider_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    # Enables or disables a provider in the matrix and persists the choice in settings.yaml.
    from receptionist.providers import PROVIDER_CATALOG, disabled_providers, probe_providers
    from receptionist.local_ai import probe_local_ai

    known = {p["id"] for p in PROVIDER_CATALOG}
    if provider_id not in known:
        raise HTTPException(status_code=404, detail="Unknown provider.")
    enabled = bool(payload.get("enabled", True))
    settings = load_settings()
    disabled = set(disabled_providers(settings))
    if enabled:
        disabled.discard(provider_id)
    else:
        disabled.add(provider_id)
    saved, backup = save_settings({"disabled_providers": sorted(disabled)})
    local_ai = probe_local_ai()
    matrix = probe_providers(saved, local_probe=local_ai)
    return {"ok": True, "providers": matrix, "backup": backup}


@router.post("/api/admin/providers/{provider_id}/test", dependencies=[Depends(require_admin_role("admin"))])
async def test_provider(provider_id: str) -> dict[str, Any]:
    # Performs a lightweight readiness check for a provider.
    from receptionist.providers import PROVIDER_CATALOG, probe_provider_key

    if provider_id not in {p["id"] for p in PROVIDER_CATALOG}:
        raise HTTPException(status_code=404, detail="Unknown provider.")
    result = await probe_provider_key(provider_id)
    return {"provider": provider_id, **result}


@router.get("/api/admin/local-ai", dependencies=[Depends(require_admin)])
async def get_local_ai_status() -> dict[str, Any]:
    # Returns readiness of local STT/LLM/TTS model servers.
    from receptionist.local_ai import probe_local_ai

    return probe_local_ai()


class AdminUserCreatePayload(BaseModel):
    username: str
    password: str
    role: str = "admin"
    full_name: str = ""


class AdminUserRolePayload(BaseModel):
    role: str


class VoicemailPayload(BaseModel):
    business_id: str | None = None
    caller_name: str
    caller_phone: str
    message: str


@router.get("/api/admin/users", dependencies=[Depends(require_admin)])
async def list_admin_users_route() -> dict[str, Any]:
    # Lists named administrators and their roles (never exposes password material).
    from receptionist.admin_users import list_admin_users

    return {"users": list_admin_users()}


@router.post("/api/admin/users", dependencies=[Depends(require_admin_role("owner"))])
async def create_admin_user_route(payload: AdminUserCreatePayload) -> dict[str, Any]:
    # Creates a named administrator account (owner only).
    from receptionist.admin_users import create_admin_user

    try:
        user = create_admin_user(payload.username, payload.password, role=payload.role, full_name=payload.full_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "user": user}


@router.put("/api/admin/users/{user_id}/role", dependencies=[Depends(require_admin_role("owner"))])
async def update_admin_user_role_route(user_id: str, payload: AdminUserRolePayload) -> dict[str, Any]:
    # Changes a named administrator's role (owner only; keeps at least one owner).
    from receptionist.admin_users import update_admin_role

    try:
        user = update_admin_role(user_id, payload.role)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if user is None:
        raise HTTPException(status_code=404, detail="Administrator not found.")
    return {"ok": True, "user": user}


@router.delete("/api/admin/users/{user_id}", dependencies=[Depends(require_admin_role("owner"))])
async def delete_admin_user_route(user_id: str) -> dict[str, Any]:
    # Deletes a named administrator (owner only; last owner is protected).
    from receptionist.admin_users import delete_admin_user

    try:
        deleted = delete_admin_user(user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Administrator not found.")
    return {"ok": True}


@router.get("/api/admin/voicemails", dependencies=[Depends(require_admin)])
async def list_voicemails_route(business_id: str | None = None) -> dict[str, Any]:
    # Lists voicemail messages left by callers.
    from receptionist.voicemail import list_voicemails

    return {"voicemails": list_voicemails(business_id=business_id)}


@router.post("/api/admin/voicemails", dependencies=[Depends(require_admin_role("admin"))])
async def create_voicemail_route(payload: VoicemailPayload) -> dict[str, Any]:
    # Records a voicemail manually from the admin console.
    from receptionist.voicemail import save_voicemail

    saved = save_voicemail(
        payload.business_id or load_settings().get("active_context", "salon"),
        payload.caller_name,
        payload.caller_phone,
        payload.message,
    )
    if saved is None:
        raise HTTPException(status_code=500, detail="Could not save voicemail.")
    return {"ok": True, "voicemail": saved}


class AgentPayload(BaseModel):
    name: str
    description: str = ""
    tone: str = ""
    extra_instructions: str = ""
    voice: str = ""
    pipeline: str = ""


@router.get("/api/admin/agents", dependencies=[Depends(require_admin)])
async def list_agents_route() -> dict[str, Any]:
    # Lists named voice agent presets and which one is active.
    from receptionist.agents import ensure_default_agents, list_agents

    ensure_default_agents()
    return {"agents": list_agents(), "active_agent": load_settings().get("active_agent")}


@router.post("/api/admin/agents", dependencies=[Depends(require_admin_role("admin"))])
async def create_agent_route(payload: AgentPayload) -> dict[str, Any]:
    # Creates a named voice agent preset.
    from receptionist.agents import create_agent

    try:
        agent = create_agent(
            payload.name,
            description=payload.description,
            tone=payload.tone,
            extra_instructions=payload.extra_instructions,
            voice=payload.voice,
            pipeline=payload.pipeline,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "agent": agent}


@router.put("/api/admin/agents/{agent_id}", dependencies=[Depends(require_admin_role("admin"))])
async def update_agent_route(agent_id: str, payload: AgentPayload) -> dict[str, Any]:
    # Updates a named voice agent preset.
    from receptionist.agents import update_agent

    try:
        agent = update_agent(agent_id, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    return {"ok": True, "agent": agent}


@router.delete("/api/admin/agents/{agent_id}", dependencies=[Depends(require_admin_role("admin"))])
async def delete_agent_route(agent_id: str) -> dict[str, Any]:
    # Deletes a named voice agent preset.
    from receptionist.agents import delete_agent

    if not delete_agent(agent_id):
        raise HTTPException(status_code=404, detail="Agent not found.")
    return {"ok": True}


@router.post("/api/admin/agents/{agent_id}/activate", dependencies=[Depends(require_admin_role("admin"))])
async def activate_agent_route(agent_id: str) -> dict[str, Any]:
    # Sets the active voice agent (named id or built-in name).
    from receptionist.agents import get_agent

    agent = get_agent(agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    # Store the agent name so prompt building and the topology label stay human readable.
    saved, backup = save_settings({"active_agent": agent["name"]})
    from receptionist.prompts import clear_agent_overlay_cache
    clear_agent_overlay_cache()
    return {"ok": True, "active_agent": saved.get("active_agent"), "agent": agent, "backup": backup}


@router.get("/api/admin/metrics", dependencies=[Depends(require_admin)])
async def get_metrics(format: str = "json") -> Response:
    # Returns runtime call/latency/tool metrics as JSON (default) or Prometheus text.
    from receptionist.metrics import metrics_snapshot, render_prometheus_text

    snapshot = metrics_snapshot()
    if format.lower() in ("prom", "prometheus", "text"):
        return Response(content=render_prometheus_text(snapshot), media_type="text/plain; version=0.0.4")
    return Response(content=json.dumps(snapshot, default=str), media_type="application/json")


class SupportBundlePayload(BaseModel):
    note: str = ""


@router.get("/api/admin/support-bundle", dependencies=[Depends(require_admin)])
async def get_support_bundle() -> dict[str, Any]:
    # Builds a sanitized support bundle: versions, health probes, topology, and recent errors (no secrets).
    from receptionist.ari import probe_ari
    from receptionist.local_ai import probe_local_ai
    from receptionist.providers import probe_providers

    settings = load_settings()
    db_health = _check_postgres_health()
    lk_health = _check_livekit_health()
    audiosocket_enabled = os.environ.get("AUDIOSOCKET_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}
    audiosocket_port = int(settings.get("audiosocket_port", 9092))
    ari_health = probe_ari()
    local_ai = probe_local_ai()
    providers = probe_providers(settings, local_probe=local_ai)
    recent_errors = [e for e in telemetry.log_handler.get_entries(limit=500) if e.get("level") in ("ERROR", "CRITICAL")][-25:]
    recent_warnings = [e for e in telemetry.log_handler.get_entries(limit=500) if e.get("level") == "WARNING"][-15:]
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "active_pipeline": settings.get("active_pipeline"),
        "active_context": settings.get("active_context"),
        "active_agent": settings.get("active_agent"),
        "audiosocket_enabled": audiosocket_enabled,
        "audiosocket": _check_audiosocket_health(audiosocket_port, audiosocket_enabled),
        "ari": ari_health,
        "postgres": db_health,
        "livekit": lk_health,
        "local_ai": {k: local_ai.get(k) for k in ("ok", "connected", "loaded", "total")},
        "providers": [{"id": p["id"], "status": p["status"], "default": p["default"]} for p in providers["providers"]],
        "recent_errors": recent_errors,
        "recent_warnings": recent_warnings,
    }


@router.get("/api/admin/support-bundle.txt", dependencies=[Depends(require_admin)])
async def download_support_bundle() -> Response:
    # Downloads the sanitized support bundle as a plain-text report.
    from receptionist.ari import probe_ari
    from receptionist.local_ai import probe_local_ai

    settings = load_settings()
    lines = [
        "LES — SUPPORT BUNDLE",
        f"generated_at: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
        f"active_pipeline: {settings.get('active_pipeline')}",
        f"active_context: {settings.get('active_context')}",
        f"active_agent: {settings.get('active_agent')}",
        f"postgres: {_check_postgres_health()}",
        f"livekit: {_check_livekit_health()}",
        f"ari: {probe_ari()}",
        f"local_ai: { {k: probe_local_ai().get(k) for k in ('ok', 'connected', 'loaded', 'total')} }",
        "",
        "Recent errors:",
    ]
    for e in [x for x in telemetry.log_handler.get_entries(limit=500) if x.get("level") in ("ERROR", "CRITICAL")][-25:]:
        lines.append(f"  {e['ts']} [{e['level']}] {e['logger']}: {e['message']}")
    return Response(
        content="\n".join(lines) + "\n",
        media_type="text/plain",
        headers={"Content-Disposition": "attachment; filename=les-support-bundle.txt"},
    )
