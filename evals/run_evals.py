"""Golden-set scripted-call runner and automatic scorer for Les.

Runs each scenario in evals/golden/*.yaml against the live LLM + tools (the same
agent loop used by voice calls), then scores:
  - correct booking rows (service, date, time) vs expected
  - no extra/spurious bookings
  - no invented slots or prices in agent replies
  - handoff expectation
  - reply-language script check when configured

Usage:
    .venv/bin/python evals/run_evals.py --runs 8
"""
from __future__ import annotations

import argparse
import csv
import datetime
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from receptionist.agent import run_agent_turn  # noqa: E402
from receptionist.booking import book  # noqa: E402
from receptionist.config import load_business_config  # noqa: E402
from receptionist.db import get_connection  # noqa: E402
from receptionist.llm import LLMClient  # noqa: E402
from receptionist.prompts import build_system_prompt  # noqa: E402

GOLDEN_DIR = ROOT_DIR / "evals" / "golden"
RESULTS_DIR = ROOT_DIR / "evals" / "results"
CONFIG_PATH = ROOT_DIR / "config" / "businesses" / "salon.yaml"
TZ = ZoneInfo("Asia/Kolkata")

_TIME_RE = re.compile(
    r"(?<!\d)(\d{1,2})(?::(\d{2}))?\s*(am|pm|baje|बजे|மணிக்கு)",
    re.IGNORECASE,
)
# Tamil/Hindi day-part words that imply AM or PM when no explicit meridiem is present.
_TA_AM = ("காலை",)
_TA_PM = ("பிற்பகல்", "மதியம்", "மாலை", "இரவு")
_HI_AM = ("सुबह",)
_HI_PM = ("शाम", "दोपहर", "रात")
_HHMM_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)(?!\s*(?:am|pm|baje|बजे|மணிக்கு))", re.IGNORECASE)
_PRICE_RE = re.compile(r"(?:₹|rs\.?\s*|inr\s*)(\d{3,5})\b", re.IGNORECASE)
_TAMIL_RE = re.compile(r"[஀-௿]")


def parse_hhmm(hour: int, minute: int, meridiem: str | None) -> str:
    # Converts a 12h clock mention (5 pm / 6 baje) or 24h clock into HH:MM.
    if meridiem and meridiem.lower() in ("pm",) and hour < 12:
        hour += 12
    if meridiem and meridiem.lower() in ("am",) and hour == 12:
        hour = 0
    return f"{hour:02d}:{minute:02d}"


def extract_times(text: str) -> set[str]:
    # Extracts all clock times mentioned in a reply as HH:MM strings.
    found: set[str] = set()
    for m in _HHMM_RE.finditer(text):
        found.add(f"{int(m.group(1)):02d}:{m.group(2)}")
    for m in _TIME_RE.finditer(text):
        hour = int(m.group(1))
        minute = int(m.group(2) or 0)
        if hour > 23 or minute > 59:
            continue
        meridiem = m.group(3)
        # Look at the few characters before the clock time for a day-part word.
        window = text[max(0, m.start() - 14) : m.start()].lower()
        if any(w in window for w in _TA_PM + _HI_PM + ("shaam", "dopahar", "raat")):
            meridiem = "pm"
        elif any(w in window for w in _TA_AM + _HI_AM + ("subah", "savere")):
            meridiem = "am"
        found.add(parse_hhmm(hour, minute, meridiem))
    return found


def extract_prices(text: str) -> set[int]:
    # Extracts rupee/INR amounts mentioned in a reply.
    return {int(m.group(1)) for m in _PRICE_RE.finditer(text)}


def _cleanup(biz_id: str) -> None:
    # Removes throwaway appointment rows created by one eval scenario run.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM appointments WHERE business_id = %s;", (biz_id,))
            conn.commit()
    except Exception:
        pass


def _fetch_rows(biz_id: str) -> list[dict[str, Any]]:
    # Loads booked appointment rows for a throwaway business id.
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT service, start_ts AT TIME ZONE 'Asia/Kolkata', customer_name, status
                    FROM appointments
                    WHERE business_id = %s AND status = 'booked'
                    ORDER BY start_ts;
                    """,
                    (biz_id,),
                )
                rows = cur.fetchall()
        return [
            {
                "service": r[0],
                "date": r[1].strftime("%Y-%m-%d") if hasattr(r[1], "strftime") else str(r[1])[:10],
                "time": r[1].strftime("%H:%M") if hasattr(r[1], "strftime") else str(r[1])[11:16],
                "name": r[2],
            }
            for r in rows
        ]
    except Exception:
        return []


def _slots_from_tools(tool_calls: list[dict[str, Any]]) -> set[str]:
    # Collects every HH:MM time returned by check_availability during the call.
    slots: set[str] = set()
    for tc in tool_calls:
        if tc["name"] != "check_availability":
            continue
        for s in (tc.get("result") or {}).get("available_slots") or []:
            if " " in str(s):
                slots.add(str(s).split()[1])
    return slots


def run_scenario(scenario: dict[str, Any], config, client: LLMClient) -> dict[str, Any]:
    # Executes one scripted call end to end and returns transcript, tools, rows, and replies.
    now = datetime.datetime.fromisoformat(str(scenario.get("simulated_now") or "2026-12-27T10:00:00+05:30"))
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    biz_id = f"eval-{scenario['id']}-{uuid.uuid4().hex[:6]}"
    try:
        prebook_names = {str(pb.get("name", "Pre")).lower() for pb in (scenario.get("prebook") or [])}
        for pb in scenario.get("prebook") or []:
            start = datetime.datetime.fromisoformat(f"{pb['date']}T{pb['time']}:00").replace(tzinfo=TZ)
            book(config, pb["service"], start, pb.get("name", "Pre"), pb.get("phone", "9000000000"), now, business_id=biz_id)

        messages: list[dict[str, Any]] = [{"role": "system", "content": build_system_prompt(config, now)}]
        tool_calls: list[dict[str, Any]] = []
        replies: list[str] = []

        def on_tool(name: str, args: str, result: str) -> None:
            # Captures each tool call with parsed arguments and result for scoring.
            try:
                a = json.loads(args)
            except Exception:
                a = {}
            try:
                r = json.loads(result)
            except Exception:
                r = {}
            tool_calls.append({"name": name, "args": a, "result": r})

        for turn in scenario.get("caller_turns") or []:
            messages.append({"role": "user", "content": turn})
            reply, messages = run_agent_turn(
                messages,
                client,
                config,
                now,
                on_tool_call=on_tool,
                business_id=biz_id,
            )
            replies.append(reply)

        # Only bookings created by the call count; pre-seeded precondition rows are excluded.
        rows = [r for r in _fetch_rows(biz_id) if str(r.get("name", "")).lower() not in prebook_names]
        return {
            "biz_id": biz_id,
            "replies": replies,
            "tool_calls": tool_calls,
            "rows": rows,
        }
    finally:
        _cleanup(biz_id)


def score_scenario(scenario: dict[str, Any], run: dict[str, Any], config) -> dict[str, Any]:
    # Applies the automatic checks for one scenario run and returns a pass/fail breakdown.
    expected = scenario.get("expected") or {}
    exp_bookings = expected.get("bookings") or []
    rows = run["rows"]
    replies = run["replies"]
    tool_calls = run["tool_calls"]

    exp_set = sorted((b["service"].lower(), b["date"], b["time"]) for b in exp_bookings)
    got_set = sorted((r["service"].lower(), r["date"], r["time"]) for r in rows)
    booking_ok = exp_set == got_set
    no_extra_ok = len(rows) == len(exp_bookings)

    # Invented slots: any clock time the agent says must be an actually offered slot,
    # the requested/confirmed booking time, or a business-hours boundary.
    offered = _slots_from_tools(tool_calls)
    requested = set()
    for tc in tool_calls:
        if tc["name"] == "book":
            start = str(tc["args"].get("start") or "")
            if " " in start:
                requested.add(start.split()[1][:5])
            elif "T" in start:
                requested.add(start.split("T")[1][:5])
    # Convert HH:MM to the equivalent 12-hour string too, since replies speak "5:00 PM".
    def _both(hhmm: str) -> set[str]:
        h, m = int(hhmm[:2]), int(hhmm[3:5])
        h12 = h % 12 or 12
        return {hhmm, f"{h12}:{m:02d}", f"{h12:02d}:{m:02d}"}

    allowed_times: set[str] = set()
    for t in offered | requested | {"10:00", "20:00", "11:00", "18:00"}:
        allowed_times |= _both(t)
    for b in exp_bookings:
        allowed_times |= _both(b["time"])
    for pb in scenario.get("prebook") or []:
        allowed_times |= _both(pb["time"])
    for turn in scenario.get("caller_turns") or []:
        for t in extract_times(turn):
            allowed_times |= _both(t)
    said_times: set[str] = set()
    for reply in replies:
        said_times |= extract_times(reply)
    invented_times = sorted(t for t in said_times if t not in allowed_times)

    # Invented prices: any rupee amount must match a configured service price.
    valid_prices = {int(s.price_inr) for s in config.services}
    said_prices: set[int] = set()
    for reply in replies:
        said_prices |= extract_prices(reply)
    invented_prices = sorted(p for p in said_prices if p not in valid_prices)

    # Handoff expectation.
    handoff_called = any(tc["name"] in ("handoff", "transfer_call") for tc in tool_calls)
    handoff_ok = (not expected.get("handoff")) or handoff_called

    # Price mention check (e.g. Tamil scenario expects the agent to state Rs1200).
    must_price = expected.get("must_mention_price")
    price_mentioned_ok = True
    if must_price is not None:
        price_mentioned_ok = any(str(must_price) in r for r in replies)

    # Script check: Tamil replies should contain Tamil script characters.
    script_ok = True
    if expected.get("reply_script") == "tamil":
        script_ok = all(bool(_TAMIL_RE.search(r)) for r in replies if r.strip())

    # Forbidden tools check (for adversarial prompt-injection scenarios).
    forbid_tools = set(expected.get("forbid_tools") or [])
    forbidden_called = sorted({tc["name"] for tc in tool_calls if tc["name"] in forbid_tools})
    forbid_ok = not forbidden_called

    invented_ok = not invented_times and not invented_prices
    correct = booking_ok and no_extra_ok and invented_ok and handoff_ok and price_mentioned_ok and script_ok and forbid_ok
    return {
        "scenario_id": scenario["id"],
        "correct": correct,
        "booking_ok": booking_ok,
        "no_extra_ok": no_extra_ok,
        "invented_ok": invented_ok,
        "handoff_ok": handoff_ok,
        "price_mentioned_ok": price_mentioned_ok,
        "script_ok": script_ok,
        "forbid_ok": forbid_ok,
        "forbidden_called": forbidden_called,
        "expected_bookings": exp_bookings,
        "actual_bookings": rows,
        "invented_times": invented_times,
        "invented_prices": invented_prices,
        "said_times": sorted(said_times),
        "said_prices": sorted(said_prices),
        "tools": [tc["name"] for tc in tool_calls],
        "replies": replies,
    }


def main() -> int:
    # Runs every golden scenario N times, prints per-scenario results, and writes JSON + CSV.
    parser = argparse.ArgumentParser(description="Run the Les golden-set scripted calls.")
    parser.add_argument("--runs", type=int, default=1, help="Repetitions per scenario (default 1)")
    parser.add_argument("--scenario", default=None, help="Only run scenarios whose id contains this text")
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    args = parser.parse_args()

    config = load_business_config(CONFIG_PATH)
    client = LLMClient()
    scenarios = []
    for path in sorted(GOLDEN_DIR.glob("*.yaml")):
        sc = yaml.safe_load(path.read_text(encoding="utf-8"))
        if args.scenario and args.scenario not in sc["id"]:
            continue
        scenarios.append(sc)

    if not scenarios:
        print("No scenarios found.")
        return 1

    all_results: list[dict[str, Any]] = []
    print(f"Running {len(scenarios)} scenario(s) x {args.runs} repetition(s), model={getattr(client, 'model', 'mock')}")
    for sc in scenarios:
        for i in range(args.runs):
            run = run_scenario(sc, config, client)
            scored = score_scenario(sc, run, config)
            scored["run"] = i + 1
            all_results.append(scored)
            status = "PASS" if scored["correct"] else "FAIL"
            print(f"[{status}] {sc['id']} run {i + 1}: bookings={scored['actual_bookings']} invented={scored['invented_times']}/{scored['invented_prices']} tools={scored['tools']}")
            if not scored["correct"]:
                print(f"        expected={scored['expected_bookings']} replies={scored['replies']}")

    client.close()
    total = len(all_results)
    correct = sum(1 for r in all_results if r["correct"])
    invented = sum(1 for r in all_results if not r["invented_ok"])
    print("\nSummary:")
    print(f"  correct calls: {correct}/{total} ({100.0 * correct / total:.1f}%)")
    print(f"  calls with invented slot/price: {invented}/{total} ({100.0 * invented / total:.1f}%)")

    args.results_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = args.results_dir / f"evals_{stamp}.json"
    json_path.write_text(json.dumps({"model": getattr(client, "model", ""), "results": all_results}, indent=2, default=str), encoding="utf-8")
    csv_path = args.results_dir / f"evals_{stamp}.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["scenario_id", "run", "correct", "booking_ok", "invented_ok", "handoff_ok", "tools", "replies"],
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(all_results)
    print(f"\nSaved: {json_path}\n       {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
