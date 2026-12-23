"""Tests for streaming sentence splitting, SSE streaming LLM client, handoff tool, and rate limits."""
from __future__ import annotations

import asyncio
import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from receptionist.config import load_business_config
from receptionist.llm import LLMClient, LLMResponse, StreamingToolCallsDetected, ToolCall
from receptionist.orchestrator import CallOrchestrator
from receptionist.ratelimit import RateLimiter, limiter
from receptionist.server import app
from receptionist.streaming import iter_sentences, pop_sentences
from receptionist.stt import MockSTT
from receptionist.telemetry import telemetry
from receptionist.tools import execute_tool_call, get_tool_definitions
from receptionist.tts import MockTTS


@pytest.fixture
def salon_config():
    # Loads salon business configuration for streaming/handoff tests.
    path = Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml"
    return load_business_config(path)


class _DummyTransport:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self.audio: list[bytes] = []

    async def send_json(self, data: dict) -> None:
        self.events.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.audio.append(data)


class StreamingFakeLLM:
    def __init__(self, tokens: list[str], tool_call_rounds: int = 0) -> None:
        # Emits scripted tokens; optionally signals tool calls first for N rounds.
        self.tokens = tokens
        self.tool_call_rounds = tool_call_rounds
        self.stream_calls = 0
        self.complete_calls = 0

    async def stream_complete(self, messages, tools=None):
        self.stream_calls += 1
        if self.tool_call_rounds > 0:
            self.tool_call_rounds -= 1
            raise StreamingToolCallsDetected("tool round")
        for token in self.tokens:
            yield token

    def complete(self, messages, tools=None):
        self.complete_calls += 1
        return LLMResponse(content="Tool round done. Anything else?", tool_calls=[])


def test_pop_sentences_splits_and_keeps_remainder():
    sentences, rest = pop_sentences("Hello there. How can I help you today? Still typ")
    assert sentences == ["Hello there.", "How can I help you today?"]
    assert rest == "Still typ"


def test_pop_sentences_ignores_short_fragments():
    sentences, rest = pop_sentences("Rs. 400 for a haircut.")
    assert sentences == []
    assert rest == "Rs. 400 for a haircut."


@pytest.mark.anyio
async def test_iter_sentences_flushes_trailing_text():
    async def tokens():
        for tok in ["Hi ", "there! ", "The salon ", "opens at 10."]:
            yield tok

    out = [s async for s in iter_sentences(tokens(), min_chars=5)]
    assert out == ["Hi there!", "The salon opens at 10."]


@pytest.mark.anyio
async def test_llm_client_stream_complete_parses_sse(monkeypatch):
    # Verifies SSE parsing yields content deltas and stops at [DONE].
    sse_lines = [
        'data: {"choices":[{"delta":{"content":"Hello "}}]}',
        'data: {"choices":[{"delta":{"content":"there."}}]}',
        "data: [DONE]",
    ]

    class FakeResponse:
        status_code = 200

        async def aiter_lines(self):
            for line in sse_lines:
                yield line

        async def aread(self):
            return b""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class FakeAsyncClient:
        def stream(self, method, url, headers=None, json=None):
            assert json["stream"] is True
            return FakeResponse()

    client = LLMClient(base_url="https://example.test/v1", model="test-model", api_key="k")
    monkeypatch.setattr(client, "_get_async_client", lambda: FakeAsyncClient())

    tokens = [t async for t in client.stream_complete([{"role": "user", "content": "hi"}])]
    assert tokens == ["Hello ", "there."]


@pytest.mark.anyio
async def test_llm_client_stream_raises_on_tool_calls(monkeypatch):
    # Confirms tool-call deltas raise StreamingToolCallsDetected so the orchestrator can fall back.
    sse_lines = ['data: {"choices":[{"delta":{"tool_calls":[{"index":0}]}}]}']

    class FakeResponse:
        status_code = 200

        async def aiter_lines(self):
            for line in sse_lines:
                yield line

        async def aread(self):
            return b""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class FakeAsyncClient:
        def stream(self, method, url, headers=None, json=None):
            return FakeResponse()

    client = LLMClient(base_url="https://example.test/v1", model="test-model", api_key="k")
    monkeypatch.setattr(client, "_get_async_client", lambda: FakeAsyncClient())

    with pytest.raises(StreamingToolCallsDetected):
        async for _ in client.stream_complete([{"role": "user", "content": "hi"}]):
            pass


@pytest.mark.anyio
async def test_orchestrator_streams_sentences_into_tts(salon_config):
    # Streaming path synthesizes each sentence as it completes and emits a single transcript.
    fake_llm = StreamingFakeLLM(["Welcome to Samantha Salon. ", "We are open today."])
    tts = MockTTS(duration_per_word_ms=10)
    transport = _DummyTransport()
    orch = CallOrchestrator(
        transport,
        salon_config,
        stt=MockSTT("What are your hours?"),
        tts=tts,
        client=fake_llm,  # type: ignore[arg-type]
    )
    try:
        await orch._process_turn(b"\x00" * 640, None, 200.0)
    finally:
        telemetry.end_call(orch.call_id)

    transcripts = [e for e in transport.events if e.get("type") == "transcript" and e.get("role") == "agent"]
    assert len(transcripts) == 1
    assert transcripts[0]["text"] == "Welcome to Samantha Salon. We are open today."
    assert len(transport.audio) > 0
    assert fake_llm.stream_calls == 1


@pytest.mark.anyio
async def test_orchestrator_falls_back_to_tools_on_streaming_tool_call(salon_config):
    # If the stream requests tools, the orchestrator falls back to the blocking agent loop.
    fake_llm = StreamingFakeLLM(["ignored"], tool_call_rounds=1)
    transport = _DummyTransport()
    orch = CallOrchestrator(
        transport,
        salon_config,
        stt=MockSTT("Can I book?"),
        tts=MockTTS(duration_per_word_ms=10),
        client=fake_llm,  # type: ignore[arg-type]
    )
    try:
        await orch._process_turn(b"\x00" * 640, None, 200.0)
    finally:
        telemetry.end_call(orch.call_id)

    transcripts = [e for e in transport.events if e.get("type") == "transcript" and e.get("role") == "agent"]
    assert transcripts and transcripts[-1]["text"] == "Tool round done. Anything else?"
    assert fake_llm.complete_calls == 1


def test_handoff_tool_definition_and_execution(salon_config):
    # Handoff tool is exposed to the LLM and returns the configured handoff message + transfer extension.
    names = {t["function"]["name"] for t in get_tool_definitions()}
    assert "handoff" in names

    tz = ZoneInfo(salon_config.business.timezone)
    now = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=tz)
    result = json.loads(execute_tool_call("handoff", json.dumps({"reason": "complaint"}), salon_config, now))
    assert result["ok"] is True
    assert result["handoff"] is True
    assert result["reason"] == "complaint"
    assert result["message"] == salon_config.handoff_message
    assert result["transfer_extension"] == "200"


@pytest.mark.anyio
async def test_orchestrator_emits_handoff_event_and_records_summary(salon_config):
    # A handoff tool call emits a handoff event to the UI and stores the summary on the call record.

    class HandoffLLM:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[ToolCall(id="h1", name="handoff", arguments=json.dumps({"reason": "billing issue"}))],
                )
            return LLMResponse(content="Let me connect you with a team member.", tool_calls=[])

    transport = _DummyTransport()
    orch = CallOrchestrator(
        transport,
        salon_config,
        stt=MockSTT("I have a billing complaint"),
        tts=MockTTS(duration_per_word_ms=10),
        client=HandoffLLM(),  # type: ignore[arg-type]
    )
    try:
        await orch._process_turn(b"\x00" * 640, None, 200.0)
        await asyncio.sleep(0.02)
        active = {c["call_id"]: c for c in telemetry.list_active_calls()}
        assert active[orch.call_id]["handoff_summary"] == "Handoff to team: billing issue"
    finally:
        telemetry.end_call(orch.call_id)

    handoff_events = [e for e in transport.events if e.get("type") == "handoff"]
    assert len(handoff_events) == 1
    assert handoff_events[0]["reason"] == "billing issue"
    assert handoff_events[0]["transfer_extension"] == "200"


def test_rate_limiter_sliding_window():
    # Allows up to `limit` hits within the window, then blocks until the window slides.
    rl = RateLimiter()
    assert all(rl.allow("k", limit=2, window_s=60.0, now=0.0) for _ in range(2))
    assert rl.allow("k", limit=2, window_s=60.0, now=0.0) is False
    assert rl.allow("k", limit=2, window_s=60.0, now=61.0) is True


def test_rate_limit_middleware_blocks_call_token_flood(monkeypatch):
    # The /api/livekit/token endpoint returns 429 once the per-IP limit is exceeded.
    monkeypatch.setenv("RATE_LIMIT_CALLS_PER_MIN", "2")
    limiter.reset()
    client = TestClient(app)
    try:
        assert client.get("/api/livekit/token?name=A").status_code == 200
        assert client.get("/api/livekit/token?name=B").status_code == 200
        blocked = client.get("/api/livekit/token?name=C")
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers
    finally:
        limiter.reset()
        monkeypatch.delenv("RATE_LIMIT_CALLS_PER_MIN", raising=False)
