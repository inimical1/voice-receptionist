"""Tests for public business API and server WebSocket timing and event messages."""
import json

import pytest
from fastapi.testclient import TestClient

from receptionist.llm import LLMResponse, ToolCall
from receptionist.server import app
from receptionist.stt import MockSTT
from receptionist.tts import MockTTS
from tests.test_agent import FakeLLMClient
from tests.test_vad import generate_pcm_silence, generate_pcm_tone


@pytest.fixture
def client():
    # Provides test client instance for FastAPI server routes.
    return TestClient(app)


def test_get_business_info_public_only(client):
    # Verifies that GET /api/business returns only public fields without secrets or credentials.
    resp = client.get("/api/business")
    assert resp.status_code == 200
    data = resp.json()

    assert "name" in data and isinstance(data["name"], str)
    assert "hours" in data and isinstance(data["hours"], dict)
    assert "services" in data and isinstance(data["services"], list)
    assert len(data["services"]) > 0

    first_svc = data["services"][0]
    assert "name" in first_svc
    assert "duration_minutes" in first_svc
    assert "price" in first_svc

    # Ensure no environment variables, secrets or database credentials leak
    raw_text = resp.text.lower()
    for sensitive in ["secret", "password", "token", "postgres", "api_key", "database_url"]:
        assert sensitive not in raw_text


def test_static_frontend_assets_served(client):
    # Verifies that index HTML, CSS, app JS, and worklet processor are served with valid status and headers.
    r_index = client.get("/")
    assert r_index.status_code == 200
    assert "Voice AI Receptionist" in r_index.text
    # Verify latency telemetry panel elements exist in the DOM
    assert "id=\"latency-panel\"" in r_index.text
    assert "id=\"val-response-ms\"" in r_index.text
    assert "id=\"stacked-bar\"" in r_index.text
    assert "id=\"btn-copy-timings\"" in r_index.text

    r_css = client.get("/style.css")
    assert r_css.status_code == 200
    assert "prefers-color-scheme" in r_css.text
    assert ".latency-panel" in r_css.text
    assert ".stacked-bar" in r_css.text

    r_js = client.get("/app.js")
    assert r_js.status_code == 200
    assert "loadBusinessInfo" in r_js.text
    assert "handleTimingEvent" in r_js.text
    assert "calculatePercentile" in r_js.text
    assert "copyTimingsAsCSV" in r_js.text

    r_worklet = client.get("/worklet.js")
    assert r_worklet.status_code == 200
    assert "audio-recorder-processor" in r_worklet.text

    r_system_css = client.get("/assets/system.css")
    assert r_system_css.status_code == 200

    # Transcript must stay in the accessibility tree (no role="img" wrapper hiding aria-live).
    assert 'id="transcript-stream"' in r_index.text
    assert 'role="img" aria-label="Live conversation stream"' not in r_index.text


def test_websocket_event_messages_and_timing(client, monkeypatch):
    # Tests state, transcript, tool, and timing JSON events emitted over WebSocket.
    mock_stt = MockSTT("Can I book a Haircut tomorrow?", language="en-IN")
    mock_tts = MockTTS(duration_per_word_ms=20)
    fake_llm = FakeLLMClient([
        LLMResponse(
            content="",
            tool_calls=[
                ToolCall(
                    id="call_check_1",
                    name="check_availability",
                    arguments='{"service": "Haircut", "date": "2026-11-25"}',
                )
            ],
        ),
        LLMResponse(
            content="Yes, we have slots at 10:00 AM.",
            tool_calls=[],
        ),
    ])

    monkeypatch.setattr("receptionist.orchestrator.get_stt_provider", lambda: mock_stt)
    monkeypatch.setattr("receptionist.orchestrator.get_tts_provider", lambda: mock_tts)
    monkeypatch.setattr("receptionist.orchestrator.LLMClient", lambda: fake_llm)

    with client.websocket_connect("/ws/call") as ws:
        tone = generate_pcm_tone(amplitude=12000)
        silence = generate_pcm_silence()

        # 1. Send speech frames to trigger onset
        for _ in range(3):
            ws.send_bytes(tone)
        s_start = ws.receive_json()
        assert s_start.get("type") == "state"
        assert s_start.get("state") == "user_speaking"

        # 2. Send silence frames to trigger hangover endpointing
        for _ in range(30):
            ws.send_bytes(silence)

        # 3. Collect downstream server messages
        messages = []
        binary_audio = []
        for _ in range(25):
            raw = ws.receive()
            if raw.get("type") == "websocket.send":
                if "text" in raw and raw["text"]:
                    msg_obj = json.loads(raw["text"])
                    messages.append(msg_obj)
                    if msg_obj.get("type") == "state" and msg_obj.get("state") == "listening":
                        break
                elif "bytes" in raw and raw["bytes"]:
                    binary_audio.append(raw["bytes"])

        # Verify state events
        assert "thinking" in [m.get("state") for m in messages if m.get("type") == "state"]
        assert "agent_speaking" in [m.get("state") for m in messages if m.get("type") == "state"]

        # Verify transcript events for both user and agent
        user_transcripts = [m for m in messages if m.get("type") == "transcript" and m.get("role") == "user"]
        assert len(user_transcripts) > 0
        assert user_transcripts[0]["language"] == "en-IN"
        assert "Haircut" in user_transcripts[0]["text"]

        agent_transcripts = [m for m in messages if m.get("type") == "transcript" and m.get("role") == "agent"]
        assert len(agent_transcripts) > 0
        assert "Yes, we have slots" in agent_transcripts[0]["text"]

        # Verify tool call message with ok and summary
        tool_events = [m for m in messages if m.get("type") == "tool"]
        assert len(tool_events) > 0
        tool_evt = tool_events[0]
        assert tool_evt["name"] == "check_availability"
        assert isinstance(tool_evt["ok"], bool)
        assert isinstance(tool_evt["summary"], str)
        assert "Haircut" in tool_evt["summary"]
        assert "phone" not in tool_evt["summary"]

        # Verify timing message
        timing_events = [m for m in messages if m.get("type") == "timing"]
        assert len(timing_events) > 0
        timing = timing_events[0]
        for field in ["hangover_ms", "stt_ms", "llm_ms", "tts_first_chunk_ms", "response_ms"]:
            assert field in timing
            assert isinstance(timing[field], (int, float))
            assert timing[field] >= 0.0

        # response_ms must include hangover_ms
        assert timing["response_ms"] >= timing["hangover_ms"]
