"""One-command end-to-end verification for the Universal AI Voice Receptionist demo.

Checks Postgres/Supabase tables, overlap lock constraint, all web pages,
guest browsing, account signup, custom business builder, cross-owner isolation,
booking visibility in both /dashboard and /admin, and double-booking rejection.
Cleans up all synthetic test rows automatically.
"""
from __future__ import annotations

import datetime
import os
import sys
import uuid
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from receptionist.booking import book
from receptionist.config import BusinessConfig
from receptionist.db import get_connection
from receptionist.server import app


def _report(name: str, ok: bool, detail: str = "") -> bool:
    badge = "PASS" if ok else "FAIL"
    print(f"[{badge}] {name:<42} {detail}")
    return ok


def main() -> int:
    all_ok = True
    email_a = f"demo-a-{uuid.uuid4().hex[:6]}@example.com"
    email_b = f"demo-b-{uuid.uuid4().hex[:6]}@example.com"

    # 1. Database schema & overlap exclusion constraint
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                tables = {}
                for tbl in ("appointments", "call_history", "accounts", "workspaces"):
                    cur.execute("SELECT to_regclass(%s);", (f"public.{tbl}",))
                    tables[tbl] = cur.fetchone()[0] is not None
                cur.execute(
                    "SELECT 1 FROM pg_constraint WHERE conname = 'appointments_no_booked_overlap';"
                )
                has_constraint = cur.fetchone() is not None
        for tbl, exists in tables.items():
            all_ok &= _report(f"DB table '{tbl}' exists", exists)
        all_ok &= _report("Overlap exclusion constraint active", has_constraint)
    except Exception as exc:
        _report("Postgres / Supabase reachable", False, type(exc).__name__)
        return 1

    # 2. All web pages & guest API
    client_a = TestClient(app)
    client_b = TestClient(app)
    for route in ("/", "/auth", "/dashboard", "/admin", "/api/business"):
        resp = client_a.get(route)
        all_ok &= _report(f"GET {route}", resp.status_code == 200, f"HTTP {resp.status_code}")

    all_ok &= _report(
        "Guest blocked from /api/workspaces",
        client_a.get("/api/workspaces").status_code == 401,
    )

    try:
        # 3. Account signup & builder
        r_a = client_a.post(
            "/api/auth/register",
            json={"email": email_a, "full_name": "Demo Owner", "password": "password123"},
        )
        all_ok &= _report("Account registration (Owner A)", r_a.status_code == 200)

        payload = {
            "config": {
                "business": {
                    "name": "Demo Dental Studio",
                    "type": "clinic",
                    "timezone": "Asia/Kolkata",
                    "languages": ["en", "hi"],
                    "hours": {"mon-sat": "09:00-20:00", "sun": "10:00-18:00"},
                },
                "services": [{"name": "Consultation", "duration_minutes": 30, "price_inr": 500}],
                "faqs": [{"question": "Parking?", "answer": "Free street parking outside."}],
                "handoff_message": "Our desk will call you right back.",
                "tone": "Warm, concise, helpful.",
            },
            "voice_settings": {"pipeline": "gemini_live", "voice": "Aoede"},
        }
        r_ws = client_a.post("/api/workspaces", json=payload)
        ws = r_ws.json().get("workspace") if r_ws.status_code == 200 else None
        all_ok &= _report("Build custom receptionist workspace", ws is not None, ws["id"] if ws else "")
        if not ws:
            return 1
        ws_id = ws["id"]

        # 4. Guest shareable link resolves custom business
        pub = client_b.get(f"/api/business?workspace={ws_id}")
        all_ok &= _report(
            "Shareable guest API (?workspace=...)",
            pub.status_code == 200 and pub.json().get("name") == "Demo Dental Studio",
        )

        # 5. Cross-owner isolation
        client_b.post(
            "/api/auth/register",
            json={"email": email_b, "full_name": "Other Owner", "password": "password123"},
        )
        all_ok &= _report(
            "Cross-owner access blocked (403)",
            client_b.get(f"/api/workspaces/{ws_id}/appointments").status_code == 403,
        )

        # 6. Booking + double-booking rejection + dashboard/admin visibility
        tz = ZoneInfo("Asia/Kolkata")
        now = datetime.datetime(2026, 12, 22, 9, 0, tzinfo=tz)
        slot = datetime.datetime(2026, 12, 22, 11, 0, tzinfo=tz)
        cfg = BusinessConfig.model_validate(ws["config"])
        b1 = book(cfg, "Consultation", slot, "Riya Verma", "9876500001", now)
        b2 = book(cfg, "Consultation", slot, "Duplicate Caller", "9876500002", now)
        all_ok &= _report("First booking saved", b1.ok, f"id={b1.appointment_id}")
        all_ok &= _report("Double-booking rejected", not b2.ok and b2.error == "slot_taken", b2.error or "")

        dash_appts = client_a.get(f"/api/workspaces/{ws_id}/appointments").json().get("appointments", [])
        admin_appts = client_a.get("/api/admin/appointments").json().get("appointments", [])
        all_ok &= _report(
            "Booking visible in /dashboard",
            any(a["id"] == b1.appointment_id for a in dash_appts),
        )
        all_ok &= _report(
            "Booking visible in /admin",
            any(a["id"] == b1.appointment_id and a["business_id"] == ws_id for a in admin_appts),
        )
    finally:
        with get_connection() as conn:
            with conn.cursor() as cur:
                for email in (email_a, email_b):
                    cur.execute(
                        "SELECT id FROM workspaces WHERE owner_id IN (SELECT id FROM accounts WHERE email = %s);",
                        (email,),
                    )
                    for (wid,) in cur.fetchall():
                        cur.execute("DELETE FROM appointments WHERE business_id = %s;", (wid,))
                    cur.execute("DELETE FROM accounts WHERE email = %s;", (email,))
            conn.commit()

    print("\nDEMO VERIFICATION:", "ALL CHECKS PASSED" if all_ok else "SOME CHECKS FAILED")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
