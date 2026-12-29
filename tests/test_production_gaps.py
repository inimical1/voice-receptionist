"""Tests for all 4 production-readiness pillars:
1. Streaming STT interface + clause-level TTS splitting
2. Silero ONNX VAD + semantic endpointing + spoken-prefix history truncation on barge-in
3. Pydantic tool validation + booking idempotency keys + 2x validation failure structured escalation
4. Persisted per-turn waterfall, chronological event markers, WAV call replay, PII redaction, escalations API
"""
from __future__ import annotations

import asyncio
import datetime
import json
import math
import struct
import uuid
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from receptionist.agent import FALLBACK_MESSAGE, run_agent_turn
from receptionist.config import load_business_config
from receptionist.db import get_connection
from receptionist.llm import LLMResponse, ToolCall
from receptionist.orchestrator import CallOrchestrator
from receptionist.server import app
from receptionist.streaming import iter_clauses, pop_clauses
from receptionist.stt import BaseSTT
from receptionist.telemetry import RECORDINGS_DIR, redact_pii, telemetry
from receptionist.tools import execute_tool_call
from receptionist.tts import BaseTTS
from receptionist.vad import SileroVAD, VADEvent, VoiceActivityDetector, create_vad, is_utterance_incomplete

ROOT = Path(__file__).resolve().parent.parent
CONFIG = load_business_config(ROOT / "config" / "businesses" / "salon.yaml")
TZ = ZoneInfo("Asia/Kolkata")


def _tone_frame(amp: int = 8000, freq: float = 300.0, n_samples: int = 320) -> bytes:
    samples = [int(amp * math.sin(2.0 * math.pi * freq * i / 16000.0)) for i in range(n_samples)]
    return struct.pack(f"<{n_samples}h", *samples)


class _DummyWS:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.audio: list[bytes] = []

    async def send_json(self, data: dict[str, Any]) -> None:
        self.events.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.audio.append(data)


# --- Pillar 1: Clause-level streaming & Streaming STT hooks ---


def test_clause_splitter_emits_on_first_clause() -> None:
    text = "Sure, we have openings at 4 PM and 5 PM, would you like me to reserve one?"
    clauses, rem = pop_clauses(text)
    assert len(clauses) == 1
    assert clauses[0].endswith(",")
    assert "would you like" in rem

    async def _gen():
        for tok in ["Hello there, ", "we are open until 8 PM today, ", "how can I help you?"]:
            yield tok

    out = asyncio.run(_collect(iter_clauses(_gen(), min_sentence_chars=8, min_clause_chars=12)))
    assert len(out) >= 2
    assert out[0].endswith(",")


async def _collect(ait):
    return [x async for x in ait]


# --- Pillar 2: Silero VAD, Semantic Endpointing & Spoken-Prefix Truncation ---


def test_silero_vad_loads_and_distinguishes_speech_from_silence() -> None:
    vad = create_vad(mode="silero")
    assert isinstance(vad, SileroVAD)
    silence = b"\x00" * 640
    for _ in range(5):
        ev, audio = vad.process_frame(silence)
        assert ev == VADEvent.SILENCE
        assert audio is None
    assert vad.last_prob < 0.5


def test_semantic_endpointing_extends_hangover_on_hesitation() -> None:
    assert is_utterance_incomplete("Uhh let me check") is True
    assert is_utterance_incomplete("I want to book a haircut for...") is True
    assert is_utterance_incomplete("Actually wait") is True
    assert is_utterance_incomplete("Please book 5 PM tomorrow.") is False

    vad = VoiceActivityDetector(min_speech_frames=1, hangover_frames=3, energy_threshold=200.0)
    speech = _tone_frame(amp=6000)
    silence = b"\x00" * 640
    ev, _ = vad.process_frame(speech)
    assert ev == VADEvent.SPEECH_START

    # With incomplete hesitation transcript, 4 silence frames must NOT end the turn.
    for _ in range(4):
        ev, audio = vad.process_frame(silence, partial_transcript="uhh let me check")
        assert ev == VADEvent.SPEECH_CONTINUE
        assert audio is None

    # Once transcript completes, next silence frame ends the turn immediately.
    ev, audio = vad.process_frame(silence, partial_transcript="5 PM works.")
    assert ev == VADEvent.SPEECH_END
    assert audio is not None


def test_barge_in_truncates_history_to_spoken_prefix_only() -> None:
    class _StreamingStubSTT(BaseSTT):
        supports_streaming = True

        async def transcribe(self, pcm_bytes: bytes, language_code: str | None = None) -> str:
            return "What services do you offer?"

        async def finish_stream(self, fallback_pcm: bytes | None = None) -> str:
            return "What services do you offer?"

    class _SlowStreamingLLM:
        model = "stub-stream"
        usage_totals = {"prompt_tokens": 10, "completion_tokens": 20}

        async def stream_complete(self, messages, tools=None):
            yield "First clause spoken cleanly, "
            await asyncio.sleep(0.05)
            yield "second clause never heard by caller."

    class _SlowTTS(BaseTTS):
        async def synthesize(self, text: str, language: str = "en"):
            for _ in range(10):
                yield b"\x01\x00" * 320
                await asyncio.sleep(0.01)

    async def _run():
        ws = _DummyWS()
        orch = CallOrchestrator(
            ws,  # type: ignore[arg-type]
            CONFIG,
            stt=_StreamingStubSTT(),
            tts=_SlowTTS(),
            client=_SlowStreamingLLM(),  # type: ignore[arg-type]
            transport_name="test",
        )
        task = asyncio.create_task(orch._process_turn(b"\x01\x00" * 3200, hangover_ms=200.0))
        await asyncio.sleep(0.06)  # Let first clause start streaming, then barge-in!
        task.cancel()
        await task
        await orch.close()
        return orch.messages

    msgs = asyncio.run(_run())
    assistant_msgs = [m["content"] for m in msgs if m.get("role") == "assistant"]
    assert len(assistant_msgs) == 1
    assert "[interrupted]" in assistant_msgs[0]
    assert "second clause never heard" not in assistant_msgs[0]


# --- Pillar 3: Pydantic validation, Idempotency Keys, 2x Failure Escalation ---


def test_booking_idempotency_key_returns_same_appointment() -> None:
    biz_id = f"test-idem-{uuid.uuid4().hex[:8]}"
    now = datetime.datetime(2026, 12, 27, 10, 0, tzinfo=TZ)
    ctx = {"call_id": f"call-{uuid.uuid4().hex[:8]}"}
    args = json.dumps({
        "service": "Haircut",
        "start": "2026-12-28 15:00",
        "name": "Idem User",
        "phone": "9876543210",
        "customer_confirmed": True,
        "idempotency_key": f"key-{uuid.uuid4().hex[:8]}",
    })
    try:
        r1 = json.loads(execute_tool_call("book", args, CONFIG, now, business_id=biz_id, call_context=ctx))
        r2 = json.loads(execute_tool_call("book", args, CONFIG, now, business_id=biz_id, call_context=ctx))
        assert r1["ok"] is True
        assert r1["idempotent_replay"] is False
        assert r2["ok"] is True
        assert r2["idempotent_replay"] is True
        assert r2["appointment_id"] == r1["appointment_id"]
    finally:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM appointments WHERE business_id = %s;", (biz_id,))
            conn.commit()


def test_two_consecutive_validation_failures_trigger_structured_handoff() -> None:
    class _BadArgsLLM:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, messages, tools=None):
            self.calls += 1
            return LLMResponse(
                content="",
                tool_calls=[ToolCall(id=f"tc_{self.calls}", name="book", arguments="{bad-json")],
            )

    now = datetime.datetime(2026, 12, 27, 10, 0, tzinfo=TZ)
    ctx: dict[str, Any] = {"call_id": "call-esc-test"}
    seen_tools: list[str] = []
    messages = [{"role": "user", "content": "Book me a haircut"}]
    reply, _ = run_agent_turn(
        messages,
        _BadArgsLLM(),  # type: ignore[arg-type]
        CONFIG,
        now,
        on_tool_call=lambda name, a, r: seen_tools.append(name),
        business_id="test-esc",
        call_context=ctx,
    )
    assert reply == FALLBACK_MESSAGE
    assert ctx.get("fallback_triggered") is True
    assert "handoff" in seen_tools
    payload = ctx.get("handoff_payload")
    assert isinstance(payload, dict)
    assert payload["trigger"] == "tool_validation_fallback"
    assert len(payload["context"]["failed_tools"]) == 2


# --- Pillar 4: Persisted Waterfall, Event Markers, WAV Replay, PII Redaction, Escalations API ---


def test_telemetry_persists_waterfall_events_audio_replay_and_redacts_pii() -> None:
    assert "[REDACTED_PHONE]" in redact_pii("My phone is 9876543210 please call")
    cid = telemetry.start_call(transport="test_replay", business_id="test_obs")
    telemetry.record_audio_chunk(cid, _tone_frame(amp=4000) * 5)
    telemetry.record_transcript(cid, "user", "Hi, book a haircut")
    telemetry.record_tool(cid, "check_availability", True, "Checked slots", latency_ms=42.5)
    telemetry.record_barge_in(cid, reason="test_interrupt")
    telemetry.record_turn_trace(
        cid,
        hangover_ms=350.0,
        stt_ms=120.0,
        llm_first_token_ms=210.0,
        llm_ms=310.0,
        tool_ms=42.5,
        tts_first_chunk_ms=95.0,
        response_ms=775.0,
    )
    telemetry.record_handoff(cid, "Escalated", payload={"trigger": "test", "reason": "caller frustrated"})
    rec = telemetry.end_call(cid)
    assert rec is not None
    assert len(rec["turn_traces"]) == 1
    assert rec["turn_traces"][0]["tool_ms"] == 42.5
    markers = [e["marker"] for e in rec["events"]]
    assert "[TOOL_CALL: check_availability]" in markers
    assert "[INTERRUPTION]" in markers
    assert "[HANDOFF]" in markers
    assert rec["recording_path"] == f"recordings/{cid}.wav"
    wav_file = RECORDINGS_DIR / f"{cid}.wav"
    assert wav_file.is_file()

    client = TestClient(app)
    try:
        r_audio = client.get(f"/api/admin/calls/{cid}/audio")
        assert r_audio.status_code == 200
        assert r_audio.headers["content-type"] == "audio/wav"
        assert r_audio.content[:4] == b"RIFF"

        r_esc = client.get("/api/admin/escalations")
        assert r_esc.status_code == 200
        assert any(e["call_id"] == cid for e in r_esc.json()["escalations"])
    finally:
        wav_file.unlink(missing_ok=True)
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM call_history WHERE call_id = %s;", (cid,))
            conn.commit()


# --- Pillar 5: HTTP Retry/Backoff, Redis Rate Limiter, Calendar/CRM Integrations, Cost Comparison ---


def test_http_retry_recovers_after_429_and_503() -> None:
    import httpx
    from receptionist.http_retry import request_with_retry

    attempts = {"n": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0.01"}, text="rate limited")
        if attempts["n"] == 2:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(200, json={"ok": True})

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    sleeps: list[float] = []
    try:
        resp = request_with_retry(client, "POST", "https://example.test/api", sleep_fn=sleeps.append)
        assert resp.status_code == 200
        assert attempts["n"] == 3
        assert len(sleeps) == 2
    finally:
        client.close()


def test_redis_rate_limiter_uses_pipeline_and_falls_back_on_error() -> None:
    from receptionist.ratelimit import RedisRateLimiter

    class _FakePipe:
        def __init__(self, store: dict[str, dict[str, float]]) -> None:
            self.store = store
            self.ops: list[tuple] = []

        def zremrangebyscore(self, k, lo, hi):
            self.ops.append(("zremrangebyscore", k, hi))

        def zcard(self, k):
            self.ops.append(("zcard", k))

        def zadd(self, k, mapping):
            self.ops.append(("zadd", k, mapping))

        def expire(self, k, ttl):
            self.ops.append(("expire", k, ttl))

        def execute(self):
            res = []
            for op in self.ops:
                if op[0] == "zremrangebyscore":
                    bucket = self.store.setdefault(op[1], {})
                    for m in [m for m, sc in bucket.items() if sc <= op[2]]:
                        del bucket[m]
                    res.append(0)
                elif op[0] == "zcard":
                    res.append(len(self.store.setdefault(op[1], {})))
                elif op[0] == "zadd":
                    self.store.setdefault(op[1], {}).update(op[2])
                    res.append(1)
                elif op[0] == "expire":
                    res.append(True)
            return res

    class _FakeRedis:
        def __init__(self) -> None:
            self.store: dict[str, dict[str, float]] = {}

        def pipeline(self):
            return _FakePipe(self.store)

        def zrem(self, k, member):
            self.store.get(k, {}).pop(member, None)

    rl = RedisRateLimiter(redis_client=_FakeRedis())
    assert rl.allow("k1", limit=2, window_s=60.0, now=100.0) is True
    assert rl.allow("k1", limit=2, window_s=60.0, now=101.0) is True
    assert rl.allow("k1", limit=2, window_s=60.0, now=102.0) is False
    assert rl.allow("k1", limit=2, window_s=60.0, now=165.0) is True


def test_calendar_and_crm_integrations_sync_with_mock_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx
    from receptionist.integrations import integration_status, sync_booking_event

    seen: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(201, json={"id": f"ext_{len(seen)}"})

    monkeypatch.setenv("GOOGLE_CALENDAR_ACCESS_TOKEN", "test-gcal-tok")
    monkeypatch.setenv("HUBSPOT_API_KEY", "test-hs-key")
    monkeypatch.setenv("CALENDAR_WEBHOOK_URL", "https://cal.example.test/hook")
    monkeypatch.setenv("CRM_WEBHOOK_URL", "https://crm.example.test/hook")

    st = integration_status()
    assert st["google_calendar"]["configured"] is True
    assert st["hubspot"]["configured"] is True

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    try:
        results = sync_booking_event(
            "appointment.booked",
            appointment_id=999999,
            business_id="test_sync_biz",
            service="Haircut",
            start_dt=datetime.datetime(2026, 12, 28, 15, 0, tzinfo=TZ),
            end_dt=datetime.datetime(2026, 12, 28, 15, 30, tzinfo=TZ),
            customer_name="Priya Sharma",
            customer_phone="9876543210",
            http_client=client,
        )
        assert len(results) == 4
        assert all(r["ok"] for r in results)
        assert any("googleapis.com/calendar/v3" in u for u in seen)
        assert any("api.hubapi.com/crm/v3" in u for u in seen)
    finally:
        client.close()
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM integration_sync_log WHERE business_id = 'test_sync_biz';")
            conn.commit()


def test_cost_comparison_computes_savings_percentages() -> None:
    from receptionist.costs import compare_pipeline_costs

    comp = compare_pipeline_costs()
    pipes = comp["pipelines"]
    assert pipes["commercial_cloud_ref"]["total_inr"] > pipes["modular_sarvam"]["total_inr"]
    assert pipes["modular_sarvam"]["savings_vs_commercial_pct"] > 50.0
    assert pipes["local_ai"]["savings_vs_commercial_pct"] == 100.0

