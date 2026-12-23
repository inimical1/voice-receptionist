"""Tests for the voice platform: AudioSocket bridge, Admin UI API, backups, and telemetry."""
from __future__ import annotations

import asyncio
import struct
import uuid
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from receptionist import settings_store
from receptionist.audiosocket_server import (
    FRAME_AUDIO,
    FRAME_HANGUP,
    FRAME_UUID,
    AudioSocketServer,
    encode_frame,
    read_frame,
    resample_8k_to_16k,
    resample_16k_to_8k,
)
from receptionist.config import load_business_config
from receptionist.server import app
from receptionist.telemetry import TelemetryHub


def test_audiosocket_framing_and_resampling() -> None:
    # Verifies big-endian AudioSocket TLV framing and 8kHz <-> 16kHz PCM resampling.
    raw_uuid = uuid.uuid4().bytes
    packet = encode_frame(FRAME_UUID, raw_uuid)
    assert packet[0] == FRAME_UUID
    assert struct.unpack(">H", packet[1:3])[0] == 16
    assert packet[3:] == raw_uuid

    t = np.arange(160) / 8000.0
    pcm_8k = (np.sin(2 * np.pi * 440.0 * t) * 10000.0).astype(np.int16).tobytes()
    assert len(pcm_8k) == 320

    pcm_16k = resample_8k_to_16k(pcm_8k)
    assert len(pcm_16k) == 640

    roundtrip_8k = resample_16k_to_8k(pcm_16k)
    assert len(roundtrip_8k) == 320


@pytest.mark.anyio
async def test_audiosocket_tcp_session_loopback() -> None:
    # Connects a simulated Asterisk channel over TCP, sends UUID + audio + hangup.
    cfg_path = Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml"
    cfg = load_business_config(cfg_path)
    server = AudioSocketServer(cfg, host="127.0.0.1", port=0)
    await server.start()
    assert server.is_running
    port = server._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(encode_frame(FRAME_UUID, uuid.uuid4().bytes))
        writer.write(encode_frame(FRAME_AUDIO, b"\x00" * 320))
        writer.write(encode_frame(FRAME_HANGUP))
        await writer.drain()
        writer.close()
        await writer.wait_closed()
        await asyncio.sleep(0.05)
    finally:
        await server.stop()


def test_read_frame_roundtrip() -> None:
    # Confirms async read_frame decodes complete TLV frames and returns None on EOF.
    async def run() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(encode_frame(FRAME_AUDIO, b"\x01\x02\x03\x04"))
        reader.feed_eof()
        assert await read_frame(reader) == (FRAME_AUDIO, b"\x01\x02\x03\x04")
        assert await read_frame(reader) is None

    asyncio.run(run())


def test_settings_store_backup_and_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Verifies settings save creates a timestamped backup and restores cleanly.
    settings_file = tmp_path / "settings.yaml"
    backup_dir = tmp_path / "backups"
    monkeypatch.setattr(settings_store, "SETTINGS_PATH", settings_file)
    monkeypatch.setattr(settings_store, "BACKUP_DIR", backup_dir)

    settings_store.save_settings({"llm_model": "sarvam-105b", "tts_speaker": "priya"}, path=settings_file)
    saved, backup = settings_store.save_settings({"llm_model": "sarvam-30b"}, path=settings_file)
    assert saved["llm_model"] == "sarvam-30b"
    assert backup is not None
    assert len(settings_store.list_backups()) == 1

    restored = settings_store.restore_backup(backup)
    assert restored == "settings.yaml"
    assert settings_store.load_settings(settings_file)["llm_model"] == "sarvam-105b"


def test_telemetry_hub_lifecycle() -> None:
    # Confirms call tracking records transcripts, tools, timing, and barge-ins.
    hub = TelemetryHub()
    cid = hub.start_call(transport="livekit")
    hub.record_transcript(cid, "user", "Hi Samantha", "en-IN")
    hub.record_tool(cid, "check_availability", True, "Checked slots")
    hub.record_timing(cid, 950.5)
    hub.record_barge_in(cid)
    assert len(hub.list_active_calls()) == 1

    ended = hub.end_call(cid)
    assert ended is not None
    assert ended["turn_count"] == 1
    assert ended["barge_in_count"] == 1
    assert ended["avg_response_ms"] == 950.5
    assert hub.get_call(cid) is not None


def test_admin_ui_and_api_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    # Validates Admin HTML/CSS/JS routes, core JSON APIs, and zero secret exposure.
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    client = TestClient(app)

    assert client.get("/admin").status_code == 200
    assert client.get("/admin.css").status_code == 200
    assert client.get("/admin.js").status_code == 200

    status_resp = client.get("/api/admin/status")
    assert status_resp.status_code == 200
    raw = status_resp.text.lower()
    for secret_word in ("sk_", "password", "database_url", "api_secret"):
        assert secret_word not in raw

    assert client.get("/api/admin/pipelines").status_code == 200
    assert len(client.get("/api/admin/tools").json()["tools"]) >= 3
    assert client.get("/api/admin/logs").status_code == 200
    assert client.get("/api/admin/calls").status_code == 200
    assert client.get("/api/admin/backups").status_code == 200


def test_admin_password_protection(monkeypatch: pytest.MonkeyPatch) -> None:
    # Ensures ADMIN_PASSWORD locks /api/admin/* until a valid session cookie is issued.
    monkeypatch.setenv("ADMIN_PASSWORD", "test-pass-123")
    client = TestClient(app)

    assert client.get("/api/admin/status").status_code == 401
    assert client.post("/api/admin/auth/login", json={"password": "wrong"}).status_code == 401

    login = client.post("/api/admin/auth/login", json={"password": "test-pass-123"})
    assert login.status_code == 200
    assert client.get("/api/admin/status").status_code == 200


def test_universal_business_contexts_all_valid() -> None:
    # Verifies every shipped business context YAML loads cleanly via Pydantic.
    contexts = settings_store.list_business_contexts()
    ids = {c["id"] for c in contexts}
    for expected in ("salon", "clinic", "restaurant", "helpdesk"):
        assert expected in ids
        cfg = load_business_config(settings_store.BUSINESSES_DIR / f"{expected}.yaml")
        assert cfg.business.name
        assert len(cfg.services) >= 1

