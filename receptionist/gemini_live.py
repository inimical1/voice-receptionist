"""True Realtime Speech-to-Speech session using Google Gemini Live (BidiGenerateContent)."""
from __future__ import annotations

import asyncio
import base64
import datetime
import json
import logging
import os
import time
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import websockets

from receptionist.config import BusinessConfig
from receptionist.orchestrator import format_tool_summary
from receptionist.prompts import build_system_prompt
from receptionist.telemetry import telemetry
from receptionist.tools import execute_tool_call, get_tool_definitions
from receptionist.vad import compute_rms

logger = logging.getLogger("receptionist.gemini_live")

GEMINI_LIVE_WS_BASE = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
DEFAULT_GEMINI_LIVE_MODEL = "models/gemini-3.8-live"
DEFAULT_GEMINI_VOICE = "Aoede"
OUT_CHUNK_BYTES = 640  # 20 ms of 16 kHz 16-bit mono PCM


def resample_24k_to_16k(pcm_24k: bytes) -> bytes:
    # Downsamples Gemini Live 24 kHz PCM16 mono output to 16 kHz PCM16 mono.
    if len(pcm_24k) < 4:
        return b""
    samples = np.frombuffer(pcm_24k, dtype=np.int16).astype(np.float32)
    n_in = len(samples)
    n_out = max(1, int(round(n_in * 16000.0 / 24000.0)))
    x_in = np.linspace(0.0, 1.0, n_in, endpoint=False)
    x_out = np.linspace(0.0, 1.0, n_out, endpoint=False)
    out = np.interp(x_out, x_in, samples)
    return np.clip(out, -32768.0, 32767.0).astype(np.int16).tobytes()


def convert_tools_to_gemini_declarations(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Converts OpenAI-style function tool schemas to Gemini functionDeclarations.
    declarations: list[dict[str, Any]] = []
    for tool in tools:
        fn = tool.get("function") or {}
        name = fn.get("name")
        if not name:
            continue
        declarations.append({
            "name": name,
            "description": fn.get("description", ""),
            "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
        })
    return declarations


class GeminiLiveSession:
    """Drop-in realtime speech-to-speech replacement for CallOrchestrator."""

    def __init__(
        self,
        websocket: Any,
        config: BusinessConfig,
        now: datetime.datetime | None = None,
        transport_name: str = "livekit",
        model: str | None = None,
        voice: str | None = None,
    ) -> None:
        self.websocket = websocket
        self.config = config
        tz = ZoneInfo(config.business.timezone)
        self.now = now or datetime.datetime.now(tz=tz)
        self.api_key = os.environ.get("GEMINI_API_KEY", "").strip()

        live_cfg: dict[str, Any] = {}
        try:
            from receptionist.settings_store import load_settings
            live_cfg = load_settings()
        except Exception:
            pass

        chosen_model = model or os.environ.get("GEMINI_LIVE_MODEL") or str(live_cfg.get("gemini_live_model") or DEFAULT_GEMINI_LIVE_MODEL)
        self.model = chosen_model if chosen_model.startswith("models/") else f"models/{chosen_model}"
        self.voice = voice or os.environ.get("GEMINI_LIVE_VOICE") or str(live_cfg.get("gemini_live_voice") or DEFAULT_GEMINI_VOICE)

        self.state = "listening"
        self.loopback_enabled = False
        self.business_id = config.business_id or config.business.type
        self.call_id = telemetry.start_call(
            transport=f"{transport_name}:gemini_live",
            business_id=self.business_id,
        )
        self.call_context: dict[str, Any] = {
            "call_id": self.call_id,
            "business_id": self.business_id,
            "transport": transport_name,
            "call_uuid": "",
            "channel_id": "",
        }

        self._ws: Any = None
        self._recv_task: asyncio.Task | None = None
        self._silence_task: asyncio.Task | None = None
        self._connect_lock = asyncio.Lock()
        self._closed = False
        self._last_frame_ts: float = 0.0
        self._last_user_speech_ts: float | None = None
        self._awaiting_first_audio = False
        self._reconnect_attempts = 0
        self._last_reconnect_ts = 0.0
        self._user_buf = ""
        self._agent_buf = ""
        self._out_buf = bytearray()
        self._audio_in_bytes = 0
        self._audio_out_bytes = 0

    async def set_state(self, new_state: str) -> None:
        # Broadcasts call state transitions to the connected UI transport.
        self.state = new_state
        try:
            await self.websocket.send_json({"type": "state", "state": new_state})
        except Exception:
            pass

    def _build_setup_message(self) -> dict[str, Any]:
        # Builds the initial Gemini Live BidiGenerateContentSetup payload with tools and prompt.
        system_prompt = build_system_prompt(self.config, self.now)
        declarations = convert_tools_to_gemini_declarations(get_tool_definitions())
        generation_config: dict[str, Any] = {
            "responseModalities": ["AUDIO"],
            "temperature": 0.4,
            "maxOutputTokens": 1024,
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": self.voice}
                }
            },
        }
        if "2.5" in self.model:
            generation_config["thinkingConfig"] = {"thinkingBudget": 0}
        setup: dict[str, Any] = {
            "model": self.model,
            "generationConfig": generation_config,
            "systemInstruction": {
                "parts": [{"text": system_prompt}],
            },
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            "realtimeInputConfig": {
                "automaticActivityDetection": {
                    "disabled": False,
                    "startOfSpeechSensitivity": "START_SENSITIVITY_HIGH",
                    "endOfSpeechSensitivity": "END_SENSITIVITY_HIGH",
                    "prefixPaddingMs": 20,
                    "silenceDurationMs": 350,
                }
            },
        }
        if declarations:
            setup["tools"] = [{"functionDeclarations": declarations}]
        return {"setup": setup}

    async def warm_up(self) -> None:
        # Opens the Gemini Live WebSocket session eagerly when a call starts.
        await self._ensure_connected()

    async def _ensure_connected(self) -> bool:
        # Establishes the bidirectional WebSocket and completes setup handshake once.
        if self._closed:
            return False
        if self._ws is not None:
            return True
        if not self.api_key:
            logger.error("GEMINI_API_KEY is not configured for Gemini Live.")
            return False
        if self._reconnect_attempts >= 3:
            return False
        if self._reconnect_attempts > 0 and (time.monotonic() - self._last_reconnect_ts) < 1.5:
            return False

        async with self._connect_lock:
            if self._ws is not None or self._closed:
                return self._ws is not None
            url = f"{GEMINI_LIVE_WS_BASE}?key={self.api_key}"
            try:
                self._last_reconnect_ts = time.monotonic()
                ws = await websockets.connect(url, open_timeout=10, max_size=None)
                await ws.send(json.dumps(self._build_setup_message()))
                await asyncio.wait_for(ws.recv(), timeout=10)
                self._ws = ws
                self._reconnect_attempts = 0
                self._last_frame_ts = time.monotonic()
                self._recv_task = asyncio.create_task(self._receive_loop())
                self._silence_task = asyncio.create_task(self._silence_pump())
                logger.info("Connected to Gemini Live (%s, voice=%s, eos=HIGH, silence=350ms)", self.model, self.voice)
                await self.set_state("listening")
                return True
            except Exception as exc:
                self._reconnect_attempts += 1
                logger.error("Failed to connect Gemini Live (attempt %d/3): %s", self._reconnect_attempts, exc)
                if self._reconnect_attempts >= 3:
                    try:
                        await self.websocket.send_json({
                            "type": "error",
                            "message": "Gemini Live connection lost. Please retry the call or switch pipeline in /admin.",
                        })
                    except Exception:
                        pass
                return False

    async def handle_binary_frame(self, data: bytes) -> None:
        # Streams 16 kHz PCM16 frames straight into Gemini Live realtimeInput.
        if self._closed:
            return
        if self.loopback_enabled:
            await self.websocket.send_bytes(data)
            return
        if not await self._ensure_connected():
            return

        self._last_frame_ts = time.monotonic()
        self._audio_in_bytes += len(data)
        telemetry.record_audio_chunk(self.call_id, data)
        if compute_rms(data) >= 700.0:
            self._last_user_speech_ts = self._last_frame_ts
            self._awaiting_first_audio = True

        await self._send_audio_pcm(data)

    async def _send_audio_pcm(self, data: bytes) -> None:
        # Sends a raw 16 kHz PCM16 frame to Gemini Live realtimeInput.audio.
        if self._ws is None or self._closed:
            return
        msg = {
            "realtimeInput": {
                "audio": {
                    "mimeType": "audio/pcm;rate=16000",
                    "data": base64.b64encode(data).decode("ascii"),
                }
            }
        }
        try:
            await self._ws.send(json.dumps(msg))
        except Exception as exc:
            logger.warning("Gemini Live send failed, clearing socket for reconnect: %s", exc)
            self._ws = None

    async def _silence_pump(self) -> None:
        # Feeds silence frames if LiveKit DTX pauses mic packets, so server VAD ends turns promptly.
        silence = b"\x00" * OUT_CHUNK_BYTES
        try:
            while not self._closed and self._ws is not None:
                await asyncio.sleep(0.04)
                if (time.monotonic() - self._last_frame_ts) >= 0.06:
                    await self._send_audio_pcm(silence)
        except asyncio.CancelledError:
            pass

    async def handle_text_message(self, text: str) -> None:
        # Handles client control messages (ping and loopback toggle).
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return
        msg_type = payload.get("type")
        if msg_type == "ping":
            await self.websocket.send_json({"type": "pong", "t": payload.get("t")})
        elif msg_type == "loopback":
            self.loopback_enabled = bool(payload.get("enabled", False))

    async def _receive_loop(self) -> None:
        # Reads realtime audio, transcripts, interruptions, and tool calls from Gemini Live.
        try:
            async for raw_msg in self._ws:
                if self._closed:
                    break
                data = json.loads(raw_msg) if isinstance(raw_msg, (str, bytes)) else raw_msg
                await self._handle_server_event(data)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if not self._closed:
                logger.warning("Gemini Live receive loop ended, scheduling reconnect: %s", exc)
                self._ws = None
        finally:
            if not self._closed and self._ws is not None:
                self._ws = None

    async def _handle_server_event(self, data: dict[str, Any]) -> None:
        # Dispatches one Gemini Live server message (audio, transcription, toolCall, interrupt).
        tool_call = data.get("toolCall")
        if tool_call:
            await self._handle_tool_calls(tool_call.get("functionCalls") or [])
            return

        sc = data.get("serverContent")
        if not sc:
            return

        if sc.get("interrupted"):
            now = time.monotonic()
            recent_speech = (
                self._last_user_speech_ts is not None and (now - self._last_user_speech_ts) <= 1.5
            )
            if not recent_speech:
                # Spurious interrupt (noise, echo, a cough): keep speaking instead of cutting mid-sentence.
                logger.info("Ignoring spurious Gemini interrupt (no recent caller speech).")
                return
            logger.info(
                "Caller barge-in honoured (speech %.0f ms ago).",
                (now - (self._last_user_speech_ts or now)) * 1000.0,
            )
            self._out_buf.clear()
            if self._agent_buf.strip():
                # Emit the partial agent line so the transcript reflects the cut sentence.
                partial = self._agent_buf.strip()
                self._agent_buf = ""
                await self.websocket.send_json({"type": "transcript", "role": "agent", "text": partial, "language": "auto"})
            telemetry.record_barge_in(self.call_id)
            await self.websocket.send_json({"type": "barge_in", "reason": "gemini_native_vad", "speech_ms": 0})
            await self.websocket.send_json({"type": "interrupt"})
            await self.set_state("user_speaking")
            return

        in_tx = (sc.get("inputTranscription") or {}).get("text")
        if in_tx:
            self._user_buf += in_tx

        out_tx = (sc.get("outputTranscription") or {}).get("text")
        if out_tx:
            self._agent_buf += out_tx

        model_turn = sc.get("modelTurn") or {}
        for part in model_turn.get("parts") or []:
            inline = part.get("inlineData") or {}
            mime = str(inline.get("mimeType", ""))
            if inline.get("data") and "audio/pcm" in mime:
                if self._user_buf.strip():
                    user_text = self._user_buf.strip()
                    self._user_buf = ""
                    telemetry.record_transcript(self.call_id, "user", user_text, "auto")
                    await self.websocket.send_json({"type": "transcript", "role": "user", "text": user_text, "language": "auto"})

                pcm_24k = base64.b64decode(inline["data"])
                pcm_16k = resample_24k_to_16k(pcm_24k)
                if self._awaiting_first_audio:
                    self._awaiting_first_audio = False
                    response_ms = (
                        (time.monotonic() - self._last_user_speech_ts) * 1000.0
                        if self._last_user_speech_ts is not None
                        else 0.0
                    )
                    telemetry.record_timing(self.call_id, response_ms)
                    telemetry.record_turn_trace(
                        self.call_id,
                        llm_first_token_ms=response_ms,
                        llm_ms=response_ms,
                        tool_ms=float(self.call_context.get("last_turn_tool_ms") or 0.0),
                        response_ms=response_ms,
                    )
                    self.call_context["last_turn_tool_ms"] = 0.0
                    await self.set_state("agent_speaking")
                    await self.websocket.send_json({
                        "type": "timing",
                        "hangover_ms": 0.0,
                        "stt_ms": 0.0,
                        "llm_ms": round(response_ms, 1),
                        "tts_first_chunk_ms": 0.0,
                        "response_ms": round(response_ms, 1),
                    })

                self._audio_out_bytes += len(pcm_16k)
                telemetry.record_audio_chunk(self.call_id, pcm_16k)
                self._out_buf.extend(pcm_16k)
                while len(self._out_buf) >= OUT_CHUNK_BYTES:
                    chunk = bytes(self._out_buf[:OUT_CHUNK_BYTES])
                    del self._out_buf[:OUT_CHUNK_BYTES]
                    await self.websocket.send_bytes(chunk)

        if sc.get("turnComplete"):
            # Flush any trailing partial chunk so the last syllables are not clipped.
            if self._out_buf:
                tail = bytes(self._out_buf)
                self._out_buf.clear()
                if tail:
                    await self.websocket.send_bytes(tail)
            if self._user_buf.strip():
                user_text = self._user_buf.strip()
                self._user_buf = ""
                telemetry.record_transcript(self.call_id, "user", user_text, "auto")
                await self.websocket.send_json({"type": "transcript", "role": "user", "text": user_text, "language": "auto"})
            if self._agent_buf.strip():
                agent_text = self._agent_buf.strip()
                self._agent_buf = ""
                telemetry.record_transcript(self.call_id, "agent", agent_text, "auto")
                await self.websocket.send_json({"type": "transcript", "role": "agent", "text": agent_text, "language": "auto"})
            await self.set_state("listening")

    async def _handle_tool_calls(self, function_calls: list[dict[str, Any]]) -> None:
        # Executes requested booking tools against Postgres and sends results to Gemini Live.
        await self.set_state("thinking")
        responses = []
        for fc in function_calls:
            call_id = fc.get("id", "")
            name = fc.get("name", "")
            args_dict = fc.get("args") or {}
            args_json = json.dumps(args_dict)
            t0 = time.monotonic()
            result_str = await asyncio.to_thread(
                execute_tool_call,
                name,
                args_json,
                self.config,
                self.now,
                self.business_id,
                None,
                self.call_context,
            )
            tool_ms = round((time.monotonic() - t0) * 1000.0, 1)
            self.call_context["last_turn_tool_ms"] = round(
                float(self.call_context.get("last_turn_tool_ms") or 0.0) + tool_ms, 1
            )
            ok, summary = format_tool_summary(name, args_json, result_str)
            telemetry.record_tool(self.call_id, name, ok, summary, latency_ms=tool_ms)
            await self.websocket.send_json({
                "type": "tool",
                "name": name,
                "ok": ok,
                "summary": summary,
                "latency_ms": tool_ms,
                "arguments": args_json,
                "result": result_str,
            })
            responses.append({
                "id": call_id,
                "name": name,
                "response": json.loads(result_str),
            })
            if name == "handoff" and ok:
                try:
                    result_data = json.loads(result_str)
                except Exception:
                    result_data = {}
                telemetry.record_handoff(self.call_id, summary)
                await self.websocket.send_json({
                    "type": "handoff",
                    "reason": result_data.get("reason", ""),
                    "message": result_data.get("message", self.config.handoff_message),
                    "transfer_extension": result_data.get("transfer_extension"),
                })
            if name == "transfer_call" and ok:
                try:
                    result_data = json.loads(result_str)
                except Exception:
                    result_data = {}
                await self.websocket.send_json({
                    "type": "transfer",
                    "extension": result_data.get("extension"),
                    "reason": result_data.get("reason", ""),
                    "executed": result_data.get("executed", False),
                })
            if name == "hangup" and ok:
                try:
                    result_data = json.loads(result_str)
                except Exception:
                    result_data = {}
                await self.websocket.send_json({
                    "type": "hangup",
                    "reason": result_data.get("reason", ""),
                    "executed": result_data.get("executed", False),
                })

        if self._ws is not None and not self._closed:
            await self._ws.send(json.dumps({"toolResponse": {"functionResponses": responses}}))

    async def close(self) -> None:
        # Closes the Gemini Live WebSocket cleanly and persists call history.
        if self._closed:
            return
        self._closed = True
        self._out_buf.clear()
        if self._recv_task and not self._recv_task.done():
            self._recv_task.cancel()
        if self._silence_task and not self._silence_task.done():
            self._silence_task.cancel()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        telemetry.record_usage(
            self.call_id,
            stt_seconds=self._audio_in_bytes / 32000.0,
            stt_provider="gemini_live",
            tts_audio_seconds=self._audio_out_bytes / 32000.0,
            tts_provider="gemini_live",
            llm_model=self.model,
        )
        telemetry.end_call(self.call_id)
        await self.set_state("idle")
