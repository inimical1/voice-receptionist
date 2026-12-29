"""Speech-to-Text (STT) client supporting Sarvam AI, OpenAI Whisper, and mock engines."""
import io
import os
import wave
from typing import Any

import httpx

from receptionist.http_retry import async_request_with_retry


def pcm_to_wav(pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1, sampwidth: int = 2) -> bytes:
    # Encapsulates raw linear PCM samples into a standard in-memory WAV container.
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(sampwidth)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm_bytes)
    return buffer.getvalue()


class BaseSTT:
    last_language: str | None = None
    supports_streaming: bool = False

    async def transcribe(self, pcm_bytes: bytes, language_code: str | None = None) -> str:
        # Base interface method for transcribing PCM audio to text.
        raise NotImplementedError

    async def start_stream(self, language_code: str | None = None) -> None:
        # Optional hook to open a streaming STT session for an utterance.
        return None

    async def feed_audio(self, pcm_bytes: bytes) -> str:
        # Optional hook to push a 20ms PCM16 frame and return latest interim/final transcript.
        return ""

    def get_partial_transcript(self) -> str:
        # Returns the latest accumulated interim + final transcript for semantic endpointing.
        return ""

    async def finish_stream(self, fallback_pcm: bytes | None = None) -> str:
        # Finalizes a streaming utterance and returns the final transcript.
        if fallback_pcm:
            return await self.transcribe(fallback_pcm)
        return ""


class MockSTT(BaseSTT):
    def __init__(self, default_text: str | None = None, language: str | None = "en") -> None:
        # Initializes mock STT with deterministic text response for testing.
        self.default_text = default_text
        self.default_script = [
            "I would like to check haircut slots for tomorrow.",
            "Please book the 11:30 AM haircut for Rahul at 9876543210, I confirm.",
            "Thank you, that's all for today!",
        ]
        self.call_count = 0
        self.last_language = language

    async def transcribe(self, pcm_bytes: bytes, language_code: str | None = None) -> str:
        # Returns predefined transcript without external network requests.
        idx = self.call_count
        self.call_count += 1
        if language_code:
            self.last_language = language_code
        if self.default_text is not None:
            return self.default_text
        return self.default_script[min(idx, len(self.default_script) - 1)]


class SarvamSTT(BaseSTT):
    def __init__(self, api_key: str | None = None, model: str = "saaras:v4") -> None:
        # Initializes Sarvam STT client with reusable keep-alive HTTP client.
        self.api_key = api_key or os.environ.get("SARVAM_API_KEY", "") or os.environ.get("LLM_API_KEY", "")
        self.model = model
        self.endpoint = "https://api.sarvam.ai/speech-to-text"
        self.last_language: str | None = None
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        # Lazily creates and reuses a keep-alive AsyncClient (HTTP/1.1).
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=15.0,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=60.0),
            )
        return self._client

    async def warm_up(self) -> None:
        # Pre-opens DNS/TCP/TLS connection without consuming STT credits.
        try:
            await self._get_client().head("https://api.sarvam.ai", timeout=5.0)
        except httpx.HTTPError:
            pass

    async def aclose(self) -> None:
        # Closes the shared HTTP client if open.
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def transcribe(self, pcm_bytes: bytes, language_code: str | None = None) -> str:
        # Uploads WAV audio to Sarvam AI speech-to-text REST endpoint using model saaras:v4.
        if not self.api_key:
            raise RuntimeError("SARVAM_API_KEY is not configured.")

        wav_data = pcm_to_wav(pcm_bytes)
        headers = {
            "api-subscription-key": self.api_key,
        }
        data: dict[str, Any] = {
            "model": self.model,
            "mode": "transcribe",
        }
        files = {"file": ("audio.wav", wav_data, "audio/wav")}

        client = self._get_client()
        resp = await async_request_with_retry(client, "POST", self.endpoint, headers=headers, data=data, files=files)
        if resp.status_code >= 400:
            raise RuntimeError(f"Sarvam STT failed with {resp.status_code}: {resp.text}")
        result = resp.json()
        self.last_language = result.get("language_code")
        return result.get("transcript", "").strip()


class OpenAISTT(BaseSTT):
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str = "whisper-1",
    ) -> None:
        # Initializes OpenAI-compatible audio transcription client with keep-alive pool.
        self.api_key = api_key or os.environ.get("LLM_API_KEY", "")
        base = (base_url or os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.endpoint = f"{base}/audio/transcriptions"
        self.model = model
        self.last_language: str | None = None
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        # Lazily creates and reuses a keep-alive AsyncClient.
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=20.0,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=60.0),
            )
        return self._client

    async def aclose(self) -> None:
        # Closes the shared HTTP client if open.
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def transcribe(self, pcm_bytes: bytes, language_code: str | None = None) -> str:
        # Submits WAV audio payload to Whisper-compatible transcription API.
        if not self.api_key:
            raise RuntimeError("LLM_API_KEY is not configured.")

        self.last_language = language_code or None
        wav_data = pcm_to_wav(pcm_bytes)
        headers = {"Authorization": f"Bearer {self.api_key}"}
        data: dict[str, Any] = {"model": self.model}
        if language_code:
            data["language"] = language_code

        files = {"file": ("audio.wav", wav_data, "audio/wav")}

        client = self._get_client()
        resp = await async_request_with_retry(client, "POST", self.endpoint, headers=headers, data=data, files=files)
        resp.raise_for_status()
        result = resp.json()
        return result.get("text", "").strip()


def get_stt_provider(preferred: str | None = None) -> BaseSTT:
    # Selects the best available STT provider based on configuration and environment keys.
    pref = (preferred or os.environ.get("STT_PROVIDER", "")).lower()
    is_sarvam_base = "sarvam" in os.environ.get("LLM_BASE_URL", "").lower()
    sarvam_key = os.environ.get("SARVAM_API_KEY") or (os.environ.get("LLM_API_KEY") if is_sarvam_base else None)

    if pref == "sarvam" or (not pref and sarvam_key):
        return SarvamSTT(api_key=sarvam_key)
    if pref == "openai" or (not pref and os.environ.get("LLM_API_KEY") and not is_sarvam_base):
        return OpenAISTT()
    return MockSTT()
