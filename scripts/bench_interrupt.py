"""Benchmark measuring false/true barge-in rates and stop latency during agent_speaking."""
from __future__ import annotations

import argparse
import asyncio
import datetime
import sys
import time
import wave
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from receptionist.config import load_business_config
from receptionist.llm import LLMResponse
from receptionist.orchestrator import CallOrchestrator
from receptionist.stt import MockSTT
from receptionist.tts import MockTTS
from receptionist.vad import VoiceActivityDetector

FRAME_BYTES_20MS = 640
SAMPLE_RATE = 16000
NOISE_DIR = ROOT_DIR / "benchmarks" / "noise"
LOG_PATH = ROOT_DIR / "INTERRUPT_LOG.md"
CONFIG_PATH = ROOT_DIR / "config" / "businesses" / "salon.yaml"
DEFAULT_OFFSETS_MS = (200, 600, 1000)


class RecordingTransport:
    """In-memory transport capturing barge_in and interrupt events with timestamps."""

    def __init__(self) -> None:
        self.interrupt_ts: float | None = None
        self.duck_ts: float | None = None
        self.unduck_count = 0
        self.barge_in_events: list[dict] = []

    async def send_json(self, data: dict) -> None:
        # Records timestamps for duck, unduck, barge-in, and interrupt control messages.
        msg_type = data.get("type")
        if msg_type == "duck" and self.duck_ts is None:
            self.duck_ts = time.monotonic()
        elif msg_type == "unduck":
            self.unduck_count += 1
        elif msg_type == "barge_in":
            self.barge_in_events.append(data)
        elif msg_type == "interrupt" and self.interrupt_ts is None:
            self.interrupt_ts = time.monotonic()

    async def send_bytes(self, data: bytes) -> None:
        # Discards outgoing TTS bytes during automated benchmarking.
        pass


class DummyLLM:
    """Minimal deterministic LLM returning a long reply so TTS stays in agent_speaking."""

    def complete(self, messages, tools=None) -> LLMResponse:
        # Returns a multi-sentence reply that keeps MockTTS speaking for several seconds.
        text = " ".join(["Please hold on while I check our salon schedule for you."] * 6)
        return LLMResponse(content=text, tool_calls=[])


class SlowLongTTS(MockTTS):
    """MockTTS producing long paced audio so orchestrator remains in agent_speaking."""

    def __init__(self) -> None:
        super().__init__(duration_per_word_ms=100)

    async def synthesize(self, text: str, language: str = "en"):
        # Yields 250 silent-cost 20ms chunks (5 seconds) paced like live streaming.
        chunk = b"\x00" * FRAME_BYTES_20MS
        for _ in range(250):
            yield chunk


def read_wav_frames(path: Path) -> list[bytes]:
    # Reads a 16 kHz mono 16-bit WAV file and slices it into 20 ms PCM frames.
    with wave.open(str(path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    frames = []
    for i in range(0, len(raw), FRAME_BYTES_20MS):
        chunk = raw[i : i + FRAME_BYTES_20MS]
        if len(chunk) == FRAME_BYTES_20MS:
            frames.append(chunk)
    return frames


def classify_clip(name: str) -> str:
    # Categorizes a benchmark clip by filename prefix.
    if name.startswith("backchannel_"):
        return "backchannel"
    if name.startswith("true_"):
        return "true"
    return "noise"


def percentile(values: list[float], pct: float) -> float:
    # Computes linear percentile over a sorted list of latency numbers.
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (idx - lo) * (ordered[hi] - ordered[lo])


def speech_onset_ms(frames: list[bytes], threshold: float) -> int:
    # Returns the ms offset of the first frame whose RMS reaches the barge-in threshold.
    from receptionist.vad import compute_rms

    for idx, frame in enumerate(frames):
        if compute_rms(frame) >= threshold:
            return idx * 20
    return 0


async def run_single_injection(frames: list[bytes], offset_ms: int, config, vad_override: VoiceActivityDetector | None = None) -> tuple[bool, float | None, str, int, bool, int]:
    # Injects one clip into an active agent_speaking orchestrator and measures stop latency.
    transport = RecordingTransport()
    tz = ZoneInfo(config.business.timezone)
    orch = CallOrchestrator(
        transport,  # type: ignore[arg-type]
        config,
        now=datetime.datetime.now(tz=tz),
        stt=MockSTT("Check haircut slots"),
        tts=SlowLongTTS(),
        client=DummyLLM(),  # type: ignore[arg-type]
    )
    if vad_override is not None:
        orch.vad = vad_override

    # Start a real agent turn in the background and wait until state is agent_speaking.
    orch.state = "agent_speaking"
    orch.active_turn_task = asyncio.create_task(orch._process_turn(b"\x00" * FRAME_BYTES_20MS, None, 600.0))
    deadline = time.monotonic() + 2.0
    while orch.state != "agent_speaking" and time.monotonic() < deadline:
        await asyncio.sleep(0.005)

    # Wait for the requested offset into agent playback.
    await asyncio.sleep(offset_ms / 1000.0)

    start_ts = time.monotonic()
    for frame in frames:
        await orch.handle_binary_frame(frame)
        if transport.interrupt_ts is not None:
            break
        await asyncio.sleep(0.02)

    cancelled = transport.interrupt_ts is not None
    stop_ms = (transport.interrupt_ts - start_ts) * 1000.0 if cancelled and transport.interrupt_ts else None
    reason = transport.barge_in_events[0]["reason"] if transport.barge_in_events else "none"
    bc_ignored = orch.vad.backchannel_ignored_count
    ducked = transport.duck_ts is not None
    unducks = transport.unduck_count

    await orch.close()
    await asyncio.sleep(0.01)
    return cancelled, stop_ms, reason, bc_ignored, ducked, unducks


def append_log_row(label: str, summary: dict[str, str], settings: str) -> None:
    # Creates INTERRUPT_LOG.md with headers if absent and appends one result row.
    header = (
        "# Barge-in & False-Interruption Log\n\n"
        "| Date | Stage / Change | Noise False-Interrupt | Backchannel False-Interrupt | "
        "True-Interrupt Detect | stop_ms p50 | stop_ms p95 | Settings |\n"
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |\n"
    )
    if not LOG_PATH.exists():
        LOG_PATH.write_text(header, encoding="utf-8")
    today = datetime.date.today().isoformat()
    row = (
        f"| {today} | {label} | {summary['noise']} | {summary['backchannel']} | "
        f"{summary['true']} | {summary['p50']} | {summary['p95']} | {settings} |\n"
    )
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(row)


def parse_args() -> argparse.Namespace:
    # Parses CLI arguments for benchmark label, directory, offsets, and log writing.
    parser = argparse.ArgumentParser(description="Benchmark false and true barge-in rates.")
    parser.add_argument("--clips-dir", type=Path, default=NOISE_DIR, help="Directory with WAV clips.")
    parser.add_argument("--label", default="I0: Baseline", help="Row label written to INTERRUPT_LOG.md.")
    parser.add_argument("--barge-in-ms", type=int, default=None, help="Override BARGE_IN_MS for this run.")
    parser.add_argument("--barge-in-threshold", type=float, default=None, help="Override BARGE_IN_THRESHOLD for this run.")
    parser.add_argument("--backchannel-max-ms", type=int, default=None, help="Override BACKCHANNEL_MAX_MS for this run.")
    parser.add_argument("--duck", action="store_true", help="Enable duck-then-cancel for this run.")
    parser.add_argument("--offsets", type=str, default="200,600,1000", help="Comma-separated offsets in ms.")
    parser.add_argument("--no-log", action="store_true", help="Do not append a row to INTERRUPT_LOG.md.")
    return parser.parse_args()


async def main() -> int:
    # Runs all clips across multiple offsets, prints metrics table, and updates INTERRUPT_LOG.md.
    args = parse_args()
    offsets = tuple(int(x.strip()) for x in args.offsets.split(",") if x.strip())
    wavs = sorted(args.clips_dir.glob("*.wav"))
    if not wavs:
        print(f"No WAV files in {args.clips_dir}. Run scripts/make_noise_clips.py first.")
        return 1

    import os
    if args.barge_in_ms is not None:
        os.environ["BARGE_IN_MS"] = str(args.barge_in_ms)
    if args.barge_in_threshold is not None:
        os.environ["BARGE_IN_THRESHOLD"] = str(args.barge_in_threshold)
    if args.backchannel_max_ms is not None:
        os.environ["BACKCHANNEL_MAX_MS"] = str(args.backchannel_max_ms)
    if args.duck:
        os.environ["DUCK_ENABLED"] = "1"

    from receptionist.vad import create_vad
    config = load_business_config(CONFIG_PATH)
    vad_sample = create_vad()
    settings = (
        f"barge_in_threshold={vad_sample.barge_in_threshold}, "
        f"barge_in_ms={vad_sample.barge_in_ms}, "
        f"backchannel_max_ms={vad_sample.backchannel_max_ms}, "
        f"duck={vad_sample.duck_enabled}, "
        f"energy_threshold={vad_sample.energy_threshold}, "
        f"VAD_MODE={os.environ.get('VAD_MODE', 'energy')}"
    )

    by_cat: dict[str, list[tuple[bool, float | None]]] = {"noise": [], "backchannel": [], "true": []}
    total_bc_ignored = 0
    total_ducks = 0
    total_unducks = 0
    print(f"Benchmarking {len(wavs)} clip(s) x {len(offsets)} offsets ({offsets} ms)")
    print(f"Settings: {settings}\n")
    print(f"{'CLIP':<28} {'CAT':<12} {'OFFSET':>6} {'CANCELLED':<10} {'STOP_MS':>8} {'DUCK':<5}  REASON")
    print("-" * 96)

    for wav_path in wavs:
        frames = read_wav_frames(wav_path)
        cat = classify_clip(wav_path.name)
        for offset_ms in offsets:
            cancelled, stop_ms, reason, bc_ignored, ducked, unducks = await run_single_injection(frames, offset_ms, config)
            onset = speech_onset_ms(frames, vad_sample.barge_in_threshold)
            if stop_ms is not None:
                # Measure from the first speech frame above threshold (excludes leading silence).
                stop_ms = max(0.0, stop_ms - onset)
            by_cat[cat].append((cancelled, stop_ms))
            total_bc_ignored += bc_ignored
            total_ducks += 1 if ducked else 0
            total_unducks += unducks
            stop_str = f"{stop_ms:7.1f}" if stop_ms is not None else "    --"
            print(f"{wav_path.name:<28} {cat:<12} {offset_ms:>4}ms {str(cancelled):<10} {stop_str} {str(ducked):<5}  {reason}")

    def fmt_rate(cat: str, want_true: bool = False) -> str:
        # Formats category interrupt percentage or marks missing clip sets cleanly.
        items = by_cat[cat]
        if not items:
            return "pending clips"
        hits = sum(1 for c, _ in items if c)
        return f"{hits}/{len(items)} ({100.0 * hits / len(items):.0f}%)"

    all_stops = [s for items in by_cat.values() for c, s in items if c and s is not None]
    p50_str = f"{percentile(all_stops, 50):.1f} ms" if all_stops else "--"
    p95_str = f"{percentile(all_stops, 95):.1f} ms" if all_stops else "--"

    print("\nSummary:")
    print(f"  noise false_interrupt_rate:       {fmt_rate('noise')}")
    print(f"  backchannel false_interrupt_rate: {fmt_rate('backchannel')}")
    print(f"  true_interrupt_detection_rate:    {fmt_rate('true', want_true=True)}")
    print(f"  stop_ms p50 / p95:                {p50_str} / {p95_str}")
    print(f"  ignored short bursts/backchannels: {total_bc_ignored} | ducks: {total_ducks} | unducks: {total_unducks}")

    if not args.no_log:
        summary = {
            "noise": fmt_rate("noise"),
            "backchannel": fmt_rate("backchannel"),
            "true": fmt_rate("true", want_true=True),
            "p50": p50_str,
            "p95": p95_str,
        }
        append_log_row(args.label, summary, settings)
        print(f"\nAppended row '{args.label}' to {LOG_PATH.relative_to(ROOT_DIR)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
