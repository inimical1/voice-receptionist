"""Voicemail / message-taking store for the receptionist take_message tool."""
from __future__ import annotations

from typing import Any

from receptionist.db import get_connection


def save_voicemail(
    business_id: str,
    caller_name: str,
    caller_phone: str,
    message: str,
    call_id: str | None = None,
) -> dict[str, Any] | None:
    # Persists a caller message for the team and returns the stored row.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO voicemails (business_id, call_id, caller_name, caller_phone, message)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING id, business_id, call_id, caller_name, caller_phone, message, created_at;
                    """,
                    (business_id, call_id, caller_name, caller_phone, message),
                )
                row = cur.fetchone()
            conn.commit()
        return {
            "id": row[0],
            "business_id": row[1],
            "call_id": row[2],
            "caller_name": row[3],
            "caller_phone": row[4],
            "message": row[5],
            "created_at": row[6].isoformat() if hasattr(row[6], "isoformat") else row[6],
        }
    except Exception:
        return None


def list_voicemails(business_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    # Lists voicemail messages, optionally scoped to one business, newest first.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                if business_id:
                    cur.execute(
                        """
                        SELECT id, business_id, call_id, caller_name, caller_phone, message, created_at
                        FROM voicemails WHERE business_id = %s
                        ORDER BY created_at DESC LIMIT %s;
                        """,
                        (business_id, limit),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id, business_id, call_id, caller_name, caller_phone, message, created_at
                        FROM voicemails
                        ORDER BY created_at DESC LIMIT %s;
                        """,
                        (limit,),
                    )
                rows = cur.fetchall()
        return [
            {
                "id": r[0],
                "business_id": r[1],
                "call_id": r[2],
                "caller_name": r[3],
                "caller_phone": r[4],
                "message": r[5],
                "created_at": r[6].isoformat() if hasattr(r[6], "isoformat") else r[6],
            }
            for r in rows
        ]
    except Exception:
        return []
