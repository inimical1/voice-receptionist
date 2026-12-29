"""Runtime metrics: call counters, latency percentiles, provider/tool usage, and system gauges."""
from __future__ import annotations

import datetime
import json
import logging
from typing import Any

from receptionist.db import get_connection
from receptionist.telemetry import telemetry

logger = logging.getLogger("receptionist.metrics")


def _percentile(values: list[float], pct: float) -> float | None:
    # Computes a nearest-rank percentile from a sorted copy of numeric values.
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[index], 1)


def compute_call_metrics(limit: int = 500) -> dict[str, Any]:
    # Aggregates call history into counters, latency percentiles, and usage breakdowns.
    calls = telemetry.list_calls(limit=limit)
    durations = [c["duration_s"] for c in calls if isinstance(c.get("duration_s"), (int, float))]
    latencies = [c["avg_response_ms"] for c in calls if isinstance(c.get("avg_response_ms"), (int, float))]
    by_status: dict[str, int] = {}
    by_transport: dict[str, int] = {}
    by_business: dict[str, int] = {}
    tools: dict[str, int] = {}
    for c in calls:
        status = str(c.get("status") or "unknown")
        by_status[status] = by_status.get(status, 0) + 1
        transport = str(c.get("transport") or "unknown")
        by_transport[transport] = by_transport.get(transport, 0) + 1
        biz = str(c.get("business_id") or "unknown")
        by_business[biz] = by_business.get(biz, 0) + 1
        for t in c.get("tools_used") or []:
            name = str(t.get("name") or "unknown")
            tools[name] = tools.get(name, 0) + 1
    handoff_calls = sum(1 for c in calls if c.get("handoff_summary") or c.get("handoff_payload"))
    total_calls = len(calls)
    resolved_without_handoff_pct = (
        round(((total_calls - handoff_calls) / total_calls) * 100.0, 1) if total_calls else 100.0
    )
    return {
        "total_calls": total_calls,
        "active_calls": len(telemetry.list_active_calls()),
        "handoff_calls": handoff_calls,
        "resolved_without_handoff_pct": resolved_without_handoff_pct,
        "by_status": by_status,
        "by_transport": by_transport,
        "by_business": by_business,
        "tools_used": tools,
        "latency_ms": {
            "samples": len(latencies),
            "p50": _percentile(latencies, 50),
            "p95": _percentile(latencies, 95),
            "max": max(latencies) if latencies else None,
        },
        "duration_s": {
            "samples": len(durations),
            "p50": _percentile(durations, 50),
            "p95": _percentile(durations, 95),
            "total": round(sum(durations), 1) if durations else 0.0,
        },
        "backlog": _count_pending(),
        "cost": _aggregate_cost(calls),
        "cost_comparison": _cost_comparison_summary(),
    }


def _cost_comparison_summary() -> dict[str, Any]:
    from receptionist.costs import compare_pipeline_costs
    return compare_pipeline_costs()


def _aggregate_cost(calls: list[dict[str, Any]]) -> dict[str, Any]:
    # Sums usage counters and estimated INR cost across calls that recorded usage.
    from receptionist.costs import estimate_usage_cost, normalize_usage

    totals = {
        "stt_seconds": 0.0,
        "tts_characters": 0,
        "tts_audio_seconds": 0.0,
        "llm_prompt_tokens": 0,
        "llm_completion_tokens": 0,
    }
    total_inr = 0.0
    calls_with_usage = 0
    for c in calls:
        raw = c.get("usage")
        if not isinstance(raw, dict) or not any(raw.get(k) for k in totals):
            continue
        calls_with_usage += 1
        u = normalize_usage(raw)
        for k in totals:
            totals[k] += u[k]
        cost = c.get("usage_cost_inr")
        if isinstance(cost, dict):
            total_inr += float(cost.get("total_inr") or 0.0)
        elif isinstance(cost, (int, float)):
            total_inr += float(cost)
        else:
            total_inr += estimate_usage_cost(raw)["total_inr"]
    return {
        "calls_with_usage": calls_with_usage,
        "stt_seconds": round(totals["stt_seconds"], 2),
        "tts_characters": int(totals["tts_characters"]),
        "tts_audio_seconds": round(totals["tts_audio_seconds"], 2),
        "llm_prompt_tokens": int(totals["llm_prompt_tokens"]),
        "llm_completion_tokens": int(totals["llm_completion_tokens"]),
        "total_inr": round(total_inr, 4),
        "avg_per_call_inr": round(total_inr / calls_with_usage, 4) if calls_with_usage else 0.0,
    }


def _count_pending() -> dict[str, int]:
    # Counts voicemails, booked appointments, and admin accounts (0 on DB failure).
    counts = {"voicemails": 0, "booked_appointments": 0}
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM voicemails;")
                counts["voicemails"] = int(cur.fetchone()[0])
                cur.execute("SELECT COUNT(*) FROM appointments WHERE status = 'booked';")
                counts["booked_appointments"] = int(cur.fetchone()[0])
    except Exception:
        pass
    return counts


def metrics_snapshot() -> dict[str, Any]:
    # Returns the full runtime metrics snapshot with a generation timestamp.
    return {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "calls": compute_call_metrics(),
        "log_entries": len(telemetry.log_handler.get_entries(limit=500)),
    }


def render_prometheus_text(snapshot: dict[str, Any] | None = None) -> str:
    # Renders the metrics snapshot in Prometheus text exposition format.
    snap = snapshot or metrics_snapshot()
    calls = snap["calls"]
    lines = [
        "# HELP les_calls_total Total number of calls recorded.",
        "# TYPE les_calls_total gauge",
        f"les_calls_total {calls['total_calls']}",
        "# HELP les_calls_active Currently active calls.",
        "# TYPE les_calls_active gauge",
        f"les_calls_active {calls['active_calls']}",
        "# HELP les_latency_p50_ms Median average response latency in ms.",
        "# TYPE les_latency_p50_ms gauge",
        f"les_latency_p50_ms {calls['latency_ms']['p50'] if calls['latency_ms']['p50'] is not None else 0}",
        "# HELP les_latency_p95_ms P95 average response latency in ms.",
        "# TYPE les_latency_p95_ms gauge",
        f"les_latency_p95_ms {calls['latency_ms']['p95'] if calls['latency_ms']['p95'] is not None else 0}",
        "# HELP les_voicemails_pending Saved voicemail messages.",
        "# TYPE les_voicemails_pending gauge",
        f"les_voicemails_pending {calls['backlog']['voicemails']}",
        "# HELP les_appointments_booked Booked appointments.",
        "# TYPE les_appointments_booked gauge",
        f"les_appointments_booked {calls['backlog']['booked_appointments']}",
        "# HELP les_cost_total_inr Estimated total API cost in INR across recorded calls.",
        "# TYPE les_cost_total_inr gauge",
        f"les_cost_total_inr {calls['cost']['total_inr']}",
        "# HELP les_cost_avg_per_call_inr Estimated average API cost per call in INR.",
        "# TYPE les_cost_avg_per_call_inr gauge",
        f"les_cost_avg_per_call_inr {calls['cost']['avg_per_call_inr']}",
    ]
    for transport, count in sorted(calls["by_transport"].items()):
        safe = transport.replace('"', "").replace("\n", "")
        lines.append(f'les_calls_by_transport{{transport="{safe}"}} {count}')
    for name, count in sorted(calls["tools_used"].items()):
        safe = name.replace('"', "").replace("\n", "")
        lines.append(f'les_tool_calls_total{{tool="{safe}"}} {count}')
    return "\n".join(lines) + "\n"
