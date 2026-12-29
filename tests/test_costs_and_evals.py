"""Tests for per-call usage accounting, INR cost estimation, and eval scoring helpers."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "evals"))

from receptionist.costs import estimate_usage_cost, normalize_usage  # noqa: E402


def test_normalize_usage_fills_defaults() -> None:
    # Missing fields default to zero/empty strings and numeric strings are coerced.
    u = normalize_usage({"stt_seconds": "2.5", "tts_characters": "40", "tts_provider": "SarvamTTS"})
    assert u["stt_seconds"] == 2.5
    assert u["tts_characters"] == 40
    assert u["llm_prompt_tokens"] == 0
    assert u["tts_provider"] == "SarvamTTS"
    assert normalize_usage(None)["stt_seconds"] == 0.0


def test_estimate_usage_cost_sarvam_rates() -> None:
    # One minute of Sarvam STT, 1000 TTS characters, 1M input + 1M output tokens.
    cost = estimate_usage_cost({
        "stt_seconds": 60,
        "tts_characters": 1000,
        "llm_prompt_tokens": 1_000_000,
        "llm_completion_tokens": 1_000_000,
        "stt_provider": "SarvamSTT",
        "tts_provider": "SarvamTTS",
        "llm_model": "sarvam-105b-conversations",
    })
    assert cost["stt_inr"] == 0.49
    assert cost["tts_inr"] == 3.0
    assert cost["llm_inr"] == 35.0
    assert cost["total_inr"] == 38.49


def test_estimate_usage_cost_free_tier_providers_zero() -> None:
    # Local/Gemini Live usage is priced at zero (no paid per-unit list rate).
    cost = estimate_usage_cost({
        "stt_seconds": 3.5,
        "tts_audio_seconds": 3.6,
        "stt_provider": "gemini_live",
        "tts_provider": "gemini_live",
        "llm_model": "models/gemini-3.8-live",
    })
    assert cost["total_inr"] == 0.0
    local = estimate_usage_cost({
        "stt_seconds": 10,
        "tts_characters": 500,
        "llm_prompt_tokens": 5000,
        "llm_completion_tokens": 500,
        "stt_provider": "LocalSTT",
        "tts_provider": "LocalTTS",
        "llm_model": "qwen2.5:0.5b-instruct",
    })
    assert local["total_inr"] == 0.0


def test_eval_time_extractor_handles_12h_24h_and_tamil() -> None:
    # Scorer time extraction: 12-hour, 24-hour, Hindi and Tamil day-part forms.
    import run_evals as R

    assert R.extract_times("Would 5:00 PM work?") == {"17:00"}
    assert R.extract_times("at 17:00 tomorrow") == {"17:00"}
    assert R.extract_times("kal shaam 6:00 baje") == {"18:00"}
    assert R.extract_times("பிற்பகல் 3:00 மணிக்கு") == {"15:00"}
    assert R.extract_times("மதியம் 3:00 மணிக்கு") == {"15:00"}
