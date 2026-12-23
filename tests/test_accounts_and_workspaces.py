"""Tests for accounts, custom business receptionist builder, and booking visibility."""
from __future__ import annotations

import datetime
import uuid
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from receptionist.booking import book
from receptionist.config import BusinessConfig
from receptionist.db import get_connection
from receptionist.server import app


def _sample_workspace_payload(name: str, biz_type: str = "clinic") -> dict:
    return {
        "config": {
            "business": {
                "name": name,
                "type": biz_type,
                "timezone": "Asia/Kolkata",
                "languages": ["en", "hi"],
                "hours": {"mon-sat": "09:00-20:00", "sun": "10:00-18:00"},
            },
            "services": [
                {"name": "Dental Checkup", "duration_minutes": 30, "price_inr": 600},
            ],
            "faqs": [
                {"question": "Do you take walk-ins?", "answer": "Yes, subject to slot availability."},
            ],
            "handoff_message": "Our coordinator will call you back shortly.",
            "tone": "Calm, concise, and helpful.",
        },
        "voice_settings": {"pipeline": "gemini_live", "voice": "Aoede"},
    }


def _cleanup_email(email: str) -> None:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM workspaces WHERE owner_id IN (SELECT id FROM accounts WHERE email = %s);", (email,))
            ws_ids = [r[0] for r in cur.fetchall()]
            for wid in ws_ids:
                cur.execute("DELETE FROM appointments WHERE business_id = %s;", (wid,))
            cur.execute("DELETE FROM accounts WHERE email = %s;", (email,))
        conn.commit()


def test_guest_can_browse_but_cannot_access_workspaces() -> None:
    client = TestClient(app)
    assert client.get("/").status_code == 200
    assert client.get("/auth").status_code == 200
    assert client.get("/dashboard").status_code == 200
    assert client.get("/api/business").status_code == 200
    assert client.get("/api/auth/me").json()["authenticated"] is False
    assert client.get("/api/workspaces").status_code == 401


def test_account_builder_isolation_and_booking_visibility() -> None:
    email_a = f"owner-a-{uuid.uuid4().hex[:6]}@example.com"
    email_b = f"owner-b-{uuid.uuid4().hex[:6]}@example.com"
    client_a = TestClient(app)
    client_b = TestClient(app)
    try:
        # Register Owner A
        r_reg = client_a.post(
            "/api/auth/register",
            json={"email": email_a, "full_name": "Owner A", "password": "password123"},
        )
        assert r_reg.status_code == 200
        assert client_a.get("/api/auth/me").json()["authenticated"] is True

        # Duplicate email rejected
        r_dup = client_a.post(
            "/api/auth/register",
            json={"email": email_a, "full_name": "Dup", "password": "password123"},
        )
        assert r_dup.status_code == 400

        # Build custom receptionist workspace
        r_ws = client_a.post("/api/workspaces", json=_sample_workspace_payload("Test Smile Clinic", "clinic"))
        assert r_ws.status_code == 200
        ws = r_ws.json()["workspace"]
        ws_id = ws["id"]

        # Public guest API serves the custom business when ?workspace=<id> is passed
        pub = client_b.get(f"/api/business?workspace={ws_id}")
        assert pub.status_code == 200
        assert pub.json()["name"] == "Test Smile Clinic"
        assert pub.json()["business_id"] == ws_id

        # Register Owner B and confirm strict workspace isolation
        assert client_b.post(
            "/api/auth/register",
            json={"email": email_b, "full_name": "Owner B", "password": "password123"},
        ).status_code == 200
        assert client_b.get(f"/api/workspaces/{ws_id}").status_code == 403
        assert client_b.get(f"/api/workspaces/{ws_id}/appointments").status_code == 403

        # Book an appointment for Owner A's workspace directly via booking.book()
        tz = ZoneInfo("Asia/Kolkata")
        now = datetime.datetime(2026, 12, 21, 9, 0, tzinfo=tz)
        start = datetime.datetime(2026, 12, 21, 11, 0, tzinfo=tz)
        cfg = BusinessConfig.model_validate(ws["config"])
        res = book(cfg, "Dental Checkup", start, "Asha Rao", "9876543210", now)
        assert res.ok is True

        # Visible in Owner A's personal dashboard
        owner_appts = client_a.get(f"/api/workspaces/{ws_id}/appointments").json()["appointments"]
        assert any(a["id"] == res.appointment_id and a["business_id"] == ws_id for a in owner_appts)

        # Also visible in Admin Control Plane
        admin_appts = client_a.get("/api/admin/appointments").json()["appointments"]
        assert any(a["id"] == res.appointment_id and a["business_id"] == ws_id for a in admin_appts)

        # Owner A can cancel their booking
        r_cancel = client_a.post(f"/api/workspaces/{ws_id}/appointments/{res.appointment_id}/cancel")
        assert r_cancel.status_code == 200

        # Logout & login check
        assert client_a.post("/api/auth/logout").status_code == 200
        assert client_a.get("/api/auth/me").json()["authenticated"] is False
        assert client_a.post("/api/auth/login", json={"email": email_a, "password": "wrong"}).status_code == 401
        assert client_a.post("/api/auth/login", json={"email": email_a, "password": "password123"}).status_code == 200
    finally:
        _cleanup_email(email_a)
        _cleanup_email(email_b)
