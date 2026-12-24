"""Local/offline AI stack adapters (Whisper STT, Ollama LLM, Piper TTS) with readiness probes."""
from __future__ import annotations

import io
import os
import socket
import wave
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlparse

import httpx

from receptionist.llm import LLMClient
from receptionist.stt import BaseSTT, pcm_to_wav
from receptionist.tts import BaseTTS

DEFAULT_LOCAL_STT_URL = "http://127.0.0.1:8081/inference"
DEFAULT_LOCAL_LLM_URL = "http://127.0.0.1:11434/v1"
DEFAULT_LOCAL_TTS_URL = "http://127.0.0.1:5002"
DEFAULT_LOCAL_STT_MODEL = "base.en"
DEFAULT_LOCAL_LLM_MODEL = "qwen2.5:0.5b-instruct"
DEFAULT_LOCAL_TTS_MODEL = "en_US-amy-medium"


def local_endpoints() -> dict[str, str]:
    # Resolves local AI service endpoints and model names from settings and environment.
    from receptionist.settings_store import load_settings

    settings = load_settings()
    return {
        "stt_url": (os.environ.get("LOCAL_STT_URL") or str(settings.get("local_stt_url") or DEFAULT_LOCAL_STT_URL)).rstrip("/"),
        "stt_model": os.environ.get("LOCAL_STT_MODEL") or str(settings.get("local_stt_model") or DEFAULT_LOCAL_STT_MODEL),
        "llm_url": (os.environ.get("LOCAL_LLM_URL") or str(settings.get("local_llm_url") or DEFAULT_LOCAL_LLM_URL)).rstrip("/"),
        "llm_model": os.environ.get("LOCAL_LLM_MODEL") or str(settings.get("local_llm_model") or DEFAULT_LOCAL_LLM_MODEL),
        "tts_url": (os.environ.get("LOCAL_TTS_URL") or str(settings.get("local_tts_url") or DEFAULT_LOCAL_TTS_URL)).rstrip("/"),
        "tts_model": os.environ.get("LOCAL_TTS_MODEL") or str(settings.get("local_tts_model") or DEFAULT_LOCAL_TTS_MODEL),
    }


class LocalSTT(BaseSTT):
    """Whisper-compatible local speech-to-text client (whisper.cpp server or OpenAI-style endpoint)."""

    def __init__(self, url: str | None = None, model: str | None = None) -> None:
        endpoints = local_endpoints()
        self.url = (url or endpoints["stt_url"]).rstrip("/")
        self.model = model or endpoints["stt_model"]
        self.last_language: str | None = None

    async def transcribe(self, pcm_bytes: bytes, language_code: str | None = None) -> str:
        # Posts a WAV payload to the local Whisper server and returns the transcript.
        wav_data = pcm_to_wav(pcm_bytes)
        async with httpx.AsyncClient(timeout=30.0) as client:
            if self.url.endswith("/inference"):
                files = {"file": ("audio.wav", wav_data, "audio/wav")}
                data = {"response_format": "json"}
                if language_code:
                    data["language"] = language_code.split("-")[0].lower()
                resp = await client.post(self.url, files=files, data=data)
            else:
                base = self.url[:-3] if self.url.endswith("/v1") else self.url
                files = {"file": ("audio.wav", wav_data, "audio/wav")}
                data = {"model": self.model, "response_format": "json"}
                resp = await client.post(f"{base}/v1/audio/transcriptions", files=files, data=data)
            resp.raise_for_status()
            result = resp.json()
        self.last_language = language_code
        return str(result.get("text", "")).strip()


class LocalLLM(LLMClient):
    """Local LLM client speaking the OpenAI-compatible API exposed by Ollama/llama.cpp."""

    def __init__(self, url: str | None = None, model: str | None = None) -> None:
        endpoints = local_endpoints()
        super().__init__(
            base_url=(url or endpoints["llm_url"]).rstrip("/"),
            model=model or endpoints["llm_model"],
            api_key="local",
            timeout=60.0,
        )
        # Force the real client path instead of the mock fallback used when base_url is empty.
        self._mock = None


class LocalTTS(BaseTTS):
    """Piper-compatible local text-to-speech client streaming 16 kHz PCM chunks."""

    def __init__(self, url: str | None = None, model: str | None = None) -> None:
        endpoints = local_endpoints()
        self.url = (url or endpoints["tts_url"]).rstrip("/")
        self.model = model or endpoints["tts_model"]

    async def synthesize(self, text: str, language: str = "en") -> AsyncIterator[bytes]:
        # Requests WAV audio from the local TTS server and yields 20 ms PCM16 chunks.
        if not text:
            return
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(self.url, json={"text": text, "voice": self.model})
            if resp.status_code in (404, 405):
                resp = await client.get(self.url, params={"text": text})
            resp.raise_for_status()
            raw = resp.content
        try:
            with wave.open(io.BytesIO(raw), "rb") as wf:
                pcm = wf.readframes(wf.getnframes())
        except Exception:
            pcm = raw[44:] if raw[:4] == b"RIFF" else raw
        chunk_size = 640
        for i in range(0, len(pcm), chunk_size):
            yield pcm[i : i + chunk_size]


def local_llm_client(url: str | None = None, model: str | None = None) -> LocalLLM:
    # Factory used by the session composer for the local LLM stage.
    return LocalLLM(url=url, model=model)


def _tcp_ok(url: str, timeout: float = 0.4) -> bool:
    # Checks that a TCP listener accepts connections at the URL host/port.
    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _probe_stt(url: str, timeout: float = 0.6) -> bool:
    # Probes the Whisper server health route, falling back to a TCP connect check.
    health = url.replace("/inference", "/health")
    if health != url:
        try:
            resp = httpx.get(health, timeout=timeout)
            if resp.status_code < 500:
                return True
        except Exception:
            pass
    return _tcp_ok(url)


def _probe_llm(url: str, model: str, timeout: float = 0.8) -> bool:
    # Probes Ollama tags or an OpenAI-compatible /models route and verifies the model is actually present.
    base = url[:-3] if url.endswith("/v1") else url
    names: list[str] = []
    try:
        tags = httpx.get(f"{base}/api/tags", timeout=timeout)
        if tags.status_code < 400:
            names = [str(m.get("name", "")) for m in (tags.json().get("models") or [])]
    except Exception:
        names = []
    if not names and url.endswith("/v1"):
        try:
            resp = httpx.get(f"{url}/models", timeout=timeout)
            if resp.status_code < 400:
                names = [str(m.get("id", "")) for m in (resp.json().get("data") or [])]
        except Exception:
            names = []
    if not names:
        return False
    wanted = model.split(":")[0]
    return any(wanted in n for n in names)


def _probe_tts(url: str, timeout: float = 0.6) -> bool:
    # Probes a Piper-compatible TTS HTTP server, rejecting unrelated HTML listeners (e.g. AirPlay on :5000).
    try:
        resp = httpx.get(url, timeout=timeout)
        content_type = resp.headers.get("content-type", "")
        if resp.status_code < 500 and "text/html" not in content_type:
            return True
    except Exception:
        pass
    return False


def probe_local_ai() -> dict[str, Any]:
    # Reports readiness for each local AI stage without raising.
    endpoints = local_endpoints()
    stt_ok = _probe_stt(endpoints["stt_url"])
    llm_ok = _probe_llm(endpoints["llm_url"], endpoints["llm_model"])
    tts_ok = _probe_tts(endpoints["tts_url"])
    models = {
        "stt": {"id": "stt", "name": endpoints["stt_model"], "ok": stt_ok, "url": endpoints["stt_url"]},
        "llm": {"id": "llm", "name": endpoints["llm_model"], "ok": llm_ok, "url": endpoints["llm_url"]},
        "tts": {"id": "tts", "name": endpoints["tts_model"], "ok": tts_ok, "url": endpoints["tts_url"]},
    }
    loaded = sum(1 for m in models.values() if m["ok"])
    return {
        "ok": loaded > 0,
        "connected": loaded == 3,
        "loaded": loaded,
        "total": 3,
        "models": models,
        "server_url": endpoints["llm_url"],
    }
