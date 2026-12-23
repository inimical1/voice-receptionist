"""Persistent local session secrets so cookies survive server restarts."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SECRET_FILE = ROOT_DIR / ".session_secret"


def _read_store(path: Path) -> dict[str, str]:
    # Parses simple KEY=VALUE lines from the local secret store file.
    values: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, val = line.split("=", 1)
                key, val = key.strip(), val.strip()
                if key and val:
                    values[key] = val
    except OSError:
        pass
    return values


def _write_store(path: Path, values: dict[str, str]) -> None:
    # Writes the secret store with owner-only permissions.
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def get_or_create_secret(key: str, env_names: tuple[str, ...] = ()) -> str:
    # Returns an env-configured secret, else a stable random secret persisted in .session_secret.
    for env_name in env_names:
        value = os.environ.get(env_name, "").strip()
        if value:
            return value

    store = _read_store(SECRET_FILE)
    if store.get(key):
        return store[key]

    generated = secrets.token_urlsafe(32)
    store[key] = generated
    try:
        _write_store(SECRET_FILE, store)
    except OSError:
        # If the directory is read-only, fall back to the generated in-memory value.
        pass
    return generated
