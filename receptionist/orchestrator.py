"""Full-duplex real-time call orchestrator managing VAD, STT, Agent, and TTS with barge-in."""
import asyncio
import datetime
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import WebSocket

from receptionist.agent import run_agent_turn
from receptionist.config import BusinessConfig
from receptionist.llm import LLMClient, LLMError, StreamingToolCallsDetected
from receptionist.prompts import build_system_prompt
from receptionist.streaming import iter_sentences
from receptionist.stt import BaseSTT, get_stt_provider
from receptionist.telemetry import telemetry
from receptionist.tools import get_tool_definitions
from receptionist.tts import BaseTTS, get_tts_provider
from receptionist.vad import VADEvent, create_vad, is_vad_debug_enabled

logger = logging.getLogger("receptionist.orchestrator")


def format_tool_summary(name: str, args_json: str, result_json: str) -> tuple[bool, str]:
    # Generates a sanitized plain-English summary of tool calls without phone numbers.
    try:
        args = json.loads(args_json) if isinstance(args_json, str) else (args_json or {})
        res = json.loads(result_json) if isinstance(result_json, str) else (result_json or {})
    except Exception:
        return False, f"Executed {name}"

    ok = bool(res.get("ok", False))
    if name == "check_availability":
        svc = args.get("service", "service")
        dt = args.get("date", "date")
        if ok:
            count = len(res.get("available_slots", []))
            return True, f"Checked free times for {svc} on {dt}: {count} slots available"
        return False, f"Could not check availability for {svc}"

    if name == "book":
        svc = args.get("service", "service")
        start = args.get("start", "")
        if ok:
            appt_id = res.get("appointment_id", "")
            return True, f"Booked {svc} for {start} (ID #{appt_id})"
        err = res.get("error", "unavailable")
        return False, f"Booking for {svc} failed: {err}"

    if name == "cancel":
        appt_id = args.get("appointment_id", "")
        if ok:
            return True, f"Cancelled appointment #{appt_id}"
        return False, f"Could not cancel appointment #{appt_id}"

    if name == "handoff":
        reason = str(args.get("reason") or "caller requested a team member")
        return True, f"Handoff to team: {reason}"

    return ok, f"Executed {name}"


class CallOrchestrator:
    def __init__(
        self,
        websocket: WebSocket,
        config: BusinessConfig,
        now: datetime.datetime | None = None,
        stt: BaseSTT | None = None,
        tts: BaseTTS | None = None,
        client: LLMClient | None = None,
        transport_name: str = "websocket",
        business_id: str | None = None,
        call_uuid: str | None = None,
    ) -> None:
        # Initializes call session state, models, and conversational history for a single caller.
        self.websocket = websocket
        self.config = config
        tz = ZoneInfo(config.business.timezone)
        self.now = now or datetime.datetime.now(tz=tz)

        self.vad = create_vad()
        self.stt = stt or get_stt_provider()
        self.tts = tts or get_tts_provider()
        self.client = client or LLMClient()

        self.state = "listening"
        system_prompt = build_system_prompt(config, self.now)
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]

        self.active_turn_task: asyncio.Task | None = None
        self.loopback_enabled = False
        effective_business_id = business_id or config.business_id or config.business.type
        self.call_id = telemetry.start_call(transport=transport_name, business_id=effective_business_id)
        self.business_id = effective_business_id
        self.call_context: dict[str, Any] = {
            "call_id": self.call_id,
            "business_id": effective_business_id,
            "transport": transport_name,
            "call_uuid": call_uuid,
            "channel_id": "",
        }

    async def warm_up(self) -> None:
        # Warms up provider keep-alive connections without blocking caller speech.
        for svc in (self.stt, self.tts):
            if hasattr(svc, "warm_up"):
                await svc.warm_up()
        if hasattr(self.client, "warm_up"):
            await asyncio.to_thread(self.client.warm_up)

    async def set_state(self, new_state: str) -> None:
        # Broadcasts conversational state changes to the connected WebSocket client.
        self.state = new_state
        try:
            await self.websocket.send_json({"type": "state", "state": new_state})
        except Exception:
            pass

    async def handle_binary_frame(self, data: bytes) -> None:
        # Processes an incoming 20ms audio frame through VAD and routes turn transitions.
        if self.loopback_enabled:
            await self.websocket.send_bytes(data)
            return

        if self.state == "agent_speaking":
            action = self.vad.process_barge_in_frame(data)
            if action == "duck":
                try:
                    await self.websocket.send_json({"type": "duck"})
                except Exception:
                    pass
                return
            if action == "unduck":
                try:
                    await self.websocket.send_json({"type": "unduck"})
                except Exception:
                    pass
                return
            if action == "barge_in":
                speech_frames = getattr(self.vad, "barge_in_speech_frames", 0) or self.vad.barge_in_frames
                speech_ms = int(speech_frames * 20)
                reason = "sustained_speech_during_agent_speaking"
                if is_vad_debug_enabled():
                    logger.info(
                        "[VAD] barge_in reason=%s speech_ms=%d speech_frames=%d rms=%.1f noise_floor=%.1f threshold=%.1f",
                        reason,
                        speech_ms,
                        speech_frames,
                        getattr(self.vad, "last_rms", 0.0),
                        getattr(self.vad, "noise_floor", 0.0),
                        getattr(self.vad, "last_threshold", 0.0),
                    )
                logger.info("Barge-in triggered: cancelling assistant turn and alerting client.")
                telemetry.record_barge_in(self.call_id)
                self.vad.reset_barge_in()
                if self.active_turn_task and not self.active_turn_task.done():
                    self.active_turn_task.cancel()
                try:
                    await self.websocket.send_json({"type": "barge_in", "reason": reason, "speech_ms": speech_ms})
                    await self.websocket.send_json({"type": "interrupt"})
                except Exception:
                    pass
                await self.set_state("user_speaking")
            return

        event, speech_audio = self.vad.process_frame(data)

        if event == VADEvent.SPEECH_START:
            logger.info("VAD detected speech start.")
            # Trigger barge-in if the assistant is currently thinking or speaking
            if self.state in {"thinking", "agent_speaking"} or (self.active_turn_task and not self.active_turn_task.done()):
                speech_frames = getattr(self.vad, "last_speech_frames", 0) or self.vad.min_speech_frames
                speech_ms = int(speech_frames * 20)
                reason = (
                    f"speech_start_during_{self.state}"
                    if self.state in {"thinking", "agent_speaking"}
                    else "speech_start_during_active_turn"
                )
                if is_vad_debug_enabled():
                    logger.info(
                        "[VAD] barge_in reason=%s speech_ms=%d speech_frames=%d rms=%.1f noise_floor=%.1f threshold=%.1f",
                        reason,
                        speech_ms,
                        speech_frames,
                        getattr(self.vad, "last_rms", 0.0),
                        getattr(self.vad, "noise_floor", 0.0),
                        getattr(self.vad, "last_threshold", 0.0),
                    )
                logger.info("Barge-in triggered: cancelling assistant turn and alerting client.")
                if self.active_turn_task and not self.active_turn_task.done():
                    self.active_turn_task.cancel()
                try:
                    await self.websocket.send_json({"type": "barge_in", "reason": reason, "speech_ms": speech_ms})
                    await self.websocket.send_json({"type": "interrupt"})
                except Exception:
                    pass
            await self.set_state("user_speaking")

        elif event == VADEvent.SPEECH_END and speech_audio:
            now_mono = time.monotonic()
            last_speech_ts = getattr(self.vad, "last_speech_time", None) or now_mono
            hangover_ms = max(0.0, (now_mono - last_speech_ts) * 1000.0)
            logger.info(f"VAD detected speech end ({len(speech_audio)} bytes, hangover={hangover_ms:.1f}ms). Launching turn.")
            await self.set_state("thinking")
            self.active_turn_task = asyncio.create_task(
                self._process_turn(speech_audio, last_speech_ts, hangover_ms)
            )

    async def _process_turn(
        self,
        speech_audio: bytes,
        last_speech_ts: float | None = None,
        hangover_ms: float = 600.0,
    ) -> None:
        # Handles speech transcription, agent reasoning, tool calls, and TTS streaming with timing metrics.
        now_mono = time.monotonic()
        ref_speech_ts = last_speech_ts or (now_mono - (hangover_ms / 1000.0))

        try:
            # 1. Transcribe user speech to text
            t_stt_start = time.monotonic()
            transcript = await self.stt.transcribe(speech_audio)
            t_stt_end = time.monotonic()
            stt_ms = max(0.0, (t_stt_end - t_stt_start) * 1000.0)

            if not transcript or not transcript.strip():
                logger.info("Empty transcript from speech audio. Resuming listening.")
                await self.set_state("listening")
                return

            detected_lang = getattr(self.stt, "last_language", None)
            logger.info(f"User transcript: '{transcript}' (lang: {detected_lang})")
            telemetry.record_transcript(self.call_id, "user", transcript, detected_lang)
            await self.websocket.send_json({
                "type": "transcript",
                "role": "user",
                "text": transcript,
                "language": detected_lang,
            })
            self.messages.append({"role": "user", "content": transcript})

            # 2. Tool callback logger for sending real-time tool updates to UI
            def on_tool(name: str, args: str, result: str) -> None:
                # Transmits tool execution logs to the browser for visibility.
                ok, summary = format_tool_summary(name, args, result)
                telemetry.record_tool(self.call_id, name, ok, summary)
                asyncio.create_task(
                    self.websocket.send_json({
                        "type": "tool",
                        "name": name,
                        "ok": ok,
                        "summary": summary,
                        "arguments": args,
                        "result": result,
                    })
                )
                if name == "handoff" and ok:
                    telemetry.record_handoff(self.call_id, summary)
                    try:
                        result_data = json.loads(result)
                    except Exception:
                        result_data = {}
                    asyncio.create_task(
                        self.websocket.send_json({
                            "type": "handoff",
                            "reason": result_data.get("reason", ""),
                            "message": result_data.get("message", self.config.handoff_message),
                            "transfer_extension": result_data.get("transfer_extension"),
                        })
                    )
                if name == "transfer_call" and ok:
                    try:
                        result_data = json.loads(result)
                    except Exception:
                        result_data = {}
                    asyncio.create_task(
                        self.websocket.send_json({
                            "type": "transfer",
                            "extension": result_data.get("extension"),
                            "reason": result_data.get("reason", ""),
                            "executed": result_data.get("executed", False),
                        })
                    )
                if name == "hangup" and ok:
                    try:
                        result_data = json.loads(result)
                    except Exception:
                        result_data = {}
                    asyncio.create_task(
                        self.websocket.send_json({
                            "type": "hangup",
                            "reason": result_data.get("reason", ""),
                            "executed": result_data.get("executed", False),
                        })
                    )

            # 3. Execute agent dialogue loop
            t_llm_start = time.monotonic()
            await self.set_state("agent_speaking")
            t_tts_start = time.monotonic()
            first_chunk_sent = False
            tts_first_chunk_ms = 0.0
            response_ms = 0.0
            spoken_parts: list[str] = []

            async def emit_pcm_stream(pcm_stream: AsyncIterator[bytes]) -> None:
                # Streams TTS PCM chunks to the caller, recording timing on the first audible chunk.
                nonlocal first_chunk_sent, tts_first_chunk_ms, response_ms
                async for pcm_chunk in pcm_stream:
                    if not first_chunk_sent:
                        t_first_chunk = time.monotonic()
                        tts_first_chunk_ms = max(0.0, (t_first_chunk - t_tts_start) * 1000.0)
                        response_ms = max(0.0, (t_first_chunk - ref_speech_ts) * 1000.0)
                        first_chunk_sent = True
                        telemetry.record_timing(self.call_id, response_ms)
                        llm_ms = max(0.0, (t_first_chunk - t_llm_start) * 1000.0)
                        await self.websocket.send_json({
                            "type": "timing",
                            "hangover_ms": round(hangover_ms, 1),
                            "stt_ms": round(stt_ms, 1),
                            "llm_ms": round(llm_ms, 1),
                            "tts_first_chunk_ms": round(tts_first_chunk_ms, 1),
                            "response_ms": round(response_ms, 1),
                        })
                    await self.websocket.send_bytes(pcm_chunk)
                    await asyncio.sleep(0.01)  # Cooperate with event loop

            async def synthesize_and_send(text: str) -> None:
                # Synthesizes one sentence and streams its PCM audio to the caller.
                await emit_pcm_stream(self.tts.synthesize(text, language=detected_lang or "en"))

            async def send_agent_transcript(text: str) -> None:
                # Persists and broadcasts the final assistant reply for this turn.
                logger.info(f"Agent reply: '{text}'")
                telemetry.record_transcript(self.call_id, "agent", text, detected_lang)
                await self.websocket.send_json({
                    "type": "transcript",
                    "role": "agent",
                    "text": text,
                    "language": detected_lang,
                })

            stream_method = getattr(self.client, "stream_complete", None)
            if stream_method is not None:
                # Streaming path: tokens -> sentence boundaries -> TTS audio while the LLM still speaks.
                try:
                    sentence_stream = iter_sentences(
                        stream_method(self.messages, tools=get_tool_definitions())
                    )
                    async for sentence in sentence_stream:
                        spoken_parts.append(sentence)
                        await synthesize_and_send(sentence)
                    reply = " ".join(spoken_parts).strip()
                    if reply:
                        self.messages.append({"role": "assistant", "content": reply})
                        await send_agent_transcript(reply)
                except StreamingToolCallsDetected:
                    # Model decided to call a tool; fall back to the blocking agent loop.
                    reply, self.messages = run_agent_turn(
                        self.messages,
                        self.client,
                        self.config,
                        self.now,
                        on_tool_call=on_tool,
                        business_id=self.business_id,
                        call_context=self.call_context,
                    )
                    await send_agent_transcript(reply)
                    await synthesize_and_send(reply)
                except LLMError as exc:
                    logger.warning("Streaming LLM failed, falling back to blocking turn: %s", exc)
                    if spoken_parts:
                        reply = " ".join(spoken_parts).strip()
                        self.messages.append({"role": "assistant", "content": reply})
                    else:
                        reply, self.messages = run_agent_turn(
                            self.messages,
                            self.client,
                            self.config,
                            self.now,
                            on_tool_call=on_tool,
                            business_id=self.business_id,
                            call_context=self.call_context,
                        )
                        await send_agent_transcript(reply)
                        await synthesize_and_send(reply)
            else:
                # Non-streaming client (tests/mocks without stream_complete): blocking loop then TTS.
                reply, self.messages = run_agent_turn(
                    self.messages,
                    self.client,
                    self.config,
                    self.now,
                    on_tool_call=on_tool,
                    business_id=self.business_id,
                    call_context=self.call_context,
                )
                await send_agent_transcript(reply)
                await synthesize_and_send(reply)

            if not first_chunk_sent:
                t_first_chunk = time.monotonic()
                tts_first_chunk_ms = max(0.0, (t_first_chunk - t_tts_start) * 1000.0)
                response_ms = max(0.0, (t_first_chunk - ref_speech_ts) * 1000.0)
                llm_ms = max(0.0, (t_first_chunk - t_llm_start) * 1000.0)
                await self.websocket.send_json({
                    "type": "timing",
                    "hangover_ms": round(hangover_ms, 1),
                    "stt_ms": round(stt_ms, 1),
                    "llm_ms": round(llm_ms, 1),
                    "tts_first_chunk_ms": round(tts_first_chunk_ms, 1),
                    "response_ms": round(response_ms, 1),
                })

            await self.set_state("listening")

        except asyncio.CancelledError:
            logger.info("Agent turn cancelled by user interruption.")
            await self.set_state("user_speaking")
        except Exception as exc:
            logger.error(f"Error processing agent turn: {exc}")
            await self.set_state("listening")

    async def handle_text_message(self, text: str) -> None:
        # Parses JSON client control messages including ping and loopback requests.
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return

        msg_type = payload.get("type")
        if msg_type == "ping":
            await self.websocket.send_json({"type": "pong", "t": payload.get("t")})
        elif msg_type == "loopback":
            self.loopback_enabled = bool(payload.get("enabled", False))
            logger.info(f"Loopback mode set to: {self.loopback_enabled}")

    async def close(self) -> None:
        # Cleans up active background tasks, HTTP pools, and buffers upon disconnection.
        if self.active_turn_task and not self.active_turn_task.done():
            self.active_turn_task.cancel()
        self.vad.reset()
        for svc in (self.stt, self.tts):
            if hasattr(svc, "aclose"):
                await svc.aclose()
        if hasattr(self.client, "close"):
            self.client.close()
        telemetry.end_call(self.call_id)
        await self.set_state("idle")
