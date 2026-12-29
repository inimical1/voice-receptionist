"""Deepgram fast STT (nova-3 REST + WebSocket streaming) and TTS (aura-asteria-en) adapters."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlencode

import httpx
import websockets

from receptionist.http_retry import async_request_with_retry
from receptionist.stt import BaseSTT, pcm_to_wav
from receptionist.tts import BaseTTS

logger = logging.getLogger("receptionist.deepgram")

DEEPGRAM_STT_URL = "https://api.deepgram.com/v1/listen"
DEEPGRAM_STT_WS_URL = "wss://api.deepgram.com/v1/listen"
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
        resp = await async_request_with_retry(
            self._get_client(), "POST", DEEPGRAM_STT_URL, params=params, headers=headers, content=wav_data
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Deepgram STT failed ({resp.status_code}): {resp.text[:200]}")
        data = resp.json()
        channel = ((data.get("results") or {}).get("channels") or [{}])[0]
        alt = (channel.get("alternatives") or [{}])[0]
        self.last_language = channel.get("detected_language") or language_code or "en"
        return str(alt.get("transcript", "")).strip()


class DeepgramStreamingSTT(DeepgramSTT):
    """Real-time WebSocket streaming STT client for Deepgram Nova (linear16 16 kHz)."""

    supports_streaming: bool = True

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "nova-3",
        endpointing_ms: int = 300,
    ) -> None:
        super().__init__(api_key=api_key, model=model)
        self.endpointing_ms = endpointing_ms
        self._ws: Any = None
        self._recv_task: asyncio.Task | None = None
        self._final_segments: list[str] = []
        self._interim_text: str = ""
        self._finalize_event = asyncio.Event()
        self._stream_open = False

    def _build_ws_url(self, language_code: str | None = None) -> str:
        params: dict[str, Any] = {
            "model": self.model,
            "encoding": "linear16",
            "sample_rate": "16000",
            "channels": "1",
            "interim_results": "true",
            "smart_format": "true",
            "endpointing": str(self.endpointing_ms),
        }
        if language_code:
            params["language"] = language_code
        else:
            params["language"] = "multi"
        return f"{DEEPGRAM_STT_WS_URL}?{urlencode(params)}"

    async def start_stream(self, language_code: str | None = None) -> None:
        # Opens a live WebSocket stream to Deepgram for real-time audio chunk transcription.
        await self._close_stream()
        self._final_segments = []
        self._interim_text = ""
        self._finalize_event = asyncio.Event()
        if not self.api_key:
            return
        url = self._build_ws_url(language_code)
        try:
            self._ws = await websockets.connect(
                url,
                additional_headers={"Authorization": f"Token {self.api_key}"},
                open_timeout=5.0,
            )
            self._stream_open = True
            self._recv_task = asyncio.create_task(self._recv_loop())
        except Exception as exc:
            logger.warning("Deepgram streaming WS connect failed, will fall back to REST: %s", exc)
            self._ws = None
            self._stream_open = False

    async def _recv_loop(self) -> None:
        # Collects interim and final transcript fragments from Deepgram live WebSocket.
        try:
            async for raw in self._ws:
                data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
                msg_type = data.get("type")
                if msg_type == "Results":
                    channel = data.get("channel") or {}
                    alts = channel.get("alternatives") or [{}]
                    transcript = str(alts[0].get("transcript") or "").strip()
                    detected = channel.get("detected_language") or alts[0].get("languages", [None])[0]
                    if detected:
                        self.last_language = str(detected)
                    if data.get("is_final"):
                        if transcript:
                            self._final_segments.append(transcript)
                        self._interim_text = ""
                        if data.get("from_finalize"):
                            self._finalize_event.set()
                    else:
                        self._interim_text = transcript
                elif msg_type == "Metadata":
                    self._finalize_event.set()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug("Deepgram streaming recv ended: %s", exc)
        finally:
            self._stream_open = False
            self._finalize_event.set()

    async def feed_audio(self, pcm_bytes: bytes) -> str:
        # Streams a raw 16 kHz PCM16 frame to Deepgram and returns the current partial transcript.
        if self._ws is not None and self._stream_open:
            try:
                await self._ws.send(pcm_bytes)
            except Exception as exc:
                logger.debug("Deepgram streaming send failed: %s", exc)
                self._stream_open = False
        return self.get_partial_transcript()

    def get_partial_transcript(self) -> str:
        # Returns concatenated final segments + live interim transcript for semantic endpointing.
        parts = list(self._final_segments)
        if self._interim_text:
            parts.append(self._interim_text)
        return " ".join(parts).strip()

    async def finish_stream(self, fallback_pcm: bytes | None = None) -> str:
        # Sends Finalize to flush pending tokens, waits briefly, and falls back to REST if empty.
        if self._ws is not None and self._stream_open:
            try:
                await self._ws.send(json.dumps({"type": "Finalize"}))
                try:
                    await asyncio.wait_for(self._finalize_event.wait(), timeout=0.6)
                except asyncio.TimeoutError:
                    pass
                await self._ws.send(json.dumps({"type": "CloseStream"}))
            except Exception:
                pass
        transcript = self.get_partial_transcript()
        await self._close_stream()
        if not transcript and fallback_pcm:
            return await self.transcribe(fallback_pcm)
        return transcript

    async def _close_stream(self) -> None:
        self._stream_open = False
        if self._recv_task and not self._recv_task.done():
            self._recv_task.cancel()
            try:
                await self._recv_task
            except (asyncio.CancelledError, Exception):
                pass
        self._recv_task = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def aclose(self) -> None:
        await self._close_stream()
        await super().aclose()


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
