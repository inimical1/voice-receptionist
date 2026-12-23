"""Tests for persistent local session secrets."""
from __future__ import annotations

from pathlib import Path

from receptionist import secrets_store


def test_secret_persists_across_calls(tmp_path: Path, monkeypatch) -> None:
    # A generated secret is written to disk and reused on subsequent reads.
    secret_file = tmp_path / ".session_secret"
    monkeypatch.setattr(secrets_store, "SECRET_FILE", secret_file)
    monkeypatch.delenv("TEST_SESSION_SECRET", raising=False)

    first = secrets_store.get_or_create_secret("user_session", ("TEST_SESSION_SECRET",))
    second = secrets_store.get_or_create_secret("user_session", ("TEST_SESSION_SECRET",))
    assert first == second
    assert len(first) >= 32
    assert "user_session=" in secret_file.read_text(encoding="utf-8")


def test_env_secret_takes_precedence(tmp_path: Path, monkeypatch) -> None:
    # Explicit environment secrets win over the local persisted store.
    monkeypatch.setattr(secrets_store, "SECRET_FILE", tmp_path / ".session_secret")
    monkeypatch.setenv("TEST_SESSION_SECRET", "env-provided-secret")
    assert secrets_store.get_or_create_secret("user_session", ("TEST_SESSION_SECRET",)) == "env-provided-secret"
    assert not (tmp_path / ".session_secret").exists()
