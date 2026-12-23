"""Account & custom receptionist workspace persistence (Postgres / Supabase compatible)."""
from __future__ import annotations

import json
import re
import secrets
from typing import Any

from psycopg.errors import UniqueViolation
from pydantic import ValidationError

from receptionist.auth import hash_password, verify_password
from receptionist.config import BusinessConfig
from receptionist.db import get_connection


def _slugify(value: str) -> str:
    # Converts a business name into a clean URL-safe workspace identifier.
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    slug = slug[:28] or "business"
    return f"{slug}-{secrets.token_hex(3)}"


def create_account(email: str, full_name: str, password: str) -> dict[str, Any]:
    # Creates a new account row in Postgres/Supabase and returns public user info.
    clean_email = email.strip().lower()
    clean_name = full_name.strip()
    if not clean_email or "@" not in clean_email:
        raise ValueError("Please enter a valid email address.")
    if len(clean_name) < 2:
        raise ValueError("Please enter your full name.")
    if len(password) < 6:
        raise ValueError("Password must be at least 6 characters.")

    pw_hash, pw_salt = hash_password(password)
    user_id = f"usr_{secrets.token_hex(8)}"
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO accounts (id, email, full_name, password_hash, password_salt)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING id, email, full_name, created_at;
                    """,
                    (user_id, clean_email, clean_name, pw_hash, pw_salt),
                )
                row = cur.fetchone()
            conn.commit()
    except UniqueViolation as exc:
        raise ValueError("An account with this email already exists.") from exc

    return {
        "id": row[0],
        "email": row[1],
        "full_name": row[2],
        "created_at": row[3].isoformat() if hasattr(row[3], "isoformat") else row[3],
    }


def authenticate_account(email: str, password: str) -> dict[str, Any] | None:
    # Verifies email/password against Postgres/Supabase and returns public user info.
    clean_email = email.strip().lower()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, email, full_name, password_hash, password_salt, created_at
                FROM accounts
                WHERE email = %s;
                """,
                (clean_email,),
            )
            row = cur.fetchone()
    if not row:
        return None
    if not verify_password(password, row[3], row[4]):
        return None
    return {
        "id": row[0],
        "email": row[1],
        "full_name": row[2],
        "created_at": row[5].isoformat() if hasattr(row[5], "isoformat") else row[5],
    }


def get_account_by_id(user_id: str) -> dict[str, Any] | None:
    # Loads public account info by user ID.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, email, full_name, created_at FROM accounts WHERE id = %s;",
                    (user_id,),
                )
                row = cur.fetchone()
    except Exception:
        return None
    if not row:
        return None
    return {
        "id": row[0],
        "email": row[1],
        "full_name": row[2],
        "created_at": row[3].isoformat() if hasattr(row[3], "isoformat") else row[3],
    }


def _validate_workspace_config(config_payload: dict[str, Any], workspace_id: str) -> dict[str, Any]:
    # Validates user-supplied receptionist configuration and pins business_id to workspace_id.
    payload = dict(config_payload)
    payload["business_id"] = workspace_id
    try:
        validated = BusinessConfig.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(exc.errors()) from exc
    return validated.model_dump()


def _workspace_row_to_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    # Serializes a DB workspace tuple into a clean JSON dictionary.
    return {
        "id": row[0],
        "owner_id": row[1],
        "business_name": row[2],
        "business_type": row[3],
        "config": row[4],
        "voice_settings": row[5] or {},
        "created_at": row[6].isoformat() if hasattr(row[6], "isoformat") else row[6],
        "updated_at": row[7].isoformat() if hasattr(row[7], "isoformat") else row[7],
    }


def create_workspace(
    owner_id: str,
    config_payload: dict[str, Any],
    voice_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Creates a new custom voice receptionist workspace owned by owner_id.
    raw_name = str((config_payload.get("business") or {}).get("name") or "business")
    workspace_id = _slugify(raw_name)
    validated_cfg = _validate_workspace_config(config_payload, workspace_id)
    biz_name = validated_cfg["business"]["name"]
    biz_type = validated_cfg["business"]["type"]
    voice_cfg = voice_settings or {"pipeline": "gemini_live", "voice": "Aoede"}

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO workspaces (id, owner_id, business_name, business_type, config_json, voice_settings)
                VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb)
                RETURNING id, owner_id, business_name, business_type, config_json, voice_settings, created_at, updated_at;
                """,
                (workspace_id, owner_id, biz_name, biz_type, json.dumps(validated_cfg), json.dumps(voice_cfg)),
            )
            row = cur.fetchone()
        conn.commit()
    return _workspace_row_to_dict(row)


def list_workspaces_for_owner(owner_id: str) -> list[dict[str, Any]]:
    # Lists all custom receptionists belonging to the signed-in user.
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, owner_id, business_name, business_type, config_json, voice_settings, created_at, updated_at
                FROM workspaces
                WHERE owner_id = %s
                ORDER BY created_at DESC;
                """,
                (owner_id,),
            )
            rows = cur.fetchall()
    return [_workspace_row_to_dict(r) for r in rows]


def get_workspace_by_id(workspace_id: str) -> dict[str, Any] | None:
    # Looks up a workspace by its slug ID (used for live demo calls and owner dashboard).
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, owner_id, business_name, business_type, config_json, voice_settings, created_at, updated_at
                    FROM workspaces
                    WHERE id = %s;
                    """,
                    (workspace_id,),
                )
                row = cur.fetchone()
    except Exception:
        return None
    if not row:
        return None
    return _workspace_row_to_dict(row)


def update_workspace(
    workspace_id: str,
    owner_id: str,
    config_payload: dict[str, Any],
    voice_settings: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    # Updates an owned workspace's config and voice settings atomically.
    validated_cfg = _validate_workspace_config(config_payload, workspace_id)
    biz_name = validated_cfg["business"]["name"]
    biz_type = validated_cfg["business"]["type"]
    voice_cfg = voice_settings if voice_settings is not None else {"pipeline": "gemini_live", "voice": "Aoede"}

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE workspaces
                SET business_name = %s,
                    business_type = %s,
                    config_json = %s::jsonb,
                    voice_settings = %s::jsonb,
                    updated_at = now()
                WHERE id = %s AND owner_id = %s
                RETURNING id, owner_id, business_name, business_type, config_json, voice_settings, created_at, updated_at;
                """,
                (biz_name, biz_type, json.dumps(validated_cfg), json.dumps(voice_cfg), workspace_id, owner_id),
            )
            row = cur.fetchone()
        conn.commit()
    return _workspace_row_to_dict(row) if row else None


def delete_workspace(workspace_id: str, owner_id: str) -> bool:
    # Deletes a workspace owned by owner_id.
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM workspaces WHERE id = %s AND owner_id = %s;", (workspace_id, owner_id))
            deleted = cur.rowcount > 0
        conn.commit()
    return deleted


def load_workspace_business_config(workspace_id: str) -> BusinessConfig | None:
    # Loads a workspace's stored JSON config as a typed BusinessConfig for live calls.
    ws = get_workspace_by_id(workspace_id)
    if not ws:
        return None
    return BusinessConfig.model_validate(ws["config"])


def load_workspace_voice_settings(workspace_id: str) -> dict[str, Any]:
    # Returns a workspace's saved pipeline/voice settings (empty dict when unavailable).
    ws = get_workspace_by_id(workspace_id)
    if not ws:
        return {}
    return dict(ws.get("voice_settings") or {})


def list_appointments_for_business(business_id: str, limit: int = 100) -> list[dict[str, Any]]:
    # Lists appointments scoped strictly to one business_id / workspace_id.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, business_id, service, start_ts, end_ts,
                           customer_name, customer_phone, status, created_at
                    FROM appointments
                    WHERE business_id = %s
                    ORDER BY start_ts DESC
                    LIMIT %s;
                    """,
                    (business_id, limit),
                )
                rows = cur.fetchall()
        return [
            {
                "id": r[0],
                "business_id": r[1],
                "service": r[2],
                "start_ts": r[3].isoformat() if hasattr(r[3], "isoformat") else r[3],
                "end_ts": r[4].isoformat() if hasattr(r[4], "isoformat") else r[4],
                "customer_name": r[5],
                "customer_phone": r[6],
                "status": r[7],
                "created_at": r[8].isoformat() if hasattr(r[8], "isoformat") else r[8],
            }
            for r in rows
        ]
    except Exception:
        return []


def cancel_appointment_for_business(appointment_id: int, business_id: str) -> bool:
    # Cancels a booked appointment only if it belongs to the specified business_id.
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE appointments
                SET status = 'cancelled'
                WHERE id = %s AND business_id = %s AND status = 'booked';
                """,
                (appointment_id, business_id),
            )
            updated = cur.rowcount > 0
        conn.commit()
    return updated


def list_calls_for_business(business_id: str, limit: int = 50) -> list[dict[str, Any]]:
    # Lists persisted call history scoped strictly to one business_id.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT call_id, business_id, transport, started_at, ended_at,
                           duration_s, language, turn_count, barge_in_count,
                           avg_response_ms, status, tools_used, transcript, handoff_summary
                    FROM call_history
                    WHERE business_id = %s
                    ORDER BY started_at DESC
                    LIMIT %s;
                    """,
                    (business_id, limit),
                )
                rows = cur.fetchall()
        return [
            {
                "call_id": r[0],
                "business_id": r[1],
                "transport": r[2],
                "started_at": r[3].isoformat() if hasattr(r[3], "isoformat") else r[3],
                "ended_at": r[4].isoformat() if hasattr(r[4], "isoformat") else r[4],
                "duration_s": r[5],
                "language": r[6],
                "turn_count": r[7],
                "barge_in_count": r[8],
                "avg_response_ms": r[9],
                "status": r[10],
                "tools_used": r[11] or [],
                "transcript": r[12] or [],
                "handoff_summary": r[13],
            }
            for r in rows
        ]
    except Exception:
        return []
