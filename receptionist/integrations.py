"""External Calendar (Google Calendar, Calendly) and CRM (HubSpot, Webhook) booking sync."""
from __future__ import annotations

import datetime
import json
import logging
import os
from typing import Any

import httpx

from receptionist.db import get_connection
from receptionist.http_retry import request_with_retry

logger = logging.getLogger("receptionist.integrations")


def integration_status() -> dict[str, Any]:
    # Reports configured external Calendar & CRM integrations (never returns secret values).
    return {
        "google_calendar": {
            "configured": bool(os.environ.get("GOOGLE_CALENDAR_ACCESS_TOKEN", "").strip()),
            "calendar_id": os.environ.get("GOOGLE_CALENDAR_ID", "primary").strip() or "primary",
        },
        "calendly": {
            "configured": bool(os.environ.get("CALENDLY_API_KEY", "").strip()),
        },
        "hubspot": {
            "configured": bool(os.environ.get("HUBSPOT_API_KEY", "").strip()),
        },
        "calendar_webhook": {
            "configured": bool(os.environ.get("CALENDAR_WEBHOOK_URL", "").strip()),
        },
        "crm_webhook": {
            "configured": bool(os.environ.get("CRM_WEBHOOK_URL", "").strip()),
        },
    }


def _record_sync_log(
    appointment_id: int | None,
    business_id: str,
    provider: str,
    action: str,
    ok: bool,
    external_id: str | None = None,
    error: str | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    # Persists one integration sync attempt to Postgres integration_sync_log (best-effort).
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO integration_sync_log (
                        appointment_id, business_id, provider, action, ok, external_id, error, payload
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb);
                    """,
                    (
                        appointment_id,
                        business_id,
                        provider,
                        action,
                        ok,
                        external_id,
                        error,
                        json.dumps(payload or {}, default=str),
                    ),
                )
            conn.commit()
    except Exception:
        pass


def list_sync_logs(limit: int = 50) -> list[dict[str, Any]]:
    # Returns recent Calendar/CRM sync attempts from Postgres.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, appointment_id, business_id, provider, action, ok, external_id, error, created_at
                    FROM integration_sync_log
                    ORDER BY created_at DESC
                    LIMIT %s;
                    """,
                    (limit,),
                )
                rows = cur.fetchall()
        return [
            {
                "id": r[0],
                "appointment_id": r[1],
                "business_id": r[2],
                "provider": r[3],
                "action": r[4],
                "ok": bool(r[5]),
                "external_id": r[6],
                "error": r[7],
                "created_at": r[8].isoformat() if hasattr(r[8], "isoformat") else r[8],
            }
            for r in rows
        ]
    except Exception:
        return []


def _sync_google_calendar(
    action: str,
    appointment_id: int | None,
    business_id: str,
    service: str,
    start_iso: str,
    end_iso: str,
    customer_name: str,
    customer_phone: str,
    client: httpx.Client,
) -> dict[str, Any] | None:
    token = os.environ.get("GOOGLE_CALENDAR_ACCESS_TOKEN", "").strip()
    if not token:
        return None
    cal_id = os.environ.get("GOOGLE_CALENDAR_ID", "primary").strip() or "primary"
    url = f"https://www.googleapis.com/calendar/v3/calendars/{cal_id}/events"
    body = {
        "summary": f"{service} — {customer_name}",
        "description": f"Booked via Les AI Receptionist (business={business_id}, appt_id={appointment_id}, phone={customer_phone})",
        "start": {"dateTime": start_iso},
        "end": {"dateTime": end_iso},
    }
    try:
        resp = request_with_retry(
            client,
            "POST",
            url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=body,
            max_retries=2,
        )
        ok = 200 <= resp.status_code < 300
        ext_id = resp.json().get("id") if ok else None
        err = None if ok else f"HTTP {resp.status_code}: {resp.text[:160]}"
        _record_sync_log(appointment_id, business_id, "google_calendar", action, ok, ext_id, err, body)
        return {"provider": "google_calendar", "ok": ok, "external_id": ext_id, "error": err}
    except Exception as exc:
        err = str(exc)
        _record_sync_log(appointment_id, business_id, "google_calendar", action, False, None, err, body)
        return {"provider": "google_calendar", "ok": False, "external_id": None, "error": err}


def _sync_hubspot_crm(
    action: str,
    appointment_id: int | None,
    business_id: str,
    service: str,
    start_iso: str,
    customer_name: str,
    customer_phone: str,
    client: httpx.Client,
) -> dict[str, Any] | None:
    api_key = os.environ.get("HUBSPOT_API_KEY", "").strip()
    if not api_key:
        return None
    parts = customer_name.strip().split(None, 1)
    first = parts[0] if parts else customer_name
    last = parts[1] if len(parts) > 1 else ""
    url = "https://api.hubapi.com/crm/v3/objects/contacts"
    body = {
        "properties": {
            "firstname": first,
            "lastname": last,
            "phone": customer_phone,
            "lifecyclestage": "customer",
        }
    }
    try:
        resp = request_with_retry(
            client,
            "POST",
            url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=body,
            max_retries=2,
        )
        ok = resp.status_code in (200, 201, 409)  # 409 = contact already exists in HubSpot
        ext_id = resp.json().get("id") if resp.status_code in (200, 201) else None
        err = None if ok else f"HTTP {resp.status_code}: {resp.text[:160]}"
        _record_sync_log(appointment_id, business_id, "hubspot", action, ok, ext_id, err, body)
        return {"provider": "hubspot", "ok": ok, "external_id": ext_id, "error": err}
    except Exception as exc:
        err = str(exc)
        _record_sync_log(appointment_id, business_id, "hubspot", action, False, None, err, body)
        return {"provider": "hubspot", "ok": False, "external_id": None, "error": err}


def _sync_webhook(
    provider: str,
    env_var: str,
    action: str,
    appointment_id: int | None,
    business_id: str,
    event_payload: dict[str, Any],
    client: httpx.Client,
) -> dict[str, Any] | None:
    url = os.environ.get(env_var, "").strip()
    if not url:
        return None
    try:
        resp = request_with_retry(
            client,
            "POST",
            url,
            headers={"Content-Type": "application/json", "X-Les-Event": action},
            json=event_payload,
            max_retries=2,
        )
        ok = 200 <= resp.status_code < 300
        ext_id = None
        if ok:
            try:
                ext_id = str(resp.json().get("id") or "") or None
            except Exception:
                ext_id = None
        err = None if ok else f"HTTP {resp.status_code}: {resp.text[:160]}"
        _record_sync_log(appointment_id, business_id, provider, action, ok, ext_id, err, event_payload)
        return {"provider": provider, "ok": ok, "external_id": ext_id, "error": err}
    except Exception as exc:
        err = str(exc)
        _record_sync_log(appointment_id, business_id, provider, action, False, None, err, event_payload)
        return {"provider": provider, "ok": False, "external_id": None, "error": err}


def sync_booking_event(
    action: str,
    *,
    appointment_id: int | None,
    business_id: str,
    service: str = "",
    start_dt: datetime.datetime | None = None,
    end_dt: datetime.datetime | None = None,
    customer_name: str = "",
    customer_phone: str = "",
    http_client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    # Dispatches booking/cancel events to all configured external Calendar & CRM integrations.
    status = integration_status()
    if not any(v["configured"] for v in status.values()):
        return []

    start_iso = start_dt.isoformat() if start_dt else ""
    end_iso = end_dt.isoformat() if end_dt else ""
    event_payload = {
        "event": action,
        "appointment_id": appointment_id,
        "business_id": business_id,
        "service": service,
        "start": start_iso,
        "end": end_iso,
        "customer_name": customer_name,
        "customer_phone": customer_phone,
    }
    results: list[dict[str, Any]] = []
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=8.0)
    try:
        if action == "appointment.booked":
            gcal = _sync_google_calendar(
                action, appointment_id, business_id, service, start_iso, end_iso, customer_name, customer_phone, client
            )
            if gcal is not None:
                results.append(gcal)
            hs = _sync_hubspot_crm(
                action, appointment_id, business_id, service, start_iso, customer_name, customer_phone, client
            )
            if hs is not None:
                results.append(hs)
        for prov, env_name in (("calendar_webhook", "CALENDAR_WEBHOOK_URL"), ("crm_webhook", "CRM_WEBHOOK_URL")):
            wh = _sync_webhook(prov, env_name, action, appointment_id, business_id, event_payload, client)
            if wh is not None:
                results.append(wh)
    finally:
        if own_client:
            client.close()
    return results
