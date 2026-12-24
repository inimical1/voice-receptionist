"""Optional Asterisk ARI (REST Interface) health probe for the PBX topology node."""
from __future__ import annotations

import os
from typing import Any

import httpx


def ari_configured() -> bool:
    # True when the ARI endpoint and credentials are provided via environment.
    return bool(
        os.environ.get("ASTERISK_ARI_URL", "").strip()
        and os.environ.get("ASTERISK_ARI_USERNAME", "").strip()
        and os.environ.get("ASTERISK_ARI_PASSWORD", "").strip()
    )


def ari_base_url() -> str:
    # Returns the configured ARI base URL without a trailing slash.
    return os.environ.get("ASTERISK_ARI_URL", "http://127.0.0.1:8088").rstrip("/")


def _ari_auth() -> tuple[str, str]:
    # Builds the Basic auth tuple for ARI requests.
    return (
        os.environ.get("ASTERISK_ARI_USERNAME", "les").strip(),
        os.environ.get("ASTERISK_ARI_PASSWORD", "").strip(),
    )


def probe_ari(timeout: float = 0.8) -> dict[str, Any]:
    # Probes ARI for reachability and live channel count; never raises.
    if not ari_configured():
        return {"ok": False, "configured": False, "active_calls": 0, "error": "not_configured"}
    base = ari_base_url()
    try:
        info = httpx.get(f"{base}/ari/asterisk/info", auth=_ari_auth(), timeout=timeout)
        if info.status_code >= 400:
            return {
                "ok": False,
                "configured": True,
                "active_calls": 0,
                "error": f"HTTP {info.status_code}",
            }
        channels = httpx.get(f"{base}/ari/channels", auth=_ari_auth(), timeout=timeout)
        count = len(channels.json()) if channels.status_code < 400 else 0
        payload = info.json() if info.headers.get("content-type", "").startswith("application/json") else {}
        return {
            "ok": True,
            "configured": True,
            "active_calls": count,
            "version": str(payload.get("system", {}).get("version", "")),
        }
    except Exception as exc:
        return {"ok": False, "configured": True, "active_calls": 0, "error": type(exc).__name__}


def _ari_request(method: str, path: str, timeout: float = 1.5) -> tuple[bool, int, Any]:
    # Performs an authenticated ARI REST call and returns (ok, status, parsed_json_or_none).
    if not ari_configured():
        return False, 0, None
    url = f"{ari_base_url()}{path}"
    try:
        resp = httpx.request(method, url, auth=_ari_auth(), timeout=timeout)
        payload = None
        if resp.headers.get("content-type", "").startswith("application/json"):
            try:
                payload = resp.json()
            except Exception:
                payload = None
        return resp.status_code < 400, resp.status_code, payload
    except Exception:
        return False, 0, None


def list_channels(timeout: float = 1.0) -> list[dict[str, Any]]:
    # Returns active ARI channels (empty list when ARI is unavailable).
    ok, _status, payload = _ari_request("GET", "/ari/channels", timeout=timeout)
    if not ok or not isinstance(payload, list):
        return []
    return [c for c in payload if isinstance(c, dict)]


def find_channel_by_call_uuid(call_uuid: str) -> dict[str, Any] | None:
    # Matches an ARI channel by the LES_CALL_UUID channel variable set in the dialplan.
    target = str(call_uuid or "").strip()
    if not target:
        return None
    for channel in list_channels():
        vars_map = channel.get("channelvars") or {}
        if str(vars_map.get("LES_CALL_UUID", "")) == target:
            return channel
        if str(channel.get("name", "")) == target or str(channel.get("id", "")) == target:
            return channel
    return None


def transfer_channel(channel_id: str, extension: str) -> dict[str, Any]:
    # Redirects a live channel to a PJSIP extension via ARI.
    ext = str(extension or "").strip()
    if not channel_id or not ext:
        return {"ok": False, "error": "invalid_arguments"}
    endpoint = f"PJSIP/{ext}"
    ok, status, _ = _ari_request("POST", f"/ari/channels/{channel_id}/redirect?endpoint={endpoint}")
    if ok:
        return {"ok": True, "channel_id": channel_id, "extension": ext}
    return {"ok": False, "error": f"ari_redirect_failed", "status": status}


def hangup_channel(channel_id: str) -> dict[str, Any]:
    # Hangs up a live channel via ARI.
    if not channel_id:
        return {"ok": False, "error": "invalid_arguments"}
    ok, status, _ = _ari_request("DELETE", f"/ari/channels/{channel_id}")
    return {"ok": ok, "status": status}


def endpoint_state(extension: str) -> dict[str, Any]:
    # Returns ARI endpoint availability/state for a PJSIP extension.
    ext = str(extension or "").strip()
    if not ext:
        return {"ok": False, "error": "invalid_arguments"}
    ok, status, payload = _ari_request("GET", f"/ari/endpoints/PJSIP/{ext}")
    if not ok or not isinstance(payload, dict):
        return {"ok": False, "status": status, "state": "unknown"}
    state = str(payload.get("state", "unknown")).lower()
    return {
        "ok": True,
        "extension": ext,
        "state": state,
        "available": state in {"online", "available", "inuse", "ringing"},
        "channel_ids": payload.get("channel_ids") or [],
    }


def send_dtmf(channel_id: str, digits: str) -> dict[str, Any]:
    # Sends DTMF digits to a channel (e.g. entering an extension on a phone tree).
    if not channel_id or not digits:
        return {"ok": False, "error": "invalid_arguments"}
    ok, status, _ = _ari_request("POST", f"/ari/channels/{channel_id}/dtmf?dtmf={digits}")
    return {"ok": ok, "status": status}
