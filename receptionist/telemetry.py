"""In-memory live log ring buffer, active call tracker, and Postgres call history store."""
from __future__ import annotations

import datetime
import json
import logging
import threading
import time
import uuid
from collections import deque
from typing import Any

from receptionist.db import get_connection

MAX_LOG_ENTRIES = 500
MAX_RECENT_CALLS = 100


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

    def record_tool(self, call_id: str, name: str, ok: bool, summary: str) -> None:
        # Records a sanitized tool execution summary on the active call.
        with self._lock:
            rec = self.active_calls.get(call_id)
            if not rec:
                return
            rec["tools_used"].append({"name": name, "ok": ok, "summary": summary})

    def record_timing(self, call_id: str, response_ms: float) -> None:
        # Stores end-to-end turn latency and updates running average.
        with self._lock:
            rec = self.active_calls.get(call_id)
            if not rec:
                return
            rec["response_times_ms"].append(float(response_ms))
            times = rec["response_times_ms"]
            rec["avg_response_ms"] = round(sum(times) / len(times), 1)

    def record_barge_in(self, call_id: str) -> None:
        # Increments barge-in count on an active call session.
        with self._lock:
            rec = self.active_calls.get(call_id)
            if rec:
                rec["barge_in_count"] += 1

    def record_handoff(self, call_id: str, summary: str) -> None:
        # Stores the human-handoff summary on the active call record.
        with self._lock:
            rec = self.active_calls.get(call_id)
            if rec:
                rec["handoff_summary"] = summary

    def end_call(self, call_id: str, status: str = "completed") -> dict[str, Any] | None:
        # Finalizes an active call, stores it in memory, and best-effort persists to Postgres.
        with self._lock:
            rec = self.active_calls.pop(call_id, None)
            if not rec:
                return None
            rec["ended_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            rec["duration_s"] = round(max(0.0, time.monotonic() - rec.pop("_started_mono", time.monotonic())), 1)
            rec["status"] = status
            rec.pop("response_times_ms", None)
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
                        status, tools_used, transcript, handoff_summary
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
                    ON CONFLICT (call_id) DO UPDATE SET
                        ended_at = EXCLUDED.ended_at,
                        duration_s = EXCLUDED.duration_s,
                        status = EXCLUDED.status,
                        turn_count = EXCLUDED.turn_count,
                        barge_in_count = EXCLUDED.barge_in_count,
                        avg_response_ms = EXCLUDED.avg_response_ms,
                        tools_used = EXCLUDED.tools_used,
                        transcript = EXCLUDED.transcript;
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
                               status, tools_used, transcript, handoff_summary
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
                               status, tools_used, transcript, handoff_summary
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
                           status, tools_used, transcript, handoff_summary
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
    }


telemetry = TelemetryHub()
