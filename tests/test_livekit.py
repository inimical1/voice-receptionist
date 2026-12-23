"""Unit tests for LiveKit WebRTC tokens, endpoints, and transport adapters."""
import asyncio

import jwt
import pytest
from starlette.testclient import TestClient

from receptionist.livekit_service import (
    LiveKitCallSession,
    LiveKitTransportAdapter,
    create_agent_token,
    create_caller_token,
)
from receptionist.server import app


def test_create_caller_token() -> None:
    # Verifies caller token is a valid signed JWT containing room_join grants.
    token = create_caller_token(
        room_name="test-room",
        caller_identity="caller-456",
        caller_name="Alice",
        api_key="testkey",
        api_secret="testsecret",
    )
    assert isinstance(token, str)
    assert len(token) > 20

    # Decode without verifying signature to check payload claims
    decoded = jwt.decode(token, options={"verify_signature": False})
    assert decoded["sub"] == "caller-456"
    assert decoded["name"] == "Alice"
    assert decoded["video"]["room"] == "test-room"
    assert decoded["video"]["roomJoin"] is True


def test_create_agent_token() -> None:
    # Verifies receptionist agent token carries correct agent identity and room privileges.
    token = create_agent_token(
        room_name="test-room",
        agent_identity="agent-samantha",
        agent_name="Samantha (Receptionist)",
        api_key="testkey",
        api_secret="testsecret",
    )
    decoded = jwt.decode(token, options={"verify_signature": False})
    assert decoded["sub"] == "agent-samantha"
    assert decoded["name"] == "Samantha (Receptionist)"
    assert decoded["video"]["room"] == "test-room"
    assert decoded["video"]["roomJoin"] is True


def test_get_livekit_token_endpoint() -> None:
    # Tests that GET /api/livekit/token returns a unique per-call room and ignores client-supplied room names.
    client = TestClient(app)
    res = client.get("/api/livekit/token?name=Bob&room=test-salon")
    assert res.status_code == 200
    data = res.json()
    assert "token" in data
    assert "url" in data
    assert data["room"].startswith("salon-room-")
    assert data["room"] != "test-salon"
    assert data["identity"].startswith("caller-")

    decoded = jwt.decode(data["token"], options={"verify_signature": False})
    assert decoded["name"] == "Bob"
    assert decoded["video"]["room"] == data["room"]

    # Two callers never share a room.
    res2 = client.get("/api/livekit/token?name=Alice")
    assert res2.json()["room"] != data["room"]


def test_get_livekit_client_asset_served() -> None:
    # Tests that GET /livekit-client.min.js serves the LiveKit client JavaScript bundle.
    client = TestClient(app)
    res = client.get("/livekit-client.min.js")
    assert res.status_code == 200
    assert "javascript" in res.headers["content-type"]
    assert len(res.content) > 100_000


@pytest.mark.anyio
async def test_livekit_transport_adapter_methods() -> None:
    # Tests that LiveKitTransportAdapter routes messages and handles barge-in interrupts.
    session = LiveKitCallSession(room_name="mock-room")
    adapter = LiveKitTransportAdapter(session)

    broadcasted: list[dict] = []
    chunks_sent: list[bytes] = []

    async def mock_broadcast(data: dict) -> None:
        broadcasted.append(data)

    async def mock_send_chunk(chunk: bytes) -> None:
        chunks_sent.append(chunk)

    session._broadcast_event = mock_broadcast  # type: ignore[assignment]
    session._send_audio_chunk = mock_send_chunk  # type: ignore[assignment]

    # Test send_json
    await adapter.send_json({"type": "state", "state": "thinking"})
    assert len(broadcasted) == 1
    assert broadcasted[0]["state"] == "thinking"

    # Test send_bytes
    dummy_audio = b"\x00\x01" * 160
    await adapter.send_bytes(dummy_audio)
    assert len(chunks_sent) == 1
    assert chunks_sent[0] == dummy_audio

    # Test interrupt clears queue if audio_source exists
    class MockAudioSource:
        def __init__(self):
            self.cleared = False

        def clear_queue(self):
            self.cleared = True

    mock_source = MockAudioSource()
    session.audio_source = mock_source  # type: ignore[assignment]
    await adapter.send_json({"type": "interrupt"})
    assert mock_source.cleared is True
    assert broadcasted[-1]["type"] == "interrupt"


@pytest.mark.anyio
async def test_livekit_session_start_uses_dual_pc_and_dtx(monkeypatch: pytest.MonkeyPatch) -> None:
    # Verifies that LiveKitCallSession connects with single_peer_connection=False
    # and publishes audio track with dtx=True to prevent Opus BUNDLE collision.
    import livekit.rtc as lk_rtc

    connect_calls = []
    publish_calls = []

    class MockLocalParticipant:
        async def publish_track(self, track, options=None):
            publish_calls.append({"track": track, "options": options})

    class MockRoom:
        def __init__(self):
            self.local_participant = MockLocalParticipant()
            self._callbacks = {}

        def on(self, event_name):
            def decorator(func):
                self._callbacks[event_name] = func
                return func
            return decorator

        async def connect(self, url, token, options=None):
            connect_calls.append({"url": url, "token": token, "options": options})

    monkeypatch.setattr(lk_rtc, "Room", MockRoom)

    session = LiveKitCallSession(room_name="test-options-room")
    await session.start()

    assert len(connect_calls) == 1
    room_opts = connect_calls[0]["options"]
    assert room_opts is not None
    assert room_opts.single_peer_connection is False
    assert room_opts.auto_subscribe is True

    assert len(publish_calls) == 1
    pub_opts = publish_calls[0]["options"]
    assert pub_opts is not None
    assert pub_opts.dtx is True
    assert pub_opts.source == lk_rtc.TrackSource.SOURCE_MICROPHONE

    await session.stop()


@pytest.mark.anyio
async def test_livekit_multiturn_flow() -> None:
    # Verifies that orchestrator handles multiple conversational turns with tools.
    from pathlib import Path

    from receptionist.config import load_business_config
    from receptionist.llm import MockLLMClient
    from receptionist.orchestrator import CallOrchestrator
    from receptionist.stt import MockSTT
    from receptionist.tts import MockTTS

    cfg_path = Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml"
    cfg = load_business_config(cfg_path)

    sent = []

    class MockTransport:
        async def send_json(self, data):
            sent.append(data)

        async def send_bytes(self, b):
            pass

    orch = CallOrchestrator(MockTransport(), cfg, stt=MockSTT(), tts=MockTTS(), client=MockLLMClient())

    # Turn 1: Availability
    await orch._process_turn(b"\x00" * 320, None, 200.0)
    await asyncio.sleep(0.02)
    transcripts = [m["text"] for m in sent if m.get("type") == "transcript" and m.get("role") == "agent"]
    assert len(transcripts) >= 1
    assert "haircut" in transcripts[-1].lower()

    # Turn 2: Booking
    await orch._process_turn(b"\x00" * 320, None, 200.0)
    await asyncio.sleep(0.02)
    transcripts = [m["text"] for m in sent if m.get("type") == "transcript" and m.get("role") == "agent"]
    assert len(transcripts) >= 2
    assert "booked" in transcripts[-1].lower() or "slot" in transcripts[-1].lower()


