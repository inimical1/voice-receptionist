"""Voice Activity Detection (VAD), Silero ONNX VAD, and semantic endpointing for 16kHz audio."""
import logging
import math
import os
import re
import struct
import time
from enum import Enum
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger("receptionist.vad")

FRAME_MS = 20
DEFAULT_SILERO_MODEL_PATH = Path(__file__).resolve().parent.parent / "models" / "silero_vad.onnx"

# Trailing hesitations, fillers, conjunctions, and prepositions that indicate the caller is pausing to think.
_INCOMPLETE_ENDINGS = (
    "uh", "uhh", "uhhh", "um", "umm", "ummm", "er", "err", "hmm", "hm",
    "wait", "hold on", "one second", "one moment", "let me check", "let me see",
    "actually", "basically", "like", "so", "and", "or", "but", "because",
    "for", "at", "on", "to", "with", "about", "my", "the", "a", "an",
    "ek minute", "ruko", "haan toh", "matlab", "ஒரு நிமிடம்",
)
_COMPLETE_PUNCT = (".", "?", "!", "।")


def is_utterance_incomplete(partial_transcript: str) -> bool:
    # Heuristic semantic endpointing check: returns True when the caller paused mid-thought.
    text = (partial_transcript or "").strip()
    if not text:
        return False
    if text.endswith(("...", "…", ",", "-", "—")):
        return True
    if text.endswith(_COMPLETE_PUNCT):
        return False
    lowered = re.sub(r"[^\w\s\u0900-\u097f\u0b80-\u0bff]+$", "", text.lower()).strip()
    if not lowered:
        return False
    for phrase in _INCOMPLETE_ENDINGS:
        if lowered == phrase or lowered.endswith(f" {phrase}"):
            return True
    return False


def is_vad_debug_enabled() -> bool:
    # Returns True when VAD_DEBUG env flag is set to a truthy value.
    return os.environ.get("VAD_DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}


def _env_bool(name: str, default: bool = False) -> bool:
    # Parses a boolean environment flag with a safe default.
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    # Parses an integer environment setting, falling back on invalid values.
    try:
        return int(os.environ.get(name, "").strip())
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    # Parses a float environment setting, falling back on invalid values.
    try:
        return float(os.environ.get(name, "").strip())
    except (TypeError, ValueError):
        return default


class VADEvent(Enum):
    SILENCE = "silence"
    SPEECH_START = "speech_start"
    SPEECH_CONTINUE = "speech_continue"
    SPEECH_END = "speech_end"


def compute_rms(pcm_bytes: bytes) -> float:
    # Calculates root-mean-square energy of 16-bit linear PCM audio samples.
    count = len(pcm_bytes) // 2
    if count == 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", pcm_bytes)
    sum_squares = sum(s * s for s in samples)
    return math.sqrt(sum_squares / count)


class VoiceActivityDetector:
    def __init__(
        self,
        min_speech_frames: int = 3,
        hangover_frames: int = 30,
        energy_threshold: float = 500.0,
        barge_in_threshold: float = 1200.0,
        barge_in_ms: int = 260,
        backchannel_max_ms: int = 240,
        duck_enabled: bool = False,
        duck_ms: int = 120,
    ) -> None:
        # Initializes VAD parameters for turn endpointing, barge-in gating, and optional ducking.
        self.min_speech_frames = min_speech_frames
        self.hangover_frames = hangover_frames
        self.energy_threshold = energy_threshold
        self.barge_in_threshold = barge_in_threshold
        self.barge_in_ms = barge_in_ms
        self.barge_in_frames = max(1, math.ceil(barge_in_ms / FRAME_MS))
        self.backchannel_max_ms = backchannel_max_ms
        self.duck_enabled = duck_enabled
        self.duck_ms = duck_ms
        self.duck_frames = max(1, math.ceil(duck_ms / FRAME_MS))

        self.noise_floor = energy_threshold * 0.5
        self.is_speech_active = False
        self.consecutive_speech = 0
        self.consecutive_silence = 0
        self.last_speech_time: float | None = None
        self.frame_count = 0
        self.last_rms = 0.0
        self.last_threshold = energy_threshold
        self.last_speech_frames = 0
        self.barge_in_speech_frames = 0
        self.is_ducked = False
        self.backchannel_ignored_count = 0
        self.audio_buffer = bytearray()

    def process_barge_in_frame(self, pcm_bytes: bytes) -> str | None:
        # Evaluates a 20ms frame during agent_speaking with higher threshold, gating, and ducking.
        self.frame_count += 1
        rms = compute_rms(pcm_bytes)
        threshold = max(self.barge_in_threshold, self.noise_floor * 2.5)
        self.last_rms = rms
        self.last_threshold = threshold

        if rms >= threshold:
            self.barge_in_speech_frames += 1
            self.last_speech_frames = self.barge_in_speech_frames
            self.last_speech_time = time.monotonic()
            speech_ms = self.barge_in_speech_frames * FRAME_MS

            if is_vad_debug_enabled():
                logger.info(
                    "[VAD] frame=%d barge_in_frames=%d rms=%.1f noise_floor=%.1f threshold=%.1f speech_ms=%d",
                    self.frame_count,
                    self.barge_in_speech_frames,
                    rms,
                    self.noise_floor,
                    threshold,
                    speech_ms,
                )

            if self.barge_in_speech_frames >= self.barge_in_frames and speech_ms > self.backchannel_max_ms:
                self.is_ducked = False
                return "barge_in"
            if self.barge_in_speech_frames >= self.barge_in_frames and self.backchannel_max_ms == 0:
                self.is_ducked = False
                return "barge_in"
            if self.duck_enabled and not self.is_ducked and self.barge_in_speech_frames >= self.duck_frames:
                self.is_ducked = True
                return "duck"
            return None

        # Below barge-in threshold: record ignored short bursts/backchannels and unduck if needed.
        if self.barge_in_speech_frames > 0:
            speech_ms = self.barge_in_speech_frames * FRAME_MS
            if speech_ms <= max(self.backchannel_max_ms, self.barge_in_ms):
                self.backchannel_ignored_count += 1
                logger.info(
                    "[VAD] backchannel_or_noise_ignored speech_ms=%d count=%d",
                    speech_ms,
                    self.backchannel_ignored_count,
                )
        self.barge_in_speech_frames = 0
        self.noise_floor = self.noise_floor * 0.95 + rms * 0.05
        if self.is_ducked:
            self.is_ducked = False
            return "unduck"
        return None

    def reset_barge_in(self) -> None:
        # Clears only active barge-in counters and duck state.
        self.barge_in_speech_frames = 0
        self.is_ducked = False

    def _log_debug(self, event: VADEvent, rms: float, threshold: float) -> None:
        # Logs per-frame VAD measurements when VAD_DEBUG is enabled.
        if is_vad_debug_enabled():
            logger.info(
                "[VAD] frame=%d speech_frames=%d rms=%.1f noise_floor=%.1f threshold=%.1f event=%s",
                self.frame_count,
                self.consecutive_speech,
                rms,
                self.noise_floor,
                threshold,
                event.value,
            )

    def effective_hangover_frames(self, partial_transcript: str = "") -> int:
        # Extends silence hangover when semantic endpointing detects a mid-thought pause ("uhh...", "let me check").
        if is_utterance_incomplete(partial_transcript):
            extra_frames = max(1, math.ceil(700 / FRAME_MS))
            return self.hangover_frames + extra_frames
        return self.hangover_frames

    def process_frame(self, pcm_bytes: bytes, partial_transcript: str = "") -> tuple[VADEvent, bytes | None]:
        # Evaluates a 20ms PCM frame and yields VAD state transitions alongside buffered speech.
        self.frame_count += 1
        rms = compute_rms(pcm_bytes)

        # Dynamic threshold based on adaptive noise floor
        dynamic_threshold = max(self.energy_threshold, self.noise_floor * 2.5)
        self.last_rms = rms
        self.last_threshold = dynamic_threshold

        if rms >= dynamic_threshold:
            self.consecutive_speech += 1
            self.consecutive_silence = 0
            self.last_speech_frames = self.consecutive_speech
            self.last_speech_time = time.monotonic()

            if not self.is_speech_active:
                if self.consecutive_speech >= self.min_speech_frames:
                    self.is_speech_active = True
                    self.audio_buffer.extend(pcm_bytes)
                    self._log_debug(VADEvent.SPEECH_START, rms, dynamic_threshold)
                    return VADEvent.SPEECH_START, None
                self._log_debug(VADEvent.SILENCE, rms, dynamic_threshold)
                return VADEvent.SILENCE, None

            self.audio_buffer.extend(pcm_bytes)
            self._log_debug(VADEvent.SPEECH_CONTINUE, rms, dynamic_threshold)
            return VADEvent.SPEECH_CONTINUE, None

        # Energy is below threshold (silence/background noise)
        self.consecutive_silence += 1
        self.consecutive_speech = 0

        # Update noise floor slowly during silence
        self.noise_floor = self.noise_floor * 0.95 + rms * 0.05

        if self.is_speech_active:
            self.audio_buffer.extend(pcm_bytes)
            if self.consecutive_silence >= self.effective_hangover_frames(partial_transcript):
                self.is_speech_active = False
                completed_audio = bytes(self.audio_buffer)
                self.audio_buffer.clear()
                self.consecutive_silence = 0
                self._log_debug(VADEvent.SPEECH_END, rms, dynamic_threshold)
                return VADEvent.SPEECH_END, completed_audio
            self._log_debug(VADEvent.SPEECH_CONTINUE, rms, dynamic_threshold)
            return VADEvent.SPEECH_CONTINUE, None

        self._log_debug(VADEvent.SILENCE, rms, dynamic_threshold)
        return VADEvent.SILENCE, None

    def reset(self) -> None:
        # Clears internal state counters and discards buffered audio.
        self.is_speech_active = False
        self.consecutive_speech = 0
        self.consecutive_silence = 0
        self.last_speech_time = None
        self.frame_count = 0
        self.last_rms = 0.0
        self.last_threshold = self.energy_threshold
        self.last_speech_frames = 0
        self.barge_in_speech_frames = 0
        self.is_ducked = False
        self.audio_buffer.clear()


class SileroVAD(VoiceActivityDetector):
    """Neural Silero VAD v5 (ONNX Runtime, 16 kHz) with sustained-speech barge-in and semantic endpointing."""

    _SILERO_WINDOW = 512  # 32 ms at 16 kHz
    _SILERO_CONTEXT = 64

    def __init__(
        self,
        model_path: str | Path | None = None,
        speech_prob_threshold: float = 0.5,
        barge_in_prob_threshold: float = 0.65,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        import onnxruntime as ort

        resolved = Path(model_path or os.environ.get("SILERO_MODEL_PATH") or DEFAULT_SILERO_MODEL_PATH)
        if not resolved.exists():
            raise FileNotFoundError(f"Silero VAD model not found at {resolved}")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self._session = ort.InferenceSession(str(resolved), sess_options=opts, providers=["CPUExecutionProvider"])
        self.speech_prob_threshold = speech_prob_threshold
        self.barge_in_prob_threshold = barge_in_prob_threshold
        self._sr = np.array(16000, dtype=np.int64)
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, self._SILERO_CONTEXT), dtype=np.float32)
        self._sample_buf = np.zeros(0, dtype=np.float32)
        self.last_prob: float = 0.0

    def _infer_prob(self, pcm_bytes: bytes) -> float:
        # Feeds 16 kHz PCM16 bytes through Silero 512-sample windows and returns latest speech probability.
        if not pcm_bytes:
            return self.last_prob
        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        self._sample_buf = np.concatenate([self._sample_buf, samples])
        while len(self._sample_buf) >= self._SILERO_WINDOW:
            chunk = self._sample_buf[: self._SILERO_WINDOW].reshape(1, self._SILERO_WINDOW)
            self._sample_buf = self._sample_buf[self._SILERO_WINDOW :]
            inp = np.concatenate([self._context, chunk], axis=1)
            out, self._state = self._session.run(
                None,
                {"input": inp, "state": self._state, "sr": self._sr},
            )
            self._context = chunk[:, -self._SILERO_CONTEXT :]
            self.last_prob = float(out[0, 0])
        return self.last_prob

    def process_barge_in_frame(self, pcm_bytes: bytes) -> str | None:
        # Uses Silero speech probability + energy floor to reject noise/echo/backchannels during playback.
        self.frame_count += 1
        rms = compute_rms(pcm_bytes)
        prob = self._infer_prob(pcm_bytes)
        self.last_rms = rms
        self.last_threshold = self.barge_in_prob_threshold
        is_speech = prob >= self.barge_in_prob_threshold and rms >= self.barge_in_threshold

        if is_speech:
            self.barge_in_speech_frames += 1
            self.last_speech_frames = self.barge_in_speech_frames
            self.last_speech_time = time.monotonic()
            speech_ms = self.barge_in_speech_frames * FRAME_MS
            if self.barge_in_speech_frames >= self.barge_in_frames and (
                speech_ms > self.backchannel_max_ms or self.backchannel_max_ms == 0
            ):
                self.is_ducked = False
                return "barge_in"
            if self.duck_enabled and not self.is_ducked and self.barge_in_speech_frames >= self.duck_frames:
                self.is_ducked = True
                return "duck"
            return None

        if self.barge_in_speech_frames > 0:
            speech_ms = self.barge_in_speech_frames * FRAME_MS
            if speech_ms <= max(self.backchannel_max_ms, self.barge_in_ms):
                self.backchannel_ignored_count += 1
        self.barge_in_speech_frames = 0
        if self.is_ducked:
            self.is_ducked = False
            return "unduck"
        return None

    def process_frame(self, pcm_bytes: bytes, partial_transcript: str = "") -> tuple[VADEvent, bytes | None]:
        # Runs Silero neural speech detection with semantic hangover endpointing.
        self.frame_count += 1
        rms = compute_rms(pcm_bytes)
        prob = self._infer_prob(pcm_bytes)
        self.last_rms = rms
        self.last_threshold = self.speech_prob_threshold

        if prob >= self.speech_prob_threshold:
            self.consecutive_speech += 1
            self.consecutive_silence = 0
            self.last_speech_frames = self.consecutive_speech
            self.last_speech_time = time.monotonic()

            if not self.is_speech_active:
                if self.consecutive_speech >= self.min_speech_frames:
                    self.is_speech_active = True
                    self.audio_buffer.extend(pcm_bytes)
                    return VADEvent.SPEECH_START, None
                return VADEvent.SILENCE, None

            self.audio_buffer.extend(pcm_bytes)
            return VADEvent.SPEECH_CONTINUE, None

        self.consecutive_silence += 1
        self.consecutive_speech = 0

        if self.is_speech_active:
            self.audio_buffer.extend(pcm_bytes)
            if self.consecutive_silence >= self.effective_hangover_frames(partial_transcript):
                self.is_speech_active = False
                completed_audio = bytes(self.audio_buffer)
                self.audio_buffer.clear()
                self.consecutive_silence = 0
                return VADEvent.SPEECH_END, completed_audio
            return VADEvent.SPEECH_CONTINUE, None

        return VADEvent.SILENCE, None

    def reset(self) -> None:
        super().reset()
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, self._SILERO_CONTEXT), dtype=np.float32)
        self._sample_buf = np.zeros(0, dtype=np.float32)
        self.last_prob = 0.0


def create_vad(mode: str | None = None) -> VoiceActivityDetector:
    # Builds the configured VAD backend from env vars or live settings.yaml defaults.
    cfg: dict = {}
    try:
        from receptionist.settings_store import load_settings
        cfg = load_settings()
    except Exception:
        pass

    selected = (mode or os.environ.get("VAD_MODE") or str(cfg.get("vad_mode", "energy"))).strip().lower()
    common_kwargs: dict[str, Any] = {
        "hangover_frames": max(1, math.ceil(_env_int("VAD_HANGOVER_MS", int(cfg.get("vad_hangover_ms", 450))) / FRAME_MS)),
        "energy_threshold": _env_float("VAD_ENERGY_THRESHOLD", float(cfg.get("vad_energy_threshold", 500.0))),
        "barge_in_threshold": _env_float("BARGE_IN_THRESHOLD", float(cfg.get("barge_in_threshold", 1200.0))),
        "barge_in_ms": _env_int("BARGE_IN_MS", int(cfg.get("barge_in_ms", 260))),
        "backchannel_max_ms": _env_int("BACKCHANNEL_MAX_MS", int(cfg.get("backchannel_max_ms", 240))),
        "duck_enabled": _env_bool("DUCK_ENABLED", bool(cfg.get("duck_enabled", False))),
        "duck_ms": _env_int("DUCK_MS", int(cfg.get("duck_ms", 120))),
    }

    if selected == "silero":
        try:
            return SileroVAD(**common_kwargs)
        except Exception as exc:
            logger.warning("Silero ONNX VAD unavailable (%s); falling back to energy VAD.", exc)
    elif selected == "webrtc":
        try:
            import webrtcvad  # noqa: F401
            logger.warning("WebRTC VAD adapter requested but not yet enabled; falling back to energy VAD.")
        except ImportError:
            logger.warning("VAD_MODE=webrtc requires optional package 'webrtcvad-wheels'; falling back to energy VAD.")
    elif selected != "energy":
        logger.warning("Unknown VAD_MODE=%r; falling back to energy VAD.", selected)

    return VoiceActivityDetector(**common_kwargs)
