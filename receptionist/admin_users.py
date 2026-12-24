"""Named administrator accounts with roles (owner > admin > viewer)."""
from __future__ import annotations

import datetime
import secrets
from typing import Any

from psycopg.errors import UniqueViolation

from receptionist.auth import hash_password, verify_password
from receptionist.db import get_connection

VALID_ROLES = ("owner", "admin", "viewer")
ROLE_RANK = {"viewer": 1, "admin": 2, "owner": 3}


def role_at_least(role: str | None, minimum: str) -> bool:
    # True when the given role meets or exceeds the minimum required role.
    return ROLE_RANK.get(str(role or ""), 0) >= ROLE_RANK.get(minimum, 99)


def _row_to_user(row: tuple[Any, ...]) -> dict[str, Any]:
    # Shapes an admin_users row into a public dict (never includes password material).
    return {
        "id": row[0],
        "username": row[1],
        "full_name": row[2],
        "role": row[3],
        "created_at": row[4].isoformat() if hasattr(row[4], "isoformat") else row[4],
        "last_login_at": row[5].isoformat() if hasattr(row[5], "isoformat") else row[5],
    }


def count_admin_users() -> int:
    # Returns how many named administrator accounts exist.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM admin_users;")
                return int(cur.fetchone()[0])
    except Exception:
        return 0


def list_admin_users() -> list[dict[str, Any]]:
    # Lists every named administrator account oldest first.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, username, full_name, role, created_at, last_login_at
                    FROM admin_users ORDER BY created_at ASC;
                    """
                )
                rows = cur.fetchall()
        return [_row_to_user(r) for r in rows]
    except Exception:
        return []


def get_admin_user_by_id(user_id: str) -> dict[str, Any] | None:
    # Loads one administrator by id.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, username, full_name, role, created_at, last_login_at
                    FROM admin_users WHERE id = %s;
                    """,
                    (user_id,),
                )
                row = cur.fetchone()
        return _row_to_user(row) if row else None
    except Exception:
        return None


def get_admin_user_credentials(username: str) -> dict[str, Any] | None:
    # Loads an administrator's public fields plus stored hash/salt for login verification.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, username, full_name, role, created_at, last_login_at,
                           password_hash, password_salt
                    FROM admin_users WHERE lower(username) = lower(%s);
                    """,
                    (username.strip(),),
                )
                row = cur.fetchone()
        if not row:
            return None
        user = _row_to_user(row[:6])
        user["password_hash"] = row[6]
        user["password_salt"] = row[7]
        return user
    except Exception:
        return None


def create_admin_user(username: str, password: str, role: str = "admin", full_name: str = "") -> dict[str, Any]:
    # Creates a named administrator after validating username, password strength, and role.
    clean_username = username.strip().lower()
    clean_name = full_name.strip() or clean_username
    if len(clean_username) < 3 or any(ch.isspace() for ch in clean_username):
        raise ValueError("Username must be at least 3 characters with no spaces.")
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")
    if role not in VALID_ROLES:
        raise ValueError(f"Role must be one of: {', '.join(VALID_ROLES)}.")

    pw_hash, pw_salt = hash_password(password)
    user_id = f"adm_{secrets.token_hex(8)}"
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO admin_users (id, username, full_name, password_hash, password_salt, role)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING id, username, full_name, role, created_at, last_login_at;
                    """,
                    (user_id, clean_username, clean_name, pw_hash, pw_salt, role),
                )
                row = cur.fetchone()
            conn.commit()
    except UniqueViolation as exc:
        raise ValueError(f"An administrator named '{clean_username}' already exists.") from exc
    return _row_to_user(row)


def authenticate_admin_user(username: str, password: str) -> dict[str, Any] | None:
    # Verifies a named administrator's username + password and stamps last_login_at.
    stored = get_admin_user_credentials(username)
    if not stored:
        return None
    if not verify_password(password, stored["password_hash"], stored["password_salt"]):
        return None
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE admin_users SET last_login_at = now() WHERE id = %s;",
                    (stored["id"],),
                )
            conn.commit()
    except Exception:
        pass
    return {
        "id": stored["id"],
        "username": stored["username"],
        "full_name": stored["full_name"],
        "role": stored["role"],
    }


def update_admin_role(user_id: str, role: str) -> dict[str, Any] | None:
    # Changes a named administrator's role, keeping at least one owner in place.
    if role not in VALID_ROLES:
        raise ValueError(f"Role must be one of: {', '.join(VALID_ROLES)}.")
    current = get_admin_user_by_id(user_id)
    if not current:
        return None
    if current["role"] == "owner" and role != "owner" and count_owners() <= 1:
        raise ValueError("At least one owner administrator is required.")
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE admin_users SET role = %s WHERE id = %s;",
                (role, user_id),
            )
        conn.commit()
    return get_admin_user_by_id(user_id)


def count_owners() -> int:
    # Counts administrators with the owner role.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM admin_users WHERE role = 'owner';")
                return int(cur.fetchone()[0])
    except Exception:
        return 0


def delete_admin_user(user_id: str) -> bool:
    # Deletes a named administrator unless it is the last owner.
    current = get_admin_user_by_id(user_id)
    if not current:
        return False
    if current["role"] == "owner" and count_owners() <= 1:
        raise ValueError("At least one owner administrator is required.")
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM admin_users WHERE id = %s;", (user_id,))
            deleted = cur.rowcount > 0
        conn.commit()
    return deleted


def ensure_bootstrap_owner(password: str) -> dict[str, Any] | None:
    # Creates the default 'admin' owner account when none exists and a bootstrap password is configured.
    if not password.strip() or count_admin_users() > 0:
        return None
    try:
        return create_admin_user("admin", password, role="owner", full_name="Administrator")
    except ValueError:
        return None


def bootstrap_legacy_owner(password: str) -> dict[str, Any]:
    # Backfills the legacy env ADMIN_PASSWORD as the owner account after the first named-admin login,
    # so existing deployments can manage users without losing their old password login.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM admin_users;")
                existing = int(cur.fetchone()[0])
    except Exception:
        existing = 0
    if existing > 0:
        return {"id": "", "username": "admin", "full_name": "Administrator", "role": "owner"}
    try:
        return create_admin_user("admin", password, role="owner", full_name="Administrator")
    except ValueError:
        return {"id": "", "username": "admin", "full_name": "Administrator", "role": "owner"}
