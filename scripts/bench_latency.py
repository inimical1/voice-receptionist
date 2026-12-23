"""Benchmark script measuring end-to-end latency across VAD, STT, LLM, and TTS."""
import argparse
import asyncio
import csv
import datetime
import sys
import time
import uuid
import wave
from pathlib import Path
from zoneinfo import ZoneInfo

# Ensure root package is importable when executed directly
sys.path.insert(0, str(Path(__file__).parent.parent))

from receptionist.agent import run_agent_turn
from receptionist.settings_store import get_active_business_config_path
from receptionist.config import load_business_config
from receptionist.db import get_connection
from receptionist.llm import LLMClient
from receptionist.prompts import build_system_prompt
from receptionist.stt import get_stt_provider
from receptionist.tts import get_tts_provider
from receptionist.vad import VADEvent, create_vad

FRAME_BYTES_20MS = 640


def parse_arguments() -> argparse.Namespace:
    # Parses command line flags for runs count, audio directory, and results directory.
    parser = argparse.ArgumentParser(description="Voice Receptionist Latency Benchmark Harness")
    parser.add_argument("--runs", "-n", type=int, default=5, help="Number of benchmark iterations per clip (default: 5)")
    parser.add_argument("--audio-dir", type=str, default="benchmarks/audio", help="Directory containing reference WAV clips")
    parser.add_argument("--results-dir", type=str, default="benchmarks/results", help="Directory where CSV results are saved")
    parser.add_argument("--clip", type=str, default=None, help="Filter for a specific clip filename")
    return parser.parse_args()


def read_pcm_frames(wav_path: Path) -> list[bytes]:
    # Reads 16kHz mono audio from a WAV file and slices into 20ms PCM frames.
    with wave.open(str(wav_path), "rb") as wf:
        sample_rate = wf.getframerate()
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        raw_data = wf.readframes(wf.getnframes())

    if sample_rate != 16000 or channels != 1 or sampwidth != 2:
        print(f"Warning: {wav_path.name} is {sample_rate}Hz {channels}ch (expected 16kHz 16-bit mono). Resampling may be required.")

    frames = [raw_data[i : i + FRAME_BYTES_20MS] for i in range(0, len(raw_data), FRAME_BYTES_20MS)]
    return frames


def calculate_percentile(values: list[float], percentile: float) -> float:
    # Computes linear percentile over a list of numeric values.
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    k = (len(sorted_vals) - 1) * (percentile / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    d = k - f
    return sorted_vals[f] + d * (sorted_vals[c] - sorted_vals[f])


def cleanup_business_bookings(business_id: str) -> None:
    # Deletes throwaway appointments created in PostgreSQL during benchmark runs.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM appointments WHERE business_id = %s;", (business_id,))
            conn.commit()
    except Exception as exc:
        print(f"Note: Could not run DB cleanup (maybe local mock mode): {exc}")


async def benchmark_single_turn(
    frames: list[bytes],
    stt_provider,
    llm_client,
    tts_provider,
    config,
    simulated_now,
    business_id: str,
) -> dict:
    # Feeds audio frames through VAD, STT, LLM, and TTS while recording stage latencies.
    vad = create_vad()
    speech_audio = None
    silence_padding = b"\x00" * FRAME_BYTES_20MS

    # 1. Process recorded frames through VAD
    for frame in frames:
        event, audio = vad.process_frame(frame)
        if event == VADEvent.SPEECH_END and audio:
            speech_audio = audio
            break

    # If audio ended without speech_end, feed silence frames to trigger hangover
    if not speech_audio:
        for _ in range(vad.hangover_frames + 5):
            event, audio = vad.process_frame(silence_padding)
            if event == VADEvent.SPEECH_END and audio:
                speech_audio = audio
                break

    if not speech_audio:
        speech_audio = bytes(vad.audio_buffer)
        vad.audio_buffer.clear()

    # Calculate actual silence hangover duration
    hangover_ms = float(vad.hangover_frames * 20.0)

    # 2. Measure Speech-to-Text latency
    t_stt_start = time.monotonic()
    transcript = await stt_provider.transcribe(speech_audio)
    t_stt_end = time.monotonic()
    stt_ms = max(0.0, (t_stt_end - t_stt_start) * 1000.0)

    # 3. Measure LLM dialogue turn latency
    system_prompt = build_system_prompt(config, simulated_now)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": transcript},
    ]

    tools_called = []

    def on_tool(name: str, args: str, result: str) -> None:
        tools_called.append(name)

    t_llm_start = time.monotonic()
    reply, _ = run_agent_turn(
        messages,
        llm_client,
        config,
        simulated_now,
        on_tool_call=on_tool,
        business_id=business_id,
    )
    t_llm_end = time.monotonic()
    llm_ms = max(0.0, (t_llm_end - t_llm_start) * 1000.0)
    llm_first_token_ms = llm_ms  # In batch mode, first token equals full response

    # 4. Measure Text-to-Speech time-to-first-chunk latency
    t_tts_start = time.monotonic()
    tts_first_chunk_ms = 0.0
    first_chunk_received = False

    async for _ in tts_provider.synthesize(reply):
        if not first_chunk_received:
            tts_first_chunk_ms = max(0.0, (time.monotonic() - t_tts_start) * 1000.0)
            first_chunk_received = True
            break

    if not first_chunk_received:
        tts_first_chunk_ms = max(0.0, (time.monotonic() - t_tts_start) * 1000.0)

    # Total caller-perceived response latency (from last speech frame to first audio)
    response_ms = hangover_ms + stt_ms + llm_ms + tts_first_chunk_ms

    return {
        "hangover_ms": round(hangover_ms, 1),
        "stt_ms": round(stt_ms, 1),
        "llm_first_token_ms": round(llm_first_token_ms, 1),
        "llm_ms": round(llm_ms, 1),
        "tts_first_chunk_ms": round(tts_first_chunk_ms, 1),
        "response_ms": round(response_ms, 1),
        "transcript": transcript,
        "reply": reply.replace("\n", " "),
        "tools_called": ", ".join(tools_called) or "none",
    }


async def main() -> None:
    # Orchestrates the benchmark runs across audio clips, logs progress, and saves CSV report.
    args = parse_arguments()
    audio_dir = Path(args.audio_dir)
    results_dir = Path(args.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)

    config_path = get_active_business_config_path()
    config = load_business_config(config_path)

    tz = ZoneInfo(config.business.timezone)
    tomorrow = datetime.date.today() + datetime.timedelta(days=1)
    simulated_now = datetime.datetime.combine(tomorrow, datetime.time(10, 0), tzinfo=tz)

    stt_provider = get_stt_provider()
    llm_client = LLMClient()
    tts_provider = get_tts_provider()

    # Warm up reusable keep-alive connections before timed runs.
    for svc in (stt_provider, tts_provider):
        if hasattr(svc, "warm_up"):
            await svc.warm_up()
    if hasattr(llm_client, "warm_up"):
        llm_client.warm_up()

    stt_name = type(stt_provider).__name__
    llm_name = getattr(llm_client, "model", "mock") or "mock"
    tts_name = type(tts_provider).__name__

    print("================================================================================")
    print("                 VOICE RECEPTIONIST LATENCY BENCHMARK                           ")
    print("================================================================================")
    print(f"STT Provider: {stt_name} | LLM Model: {llm_name} | TTS Provider: {tts_name}")
    print(f"Audio Directory: {audio_dir} | Iterations per clip: {args.runs}")
    print("--------------------------------------------------------------------------------")

    if not audio_dir.exists():
        audio_dir.mkdir(parents=True, exist_ok=True)

    wav_files = sorted(list(audio_dir.glob("*.wav")))
    if args.clip:
        wav_files = [f for f in wav_files if f.name == args.clip]

    if not wav_files:
        print(f"No WAV files found in '{audio_dir}'.")
        print("Please record the 8 reference clips as described in benchmarks/README.md:")
        print("  - en_avail_haircut.wav, en_book_haircut.wav, en_info_hours.wav")
        print("  - hi_avail_facial.wav, hi_info_price.wav")
        print("  - ta_avail_haircut.wav, ta_info_hours.wav")
        print("  - hinglish_info_walkin.wav")
        return

    all_results = []
    throwaway_id = f"bench_{uuid.uuid4().hex[:6]}"

    try:
        for wav_path in wav_files:
            print(f"\nBenchmarking '{wav_path.name}' ({args.runs} runs):")
            frames = read_pcm_frames(wav_path)
            clip_metrics = []

            for run_i in range(1, args.runs + 1):
                res = await benchmark_single_turn(
                    frames,
                    stt_provider,
                    llm_client,
                    tts_provider,
                    config,
                    simulated_now,
                    throwaway_id,
                )
                res["clip"] = wav_path.name
                res["run"] = run_i
                clip_metrics.append(res)
                all_results.append(res)
                print(f"  Run {run_i:02d}: response_ms={res['response_ms']:6.1f} | stt={res['stt_ms']:5.1f} | llm={res['llm_ms']:5.1f} | tts={res['tts_first_chunk_ms']:5.1f} | tool={res['tools_called']}")

            # Print per-clip summary
            r_ms = [m["response_ms"] for m in clip_metrics]
            p50 = calculate_percentile(r_ms, 50)
            p95 = calculate_percentile(r_ms, 95)
            print(f"  --> {wav_path.name} Summary: p50={p50:.1f}ms | p95={p95:.1f}ms (over {args.runs} runs)")

    finally:
        cleanup_business_bookings(throwaway_id)
        for svc in (stt_provider, tts_provider):
            if hasattr(svc, "aclose"):
                await svc.aclose()
        if hasattr(llm_client, "close"):
            llm_client.close()

    # Summary table across all clips
    print("\n================================================================================")
    print("                             BENCHMARK SUMMARY                                  ")
    print("================================================================================")
    print(f"{'Clip Filename':<26} {'p50 (ms)':<10} {'p95 (ms)':<10} {'STT p50':<10} {'LLM p50':<10} {'TTS p50':<10}")
    print("--------------------------------------------------------------------------------")

    all_response_ms = []
    for wav_path in wav_files:
        c_items = [m for m in all_results if m["clip"] == wav_path.name]
        if not c_items:
            continue
        c_resp = [m["response_ms"] for m in c_items]
        c_stt = [m["stt_ms"] for m in c_items]
        c_llm = [m["llm_ms"] for m in c_items]
        c_tts = [m["tts_first_chunk_ms"] for m in c_items]
        all_response_ms.extend(c_resp)
        print(
            f"{wav_path.name:<26} "
            f"{calculate_percentile(c_resp, 50):<10.1f} "
            f"{calculate_percentile(c_resp, 95):<10.1f} "
            f"{calculate_percentile(c_stt, 50):<10.1f} "
            f"{calculate_percentile(c_llm, 50):<10.1f} "
            f"{calculate_percentile(c_tts, 50):<10.1f}"
        )

    overall_p50 = calculate_percentile(all_response_ms, 50)
    overall_p95 = calculate_percentile(all_response_ms, 95)
    print("--------------------------------------------------------------------------------")
    print(f"OVERALL RESPONSE LATENCY: p50 = {overall_p50:.1f} ms | p95 = {overall_p95:.1f} ms")
    print("================================================================================")

    # Save CSV
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = results_dir / f"benchmark_{timestamp}.csv"
    fieldnames = [
        "clip",
        "run",
        "response_ms",
        "hangover_ms",
        "stt_ms",
        "llm_first_token_ms",
        "llm_ms",
        "tts_first_chunk_ms",
        "tools_called",
        "transcript",
        "reply",
    ]

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(all_results)

    print(f"\nRaw benchmark metrics saved to: {csv_path}\n")


if __name__ == "__main__":
    asyncio.run(main())
