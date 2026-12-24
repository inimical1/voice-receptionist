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
