"""Unit tests for Gemini Live realtime session, Deepgram adapters, and session factory."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from receptionist.config import load_business_config
from receptionist.deepgram_service import DeepgramSTT, DeepgramTTS
from receptionist.gemini_live import (
    GeminiLiveSession,
    convert_tools_to_gemini_declarations,
    resample_24k_to_16k,
)
from receptionist.orchestrator import CallOrchestrator
from receptionist.session_factory import create_call_session
from receptionist.tools import get_tool_definitions


class _DummyTransport:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self.audio: list[bytes] = []

    async def send_json(self, data: dict) -> None:
        self.events.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.audio.append(data)


def test_gemini_resample_24k_to_16k() -> None:
    # Verifies 24 kHz PCM16 output downsamples cleanly to 16 kHz length.
    pcm_24k = (np.sin(np.linspace(0, 20, 480)) * 10000).astype(np.int16).tobytes()
    pcm_16k = resample_24k_to_16k(pcm_24k)
    assert len(pcm_16k) == 640  # 320 samples * 2 bytes


def test_gemini_tool_declaration_conversion() -> None:
    # Ensures OpenAI tool schemas translate cleanly into Gemini functionDeclarations.
    decls = convert_tools_to_gemini_declarations(get_tool_definitions())
    names = {d["name"] for d in decls}
    assert {"check_availability", "book", "cancel"}.issubset(names)


def test_gemini_setup_payload_contains_audio_and_tools() -> None:
    # Checks initial BidiGenerateContent setup requests AUDIO + transcriptions + tools.
    cfg = load_business_config(Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml")
    session = GeminiLiveSession(_DummyTransport(), cfg)
    setup = session._build_setup_message()["setup"]
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert "inputAudioTranscription" in setup
    assert "outputAudioTranscription" in setup
    assert len(setup["tools"][0]["functionDeclarations"]) >= 3


def test_session_factory_switches_pipelines(monkeypatch: pytest.MonkeyPatch) -> None:
    # Verifies ACTIVE_PIPELINE routes cleanly to Gemini Live, Deepgram+Gemini, or Mock.
    cfg = load_business_config(Path(__file__).parent.parent / "config" / "businesses" / "clinic.yaml")
    transport = _DummyTransport()

    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "fake-dg")

    monkeypatch.setenv("ACTIVE_PIPELINE", "gemini_live")
    assert isinstance(create_call_session(transport, cfg), GeminiLiveSession)

    monkeypatch.setenv("ACTIVE_PIPELINE", "deepgram_gemini")
    dg_sess = create_call_session(transport, cfg)
    assert isinstance(dg_sess, CallOrchestrator)
    assert isinstance(dg_sess.stt, DeepgramSTT)
    assert isinstance(dg_sess.tts, DeepgramTTS)

    monkeypatch.setenv("ACTIVE_PIPELINE", "offline_mock")
    assert isinstance(create_call_session(transport, cfg), CallOrchestrator)


def test_session_factory_honors_workspace_voice_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    # Workspace pipeline/voice settings take effect when ACTIVE_PIPELINE env override is absent.
    cfg = load_business_config(Path(__file__).parent.parent / "config" / "businesses" / "clinic.yaml")
    transport = _DummyTransport()
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini")
    monkeypatch.delenv("ACTIVE_PIPELINE", raising=False)

    session = create_call_session(
        transport,
        cfg,
        voice_settings={"pipeline": "gemini_live", "voice": "Kore"},
    )
    assert isinstance(session, GeminiLiveSession)
    assert session.voice == "Kore"


def test_orchestrator_records_business_id_in_telemetry() -> None:
    # Calls on modular pipelines are attributed to the active business/workspace, not "default".
    from receptionist.telemetry import telemetry

    cfg = load_business_config(Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml")
    orch = CallOrchestrator(_DummyTransport(), cfg, business_id="ws-demo-123")
    try:
        active = {c["call_id"]: c for c in telemetry.list_active_calls()}
        assert active[orch.call_id]["business_id"] == "ws-demo-123"
    finally:
        telemetry.end_call(orch.call_id)
