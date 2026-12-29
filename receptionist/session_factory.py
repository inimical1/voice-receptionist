"""Selects the live voice session pipeline configured in settings.yaml."""
from __future__ import annotations

import logging
import os
from typing import Any

from receptionist.settings_store import load_settings
from receptionist.config import BusinessConfig
from receptionist.deepgram_service import DeepgramSTT, DeepgramStreamingSTT, DeepgramTTS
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

    from receptionist.providers import PIPELINE_PROVIDER_ID, provider_enabled

    def pipeline_allowed(name: str) -> bool:
        # Enforces the Admin provider matrix: a pipeline whose provider is disabled must not run.
        pid = PIPELINE_PROVIDER_ID.get(name)
        if pid is None:
            return True
        if provider_enabled(pid, settings):
            return True
        logger.warning("Pipeline '%s' requires provider '%s', which is DISABLED in the provider matrix.", name, pid)
        return False

    if pipeline == "gemini_live":
        if not pipeline_allowed("gemini_live"):
            pipeline = "modular_sarvam"
        elif os.environ.get("GEMINI_API_KEY", "").strip():
            logger.info("Starting call with Gemini Live Realtime (%s)", transport_name)
            return GeminiLiveSession(
                websocket,
                config,
                transport_name=transport_name,
                voice=workspace_voice,
            )
        else:
            logger.warning("active_pipeline=gemini_live but GEMINI_API_KEY missing; falling back to modular_sarvam.")
            pipeline = "modular_sarvam"

    if pipeline == "deepgram_gemini":
        if not pipeline_allowed("deepgram_gemini") or not provider_enabled("google", settings):
            pipeline = "modular_sarvam"
        elif os.environ.get("DEEPGRAM_API_KEY", "").strip() and os.environ.get("GEMINI_API_KEY", "").strip():
            logger.info("Starting call with Deepgram STT/TTS + Gemini Flash (%s)", transport_name)
            llm = LLMClient(
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                model="gemini-2.5-flash",
                api_key=os.environ["GEMINI_API_KEY"],
            )
            return CallOrchestrator(
                websocket,
                config,
                stt=DeepgramStreamingSTT(),
                tts=DeepgramTTS(),
                client=llm,
                transport_name=transport_name,
                business_id=business_id,
            )
        else:
            logger.warning("deepgram_gemini requires DEEPGRAM_API_KEY + GEMINI_API_KEY; falling back to modular_sarvam.")
            pipeline = "modular_sarvam"

    if pipeline == "local_ai":
        if not pipeline_allowed("local_ai"):
            pipeline = "modular_sarvam"
        else:
            from receptionist.local_ai import LocalLLM, LocalSTT, LocalTTS

            logger.info("Starting call with Local AI pipeline (%s)", transport_name)
            return CallOrchestrator(
                websocket,
                config,
                stt=LocalSTT(),
                tts=LocalTTS(),
                client=LocalLLM(),
                transport_name=transport_name,
                business_id=business_id,
            )

    if pipeline == "modular_sarvam" and not pipeline_allowed("modular_sarvam"):
        logger.warning("modular_sarvam is disabled; resolving a permitted stage-wise pipeline instead.")
        pipeline = "stage_cloud"

    if pipeline == "stage_cloud":
        from receptionist.providers import build_llm, build_stt, build_tts, resolve_stage

        stt_name = resolve_stage("stt", settings)
        llm_name = resolve_stage("llm", settings)
        tts_name = resolve_stage("tts", settings)
        stage_stt = build_stt(stt_name, settings)
        stage_tts = build_tts(tts_name, settings)
        stage_llm = build_llm(llm_name, settings)
        if stage_stt is not None and stage_tts is not None and stage_llm is not None:
            logger.info(
                "Starting call with stage-wise cloud pipeline (%s): stt=%s llm=%s tts=%s",
                transport_name,
                stt_name,
                llm_name,
                tts_name,
            )
            return CallOrchestrator(
                websocket,
                config,
                stt=stage_stt,
                tts=stage_tts,
                client=stage_llm,
                transport_name=transport_name,
                business_id=business_id,
            )
        logger.warning("stage_cloud: one or more stage providers unavailable; falling back to modular_sarvam.")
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

    if not provider_enabled("sarvam", settings):
        from receptionist.orchestrator import CallOrchestrator as _CO
        from receptionist.providers import build_llm as _bllm, build_stt as _bstt, build_tts as _btts, resolve_stage as _rs

        s_stt = _bstt(_rs("stt", settings), settings)
        s_tts = _btts(_rs("tts", settings), settings)
        s_llm = _bllm(_rs("llm", settings), settings)
        if s_stt is not None and s_tts is not None and s_llm is not None:
            logger.info("Sarvam disabled; using stage-wise providers (%s).", transport_name)
            return _CO(
                websocket,
                config,
                stt=s_stt,
                tts=s_tts,
                client=s_llm,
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
