"""Automated end-to-end voice eval runner (clean + noisy-mixed audio, multilingual).

Streams real 16 kHz WAV audio clips (clean and mixed with background fan/keyboard noise)
through VAD -> STT -> LLM + tools -> TTS and scores transcript capture, expected tool/answer
behavior, and response latency.

Usage:
    .venv/bin/python evals/run_voice_evals.py --pipeline modular_sarvam
    .venv/bin/python evals/run_voice_evals.py --pipeline deepgram_gemini
"""
from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import os
import sys
import wave
from pathlib import Path
from typing import Any

import numpy as np
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from receptionist.config import load_business_config  # noqa: E402
from receptionist.llm import LLMClient  # noqa: E402
from receptionist.orchestrator import CallOrchestrator  # noqa: E402
from receptionist.stt import get_stt_provider  # noqa: E402
from receptionist.tts import get_tts_provider  # noqa: E402

AUDIO_DIR = ROOT_DIR / "benchmarks" / "audio"
NOISE_DIR = ROOT_DIR / "benchmarks" / "noise"
RESULTS_DIR = ROOT_DIR / "evals" / "results"
CONFIG_PATH = ROOT_DIR / "config" / "businesses" / "salon.yaml"
FRAME_BYTES = 640

VOICE_CASES = [
    {"id": "clean_en_hours", "clip": "en_info_hours.wav", "noise": None, "expect_keywords": ["10", "8", "open", "hour", "am", "pm"]},
    {"id": "noisy_fan_en_hours", "clip": "en_info_hours.wav", "noise": "noise_fan_hum.wav", "snr_db": 10.0, "expect_keywords": ["10", "8", "open", "hour", "am", "pm"]},
    {"id": "noisy_kbd_en_avail", "clip": "en_avail_haircut.wav", "noise": "noise_keyboard_clicks.wav", "snr_db": 12.0, "expect_tool": "check_availability"},
    {"id": "clean_hi_price", "clip": "hi_info_price.wav", "noise": None, "expect_keywords": ["400", "500", "1200", "250", "800", "rupee", "₹"]},
    {"id": "clean_ta_avail", "clip": "ta_avail_haircut.wav", "noise": None, "expect_tool": "check_availability"},
]


def load_pcm(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        return np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32)


def mix_with_noise(speech: np.ndarray, noise: np.ndarray, snr_db: float = 10.0) -> bytes:
    # Loops noise to speech length and mixes at the target signal-to-noise ratio (dB).
    if len(noise) == 0:
        return np.clip(speech, -32768, 32767).astype(np.int16).tobytes()
    reps = int(np.ceil(len(speech) / len(noise)))
    tiled = np.tile(noise, reps)[: len(speech)]
    s_rms = float(np.sqrt(np.mean(speech ** 2))) + 1e-6
    n_rms = float(np.sqrt(np.mean(tiled ** 2))) + 1e-6
    scale = (s_rms / (10.0 ** (snr_db / 20.0))) / n_rms
    mixed = speech + tiled * scale
    return np.clip(mixed, -32768, 32767).astype(np.int16).tobytes()


class CaptureWS:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.audio_bytes = 0

    async def send_json(self, data: dict[str, Any]) -> None:
        self.events.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.audio_bytes += len(data)


async def run_case(case: dict[str, Any], config, stt, tts, llm) -> dict[str, Any]:
    speech = load_pcm(AUDIO_DIR / case["clip"])
    if case.get("noise") and (NOISE_DIR / case["noise"]).exists():
        noise = load_pcm(NOISE_DIR / case["noise"])
        raw_pcm = mix_with_noise(speech, noise, snr_db=float(case.get("snr_db", 10.0)))
    else:
        raw_pcm = np.clip(speech, -32768, 32767).astype(np.int16).tobytes()

    ws = CaptureWS()
    orch = CallOrchestrator(ws, config, stt=stt, tts=tts, client=llm, transport_name="voice_eval")  # type: ignore[arg-type]
    frames = [raw_pcm[i : i + FRAME_BYTES] for i in range(0, len(raw_pcm), FRAME_BYTES)]
    silence = b"\x00" * FRAME_BYTES
    for fr in frames:
        await orch.handle_binary_frame(fr)
        if getattr(stt, "supports_streaming", False):
            await asyncio.sleep(0.01)
    for _ in range(orch.vad.hangover_frames + 5):
        await orch.handle_binary_frame(silence)
        if orch.active_turn_task is not None:
            break
    if orch.active_turn_task is not None:
        await orch.active_turn_task
    await orch.close()

    user_tx = " ".join(e.get("text", "") for e in ws.events if e.get("type") == "transcript" and e.get("role") == "user").strip()
    agent_tx = " ".join(e.get("text", "") for e in ws.events if e.get("type") == "transcript" and e.get("role") == "agent").strip()
    tools = [e.get("name") for e in ws.events if e.get("type") == "tool"]
    timings = [e for e in ws.events if e.get("type") == "timing"]
    response_ms = float(timings[0].get("response_ms", 0.0)) if timings else 0.0

    passed = bool(user_tx) and bool(agent_tx) and ws.audio_bytes > 0
    if passed and case.get("expect_tool"):
        passed = case["expect_tool"] in tools
    if passed and case.get("expect_keywords"):
        low = agent_tx.lower()
        passed = any(k.lower() in low for k in case["expect_keywords"])

    return {
        "id": case["id"],
        "clip": case["clip"],
        "noise": case.get("noise"),
        "passed": passed,
        "user_transcript": user_tx,
        "agent_reply": agent_tx,
        "tools": tools,
        "response_ms": round(response_ms, 1),
        "audio_bytes": ws.audio_bytes,
    }


async def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="End-to-end voice eval suite (clean + noisy audio).")
    parser.add_argument("--pipeline", choices=["modular_sarvam", "deepgram_gemini"], default="modular_sarvam")
    args = parser.parse_args()

    config = load_business_config(CONFIG_PATH)
    if args.pipeline == "deepgram_gemini":
        from receptionist.deepgram_service import DeepgramStreamingSTT, DeepgramTTS
        stt = DeepgramStreamingSTT()
        tts = DeepgramTTS()
        llm = LLMClient(
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            model="gemini-2.5-flash",
            api_key=os.environ.get("GEMINI_API_KEY", ""),
        )
    else:
        stt = get_stt_provider()
        tts = get_tts_provider()
        llm = LLMClient()

    for svc in (stt, tts):
        if hasattr(svc, "warm_up"):
            await svc.warm_up()

    results = []
    try:
        for case in VOICE_CASES:
            res = await run_case(case, config, stt, tts, llm)
            results.append(res)
            status = "PASS" if res["passed"] else "FAIL"
            print(f"[{status}] {res['id']}: {res['response_ms']}ms | tools={res['tools']} | user='{res['user_transcript'][:50]}'")
    finally:
        for svc in (stt, tts):
            if hasattr(svc, "aclose"):
                await svc.aclose()
        if hasattr(llm, "close"):
            llm.close()

    passed_n = sum(1 for r in results if r["passed"])
    print(f"\nVOICE EVAL SUMMARY ({args.pipeline}): {passed_n}/{len(results)} passed")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out = RESULTS_DIR / f"voice_evals_{args.pipeline}_{stamp}.json"
    out.write_text(json.dumps({"pipeline": args.pipeline, "passed": passed_n, "total": len(results), "results": results}, indent=2), encoding="utf-8")
    print(f"Saved {out}")
    return 0 if passed_n == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
