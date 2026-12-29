"""Load test: N concurrent voice calls over WebSocket + concurrent booking attempts.

Part 1 opens N concurrent /ws/call sessions, streams the same 16 kHz WAV clip
to each, and records the server-reported response_ms (time-to-first-audio) per call.
Part 2 fires M concurrent booking attempts for the same slot through the voice
`book` tool and verifies the Postgres exclusion constraint allows exactly one.

Usage:
    .venv/bin/python scripts/load_test.py --calls 10 --url ws://127.0.0.1:8011
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import datetime
import json
import sys
import time
import uuid
import wave
from pathlib import Path
from zoneinfo import ZoneInfo

import websockets

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from receptionist.booking import book  # noqa: E402
from receptionist.config import load_business_config  # noqa: E402
from receptionist.db import get_connection  # noqa: E402

FRAME_BYTES = 640
SILENCE_FRAMES = 35
CONFIG_PATH = ROOT_DIR / "config" / "businesses" / "salon.yaml"
RESULTS_DIR = ROOT_DIR / "benchmarks" / "results"


def percentile(values: list[float], pct: float) -> float:
    # Computes a linear-interpolated percentile over numeric values.
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(ordered) - 1)
    return ordered[f] + (k - f) * (ordered[c] - ordered[f])


def load_frames(wav_path: Path) -> list[bytes]:
    # Reads a 16 kHz mono PCM16 WAV into 20 ms frames.
    with wave.open(str(wav_path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    return [raw[i : i + FRAME_BYTES] for i in range(0, len(raw), FRAME_BYTES)]


async def one_call(call_index: int, url: str, frames: list[bytes], context: str) -> dict:
    # Opens one WebSocket call, streams the clip, and returns its timing event and wall time.
    t0 = time.monotonic()
    timing: dict | None = None
    errors: list[str] = []
    try:
        async with websockets.connect(f"{url}/ws/call?context={context}", open_timeout=10, close_timeout=3) as ws:
            async def reader() -> None:
                nonlocal timing
                try:
                    async for msg in ws:
                        if isinstance(msg, str):
                            data = json.loads(msg)
                            if data.get("type") == "timing" and timing is None:
                                timing = data
                                return
                except Exception:
                    return

            reader_task = asyncio.create_task(reader())
            for frame in frames:
                await ws.send(frame)
                await asyncio.sleep(0.02)
            silence = b"\x00" * FRAME_BYTES
            for _ in range(SILENCE_FRAMES):
                await ws.send(silence)
                await asyncio.sleep(0.02)
            try:
                await asyncio.wait_for(reader_task, timeout=25)
            except asyncio.TimeoutError:
                reader_task.cancel()
                errors.append("timeout_waiting_for_timing")
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
    wall_ms = (time.monotonic() - t0) * 1000.0
    return {
        "call_index": call_index,
        "response_ms": float((timing or {}).get("response_ms") or 0.0),
        "stt_ms": float((timing or {}).get("stt_ms") or 0.0),
        "llm_ms": float((timing or {}).get("llm_ms") or 0.0),
        "tts_first_chunk_ms": float((timing or {}).get("tts_first_chunk_ms") or 0.0),
        "wall_ms": round(wall_ms, 1),
        "ok": timing is not None and not errors,
        "error": "; ".join(errors),
    }


async def run_calls(n: int, url: str, clip: Path, context: str) -> list[dict]:
    # Launches N calls concurrently and returns their results.
    frames = load_frames(clip)
    results = await asyncio.gather(*(one_call(i, url, frames, context) for i in range(n)))
    return list(results)


def run_concurrent_bookings(attempts: int, config) -> dict:
    # Fires M concurrent booking attempts at the same slot; returns success count and rows.
    biz_id = f"loadtest-{uuid.uuid4().hex[:6]}"
    tz = ZoneInfo(config.business.timezone)
    now = datetime.datetime.now(tz)
    target_date = (now + datetime.timedelta(days=2)).date()
    start = datetime.datetime.combine(target_date, datetime.time(12, 0), tzinfo=tz)

    import threading

    results: list[tuple[bool, str | None]] = []
    lock = threading.Lock()

    def attempt(i: int) -> None:
        r = book(config, "Haircut", start, f"LoadTester{i}", f"+91990000{i:04d}", now, business_id=biz_id)
        with lock:
            results.append((r.ok, r.error))

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(attempts)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM appointments WHERE business_id = %s AND status = 'booked';",
                    (biz_id,),
                )
                rows = int(cur.fetchone()[0])
    finally:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM appointments WHERE business_id = %s;", (biz_id,))
            conn.commit()

    return {
        "attempts": attempts,
        "ok_responses": sum(1 for ok, _ in results if ok),
        "slot_taken_responses": sum(1 for ok, err in results if not ok and err == "slot_taken"),
        "other_errors": sorted({err for ok, err in results if not ok and err != "slot_taken"}),
        "rows_in_db": rows,
        "double_bookings": max(0, rows - 1),
    }


def main() -> int:
    # Runs the WebSocket concurrency test and the concurrent booking test, saving CSVs.
    parser = argparse.ArgumentParser(description="Les concurrency load test.")
    parser.add_argument("--calls", type=int, default=10, help="Concurrent WebSocket calls")
    parser.add_argument("--url", default="ws://127.0.0.1:8000")
    parser.add_argument("--clip", type=Path, default=ROOT_DIR / "benchmarks" / "audio" / "en_info_hours.wav")
    parser.add_argument("--context", default="salon")
    parser.add_argument("--bookings", type=int, default=20, help="Concurrent booking attempts for one slot")
    parser.add_argument("--skip-calls", action="store_true")
    parser.add_argument("--skip-bookings", action="store_true")
    args = parser.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    if not args.skip_calls:
        print(f"Running {args.calls} concurrent WebSocket calls against {args.url} ...")
        results = asyncio.run(run_calls(args.calls, args.url, args.clip, args.context))
        ok = [r for r in results if r["ok"]]
        lat = [r["response_ms"] for r in ok]
        print(f"  ok: {len(ok)}/{len(results)}")
        if lat:
            print(f"  response_ms p50={percentile(lat, 50):.1f}  p95={percentile(lat, 95):.1f}  max={max(lat):.1f}")
        wall = [r["wall_ms"] for r in ok]
        if wall:
            print(f"  wall_ms p50={percentile(wall, 50):.1f}  p95={percentile(wall, 95):.1f}")
        for r in results:
            if not r["ok"]:
                print(f"  FAIL call {r['call_index']}: {r['error']}")
        out = RESULTS_DIR / f"load_calls_{args.calls}_{stamp}.csv"
        with out.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["call_index", "ok", "response_ms", "stt_ms", "llm_ms", "tts_first_chunk_ms", "wall_ms", "error"])
            writer.writeheader()
            writer.writerows(results)
        print(f"Saved {out}")

    if not args.skip_bookings:
        config = load_business_config(CONFIG_PATH)
        print(f"Running {args.bookings} concurrent booking attempts for the same slot ...")
        b = run_concurrent_bookings(args.bookings, config)
        print(f"  ok_responses={b['ok_responses']} slot_taken={b['slot_taken_responses']} rows_in_db={b['rows_in_db']} double_bookings={b['double_bookings']} other_errors={b['other_errors']}")
        out = RESULTS_DIR / f"load_bookings_{args.bookings}_{stamp}.json"
        out.write_text(json.dumps(b, indent=2), encoding="utf-8")
        print(f"Saved {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
