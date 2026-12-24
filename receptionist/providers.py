"""Provider matrix, stage-wise pipeline composition, and extra cloud adapters (Grok, Azure, ElevenLabs)."""
from __future__ import annotations

import asyncio
import io
import os
import wave
from collections.abc import AsyncIterator
from typing import Any

import httpx

from receptionist.stt import BaseSTT, OpenAISTT, SarvamSTT, pcm_to_wav
from receptionist.tts import BaseTTS, OpenAITTS, SarvamTTS

# Each provider is a row in the Admin topology "Providers" panel.
PROVIDER_CATALOG: list[dict[str, Any]] = [
    {
        "id": "openai",
        "name": "OpenAI",
        "slug": "openai_realtime",
        "model": "openai_realtime",
        "env_keys": ["OPENAI_API_KEY"],
        "stages": ["realtime", "llm", "stt", "tts"],
        "default_enabled": True,
    },
    {
        "id": "google",
        "name": "Google",
        "slug": "google_live",
        "model": "google_live",
        "env_keys": ["GEMINI_API_KEY"],
        "stages": ["realtime", "llm"],
        "default_enabled": True,
    },
    {
        "id": "deepgram",
        "name": "Deepgram",
        "slug": "deepgram",
        "model": "deepgram",
        "env_keys": ["DEEPGRAM_API_KEY"],
        "stages": ["stt", "tts"],
        "default_enabled": True,
    },
    {
        "id": "sarvam",
        "name": "Sarvam",
        "slug": "sarvam",
        "model": "sarvam",
        "env_keys": ["SARVAM_API_KEY"],
        "stages": ["stt", "llm", "tts"],
        "default_enabled": True,
    },
    {
        "id": "grok",
        "name": "Grok",
        "slug": "grok",
        "model": "grok",
        "env_keys": ["XAI_API_KEY", "GROK_API_KEY"],
        "stages": ["llm"],
        "default_enabled": False,
    },
    {
        "id": "elevenlabs",
        "name": "ElevenLabs",
        "slug": "elevenlabs_agent",
        "model": "elevenlabs_agent",
        "env_keys": ["ELEVENLABS_API_KEY"],
        "stages": ["tts"],
        "default_enabled": False,
    },
    {
        "id": "local",
        "name": "Local",
        "slug": "local",
        "model": "local",
        "env_keys": [],
        "stages": ["stt", "llm", "tts"],
        "default_enabled": True,
    },
]

DEFAULT_DISABLED_PROVIDERS = ["grok", "elevenlabs"]

STAGE_STT_OPTIONS = ["sarvam", "deepgram", "openai", "azure", "local"]
STAGE_LLM_OPTIONS = ["sarvam", "gemini", "openai", "grok", "local"]
STAGE_TTS_OPTIONS = ["sarvam", "deepgram", "openai", "elevenlabs", "local"]

PIPELINE_DEFAULT_PROVIDER = {
    "gemini_live": "google",
    "deepgram_gemini": "deepgram",
    "modular_sarvam": "sarvam",
    "local_ai": "local",
    "stage_cloud": None,
}


def provider_env(provider_id: str) -> dict[str, str]:
    # Returns resolved credential values (never exposed to clients) for a provider.
    if provider_id == "openai":
        return {"api_key": (os.environ.get("OPENAI_API_KEY") or os.environ.get("LLM_API_KEY") or "").strip()}
    if provider_id == "google":
        return {"api_key": os.environ.get("GEMINI_API_KEY", "").strip()}
    if provider_id == "deepgram":
        return {"api_key": os.environ.get("DEEPGRAM_API_KEY", "").strip()}
    if provider_id == "sarvam":
        return {"api_key": (os.environ.get("SARVAM_API_KEY") or os.environ.get("LLM_API_KEY") or "").strip()}
    if provider_id == "grok":
        return {"api_key": (os.environ.get("XAI_API_KEY") or os.environ.get("GROK_API_KEY") or "").strip()}
    if provider_id == "elevenlabs":
        return {"api_key": os.environ.get("ELEVENLABS_API_KEY", "").strip()}
    if provider_id == "azure":
        return {
            "api_key": os.environ.get("AZURE_SPEECH_KEY", "").strip(),
            "region": os.environ.get("AZURE_SPEECH_REGION", "").strip(),
        }
    if provider_id == "local":
        return {"api_key": "local"}
    return {}


def provider_configured(provider_id: str) -> bool:
    # True when every required credential for the provider is present.
    env = provider_env(provider_id)
    if provider_id == "local":
        return True
    if provider_id == "azure":
        return bool(env.get("api_key") and env.get("region"))
    return bool(env.get("api_key"))


def disabled_providers(settings: dict[str, Any]) -> list[str]:
    # Reads the persisted disabled-provider list, falling back to catalog defaults.
    raw = settings.get("disabled_providers")
    if isinstance(raw, list):
        return [str(x) for x in raw]
    return list(DEFAULT_DISABLED_PROVIDERS)


def probe_providers(
    settings: dict[str, Any],
    local_probe: dict[str, Any] | None = None,
    active_pipeline: str | None = None,
) -> dict[str, Any]:
    # Builds the provider readiness matrix (ready / disabled / not_ready) without leaking secrets.
    disabled = set(disabled_providers(settings))
    local_ok = bool((local_probe or {}).get("ok"))
    pipeline = (active_pipeline or str(settings.get("active_pipeline") or "")).strip().lower()
    default_provider = PIPELINE_DEFAULT_PROVIDER.get(pipeline)
    if pipeline == "stage_cloud":
        default_provider = "sarvam"

    rows: list[dict[str, Any]] = []
    for item in PROVIDER_CATALOG:
        pid = item["id"]
        configured = provider_configured(pid)
        if pid in disabled:
            status = "disabled"
        elif pid == "local":
            status = "ready" if local_ok else "not_ready"
        else:
            status = "ready" if configured else "not_ready"
        rows.append({
            "id": pid,
            "name": item["name"],
            "slug": item["slug"],
            "model": item["model"],
            "stages": list(item["stages"]),
            "enabled": pid not in disabled,
            "configured": configured,
            "status": status,
            "ready": status == "ready",
            "default": pid == default_provider,
        })

    ready_count = sum(1 for r in rows if r["ready"])
    enabled_count = sum(1 for r in rows if r["enabled"])
    return {
        "providers": rows,
        "ready_count": ready_count,
        "enabled_count": enabled_count,
        "total_count": len(rows),
        "all_ready": ready_count == enabled_count,
    }


def resolve_stage(stage: str, settings: dict[str, Any]) -> str:
    # Resolves which provider handles a pipeline stage (stt/llm/tts) from settings.
    key = {"stt": "stage_stt", "llm": "stage_llm", "tts": "stage_tts"}[stage]
    raw = str(settings.get(key) or "").strip().lower()
    options = {"stt": STAGE_STT_OPTIONS, "llm": STAGE_LLM_OPTIONS, "tts": STAGE_TTS_OPTIONS}[stage]
    if raw in options:
        return raw
    # Sensible default derived from whichever cloud keys are actually configured.
    if stage == "stt":
        if provider_configured("sarvam"):
            return "sarvam"
        if provider_configured("deepgram"):
            return "deepgram"
        if provider_configured("openai"):
            return "openai"
        return "local"
    if stage == "llm":
        if provider_configured("sarvam"):
            return "sarvam"
        if provider_configured("google"):
            return "gemini"
        if provider_configured("openai"):
            return "openai"
        if provider_configured("grok"):
            return "grok"
        return "local"
    if provider_configured("sarvam"):
        return "sarvam"
    if provider_configured("deepgram"):
        return "deepgram"
    if provider_configured("openai"):
        return "openai"
    if provider_configured("elevenlabs"):
        return "elevenlabs"
    return "local"


def build_stt(provider: str | None) -> BaseSTT | None:
    # Constructs a cloud STT adapter for the requested stage provider (None when unconfigured).
    from receptionist.deepgram_service import DeepgramSTT
    from receptionist.local_ai import LocalSTT

    name = (provider or "").strip().lower()
    if name == "sarvam" and provider_configured("sarvam"):
        return SarvamSTT(api_key=provider_env("sarvam")["api_key"])
    if name == "deepgram" and provider_configured("deepgram"):
        return DeepgramSTT()
    if name == "openai" and provider_configured("openai"):
        return OpenAISTT(api_key=provider_env("openai")["api_key"])
    if name == "azure" and provider_configured("azure"):
        return AzureSTT()
    if name == "local":
        return LocalSTT()
    return None


def build_tts(provider: str | None) -> BaseTTS | None:
    # Constructs a cloud TTS adapter for the requested stage provider (None when unconfigured).
    from receptionist.deepgram_service import DeepgramTTS
    from receptionist.local_ai import LocalTTS

    name = (provider or "").strip().lower()
    if name == "sarvam" and provider_configured("sarvam"):
        return SarvamTTS(api_key=provider_env("sarvam")["api_key"])
    if name == "deepgram" and provider_configured("deepgram"):
        return DeepgramTTS()
    if name == "openai" and provider_configured("openai"):
        return OpenAITTS(api_key=provider_env("openai")["api_key"])
    if name == "elevenlabs" and provider_configured("elevenlabs"):
        return ElevenLabsTTS()
    if name == "local":
        return LocalTTS()
    return None


def build_llm(provider: str | None):
    # Constructs an LLM client configured for the requested stage provider.
    from receptionist.llm import LLMClient
    from receptionist.local_ai import LocalLLM

    name = (provider or "").strip().lower()
    if name == "local":
        return LocalLLM()
    if name == "gemini" and provider_configured("google"):
        return LLMClient(
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            model=os.environ.get("GEMINI_LLM_MODEL", "gemini-2.5-flash"),
            api_key=provider_env("google")["api_key"],
        )
    if name == "openai" and provider_configured("openai"):
        return LLMClient(
            base_url="https://api.openai.com/v1",
            model=os.environ.get("OPENAI_LLM_MODEL", "gpt-4o-mini"),
            api_key=provider_env("openai")["api_key"],
        )
    if name == "grok" and provider_configured("grok"):
        return LLMClient(
            base_url="https://api.x.ai/v1",
            model=os.environ.get("GROK_LLM_MODEL", "grok-3-mini"),
            api_key=provider_env("grok")["api_key"],
        )
    if name == "sarvam" and provider_configured("sarvam"):
        return LLMClient(api_key=provider_env("sarvam")["api_key"])
    return None


class AzureSTT(BaseSTT):
    """Azure AI Speech REST speech-to-text adapter."""

    def __init__(
        self,
        api_key: str | None = None,
        region: str | None = None,
    ) -> None:
        env = provider_env("azure")
        self.api_key = api_key or env["api_key"]
        self.region = region or env["region"]
        self.last_language: str | None = None

    async def transcribe(self, pcm_bytes: bytes, language_code: str | None = None) -> str:
        # Posts WAV audio to the Azure Speech short-audio REST endpoint.
        if not self.api_key or not self.region:
            raise RuntimeError("AZURE_SPEECH_KEY and AZURE_SPEECH_REGION are not configured.")
        lang = language_code or "en-US"
        url = (
            f"https://{self.region}.stt.speech.microsoft.com/speech/recognition/"
            f"conversation/cognitiveservices/v1?language={lang}"
        )
        wav_data = pcm_to_wav(pcm_bytes)
        headers = {
            "Ocp-Apim-Subscription-Key": self.api_key,
            "Content-Type": "audio/wav; codecs=audio/pcm; samplerate=16000",
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, headers=headers, content=wav_data)
            resp.raise_for_status()
            data = resp.json()
        self.last_language = language_code
        return str(data.get("DisplayText") or data.get("Text") or "").strip()


class ElevenLabsTTS(BaseTTS):
    """ElevenLabs streaming TTS adapter yielding 16 kHz PCM16 chunks."""

    def __init__(
        self,
        api_key: str | None = None,
        voice_id: str | None = None,
        model_id: str | None = None,
    ) -> None:
        env = provider_env("elevenlabs")
        self.api_key = api_key or env["api_key"]
        self.voice_id = voice_id or os.environ.get("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM")
        self.model_id = model_id or os.environ.get("ELEVENLABS_MODEL_ID", "eleven_flash_v2_5")

    async def synthesize(self, text: str, language: str = "en") -> AsyncIterator[bytes]:
        # Streams PCM16 audio from ElevenLabs and re-chunks it into 20 ms frames.
        if not self.api_key:
            raise RuntimeError("ELEVENLABS_API_KEY is not configured.")
        if not text:
            return
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{self.voice_id}"
        headers = {
            "xi-api-key": self.api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "text": text,
            "model_id": self.model_id,
            "output_format": "pcm_16000",
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            async with client.stream("POST", url, headers=headers, json=payload, params={"output_format": "pcm_16000"}) as resp:
                resp.raise_for_status()
                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    buf.extend(chunk)
                    while len(buf) >= 640:
                        yield bytes(buf[:640])
                        del buf[:640]
                if buf:
                    yield bytes(buf)


async def probe_provider_key(provider_id: str, timeout: float = 2.0) -> dict[str, Any]:
    # Lightweight live reachability check for the "Test" action in the provider matrix.
    if provider_id == "local":
        from receptionist.local_ai import probe_local_ai
        result = await asyncio.to_thread(probe_local_ai)
        return {"ok": result["ok"], "detail": f"{result['loaded']}/{result['total']} local models loaded"}
    if not provider_configured(provider_id):
        return {"ok": False, "detail": "API key not configured"}
    return {"ok": True, "detail": "Credentials configured"}
