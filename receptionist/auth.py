"""Account authentication helpers using Python stdlib scrypt and HMAC cookies."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time

from receptionist.secrets_store import get_or_create_secret

USER_SESSION_COOKIE = "user_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600
_SECRET = get_or_create_secret("user_session", ("USER_SESSION_SECRET", "ADMIN_SESSION_SECRET"))


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    # Hashes a password with scrypt and a random 16-byte salt.
    raw_salt = base64.b64decode(salt) if salt else secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=raw_salt, n=2**14, r=8, p=1, dklen=32)
    return base64.b64encode(digest).decode("ascii"), base64.b64encode(raw_salt).decode("ascii")


def verify_password(password: str, stored_hash: str, stored_salt: str) -> bool:
    # Verifies a candidate password against a stored scrypt hash in constant time.
    try:
        candidate_hash, _ = hash_password(password, salt=stored_salt)
        return hmac.compare_digest(candidate_hash, stored_hash)
    except Exception:
        return False


def create_user_token(user_id: str, email: str, full_name: str) -> str:
    # Creates an HMAC-signed session token carrying user_id, email, full_name, and expiry.
    exp = int(time.time()) + SESSION_TTL_SECONDS
    payload = base64.urlsafe_b64encode(f"{user_id}|{exp}".encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_user_token(token: str | None) -> str | None:
    # Returns the authenticated user_id if token is valid and unexpired, else None.
    if not token or "." not in token:
        return None
    payload, sig = token.split(".", 1)
    expected = hmac.new(_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    padded = payload + "=" * (-len(payload) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded).decode("utf-8")
        user_id, exp_str = decoded.rsplit("|", 1)
        if int(exp_str) < int(time.time()):
            return None
        return user_id
    except Exception:
        return None
