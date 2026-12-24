"""Tests for telephony tools, voicemail, named admin roles, agents, metrics, filters, and export."""
from __future__ import annotations

import datetime
import json
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from receptionist.config import load_business_config
from receptionist.db import get_connection
from receptionist.server import app
from receptionist.tools import execute_tool_call, get_tool_definitions


@pytest.fixture
def salon_config():
    return load_business_config(Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml")


def test_tool_definitions_include_telephony_tools() -> None:
    names = {t["function"]["name"] for t in get_tool_definitions()}
    assert {"check_availability", "book", "cancel", "handoff"} <= names
    assert {"check_extension_availability", "transfer_call", "take_message", "hangup"} <= names


def test_check_extension_availability_uses_ari(monkeypatch: pytest.MonkeyPatch, salon_config) -> None:
    monkeypatch.setattr(
        "receptionist.ari.endpoint_state",
        lambda ext: {"ok": True, "extension": ext, "state": "online", "available": True},
    )
    now = datetime.datetime.now(ZoneInfo("Asia/Kolkata"))
    result = json.loads(execute_tool_call("check_extension_availability", json.dumps({"extension": "200"}), salon_config, now))
    assert result["ok"] is True
    assert result["available"] is True
    assert result["state"] == "online"


def test_transfer_call_executes_ari_redirect_with_channel(monkeypatch: pytest.MonkeyPatch, salon_config) -> None:
    calls: list[tuple[str, str]] = []

    def fake_transfer(channel_id: str, extension: str):
        calls.append((channel_id, extension))
        return {"ok": True, "channel_id": channel_id, "extension": extension}

    monkeypatch.setattr("receptionist.ari.transfer_channel", fake_transfer)
    now = datetime.datetime.now(ZoneInfo("Asia/Kolkata"))
    ctx = {"call_id": "call-x", "channel_id": "chan-1"}
    result = json.loads(
        execute_tool_call("transfer_call", json.dumps({"extension": "200", "reason": "manager"}), salon_config, now, call_context=ctx)
    )
    assert result["ok"] is True
    assert result["extension"] == "200"
    assert result["executed"] is True
    assert calls == [("chan-1", "200")]


def test_transfer_call_without_channel_reports_not_executed(salon_config) -> None:
    now = datetime.datetime.now(ZoneInfo("Asia/Kolkata"))
    result = json.loads(execute_tool_call("transfer_call", json.dumps({"extension": "200"}), salon_config, now))
    assert result["ok"] is True
    assert result["executed"] is False


def test_hangup_tool_with_and_without_channel(monkeypatch: pytest.MonkeyPatch, salon_config) -> None:
    executed: list[str] = []
    monkeypatch.setattr("receptionist.ari.hangup_channel", lambda ch: executed.append(ch) or {"ok": True})
    now = datetime.datetime.now(ZoneInfo("Asia/Kolkata"))
    res = json.loads(execute_tool_call("hangup", json.dumps({}), salon_config, now, call_context={"channel_id": "chan-9"}))
    assert res["ok"] is True and res["hangup"] is True and res["executed"] is True
    assert executed == ["chan-9"]
    res2 = json.loads(execute_tool_call("hangup", json.dumps({}), salon_config, now))
    assert res2["executed"] is False


def test_take_message_persists_voicemail(salon_config) -> None:
    from receptionist.voicemail import list_voicemails

    biz_id = f"test-biz-{uuid.uuid4().hex[:8]}"
    now = datetime.datetime.now(ZoneInfo("Asia/Kolkata"))
    phone = f"+9199{uuid.uuid4().int % 100000000:08d}"
    try:
        res = json.loads(
            execute_tool_call(
                "take_message",
                json.dumps({"name": "Asha", "phone": phone, "message": "Please call back about my appointment."}),
                salon_config,
                now,
                business_id=biz_id,
            )
        )
        assert res["ok"] is True
        assert isinstance(res["voicemail_id"], int)
        rows = list_voicemails(biz_id)
        assert any(r["caller_phone"] == phone and r["message"].startswith("Please call back") for r in rows)
    finally:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM voicemails WHERE business_id = %s;", (biz_id,))
            conn.commit()


def test_take_message_requires_fields(salon_config) -> None:
    now = datetime.datetime.now(ZoneInfo("Asia/Kolkata"))
    res = json.loads(execute_tool_call("take_message", json.dumps({"name": "Asha"}), salon_config, now))
    assert res["ok"] is False
    assert res["error"] == "missing_arguments"


def test_admin_users_roles_and_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    # Creates owner/viewer accounts in DB, verifies viewer cannot mutate and owner can manage users.
    from receptionist import admin_users
    from receptionist.admin_api import _make_session_token

    suffix = uuid.uuid4().hex[:6]
    owner_name = f"owner-{suffix}"
    viewer_name = f"viewer-{suffix}"
    owner = admin_users.create_admin_user(owner_name, "ownerpass123", role="owner", full_name="Owner")
    viewer = admin_users.create_admin_user(viewer_name, "viewerpass123", role="viewer", full_name="Viewer")
    try:
        client = TestClient(app)
        # Unauthenticated must be rejected while named admins exist.
        assert client.get("/api/admin/users").status_code == 401

        client.cookies.set("admin_session", _make_session_token(owner["id"], "owner", owner["username"]))
        users_resp = client.get("/api/admin/users")
        assert users_resp.status_code == 200
        names = {u["username"] for u in users_resp.json()["users"]}
        assert {owner_name, viewer_name} <= names

        # Owner can change viewer role.
        upd = client.put(f"/api/admin/users/{viewer['id']}/role", json={"role": "admin"})
        assert upd.status_code == 200 and upd.json()["user"]["role"] == "admin"

        # Viewer session cannot mutate config (fresh viewer, not promoted).
        viewer2 = admin_users.create_admin_user(f"{viewer_name}-v", "viewerpass123", role="viewer", full_name="Viewer Two")
        viewer_client = TestClient(app)
        viewer_client.cookies.set("admin_session", _make_session_token(viewer2["id"], "viewer", viewer2["username"]))
        assert viewer_client.get("/api/admin/users").status_code == 200
        assert viewer_client.put("/api/admin/settings", json={"vad_hangover_ms": 500}).status_code == 403
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM admin_users WHERE id = %s;", (viewer2["id"],))
            conn.commit()
    finally:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM admin_users WHERE id IN (%s, %s);", (owner["id"], viewer["id"]))
            conn.commit()


def test_call_history_filters_and_export(monkeypatch: pytest.MonkeyPatch) -> None:
    from receptionist.telemetry import telemetry

    class FakeHubCalls:
        pass

    calls = [
        {"call_id": "c-1", "business_id": "biz-a", "transport": "websocket", "started_at": "2026-12-01T10:00:00+00:00", "status": "completed", "handoff_summary": None, "transcript": [{"role": "user", "text": "I want a haircut"}], "tools_used": []},
        {"call_id": "c-2", "business_id": "biz-b", "transport": "audiosocket", "started_at": "2026-12-02T11:00:00+00:00", "status": "completed", "handoff_summary": "Handoff to team: billing", "transcript": [], "tools_used": []},
    ]
    monkeypatch.setattr(telemetry, "list_calls", lambda **kw: [
        c for c in calls
        if (not kw.get("business_id") or c["business_id"] == kw["business_id"])
        and (not kw.get("search") or kw["search"].lower() in json.dumps(c).lower())
        and (not kw.get("transport") or kw["transport"] in c["transport"])
    ])
    client = TestClient(app)
    businesses = client.get("/api/admin/calls", params={"business_id": "biz-a"}).json()["calls"]
    assert [c["call_id"] for c in businesses] == ["c-1"]
    search = client.get("/api/admin/calls", params={"search": "haircut"}).json()["calls"]
    assert [c["call_id"] for c in search] == ["c-1"]
    csv_resp = client.get("/api/admin/calls/export", params={"format": "csv"})
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "call_id" in csv_resp.text


def test_agents_ensure_defaults_and_crud() -> None:
    from receptionist.agents import create_agent, delete_agent, ensure_default_agents, list_agents, update_agent

    ensure_default_agents()
    assert len(list_agents()) >= 3
    agent = create_agent("Test Night Desk", description="Night shift", tone="Calm", extra_instructions="Be brief.")
    try:
        updated = update_agent(agent["id"], {"name": "Test Night Desk 2", "tone": "Warm"})
        assert updated and updated["name"] == "Test Night Desk 2" and updated["tone"] == "Warm"
    finally:
        assert delete_agent(agent["id"]) is True


def test_metrics_snapshot_and_prometheus() -> None:
    from receptionist.metrics import compute_call_metrics, render_prometheus_text

    metrics = compute_call_metrics()
    assert {"total_calls", "latency_ms", "by_status", "tools_used", "backlog"} <= set(metrics.keys())
    text = render_prometheus_text({"generated_at": "now", "calls": metrics, "log_entries": 0})
    assert "les_calls_total" in text
    assert "les_latency_p50_ms" in text
