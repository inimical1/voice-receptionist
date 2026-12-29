"""Streaming vs blocking latency benchmark for the Les voice pipeline.

Measures time-to-first-audio (response_ms) plus per-stage timings on the same
16 kHz WAV clip, through the real CallOrchestrator streaming path (STT ->
streaming LLM -> sentence-boundary TTS) or the old blocking path.

Usage:
    .venv/bin/python scripts/bench_streaming.py --mode streaming --runs 10 --clip en_info_hours.wav
    .venv/bin/python scripts/bench_streaming.py --mode batch --runs 10 --clip en_info_hours.wav
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import datetime
import sys
import time
import wave
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from receptionist.agent import run_agent_turn  # noqa: E402
from receptionist.config import load_business_config  # noqa: E402
from receptionist.llm import LLMClient  # noqa: E402
from receptionist.orchestrator import CallOrchestrator  # noqa: E402
from receptionist.prompts import build_system_prompt  # noqa: E402
from receptionist.stt import get_stt_provider  # noqa: E402
from receptionist.tts import get_tts_provider  # noqa: E402
from receptionist.vad import VADEvent, create_vad  # noqa: E402

FRAME_BYTES_20MS = 640
CONFIG_PATH = ROOT_DIR / "config" / "businesses" / "salon.yaml"
RESULTS_DIR = ROOT_DIR / "benchmarks" / "results"


def read_pcm_frames(wav_path: Path) -> list[bytes]:
    # Reads 16 kHz mono 16-bit WAV and slices into 20 ms frames.
    with wave.open(str(wav_path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    return [raw[i : i + FRAME_BYTES_20MS] for i in range(0, len(raw), FRAME_BYTES_20MS)]


def percentile(values: list[float], pct: float) -> float:
    # Computes a linear-interpolated percentile over numeric values.
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(ordered) - 1)
    return ordered[f] + (k - f) * (ordered[c] - ordered[f])


class CaptureTransport:
    """In-memory transport capturing timing events and audio chunks."""

    def __init__(self) -> None:
        self.events: list[dict] = []
        self.audio: list[bytes] = []

    async def send_json(self, data: dict) -> None:
        self.events.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.audio.append(data)


def detect_speech(frames: list[bytes]) -> tuple[bytes, float]:
    # Runs frames through VAD and returns buffered speech audio + hangover ms.
    vad = create_vad()
    silence = b"\x00" * FRAME_BYTES_20MS
    speech_audio = None
    for frame in frames:
        event, audio = vad.process_frame(frame)
        if event == VADEvent.SPEECH_END and audio:
            speech_audio = audio
            break
    if not speech_audio:
        for _ in range(vad.hangover_frames + 5):
            event, audio = vad.process_frame(silence)
            if event == VADEvent.SPEECH_END and audio:
                speech_audio = audio
                break
    if not speech_audio:
        speech_audio = bytes(vad.audio_buffer)
        vad.audio_buffer.clear()
    return speech_audio, float(vad.hangover_frames * 20.0)


async def run_streaming(speech_audio: bytes, hangover_ms: float, config, stt, tts, llm) -> dict:
    # Runs one turn through CallOrchestrator's streaming path and reads its timing event.
    transport = CaptureTransport()
    orch = CallOrchestrator(
        transport,  # type: ignore[arg-type]
        config,
        stt=stt,
        tts=tts,
        client=llm,
        transport_name="bench",
    )
    t0 = time.monotonic()
    await orch._process_turn(speech_audio, t0, hangover_ms)
    timings = [e for e in transport.events if e.get("type") == "timing"]
    await orch.close()
    if not timings:
        return {"response_ms": 0.0, "hangover_ms": hangover_ms, "stt_ms": 0.0, "llm_ms": 0.0, "tts_first_chunk_ms": 0.0}
    t = timings[0]
    return {
        "response_ms": float(t.get("response_ms") or 0.0),
        "hangover_ms": float(t.get("hangover_ms") or hangover_ms),
        "stt_ms": float(t.get("stt_ms") or 0.0),
        "llm_first_token_ms": float(t.get("llm_first_token_ms") or 0.0),
        "llm_ms": float(t.get("llm_ms") or 0.0),
        "tts_first_chunk_ms": float(t.get("tts_first_chunk_ms") or 0.0),
    }


async def run_batch(speech_audio: bytes, hangover_ms: float, config, stt, tts, llm) -> dict:
    # Runs one turn through the old blocking agent loop + full-sentence TTS.
    tz = ZoneInfo(config.business.timezone)
    simulated_now = datetime.datetime.now(tz=tz)
    t_stt = time.monotonic()
    transcript = await stt.transcribe(speech_audio)
    stt_ms = (time.monotonic() - t_stt) * 1000.0
    messages = [
        {"role": "system", "content": build_system_prompt(config, simulated_now)},
        {"role": "user", "content": transcript},
    ]
    t_llm = time.monotonic()
    reply, _ = run_agent_turn(messages, llm, config, simulated_now, business_id="bench")
    llm_ms = (time.monotonic() - t_llm) * 1000.0
    t_tts = time.monotonic()
    tts_first_ms = 0.0
    async for _chunk in tts.synthesize(reply):
        tts_first_ms = (time.monotonic() - t_tts) * 1000.0
        break
    return {
        "response_ms": hangover_ms + stt_ms + llm_ms + tts_first_ms,
        "hangover_ms": hangover_ms,
        "stt_ms": stt_ms,
        "llm_first_token_ms": llm_ms,
        "llm_ms": llm_ms,
        "tts_first_chunk_ms": tts_first_ms,
    }


async def run_streaming_frames(frames: list[bytes], config, stt, tts, llm) -> dict:
    # Streams 20ms frames end-to-end through CallOrchestrator (including live streaming STT when supported).
    transport = CaptureTransport()
    orch = CallOrchestrator(
        transport,  # type: ignore[arg-type]
        config,
        stt=stt,
        tts=tts,
        client=llm,
        transport_name="bench",
    )
    silence = b"\x00" * FRAME_BYTES_20MS
    for frame in frames:
        await orch.handle_binary_frame(frame)
        if getattr(stt, "supports_streaming", False):
            await asyncio.sleep(0.01)
    for _ in range(orch.vad.hangover_frames + 5):
        await orch.handle_binary_frame(silence)
        if orch.active_turn_task is not None:
            break
        if getattr(stt, "supports_streaming", False):
            await asyncio.sleep(0.01)
    if orch.active_turn_task is not None:
        await orch.active_turn_task
    timings = [e for e in transport.events if e.get("type") == "timing"]
    await orch.close()
    if not timings:
        return {"response_ms": 0.0, "hangover_ms": 0.0, "stt_ms": 0.0, "llm_first_token_ms": 0.0, "llm_ms": 0.0, "tts_first_chunk_ms": 0.0}
    t = timings[0]
    return {
        "response_ms": float(t.get("response_ms") or 0.0),
        "hangover_ms": float(t.get("hangover_ms") or 0.0),
        "stt_ms": float(t.get("stt_ms") or 0.0),
        "llm_first_token_ms": float(t.get("llm_first_token_ms") or 0.0),
        "llm_ms": float(t.get("llm_ms") or 0.0),
        "tts_first_chunk_ms": float(t.get("tts_first_chunk_ms") or 0.0),
    }


async def run_gemini_live_frames(frames: list[bytes], config) -> dict:
    # Streams 20ms frames into GeminiLiveSession and measures mouth-to-ear first-audio response_ms.
    from receptionist.gemini_live import GeminiLiveSession

    transport = CaptureTransport()
    session = GeminiLiveSession(transport, config, transport_name="bench")
    await session.warm_up()
    silence = b"\x00" * FRAME_BYTES_20MS
    for frame in frames:
        await session.handle_binary_frame(frame)
        await asyncio.sleep(0.015)
    for _ in range(30):
        await session.handle_binary_frame(silence)
        await asyncio.sleep(0.02)
        if any(e.get("type") == "timing" for e in transport.events):
            break
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and not any(e.get("type") == "timing" for e in transport.events):
        await asyncio.sleep(0.05)
    timings = [e for e in transport.events if e.get("type") == "timing"]
    await session.close()
    if not timings:
        return {"response_ms": 0.0, "hangover_ms": 0.0, "stt_ms": 0.0, "llm_first_token_ms": 0.0, "llm_ms": 0.0, "tts_first_chunk_ms": 0.0}
    t = timings[0]
    return {
        "response_ms": float(t.get("response_ms") or 0.0),
        "hangover_ms": 0.0,
        "stt_ms": 0.0,
        "llm_first_token_ms": float(t.get("response_ms") or 0.0),
        "llm_ms": float(t.get("response_ms") or 0.0),
        "tts_first_chunk_ms": 0.0,
    }


async def main() -> int:
    # Runs the benchmark for one clip and writes a CSV to benchmarks/results.
    import os
    from dotenv import load_dotenv
    load_dotenv()

    parser = argparse.ArgumentParser(description="Streaming vs blocking voice latency benchmark.")
    parser.add_argument("--mode", choices=["streaming", "batch"], default="streaming")
    parser.add_argument("--pipeline", choices=["modular_sarvam", "deepgram_sarvam", "deepgram_gemini", "gemini_live"], default="modular_sarvam")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--clip", default="en_info_hours.wav")
    parser.add_argument("--audio-dir", type=Path, default=ROOT_DIR / "benchmarks" / "audio")
    args = parser.parse_args()

    config = load_business_config(CONFIG_PATH)
    frames = read_pcm_frames(args.audio_dir / args.clip)

    if args.pipeline == "gemini_live":
        print(f"Pipeline=gemini_live clip={args.clip} runs={args.runs}")
        rows: list[dict] = []
        for i in range(1, args.runs + 1):
            res = await run_gemini_live_frames(frames, config)
            res["run"] = i
            res["clip"] = args.clip
            res["mode"] = "gemini_live"
            rows.append(res)
            print(f"  run {i:02d}: response={res['response_ms']:7.1f} ms")
        r = [x["response_ms"] for x in rows if x["response_ms"] > 0]
        print(f"\nGEMINI_LIVE OVERALL: p50={percentile(r, 50):.1f} ms | p95={percentile(r, 95):.1f} ms (n={len(r)})")
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        out = RESULTS_DIR / f"streaming_gemini_live_{stamp}.csv"
        with out.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["clip", "mode", "run", "response_ms", "hangover_ms", "stt_ms", "llm_first_token_ms", "llm_ms", "tts_first_chunk_ms"])
            writer.writeheader()
            writer.writerows(rows)
        print(f"Saved {out}")
        return 0

    if args.pipeline == "deepgram_gemini":
        from receptionist.deepgram_service import DeepgramStreamingSTT, DeepgramTTS
        stt = DeepgramStreamingSTT()
        tts = DeepgramTTS()
        llm = LLMClient(
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            model="gemini-2.5-flash",
            api_key=os.environ.get("GEMINI_API_KEY", ""),
        )
    elif args.pipeline == "deepgram_sarvam":
        from receptionist.deepgram_service import DeepgramStreamingSTT, DeepgramTTS
        stt = DeepgramStreamingSTT()
        tts = DeepgramTTS()
        llm = LLMClient()
    else:
        stt = get_stt_provider()
        tts = get_tts_provider()
        llm = LLMClient()
    for svc in (stt, tts):
        if hasattr(svc, "warm_up"):
            await svc.warm_up()
    if hasattr(llm, "warm_up"):
        llm.warm_up()

    print(f"Pipeline={args.pipeline} Mode={args.mode} clip={args.clip} runs={args.runs} stt={type(stt).__name__} llm={llm.model} tts={type(tts).__name__}")
    rows = []
    try:
        for i in range(1, args.runs + 1):
            if args.mode == "streaming" and getattr(stt, "supports_streaming", False):
                res = await run_streaming_frames(frames, config, stt, tts, llm)
            else:
                speech_audio, hangover_ms = detect_speech(frames)
                if args.mode == "streaming":
                    res = await run_streaming(speech_audio, hangover_ms, config, stt, tts, llm)
                else:
                    res = await run_batch(speech_audio, hangover_ms, config, stt, tts, llm)
            res["run"] = i
            res["clip"] = args.clip
            res["mode"] = f"{args.pipeline}:{args.mode}"
            rows.append(res)
            print(f"  run {i:02d}: response={res['response_ms']:7.1f} ms | stt={res['stt_ms']:6.1f} | llm_ttft={res['llm_first_token_ms']:6.1f} | tts_first={res['tts_first_chunk_ms']:6.1f} | hangover={res['hangover_ms']:.0f}")
    finally:
        for svc in (stt, tts):
            if hasattr(svc, "aclose"):
                await svc.aclose()
        if hasattr(llm, "close"):
            llm.close()

    r = [x["response_ms"] for x in rows if x["response_ms"] > 0]
    print(f"\n{args.pipeline.upper()} ({args.mode.upper()}) OVERALL: p50={percentile(r, 50):.1f} ms | p95={percentile(r, 95):.1f} ms (n={len(r)})")

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out = RESULTS_DIR / f"streaming_{args.pipeline}_{args.mode}_{stamp}.csv"
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["clip", "mode", "run", "response_ms", "hangover_ms", "stt_ms", "llm_first_token_ms", "llm_ms", "tts_first_chunk_ms"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"Saved {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
