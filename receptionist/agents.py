"""Named voice agents: persona presets persisted in Postgres and selectable as the active agent."""
from __future__ import annotations

import secrets
from typing import Any

from receptionist.db import get_connection

DEFAULT_AGENTS: list[dict[str, Any]] = [
    {
        "name": "Universal Receptionist",
        "description": "Default warm, concise front-desk receptionist for any business type.",
        "tone": "",
        "extra_instructions": "",
        "voice": "",
        "pipeline": "",
    },
    {
        "name": "Billing & Appointments Desk",
        "description": "Focuses on booking changes, cancellations, and billing questions.",
        "tone": "Calm, precise, and reassuring.",
        "extra_instructions": (
            "Prioritise resolving appointment changes and billing questions. "
            "Confirm appointment IDs before cancelling."
        ),
        "voice": "",
        "pipeline": "",
    },
    {
        "name": "After-Hours Message Taker",
        "description": "Takes concise messages when the team is closed.",
        "tone": "Friendly, brief, and efficient.",
        "extra_instructions": (
            "If the caller asks for a person, take a message with take_message instead of transferring."
        ),
        "voice": "",
        "pipeline": "",
    },
]


def _row_to_agent(row: tuple[Any, ...]) -> dict[str, Any]:
    # Shapes an agents row into a JSON-safe dict.
    return {
        "id": row[0],
        "name": row[1],
        "description": row[2],
        "tone": row[3],
        "extra_instructions": row[4],
        "voice": row[5],
        "pipeline": row[6],
        "created_at": row[7].isoformat() if hasattr(row[7], "isoformat") else row[7],
    }


def ensure_default_agents() -> None:
    # Seeds the three built-in agent presets once when the table is empty.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM agents;")
                if int(cur.fetchone()[0]) > 0:
                    return
                for preset in DEFAULT_AGENTS:
                    cur.execute(
                        """
                        INSERT INTO agents (id, name, description, tone, extra_instructions, voice, pipeline)
                        VALUES (%s, %s, %s, %s, %s, %s, %s);
                        """,
                        (
                            f"agt_{secrets.token_hex(6)}",
                            preset["name"],
                            preset["description"],
                            preset["tone"],
                            preset["extra_instructions"],
                            preset["voice"],
                            preset["pipeline"],
                        ),
                    )
            conn.commit()
    except Exception:
        pass


def list_agents() -> list[dict[str, Any]]:
    # Lists every configured voice agent, oldest first.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, name, description, tone, extra_instructions, voice, pipeline, created_at
                    FROM agents ORDER BY created_at ASC;
                    """
                )
                rows = cur.fetchall()
        return [_row_to_agent(r) for r in rows]
    except Exception:
        return []


def get_agent(agent_id: str) -> dict[str, Any] | None:
    # Loads one agent by id or by case-insensitive name.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, name, description, tone, extra_instructions, voice, pipeline, created_at
                    FROM agents WHERE id = %s OR lower(name) = lower(%s);
                    """,
                    (agent_id, agent_id.replace("_", " ")),
                )
                row = cur.fetchone()
        return _row_to_agent(row) if row else None
    except Exception:
        return None


def create_agent(
    name: str,
    description: str = "",
    tone: str = "",
    extra_instructions: str = "",
    voice: str = "",
    pipeline: str = "",
) -> dict[str, Any]:
    # Creates a named voice agent preset.
    clean_name = name.strip()
    if len(clean_name) < 2:
        raise ValueError("Agent name must be at least 2 characters.")
    agent_id = f"agt_{secrets.token_hex(6)}"
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO agents (id, name, description, tone, extra_instructions, voice, pipeline)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id, name, description, tone, extra_instructions, voice, pipeline, created_at;
                """,
                (agent_id, clean_name, description.strip(), tone.strip(), extra_instructions.strip(), voice.strip(), pipeline.strip()),
            )
            row = cur.fetchone()
        conn.commit()
    return _row_to_agent(row)


def update_agent(agent_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
    # Updates a subset of mutable fields on an existing agent.
    current = get_agent(agent_id)
    if not current:
        return None
    fields = ["name", "description", "tone", "extra_instructions", "voice", "pipeline"]
    values = {f: str(updates.get(f, current.get(f) or "")).strip() for f in fields}
    if len(values["name"]) < 2:
        raise ValueError("Agent name must be at least 2 characters.")
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE agents SET name = %s, description = %s, tone = %s,
                       extra_instructions = %s, voice = %s, pipeline = %s
                WHERE id = %s;
                """,
                (
                    values["name"],
                    values["description"],
                    values["tone"],
                    values["extra_instructions"],
                    values["voice"],
                    values["pipeline"],
                    agent_id,
                ),
            )
        conn.commit()
    return get_agent(agent_id)


def delete_agent(agent_id: str) -> bool:
    # Deletes an agent preset by id.
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM agents WHERE id = %s;", (agent_id,))
            deleted = cur.rowcount > 0
        conn.commit()
    return deleted
