"""Text-to-Speech (TTS) audio synthesis interface with streaming chunk support."""
import base64
import io
import math
import os
import struct
import wave
from collections.abc import AsyncIterator
from typing import Any

import httpx

from receptionist.http_retry import async_request_with_retry


def generate_synthetic_pcm_chunks(duration_ms: int = 400, chunk_ms: int = 20) -> list[bytes]:
    # Synthesizes audible 16kHz 16-bit PCM chunks as an offline test fallback.
    sample_rate = 16000
    chunk_samples = int(sample_rate * (chunk_ms / 1000.0))
    total_samples = int(sample_rate * (duration_ms / 1000.0))
    frequency = 440.0

    all_samples = []
    for i in range(total_samples):
        env = min(1.0, i / 200.0, (total_samples - i) / 200.0)
        t = i / sample_rate
        val = int(env * 6000.0 * math.sin(2 * math.pi * frequency * t))
        all_samples.append(val)

    pcm_data = struct.pack(f"<{len(all_samples)}h", *all_samples)
    bytes_per_chunk = chunk_samples * 2
    chunks = [pcm_data[i : i + bytes_per_chunk] for i in range(0, len(pcm_data), bytes_per_chunk)]
    return chunks


class BaseTTS:
    async def synthesize(self, text: str, language: str = "en") -> AsyncIterator[bytes]:
        # Generates an asynchronous stream of 16kHz 16-bit linear PCM audio chunks.
        raise NotImplementedError
        yield b""


class MockTTS(BaseTTS):
    def __init__(self, duration_per_word_ms: int = 100) -> None:
        # Initializes mock synthesizer with configurable speech speed.
        self.duration_per_word_ms = duration_per_word_ms

    async def synthesize(self, text: str, language: str = "en") -> AsyncIterator[bytes]:
        # Yields simulated 16kHz PCM chunks for testing without making external API calls.
        word_count = max(1, len(text.split()))
        total_duration = min(2000, word_count * self.duration_per_word_ms)
        chunks = generate_synthetic_pcm_chunks(duration_ms=total_duration, chunk_ms=20)
        for chunk in chunks:
            yield chunk


class SarvamTTS(BaseTTS):
    def __init__(self, api_key: str | None = None, model: str = "bulbul:v3", speaker: str | None = None) -> None:
        # Initializes Sarvam TTS client using live settings.yaml speaker and keep-alive pool.
        live_speaker = "priya"
        if speaker is None:
            try:
                from receptionist.settings_store import load_settings
                live_speaker = str(load_settings().get("tts_speaker") or "priya")
            except Exception:
                pass
        self.api_key = api_key or os.environ.get("SARVAM_API_KEY", "") or os.environ.get("LLM_API_KEY", "")
        self.model = model
        self.speaker = speaker or os.environ.get("SARVAM_SPEAKER", "") or live_speaker
        self.endpoint = "https://api.sarvam.ai/text-to-speech"
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        # Lazily creates and reuses a keep-alive AsyncClient (HTTP/1.1).
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=20.0,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=60.0),
            )
        return self._client

    async def warm_up(self) -> None:
        # Pre-opens DNS/TCP/TLS connection without consuming TTS credits.
        try:
            await self._get_client().head("https://api.sarvam.ai", timeout=5.0)
        except httpx.HTTPError:
            pass

    async def aclose(self) -> None:
        # Closes the shared HTTP client if open.
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def synthesize(self, text: str, language: str = "en") -> AsyncIterator[bytes]:
        # Calls Sarvam AI text-to-speech API and streams back decoded audio frames.
        if not self.api_key:
            raise RuntimeError("SARVAM_API_KEY is not configured.")

        headers = {
            "api-subscription-key": self.api_key,
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        raw_lang = (language or "en").strip().lower()
        if raw_lang in ("en", "en-in", "en-us"):
            lang_code = "en-IN"
        elif raw_lang in ("hi", "hi-in"):
            lang_code = "hi-IN"
        elif raw_lang in ("ta", "ta-in"):
            lang_code = "ta-IN"
        elif "-" in language:
            lang_code = language
        else:
            lang_code = "en-IN"
        payload: dict[str, Any] = {
            "text": text,
            "target_language_code": lang_code,
            "speaker": self.speaker,
            "model": self.model,
            "speech_sample_rate": 16000,
        }

        client = self._get_client()
        resp = await async_request_with_retry(client, "POST", self.endpoint, headers=headers, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"Sarvam TTS failed with {resp.status_code}: {resp.text}")
        data = resp.json()

        audio_b64 = data.get("audios", [""])[0]
        if not audio_b64:
            return

        raw_bytes = base64.b64decode(audio_b64)
        try:
            with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
                pcm_bytes = wf.readframes(wf.getnframes())
        except Exception:
            pcm_bytes = raw_bytes[44:] if raw_bytes[:4] == b"RIFF" else raw_bytes

        chunk_size = 640
        for i in range(0, len(pcm_bytes), chunk_size):
            yield pcm_bytes[i : i + chunk_size]


class OpenAITTS(BaseTTS):
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str = "tts-1",
        voice: str = "alloy",
    ) -> None:
        # Initializes OpenAI-compatible streaming speech synthesis client.
        self.api_key = api_key or os.environ.get("LLM_API_KEY", "")
        base = (base_url or os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.endpoint = f"{base}/audio/speech"
        self.model = model
        self.voice = voice

    async def synthesize(self, text: str, language: str = "en") -> AsyncIterator[bytes]:
        # Streams raw 16kHz PCM audio bytes directly from OpenAI speech endpoint.
        if not self.api_key:
            raise RuntimeError("LLM_API_KEY is not configured.")

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "input": text,
            "voice": self.voice,
            "response_format": "pcm",
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            async with client.stream("POST", self.endpoint, headers=headers, json=payload) as response:
                response.raise_for_status()
                chunk_size = 640
                buf = bytearray()
                async for chunk in response.aiter_bytes():
                    buf.extend(chunk)
                    while len(buf) >= chunk_size:
                        yield bytes(buf[:chunk_size])
                        del buf[:chunk_size]
                if buf:
                    yield bytes(buf)


def get_tts_provider(preferred: str | None = None) -> BaseTTS:
    # Selects the best available TTS provider based on configuration and environment keys.
    pref = (preferred or os.environ.get("TTS_PROVIDER", "")).lower()
    is_sarvam_base = "sarvam" in os.environ.get("LLM_BASE_URL", "").lower()
    sarvam_key = os.environ.get("SARVAM_API_KEY") or (os.environ.get("LLM_API_KEY") if is_sarvam_base else None)

    if pref == "sarvam" or (not pref and sarvam_key):
        return SarvamTTS(api_key=sarvam_key)
    if pref == "openai" or (not pref and os.environ.get("LLM_API_KEY") and not is_sarvam_base):
        return OpenAITTS()
    return MockTTS()
