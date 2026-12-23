"""Deepgram fast STT (nova-3) and TTS (aura-asteria-en) adapters with keep-alive pooling."""
from __future__ import annotations

import os
from collections.abc import AsyncIterator

import httpx

from receptionist.stt import BaseSTT, pcm_to_wav
from receptionist.tts import BaseTTS

DEEPGRAM_STT_URL = "https://api.deepgram.com/v1/listen"
DEEPGRAM_TTS_URL = "https://api.deepgram.com/v1/speak"


class DeepgramSTT(BaseSTT):
    """Deepgram REST speech-to-text client using reusable keep-alive HTTP pooling."""

    def __init__(self, api_key: str | None = None, model: str = "nova-3") -> None:
        self.api_key = (api_key or os.environ.get("DEEPGRAM_API_KEY", "")).strip()
        self.model = model
        self.last_language: str | None = None
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        # Lazily creates and reuses a keep-alive AsyncClient.
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=15.0,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=60.0),
            )
        return self._client

    async def warm_up(self) -> None:
        # Pre-opens DNS/TCP/TLS connection without consuming credits.
        try:
            await self._get_client().head("https://api.deepgram.com", timeout=5.0)
        except httpx.HTTPError:
            pass

    async def aclose(self) -> None:
        # Closes the shared HTTP client if open.
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def transcribe(self, pcm_bytes: bytes, language_code: str | None = None) -> str:
        # Posts WAV-wrapped 16 kHz PCM audio to Deepgram nova-3 with language detection.
        if not self.api_key:
            raise RuntimeError("DEEPGRAM_API_KEY is not configured.")
        wav_data = pcm_to_wav(pcm_bytes)
        params = {"model": self.model, "smart_format": "true"}
        if language_code:
            params["language"] = language_code
        else:
            params["detect_language"] = "true"

        headers = {"Authorization": f"Token {self.api_key}", "Content-Type": "audio/wav"}
        resp = await self._get_client().post(DEEPGRAM_STT_URL, params=params, headers=headers, content=wav_data)
        if resp.status_code >= 400:
            raise RuntimeError(f"Deepgram STT failed ({resp.status_code}): {resp.text[:200]}")
        data = resp.json()
        channel = ((data.get("results") or {}).get("channels") or [{}])[0]
        alt = (channel.get("alternatives") or [{}])[0]
        self.last_language = channel.get("detected_language") or language_code or "en"
        return str(alt.get("transcript", "")).strip()


class DeepgramTTS(BaseTTS):
    """Deepgram Aura TTS client streaming raw headerless 16 kHz PCM16 frames."""

    def __init__(self, api_key: str | None = None, model: str = "aura-asteria-en") -> None:
        self.api_key = (api_key or os.environ.get("DEEPGRAM_API_KEY", "")).strip()
        self.model = model
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        # Lazily creates and reuses a keep-alive AsyncClient.
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=20.0,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=60.0),
            )
        return self._client

    async def warm_up(self) -> None:
        # Pre-opens DNS/TCP/TLS connection without consuming credits.
        try:
            await self._get_client().head("https://api.deepgram.com", timeout=5.0)
        except httpx.HTTPError:
            pass

    async def aclose(self) -> None:
        # Closes the shared HTTP client if open.
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def synthesize(self, text: str, language: str = "en") -> AsyncIterator[bytes]:
        # Streams raw 16 kHz linear16 PCM chunks from Deepgram Aura TTS.
        if not text:
            return
        if not self.api_key:
            raise RuntimeError("DEEPGRAM_API_KEY is not configured.")
        params = {
            "model": self.model,
            "encoding": "linear16",
            "sample_rate": "16000",
            "container": "none",
        }
        headers = {"Authorization": f"Token {self.api_key}", "Content-Type": "application/json"}
        client = self._get_client()
        async with client.stream("POST", DEEPGRAM_TTS_URL, params=params, headers=headers, json={"text": text}) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="ignore")
                raise RuntimeError(f"Deepgram TTS failed ({resp.status_code}): {body[:200]}")
            chunk_size = 640
            buf = bytearray()
            async for chunk in resp.aiter_bytes():
                buf.extend(chunk)
                while len(buf) >= chunk_size:
                    yield bytes(buf[:chunk_size])
                    del buf[:chunk_size]
            if buf:
                yield bytes(buf)
