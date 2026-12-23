"""Integration tests for the full-duplex voice pipeline and barge-in handling."""
import json

import pytest
from fastapi.testclient import TestClient

from receptionist.llm import LLMResponse
from receptionist.server import app
from receptionist.stt import MockSTT
from receptionist.tts import MockTTS
from tests.test_agent import FakeLLMClient
from tests.test_vad import generate_pcm_silence, generate_pcm_tone


@pytest.fixture
def client():
    # Provides a FastAPI TestClient instance connected to the application.
    return TestClient(app)


def test_full_pipeline_turn(client, monkeypatch):
    # Verifies end-to-end voice flow from audio input through VAD, STT, LLM, and TTS output.
    fake_stt = MockSTT("Do you take walk-ins?")
    fake_tts = MockTTS(duration_per_word_ms=20)
    fake_llm = FakeLLMClient([
        LLMResponse(
            content="Walk-ins are welcome subject to availability, though booking ahead is recommended.",
            tool_calls=[],
        )
    ])

    monkeypatch.setattr("receptionist.orchestrator.get_stt_provider", lambda: fake_stt)
    monkeypatch.setattr("receptionist.orchestrator.get_tts_provider", lambda: fake_tts)
    monkeypatch.setattr("receptionist.orchestrator.LLMClient", lambda: fake_llm)

    with client.websocket_connect("/ws/call") as ws:
        tone = generate_pcm_tone(amplitude=10000)
        silence = generate_pcm_silence()

        # Step 1: Send tone frames to trigger SPEECH_START (needs 3 consecutive frames)
        ws.send_bytes(tone)
        ws.send_bytes(tone)
        ws.send_bytes(tone)

        # Read state update: user_speaking
        msg1 = ws.receive_json()
        assert msg1.get("type") == "state"
        assert msg1.get("state") == "user_speaking"

        # Step 2: Send silence frames to trigger SPEECH_END (hangover threshold = 30 frames)
        for _ in range(30):
            ws.send_bytes(silence)

        events = []
        binary_chunks = []
        for _ in range(15):
            raw = ws.receive()
            if raw.get("type") == "websocket.send":
                if "text" in raw and raw["text"]:
                    events.append(json.loads(raw["text"]))
                elif "bytes" in raw and raw["bytes"]:
                    binary_chunks.append(raw["bytes"])

        event_types = [e.get("type") for e in events]
        assert "state" in event_types
        assert "transcript" in event_types

        transcripts = [e for e in events if e.get("type") == "transcript"]
        user_transcript = next((t for t in transcripts if t.get("role") == "user"), None)
        assert user_transcript is not None
        assert "walk-ins" in user_transcript["text"]

        assistant_transcript = next((t for t in transcripts if t.get("role") in ("agent", "assistant")), None)
        assert assistant_transcript is not None
        assert "Walk-ins are welcome" in assistant_transcript["text"]

        assert len(binary_chunks) > 0


def test_barge_in_interruption(client, monkeypatch):
    # Verifies that sending speech frames while the assistant is processing triggers an interrupt.
    slow_tts = MockTTS(duration_per_word_ms=500)
    fake_stt = MockSTT("Tell me about bridal packages.")
    fake_llm = FakeLLMClient([
        LLMResponse(
            content="Yes, we offer comprehensive bridal packages with hair styling and makeup.",
            tool_calls=[],
        )
    ])

    monkeypatch.setattr("receptionist.orchestrator.get_stt_provider", lambda: fake_stt)
    monkeypatch.setattr("receptionist.orchestrator.get_tts_provider", lambda: slow_tts)
    monkeypatch.setattr("receptionist.orchestrator.LLMClient", lambda: fake_llm)

    with client.websocket_connect("/ws/call") as ws:
        tone = generate_pcm_tone(amplitude=12000)
        silence = generate_pcm_silence()

        # Step 1: Trigger speech start
        for _ in range(3):
            ws.send_bytes(tone)
        msg1 = ws.receive_json()
        assert msg1.get("type") == "state"
        assert msg1.get("state") == "user_speaking"

        # Step 2: Trigger speech end to launch turn
        for _ in range(30):
            ws.send_bytes(silence)

        # Catch thinking state
        state_msg = ws.receive_json()
        assert state_msg.get("type") == "state"
        assert state_msg.get("state") == "thinking"

        # Step 3: Now simulate user interrupting with sustained loud tone frames
        # (long enough to cross sustained-speech barge-in gating even if state reached agent_speaking)
        for _ in range(16):
            ws.send_bytes(tone)

        # Server must send interrupt signal
        interrupt_received = False
        for _ in range(30):
            msg = ws.receive()
            if "text" in msg and msg["text"]:
                parsed = json.loads(msg["text"])
                if parsed.get("type") == "interrupt":
                    interrupt_received = True
                    break

        assert interrupt_received is True
