"""In-memory live log ring buffer, active call tracker, audio recorder, and Postgres call history store."""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
import threading
import time
import uuid
import wave
from collections import deque
from pathlib import Path
from typing import Any

from receptionist.db import get_connection

MAX_LOG_ENTRIES = 500
MAX_RECENT_CALLS = 100
MAX_RECORDING_BYTES = 10 * 1024 * 1024  # 10 MB (~5 min @ 16 kHz PCM16)
RECORDINGS_DIR = Path(__file__).resolve().parent.parent / "recordings"

_PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d[\d\s\-()]{7,14}\d)(?!\d)")


def redact_pii(text: str) -> str:
    # Masks phone numbers in log output while preserving readability.
    if not text:
        return text
    return _PHONE_RE.sub("[REDACTED_PHONE]", text)


class RingBufferLogHandler(logging.Handler):
    """Captures structured log records in memory for the Admin UI live log viewer."""

    def __init__(self, maxlen: int = MAX_LOG_ENTRIES) -> None:
        super().__init__()
        self._records: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        # Appends a sanitized structured log record to the ring buffer.
        entry = {
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": self.format(record) if self.formatter else record.getMessage(),
        }
        with self._lock:
            self._records.append(entry)

    def get_entries(self, level: str | None = None, limit: int = 120) -> list[dict[str, Any]]:
        # Returns recent log records optionally filtered by minimum/exact level.
        with self._lock:
            items = list(self._records)
        if level:
            target = level.upper()
            items = [e for e in items if e["level"] == target]
        return items[-max(1, min(limit, MAX_LOG_ENTRIES)):]


class TelemetryHub:
    """Tracks active calls, live logs, and persisted call history records."""

    def __init__(self) -> None:
        self.log_handler = RingBufferLogHandler()
        self.active_calls: dict[str, dict[str, Any]] = {}
        self.recent_calls: deque[dict[str, Any]] = deque(maxlen=MAX_RECENT_CALLS)
        self._lock = threading.Lock()
        self._installed = False

    def install_log_handler(self) -> None:
        # Attaches the ring buffer handler once to the root logger.
        if self._installed:
            return
        self.log_handler.setFormatter(logging.Formatter("%(message)s"))
        logging.getLogger().addHandler(self.log_handler)
        self._installed = True

    def start_call(self, transport: str, business_id: str = "default", call_id: str | None = None) -> str:
        # Registers an active call session and returns its unique call_id.
        cid = call_id or f"call-{uuid.uuid4().hex[:10]}"
        record = {
            "call_id": cid,
            "business_id": business_id,
            "transport": transport,
            "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "_started_mono": time.monotonic(),
            "ended_at": None,
            "duration_s": 0.0,
            "language": None,
            "turn_count": 0,
            "barge_in_count": 0,
            "response_times_ms": [],
            "avg_response_ms": None,
            "status": "active",
            "tools_used": [],
            "transcript": [],
            "handoff_summary": None,
            "handoff_payload": None,
            "turn_traces": [],
            "events": [],
            "recording_path": None,
            "_audio_buf": bytearray(),
            "usage": {
                "stt_seconds": 0.0,
                "tts_characters": 0,
                "tts_audio_seconds": 0.0,
                "llm_prompt_tokens": 0,
                "llm_completion_tokens": 0,
                "stt_provider": "",
                "tts_provider": "",
                "llm_model": "",
            },
        }
        with self._lock:
            self.active_calls[cid] = record
        return cid

    def record_transcript(self, call_id: str, role: str, text: str, language: str | None = None) -> None:
        # Appends a caller or agent message to the active call transcript.
        with self._lock:
            rec = self.active_calls.get(call_id)
            if not rec:
                return
            rec["transcript"].append({
                "role": role,
                "text": text,
                "language": language,
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            })
            if language:
                rec["language"] = language
            if role == "user":
                rec["turn_count"] += 1

    def record_tool(self, call_id: str, name: str, ok: bool, summary: str, latency_ms: float | None = None) -> None:
        # Records a sanitized tool execution summary and timeline marker on the active call.
        with self._lock:
            rec = self.active_calls.get(call_id)
            if not rec:
                return
            entry: dict[str, Any] = {"name": name, "ok": ok, "summary": summary}
            if latency_ms is not None:
                entry["latency_ms"] = round(float(latency_ms), 1)
            rec["tools_used"].append(entry)
            offset_s = round(max(0.0, time.monotonic() - rec.get("_started_mono", time.monotonic())), 2)
            rec["events"].append({
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                "offset_s": offset_s,
                "type": "tool_call",
                "marker": f"[TOOL_CALL: {name}]",
                "ok": ok,
                "latency_ms": round(float(latency_ms), 1) if latency_ms is not None else None,
                "detail": summary,
            })

    def record_timing(self, call_id: str, response_ms: float) -> None:
        # Stores end-to-end turn latency and updates running average.
        with self._lock:
            rec = self.active_calls.get(call_id)
            if not rec:
                return
            rec["response_times_ms"].append(float(response_ms))
            times = rec["response_times_ms"]
            rec["avg_response_ms"] = round(sum(times) / len(times), 1)

    def record_turn_trace(
        self,
        call_id: str,
        *,
        hangover_ms: float = 0.0,
        stt_ms: float = 0.0,
        llm_first_token_ms: float = 0.0,
        llm_ms: float = 0.0,
        tool_ms: float = 0.0,
        tts_first_chunk_ms: float = 0.0,
        response_ms: float = 0.0,
    ) -> None:
        # Persists a per-turn millisecond waterfall breakdown on the active call record.
        with self._lock:
            rec = self.active_calls.get(call_id)
            if not rec:
                return
            rec["turn_traces"].append({
                "turn": len(rec["turn_traces"]) + 1,
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                "hangover_ms": round(float(hangover_ms), 1),
                "stt_ms": round(float(stt_ms), 1),
                "llm_first_token_ms": round(float(llm_first_token_ms), 1),
                "llm_ms": round(float(llm_ms), 1),
                "tool_ms": round(float(tool_ms), 1),
                "tts_first_chunk_ms": round(float(tts_first_chunk_ms), 1),
                "response_ms": round(float(response_ms), 1),
            })

    def record_event(self, call_id: str, event_type: str, marker: str, detail: str = "") -> None:
        # Appends a timestamped event marker (e.g. [INTERRUPTION], [FALLBACK_TRIGGERED]) to the call timeline.
        with self._lock:
            rec = self.active_calls.get(call_id)
            if not rec:
                return
            offset_s = round(max(0.0, time.monotonic() - rec.get("_started_mono", time.monotonic())), 2)
            rec["events"].append({
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                "offset_s": offset_s,
                "type": event_type,
                "marker": marker,
                "detail": detail,
            })

    def record_audio_chunk(self, call_id: str, pcm_bytes: bytes) -> None:
        # Buffers 16 kHz mono PCM16 audio frames for post-call WAV replay (capped per call).
        if not pcm_bytes:
            return
        with self._lock:
            rec = self.active_calls.get(call_id)
            if not rec:
                return
            buf: bytearray = rec.get("_audio_buf")
            if buf is not None and len(buf) + len(pcm_bytes) <= MAX_RECORDING_BYTES:
                buf.extend(pcm_bytes)

    def record_usage(self, call_id: str, **deltas: Any) -> None:
        # Adds per-turn usage counters (audio seconds, characters, tokens, provider names) to a call.
        from receptionist.costs import normalize_usage
        with self._lock:
            rec = self.active_calls.get(call_id)
            if not rec:
                return
            usage = normalize_usage(rec.get("usage"))
            for key in ("stt_seconds", "tts_audio_seconds"):
                if key in deltas:
                    usage[key] = round(float(usage[key]) + float(deltas[key] or 0.0), 3)
            for key in ("tts_characters", "llm_prompt_tokens", "llm_completion_tokens"):
                if key in deltas:
                    usage[key] = int(usage[key]) + int(deltas[key] or 0)
            for key in ("stt_provider", "tts_provider", "llm_model"):
                if deltas.get(key):
                    usage[key] = str(deltas[key])
            rec["usage"] = usage

    def record_barge_in(self, call_id: str, reason: str = "sustained_speech") -> None:
        # Increments barge-in count and adds an [INTERRUPTION] event marker on the active call.
        with self._lock:
            rec = self.active_calls.get(call_id)
            if rec:
                rec["barge_in_count"] += 1
                offset_s = round(max(0.0, time.monotonic() - rec.get("_started_mono", time.monotonic())), 2)
                rec["events"].append({
                    "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                    "offset_s": offset_s,
                    "type": "interruption",
                    "marker": "[INTERRUPTION]",
                    "detail": reason,
                })

    def record_handoff(self, call_id: str, summary: str, payload: dict[str, Any] | None = None) -> None:
        # Stores the human-handoff summary and structured JSON payload on the active call record.
        with self._lock:
            rec = self.active_calls.get(call_id)
            if rec:
                rec["handoff_summary"] = summary
                if payload is not None:
                    rec["handoff_payload"] = payload
                offset_s = round(max(0.0, time.monotonic() - rec.get("_started_mono", time.monotonic())), 2)
                rec["events"].append({
                    "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                    "offset_s": offset_s,
                    "type": "handoff",
                    "marker": "[HANDOFF]",
                    "detail": summary,
                })

    def end_call(self, call_id: str, status: str = "completed") -> dict[str, Any] | None:
        # Finalizes an active call, writes its WAV recording if audio was captured, and persists to Postgres.
        audio_bytes = b""
        with self._lock:
            rec = self.active_calls.pop(call_id, None)
            if not rec:
                return None
            rec["ended_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            rec["duration_s"] = round(max(0.0, time.monotonic() - rec.pop("_started_mono", time.monotonic())), 1)
            rec["status"] = status
            rec.pop("response_times_ms", None)
            raw_buf = rec.pop("_audio_buf", None)
            if raw_buf:
                audio_bytes = bytes(raw_buf)
            from receptionist.costs import estimate_usage_cost
            rec["usage_cost_inr"] = estimate_usage_cost(rec.get("usage"))
            if audio_bytes and os.environ.get("RECORD_CALL_AUDIO", "1").strip().lower() not in {"0", "false", "no"}:
                saved = _write_recording_wav(call_id, audio_bytes)
                if saved:
                    rec["recording_path"] = saved
            self.recent_calls.appendleft(rec)
        _persist_call_record(rec)
        return rec

    def list_active_calls(self) -> list[dict[str, Any]]:
        # Returns public snapshots of currently active calls.
        with self._lock:
            snapshots = []
            for rec in self.active_calls.values():
                snap = {k: v for k, v in rec.items() if not k.startswith("_") and k != "response_times_ms"}
                snap["duration_s"] = round(max(0.0, time.monotonic() - rec.get("_started_mono", time.monotonic())), 1)
                snapshots.append(snap)
            return snapshots

    def list_calls(
        self,
        limit: int = 50,
        business_id: str | None = None,
        status: str | None = None,
        transport: str | None = None,
        search: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> list[dict[str, Any]]:
        # Merges Postgres call_history (if available) with recent in-memory calls, applying filters.
        db_calls = _fetch_call_history(limit=max(limit, 50), business_id=business_id)
        seen = {c["call_id"] for c in db_calls}
        with self._lock:
            mem_calls = [c for c in self.recent_calls if c["call_id"] not in seen]
        merged = self.list_active_calls() + mem_calls + db_calls
        filtered = [c for c in merged if _call_matches_filters(c, business_id, status, transport, search, date_from, date_to)]
        return filtered[:limit]

    def get_call(self, call_id: str) -> dict[str, Any] | None:
        # Looks up a single call across active, recent memory, and Postgres records.
        for call in self.list_active_calls():
            if call["call_id"] == call_id:
                return call
        with self._lock:
            for call in self.recent_calls:
                if call["call_id"] == call_id:
                    return call
        return _fetch_single_call(call_id)


def _write_recording_wav(call_id: str, pcm_bytes: bytes) -> str | None:
    # Saves captured 16 kHz mono PCM16 audio to recordings/<safe_call_id>.wav for call replay.
    safe_id = re.sub(r"[^a-zA-Z0-9_\-]", "_", call_id)[:80]
    if not safe_id or not pcm_bytes:
        return None
    try:
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        out_path = RECORDINGS_DIR / f"{safe_id}.wav"
        with wave.open(str(out_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(pcm_bytes)
        return f"recordings/{safe_id}.wav"
    except Exception:
        return None


def _persist_call_record(rec: dict[str, Any]) -> None:
    # Saves a finalized call record to Postgres call_history without failing the call flow.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO call_history (
                        call_id, business_id, transport, started_at, ended_at,
                        duration_s, language, turn_count, barge_in_count, avg_response_ms,
                        status, tools_used, transcript, handoff_summary, usage, usage_cost_inr,
                        turn_traces, events, handoff_payload, recording_path
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s::jsonb, %s::jsonb, %s, %s::jsonb, %s,
                        %s::jsonb, %s::jsonb, %s::jsonb, %s
                    )
                    ON CONFLICT (call_id) DO UPDATE SET
                        ended_at = EXCLUDED.ended_at,
                        duration_s = EXCLUDED.duration_s,
                        status = EXCLUDED.status,
                        turn_count = EXCLUDED.turn_count,
                        barge_in_count = EXCLUDED.barge_in_count,
                        avg_response_ms = EXCLUDED.avg_response_ms,
                        tools_used = EXCLUDED.tools_used,
                        transcript = EXCLUDED.transcript,
                        handoff_summary = EXCLUDED.handoff_summary,
                        usage = EXCLUDED.usage,
                        usage_cost_inr = EXCLUDED.usage_cost_inr,
                        turn_traces = EXCLUDED.turn_traces,
                        events = EXCLUDED.events,
                        handoff_payload = EXCLUDED.handoff_payload,
                        recording_path = EXCLUDED.recording_path;
                    """,
                    (
                        rec["call_id"],
                        rec["business_id"],
                        rec["transport"],
                        rec["started_at"],
                        rec["ended_at"],
                        rec["duration_s"],
                        rec["language"],
                        rec["turn_count"],
                        rec["barge_in_count"],
                        rec["avg_response_ms"],
                        rec["status"],
                        json.dumps(rec["tools_used"]),
                        json.dumps(rec["transcript"]),
                        rec["handoff_summary"],
                        json.dumps(rec.get("usage") or {}),
                        float((rec.get("usage_cost_inr") or {}).get("total_inr", 0.0)),
                        json.dumps(rec.get("turn_traces") or []),
                        json.dumps(rec.get("events") or []),
                        json.dumps(rec.get("handoff_payload")) if rec.get("handoff_payload") is not None else None,
                        rec.get("recording_path"),
                    ),
                )
            conn.commit()
    except Exception:
        # Table may not exist yet or DB may be down during unit tests; memory buffer still holds it.
        pass


def _call_matches_filters(
    call: dict[str, Any],
    business_id: str | None,
    status: str | None,
    transport: str | None,
    search: str | None,
    date_from: str | None,
    date_to: str | None,
) -> bool:
    # Evaluates whether one call record satisfies all provided history filters.
    if business_id and str(call.get("business_id") or "") != business_id:
        return False
    if status and str(call.get("status") or "").lower() != status.lower():
        return False
    if transport and transport.lower() not in str(call.get("transport") or "").lower():
        return False
    started = str(call.get("started_at") or "")
    if date_from and started and started[:10] < date_from[:10]:
        return False
    if date_to and started and started[:10] > date_to[:10]:
        return False
    if search:
        needle = search.strip().lower()
        if needle:
            haystack = " ".join(
                [
                    str(call.get("call_id") or ""),
                    str(call.get("business_id") or ""),
                    str(call.get("handoff_summary") or ""),
                    " ".join(str(t.get("text") or "") for t in (call.get("transcript") or [])),
                    " ".join(str(t.get("summary") or "") for t in (call.get("tools_used") or [])),
                ]
            ).lower()
            if needle not in haystack:
                return False
    return True


def _fetch_call_history(limit: int = 50, business_id: str | None = None) -> list[dict[str, Any]]:
    # Queries recent call history rows from Postgres if the table exists, optionally scoped to a business.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                if business_id:
                    cur.execute(
                        """
                        SELECT call_id, business_id, transport, started_at, ended_at,
                               duration_s, language, turn_count, barge_in_count, avg_response_ms,
                               status, tools_used, transcript, handoff_summary, usage, usage_cost_inr,
                               turn_traces, events, handoff_payload, recording_path
                        FROM call_history
                        WHERE business_id = %s
                        ORDER BY started_at DESC
                        LIMIT %s;
                        """,
                        (business_id, limit),
                    )
                else:
                    cur.execute(
                        """
                        SELECT call_id, business_id, transport, started_at, ended_at,
                               duration_s, language, turn_count, barge_in_count, avg_response_ms,
                               status, tools_used, transcript, handoff_summary, usage, usage_cost_inr,
                               turn_traces, events, handoff_payload, recording_path
                        FROM call_history
                        ORDER BY started_at DESC
                        LIMIT %s;
                        """,
                        (limit,),
                    )
                rows = cur.fetchall()
        return [_row_to_call(r) for r in rows]
    except Exception:
        return []


def _fetch_single_call(call_id: str) -> dict[str, Any] | None:
    # Loads a single call_history record from Postgres by call_id.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT call_id, business_id, transport, started_at, ended_at,
                           duration_s, language, turn_count, barge_in_count, avg_response_ms,
                           status, tools_used, transcript, handoff_summary, usage, usage_cost_inr,
                           turn_traces, events, handoff_payload, recording_path
                    FROM call_history
                    WHERE call_id = %s;
                    """,
                    (call_id,),
                )
                row = cur.fetchone()
        return _row_to_call(row) if row else None
    except Exception:
        return None


def _row_to_call(row: tuple[Any, ...]) -> dict[str, Any]:
    # Converts a database row tuple into a JSON-safe call history dict.
    return {
        "call_id": row[0],
        "business_id": row[1],
        "transport": row[2],
        "started_at": row[3].isoformat() if hasattr(row[3], "isoformat") else row[3],
        "ended_at": row[4].isoformat() if hasattr(row[4], "isoformat") else row[4],
        "duration_s": row[5],
        "language": row[6],
        "turn_count": row[7],
        "barge_in_count": row[8],
        "avg_response_ms": row[9],
        "status": row[10],
        "tools_used": row[11] or [],
        "transcript": row[12] or [],
        "handoff_summary": row[13],
        "usage": row[14] if len(row) > 14 and row[14] else {},
        "usage_cost_inr": row[15] if len(row) > 15 and row[15] is not None else 0.0,
        "turn_traces": row[16] if len(row) > 16 and row[16] else [],
        "events": row[17] if len(row) > 17 and row[17] else [],
        "handoff_payload": row[18] if len(row) > 18 else None,
        "recording_path": row[19] if len(row) > 19 else None,
    }


telemetry = TelemetryHub()
