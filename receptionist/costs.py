"""Per-call usage accounting and INR cost estimation (tokens, characters, audio minutes)."""
from __future__ import annotations

from typing import Any

# Pay-as-you-go list rates in INR (Sarvam AI public pricing, retrieved 2026-12-27; excl. GST).
# Providers without a public per-unit rate (free tier / credit) are priced at 0.0.
STT_RATES_INR_PER_MINUTE: dict[str, float] = {
    "sarvam": 0.49,
    "deepgram": 0.0,
    "openai": 0.0,
    "local": 0.0,
    "mock": 0.0,
    "gemini_live": 0.0,
}

TTS_RATES_INR_PER_1000_CHARS: dict[str, float] = {
    "sarvam": 3.00,
    "deepgram": 0.0,
    "openai": 0.0,
    "local": 0.0,
    "mock": 0.0,
    "gemini_live": 0.0,
}

# Input/output token rates per 1M tokens in INR, keyed by model-name substring.
LLM_RATES_INR_PER_MILLION: dict[str, tuple[float, float]] = {
    "sarvam-105b-conversations": (10.0, 25.0),
    "sarvam-105b": (10.0, 25.0),
    "sarvam-30b": (10.0, 25.0),
    "gemini-2.5-flash": (0.0, 0.0),
    "qwen2.5": (0.0, 0.0),
}

EMPTY_USAGE: dict[str, Any] = {
    "stt_seconds": 0.0,
    "tts_characters": 0,
    "tts_audio_seconds": 0.0,
    "llm_prompt_tokens": 0,
    "llm_completion_tokens": 0,
    "stt_provider": "",
    "tts_provider": "",
    "llm_model": "",
}


def _provider_key(name: str, kind: str) -> str:
    # Maps a provider class name or id to a rate-card key.
    lowered = (name or "").strip().lower()
    if not lowered:
        return ""
    for key in ("sarvam", "deepgram", "openai", "local", "mock", "gemini"):
        if key in lowered:
            return "gemini_live" if key == "gemini" else key
    return lowered if kind == "llm" else ""


def _llm_rates(model: str) -> tuple[float, float]:
    # Returns (input, output) INR per 1M tokens for the closest matching model name.
    lowered = (model or "").strip().lower()
    if not lowered:
        return (0.0, 0.0)
    for key, rates in LLM_RATES_INR_PER_MILLION.items():
        if key in lowered:
            return rates
    return (0.0, 0.0)


def normalize_usage(raw: dict[str, Any] | None) -> dict[str, Any]:
    # Returns a usage dict with every counter present and numeric fields coerced.
    usage = dict(EMPTY_USAGE)
    if not isinstance(raw, dict):
        return usage
    for key in ("stt_seconds", "tts_audio_seconds"):
        try:
            usage[key] = round(float(raw.get(key) or 0.0), 3)
        except (TypeError, ValueError):
            usage[key] = 0.0
    for key in ("tts_characters", "llm_prompt_tokens", "llm_completion_tokens"):
        try:
            usage[key] = int(raw.get(key) or 0)
        except (TypeError, ValueError):
            usage[key] = 0
    for key in ("stt_provider", "tts_provider", "llm_model"):
        usage[key] = str(raw.get(key) or "")
    return usage


def estimate_usage_cost(usage: dict[str, Any] | None) -> dict[str, float]:
    # Computes INR cost per stage from accumulated usage counters.
    u = normalize_usage(usage)
    stt_key = _provider_key(u["stt_provider"], "stt")
    tts_key = _provider_key(u["tts_provider"], "tts")
    stt_rate = STT_RATES_INR_PER_MINUTE.get(stt_key, 0.0)
    tts_rate = TTS_RATES_INR_PER_1000_CHARS.get(tts_key, 0.0)
    in_rate, out_rate = _llm_rates(u["llm_model"])

    stt_inr = (u["stt_seconds"] / 60.0) * stt_rate
    tts_inr = (u["tts_characters"] / 1000.0) * tts_rate
    llm_inr = (
        (u["llm_prompt_tokens"] / 1_000_000.0) * in_rate
        + (u["llm_completion_tokens"] / 1_000_000.0) * out_rate
    )
    total = stt_inr + tts_inr + llm_inr
    return {
        "stt_inr": round(stt_inr, 4),
        "tts_inr": round(tts_inr, 4),
        "llm_inr": round(llm_inr, 4),
        "total_inr": round(total, 4),
    }


def compare_pipeline_costs(
    stt_seconds: float = 30.0,
    tts_characters: int = 450,
    llm_prompt_tokens: int = 3500,
    llm_completion_tokens: int = 180,
) -> dict[str, Any]:
    # Computes a standardized 1-call cost comparison and % savings across Les pipelines.
    # Commercial reference (USD->INR @ 85): OpenAI Whisper ($0.006/m) + GPT-4o ($2.50/$10 per 1M) + ElevenLabs (~$0.22/1k chars).
    commercial_stt_inr = (stt_seconds / 60.0) * (0.006 * 85.0)
    commercial_llm_inr = (llm_prompt_tokens / 1_000_000.0) * (2.50 * 85.0) + (llm_completion_tokens / 1_000_000.0) * (10.0 * 85.0)
    commercial_tts_inr = (tts_characters / 1000.0) * (0.22 * 85.0)
    commercial_total = round(commercial_stt_inr + commercial_llm_inr + commercial_tts_inr, 4)

    profiles = {
        "modular_sarvam": {
            "stt_seconds": stt_seconds,
            "tts_characters": tts_characters,
            "llm_prompt_tokens": llm_prompt_tokens,
            "llm_completion_tokens": llm_completion_tokens,
            "stt_provider": "SarvamSTT",
            "tts_provider": "SarvamTTS",
            "llm_model": "sarvam-105b-conversations",
        },
        "local_ai": {
            "stt_seconds": stt_seconds,
            "tts_characters": tts_characters,
            "llm_prompt_tokens": llm_prompt_tokens,
            "llm_completion_tokens": llm_completion_tokens,
            "stt_provider": "LocalSTT",
            "tts_provider": "LocalTTS",
            "llm_model": "qwen2.5:0.5b-instruct",
        },
        "gemini_live_free_tier": {
            "stt_seconds": stt_seconds,
            "tts_characters": tts_characters,
            "llm_prompt_tokens": llm_prompt_tokens,
            "llm_completion_tokens": llm_completion_tokens,
            "stt_provider": "gemini_live",
            "tts_provider": "gemini_live",
            "llm_model": "gemini-3.8-live",
        },
    }

    rows: dict[str, Any] = {
        "commercial_cloud_ref": {
            "stt_inr": round(commercial_stt_inr, 4),
            "tts_inr": round(commercial_tts_inr, 4),
            "llm_inr": round(commercial_llm_inr, 4),
            "total_inr": commercial_total,
            "savings_vs_commercial_pct": 0.0,
        }
    }
    for name, usage in profiles.items():
        est = estimate_usage_cost(usage)
        pct = round(((commercial_total - est["total_inr"]) / commercial_total) * 100.0, 1) if commercial_total > 0 else 0.0
        rows[name] = {**est, "savings_vs_commercial_pct": pct}
    return {
        "assumptions": {
            "stt_seconds": stt_seconds,
            "tts_characters": tts_characters,
            "llm_prompt_tokens": llm_prompt_tokens,
            "llm_completion_tokens": llm_completion_tokens,
            "usd_to_inr": 85.0,
        },
        "pipelines": rows,
    }
