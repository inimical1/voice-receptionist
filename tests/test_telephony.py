"""Tests for phone number provisioning helpers and the Twilio media bridge."""
from __future__ import annotations

import base64

import pytest

from receptionist import telephony
from receptionist.telephony import (
    _decode_mulaw_to_pcm16k,
    _encode_pcm16k_to_mulaw,
    build_voice_twiml,
    public_base_url,
    twilio_configured,
)


def test_twilio_not_configured_by_default(monkeypatch):
    monkeypatch.delenv("TWILIO_ACCOUNT_SID", raising=False)
    monkeypatch.delenv("TWILIO_AUTH_TOKEN", raising=False)
    assert twilio_configured() is False


@pytest.mark.anyio
async def test_provision_without_credentials_fails_cleanly(monkeypatch):
    monkeypatch.delenv("TWILIO_ACCOUNT_SID", raising=False)
    monkeypatch.delenv("TWILIO_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    with pytest.raises(RuntimeError) as exc:
        await telephony.provision_phone_number("ws-test-123")
    assert "Twilio" in str(exc.value)


def test_build_voice_twiml_points_at_media_stream():
    twiml = build_voice_twiml("ws-abc", "https://demo.example.com")
    assert "<Connect>" in twiml
    assert 'url="wss://demo.example.com/twilio/media?workspace=ws-abc"' in twiml


def test_public_base_url_strips_trailing_slash(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://demo.example.com/")
    assert public_base_url() == "https://demo.example.com"


def test_mulaw_roundtrip_audio_lengths():
    # 20 ms of 8 kHz PCM16 (320 bytes) -> 160 bytes mu-law -> 20 ms of 16 kHz PCM16 (640 bytes).
    pcm_8k = b"\x00\x10" * 160
    b64 = _encode_pcm16k_to_mulaw(pcm_8k)
    mulaw = base64.b64decode(b64)
    assert len(mulaw) == 160
    back = _decode_mulaw_to_pcm16k(b64)
    assert len(back) == 640
