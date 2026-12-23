"""Selects the live voice session pipeline configured in settings.yaml."""
from __future__ import annotations

import logging
import os
from typing import Any

from receptionist.settings_store import load_settings
from receptionist.config import BusinessConfig
from receptionist.deepgram_service import DeepgramSTT, DeepgramTTS
from receptionist.gemini_live import GeminiLiveSession
from receptionist.llm import LLMClient, MockLLMClient
from receptionist.orchestrator import CallOrchestrator
from receptionist.stt import MockSTT
from receptionist.tts import MockTTS

logger = logging.getLogger("receptionist.session_factory")


def create_call_session(
    websocket: Any,
    config: BusinessConfig,
    transport_name: str = "websocket",
    voice_settings: dict[str, Any] | None = None,
) -> Any:
    # Builds Gemini Live, Deepgram+Gemini, Sarvam Modular, or Mock offline call session.
    settings = load_settings()
    voice_settings = voice_settings or {}
    pipeline = str(
        os.environ.get("ACTIVE_PIPELINE")
        or voice_settings.get("pipeline")
        or settings.get("active_pipeline")
        or "gemini_live"
    ).strip().lower()
    workspace_voice = str(voice_settings.get("voice") or "").strip() or None
    business_id = config.business_id or config.business.type

    if pipeline == "gemini_live":
        if os.environ.get("GEMINI_API_KEY", "").strip():
            logger.info("Starting call with Gemini Live Realtime (%s)", transport_name)
            return GeminiLiveSession(
                websocket,
                config,
                transport_name=transport_name,
                voice=workspace_voice,
            )
        logger.warning("active_pipeline=gemini_live but GEMINI_API_KEY missing; falling back to modular_sarvam.")
        pipeline = "modular_sarvam"

    if pipeline == "deepgram_gemini":
        if os.environ.get("DEEPGRAM_API_KEY", "").strip() and os.environ.get("GEMINI_API_KEY", "").strip():
            logger.info("Starting call with Deepgram STT/TTS + Gemini Flash (%s)", transport_name)
            llm = LLMClient(
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                model="gemini-2.5-flash",
                api_key=os.environ["GEMINI_API_KEY"],
            )
            return CallOrchestrator(
                websocket,
                config,
                stt=DeepgramSTT(),
                tts=DeepgramTTS(),
                client=llm,
                transport_name=transport_name,
                business_id=business_id,
            )
        logger.warning("deepgram_gemini requires DEEPGRAM_API_KEY + GEMINI_API_KEY; falling back to modular_sarvam.")
        pipeline = "modular_sarvam"

    if pipeline == "offline_mock":
        logger.info("Starting call with Offline Mock pipeline (%s)", transport_name)
        return CallOrchestrator(
            websocket,
            config,
            stt=MockSTT(),
            tts=MockTTS(),
            client=MockLLMClient(),  # type: ignore[arg-type]
            transport_name=transport_name,
            business_id=business_id,
        )

    # Default modular Sarvam AI pipeline (lets CallOrchestrator resolve providers cleanly)
    return CallOrchestrator(
        websocket,
        config,
        transport_name=transport_name,
        business_id=business_id,
    )
