"""Real phone number provisioning per business workspace via Twilio.

When TWILIO_ACCOUNT_SID + TWILIO_AUTH_TOKEN are set, `provision_phone_number`
buys a real local number and points its voice webhook at this server's Twilio
bridge (`/twilio/voice`). Without Twilio credentials it fails cleanly with a
clear message instead of pretending to provision.

Inbound calls hit `/twilio/voice`, which returns TwiML that opens a Media
Streams WebSocket (`/twilio/media`) bridged to a per-workspace voice session.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from typing import Any
from xml.sax.saxutils import escape

import httpx
import numpy as np

from receptionist.config import BusinessConfig
from receptionist.db import get_connection
from receptionist.session_factory import create_call_session
from receptionist.workspaces import get_workspace_by_id

logger = logging.getLogger("receptionist.telephony")

TWILIO_API_BASE = "https://api.twilio.com/2010-04-01"


def twilio_configured() -> bool:
    # True when Twilio credentials and a public webhook base URL are configured.
    return bool(
        os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
        and os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
    )


def public_base_url() -> str:
    # Public HTTPS base URL Twilio should call back (e.g. ngrok URL).
    return os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")


def _twilio_auth() -> tuple[str, str]:
    return (
        os.environ.get("TWILIO_ACCOUNT_SID", "").strip(),
        os.environ.get("TWILIO_AUTH_TOKEN", "").strip(),
    )


def list_owned_numbers(workspace_id: str) -> list[dict[str, Any]]:
    # Lists phone numbers provisioned for a workspace.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, workspace_id, e164, provider, provider_sid, status, created_at
                    FROM phone_numbers
                    WHERE workspace_id = %s
                    ORDER BY created_at DESC;
                    """,
                    (workspace_id,),
                )
                rows = cur.fetchall()
        return [
            {
                "id": r[0],
                "workspace_id": r[1],
                "e164": r[2],
                "provider": r[3],
                "provider_sid": r[4],
                "status": r[5],
                "created_at": r[6].isoformat() if hasattr(r[6], "isoformat") else r[6],
            }
            for r in rows
        ]
    except Exception:
        return []


def _find_workspace_by_number(e164: str) -> dict[str, Any] | None:
    # Resolves which workspace owns an inbound Twilio "To" number.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT workspace_id FROM phone_numbers WHERE e164 = %s LIMIT 1;", (e164,))
                row = cur.fetchone()
        if not row:
            return None
        return get_workspace_by_id(row[0])
    except Exception:
        return None


async def provision_phone_number(workspace_id: str, area_code: str | None = None) -> dict[str, Any]:
    # Buys a Twilio local number, points its voice webhook at /twilio/voice, and stores it.
    if not twilio_configured():
        raise RuntimeError(
            "Phone numbers need Twilio. Set TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN in .env "
            "and restart the server."
        )
    base = public_base_url()
    if not base:
        raise RuntimeError(
            "Set PUBLIC_BASE_URL to your public HTTPS URL (e.g. an ngrok tunnel) so Twilio can "
            "reach /twilio/voice."
        )

    sid, token = _twilio_auth()
    auth = (sid, token)
    async with httpx.AsyncClient(timeout=20.0) as client:
        # 1. Find an available local number.
        search_params: dict[str, str] = {"VoiceEnabled": "true", "Limit": "5"}
        if area_code and area_code.strip().isdigit():
            search_params["AreaCode"] = area_code.strip()
        avail = await client.get(f"{TWILIO_API_BASE}/Accounts/{sid}/AvailablePhoneNumbers/US/Local.json", params=search_params, auth=auth)
        if avail.status_code >= 400:
            raise RuntimeError(f"Twilio number search failed ({avail.status_code}): {avail.text[:200]}")
        candidates = avail.json().get("available_phone_numbers") or []
        if not candidates:
            raise RuntimeError("No Twilio phone numbers are available for that area code right now.")
        phone = candidates[0]["phone_number"]

        # 2. Purchase it and attach the voice webhook.
        buy = await client.post(
            f"{TWILIO_API_BASE}/Accounts/{sid}/IncomingPhoneNumbers.json",
            data={"PhoneNumber": phone, "VoiceUrl": f"{base}/twilio/voice", "VoiceMethod": "POST"},
            auth=auth,
        )
        if buy.status_code >= 400:
            raise RuntimeError(f"Twilio number purchase failed ({buy.status_code}): {buy.text[:200]}")
        bought = buy.json()

    # 3. Persist ownership.
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO phone_numbers (workspace_id, e164, provider, provider_sid, status)
                VALUES (%s, %s, 'twilio', %s, 'active')
                RETURNING id, workspace_id, e164, provider, provider_sid, status, created_at;
                """,
                (workspace_id, bought.get("phone_number", phone), bought.get("sid")),
            )
            row = cur.fetchone()
        conn.commit()
    return {
        "id": row[0],
        "workspace_id": row[1],
        "e164": row[2],
        "provider": row[3],
        "provider_sid": row[4],
        "status": row[5],
        "created_at": row[6].isoformat() if hasattr(row[6], "isoformat") else row[6],
    }


def build_voice_twiml(workspace_id: str, base_url: str) -> str:
    # TwiML that opens a bidirectional Media Stream to /twilio/media for this workspace.
    ws_url = f"{base_url.replace('https://', 'wss://').replace('http://', 'ws://')}/twilio/media?workspace={escape(workspace_id)}"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<Response>\n"
        "  <Connect>\n"
        f'    <Stream url="{ws_url}" />\n'
        "  </Connect>\n"
        "</Response>"
    )


def resolve_workspace_for_twilio(to_number: str | None, workspace: str | None) -> tuple[str | None, dict[str, Any] | None]:
    # Resolves (workspace_id, workspace_row) from an inbound To number or explicit query param.
    if workspace:
        ws = get_workspace_by_id(workspace)
        if ws:
            return workspace, ws
    if to_number:
        ws = _find_workspace_by_number(to_number.strip())
        if ws:
            return ws["id"], ws
    return None, None


# --- Twilio Media Streams audio bridge -------------------------------------
# Twilio sends 8 kHz mu-law mono frames (20 ms = 160 bytes) base64-encoded.
# The voice session works in 16 kHz linear PCM16 (20 ms = 640 bytes).

def _decode_mulaw_to_pcm16k(payload_b64: str) -> bytes:
    # Decodes Twilio base64 mu-law 8 kHz audio into 16 kHz PCM16 bytes.
    import audioop

    mulaw = base64.b64decode(payload_b64)
    pcm_8k = audioop.ulaw2lin(mulaw, 2)
    return _resample_8k_to_16k(pcm_8k)


def _encode_pcm16k_to_mulaw(pcm: bytes) -> str:
    # Encodes 8 kHz PCM16 bytes to base64 mu-law for Twilio.
    import audioop

    mulaw = audioop.lin2ulaw(pcm, 2)
    return base64.b64encode(mulaw).decode("ascii")


def _resample_8k_to_16k(pcm_8k: bytes) -> bytes:
    if len(pcm_8k) < 2:
        return b""
    samples = np.frombuffer(pcm_8k, dtype=np.int16).astype(np.float32)
    n = len(samples)
    if n == 1:
        return np.repeat(samples, 2).astype(np.int16).tobytes()
    out = np.empty(n * 2, dtype=np.float32)
    out[0::2] = samples
    out[1:-1:2] = 0.5 * (samples[:-1] + samples[1:])
    out[-1] = samples[-1]
    return np.clip(out, -32768.0, 32767.0).astype(np.int16).tobytes()


def _resample_16k_to_8k(pcm_16k: bytes) -> bytes:
    if len(pcm_16k) < 4:
        return b""
    samples = np.frombuffer(pcm_16k, dtype=np.int16).astype(np.float32)
    usable = (len(samples) // 2) * 2
    averaged = 0.5 * (samples[:usable:2] + samples[1:usable:2])
    return np.clip(averaged, -32768.0, 32767.0).astype(np.int16).tobytes()


class TwilioMediaBridge:
    """Adapts a voice session to a Twilio Media Streams WebSocket."""

    def __init__(self, websocket: Any, stream_sid: str) -> None:
        self.websocket = websocket
        self.stream_sid = stream_sid
        self._out_buf = bytearray()

    async def send_json(self, data: dict[str, Any]) -> None:
        # No UI in a phone call; keep the control messages minimal.
        if data.get("type") == "interrupt":
            self._out_buf.clear()

    async def send_bytes(self, data: bytes) -> None:
        # Sends 16 kHz PCM audio to Twilio as 8 kHz mu-law media messages in 20 ms frames.
        if not self.stream_sid:
            return
        self._out_buf.extend(_resample_16k_to_8k(data))
        while len(self._out_buf) >= 320:  # 20 ms of 8 kHz PCM16 = 160 samples
            frame = bytes(self._out_buf[:320])
            del self._out_buf[:320]
            payload = _encode_pcm16k_to_mulaw(frame)
            try:
                await self.websocket.send_text(
                    json.dumps({"event": "media", "streamSid": self.stream_sid, "media": {"payload": payload}})
                )
            except Exception:
                return


async def run_twilio_media_session(websocket: Any, config: BusinessConfig, voice_settings: dict[str, Any] | None = None) -> None:
    # Bridges a Twilio Media Streams WebSocket to a voice session for one inbound phone call.
    stream_sid = ""
    bridge = TwilioMediaBridge(websocket, stream_sid)
    orchestrator = create_call_session(bridge, config, transport_name="twilio", voice_settings=voice_settings or {})
    asyncio.create_task(orchestrator.warm_up())
    in_buf = bytearray()

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            event = msg.get("event")
            if event == "start":
                stream_sid = str((msg.get("start") or {}).get("streamSid") or "")
                bridge.stream_sid = stream_sid
                logger.info("Twilio media stream started: %s", stream_sid)
            elif event == "media":
                payload = str((msg.get("media") or {}).get("payload") or "")
                if not payload:
                    continue
                in_buf.extend(_decode_mulaw_to_pcm16k(payload))
                while len(in_buf) >= 640:
                    frame = bytes(in_buf[:640])
                    del in_buf[:640]
                    await orchestrator.handle_binary_frame(frame)
            elif event == "stop":
                break
    except Exception as exc:
        logger.warning("Twilio media stream ended: %s", exc)
    finally:
        await orchestrator.close()
