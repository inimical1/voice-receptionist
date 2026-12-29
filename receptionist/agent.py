"""Agent dialogue turn loop with tool calling, latency tracking, and 2x-failure warm handoff."""
import datetime
import json
import time
from collections.abc import Callable
from typing import Any

import psycopg

from receptionist.config import BusinessConfig
from receptionist.llm import LLMClient
from receptionist.tools import execute_tool_call, get_tool_definitions

MAX_ROUNDS = 6
MAX_CONSECUTIVE_VALIDATION_FAILURES = 2
VALIDATION_ERRORS = {"malformed_arguments", "missing_arguments", "invalid_input", "unknown_tool"}
FALLBACK_MESSAGE = (
    "I apologize, but I am having trouble completing this request right now. "
    "Let me connect you with a member of our team."
)


def build_handoff_payload(
    reason: str,
    messages: list[dict[str, Any]],
    attempted_tools: list[dict[str, Any]],
    config: BusinessConfig,
    business_id: str | None = None,
    call_context: dict[str, Any] | None = None,
    trigger: str = "agent_tool",
) -> dict[str, Any]:
    # Builds a structured JSON handoff packet for the human-agent escalation dashboard.
    recent_turns = [
        {"role": m.get("role"), "text": str(m.get("content") or "")[:300]}
        for m in messages
        if m.get("role") in ("user", "assistant") and m.get("content")
    ][-6:]
    caller_name = ""
    caller_phone = ""
    attempted_service = ""
    attempted_slot = ""
    for item in attempted_tools:
        args = item.get("args") or {}
        if args.get("name") and not caller_name:
            caller_name = str(args["name"])
        if args.get("phone") and not caller_phone:
            caller_phone = str(args["phone"])
        if args.get("service") and not attempted_service:
            attempted_service = str(args["service"])
        if args.get("start") and not attempted_slot:
            attempted_slot = str(args["start"])
    return {
        "trigger": trigger,
        "reason": reason,
        "business_id": business_id or config.business_id or config.business.type,
        "business_name": config.business.name,
        "call_id": (call_context or {}).get("call_id"),
        "caller": {"name": caller_name or None, "phone": caller_phone or None},
        "context": {
            "service": attempted_service or None,
            "requested_slot": attempted_slot or None,
            "failed_tools": [t for t in attempted_tools if not t.get("ok")],
        },
        "recent_transcript": recent_turns,
        "handoff_message": config.handoff_message,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    }


def run_agent_turn(
    messages: list[dict[str, Any]],
    client: LLMClient,
    config: BusinessConfig,
    now: datetime.datetime,
    on_tool_call: Callable[[str, str, str], None] | None = None,
    business_id: str | None = None,
    conn: psycopg.Connection | None = None,
    call_context: dict[str, Any] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    # Runs the agent conversation loop until a text reply is produced, escalating on 2x tool validation failures.
    tools = get_tool_definitions()
    consecutive_validation_failures = 0
    attempted_tools: list[dict[str, Any]] = []
    total_tool_ms = 0.0

    for _ in range(MAX_ROUNDS):
        response = client.complete(messages, tools=tools)

        if not response.tool_calls:
            text = response.content or ""
            messages.append({"role": "assistant", "content": text})
            if call_context is not None:
                call_context["last_turn_tool_ms"] = round(total_tool_ms, 1)
            return text, messages

        assistant_msg: dict[str, Any] = {
            "role": "assistant",
            "content": response.content or "",
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.name, "arguments": tc.arguments},
                }
                for tc in response.tool_calls
            ],
        }
        messages.append(assistant_msg)

        for tc in response.tool_calls:
            t0 = time.monotonic()
            result_str = execute_tool_call(
                tc.name,
                tc.arguments,
                config,
                now,
                business_id=business_id,
                conn=conn,
                call_context=call_context,
            )
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            total_tool_ms += elapsed_ms
            if call_context is not None:
                call_context["last_tool_ms"] = round(elapsed_ms, 1)
                call_context["last_turn_tool_ms"] = round(total_tool_ms, 1)

            try:
                parsed_args = json.loads(tc.arguments) if isinstance(tc.arguments, str) else {}
            except Exception:
                parsed_args = {}
            try:
                parsed_res = json.loads(result_str)
            except Exception:
                parsed_res = {}

            ok = bool(parsed_res.get("ok", False))
            err = str(parsed_res.get("error") or "")
            attempted_tools.append({
                "name": tc.name,
                "ok": ok,
                "error": err or None,
                "latency_ms": round(elapsed_ms, 1),
                "args": parsed_args if isinstance(parsed_args, dict) else {},
            })

            if tc.name == "handoff" and ok and call_context is not None:
                call_context["handoff_payload"] = build_handoff_payload(
                    reason=str(parsed_res.get("reason") or "Caller requested a human team member"),
                    messages=messages,
                    attempted_tools=attempted_tools,
                    config=config,
                    business_id=business_id,
                    call_context=call_context,
                    trigger="agent_tool",
                )

            if on_tool_call:
                on_tool_call(tc.name, tc.arguments, result_str)

            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": result_str,
            })

            if not ok and err in VALIDATION_ERRORS:
                consecutive_validation_failures += 1
            elif ok:
                consecutive_validation_failures = 0

            if consecutive_validation_failures >= MAX_CONSECUTIVE_VALIDATION_FAILURES:
                reason = f"Automatic escalation after {consecutive_validation_failures} consecutive tool validation failures ({err})"
                payload = build_handoff_payload(
                    reason=reason,
                    messages=messages,
                    attempted_tools=attempted_tools,
                    config=config,
                    business_id=business_id,
                    call_context=call_context,
                    trigger="tool_validation_fallback",
                )
                if call_context is not None:
                    call_context["handoff_payload"] = payload
                    call_context["fallback_triggered"] = True
                handoff_args = json.dumps({"reason": reason})
                handoff_res = execute_tool_call(
                    "handoff",
                    handoff_args,
                    config,
                    now,
                    business_id=business_id,
                    conn=conn,
                    call_context=call_context,
                )
                if on_tool_call:
                    on_tool_call("handoff", handoff_args, handoff_res)
                messages.append({"role": "assistant", "content": FALLBACK_MESSAGE})
                return FALLBACK_MESSAGE, messages

    if call_context is not None:
        call_context["fallback_triggered"] = True
        call_context["handoff_payload"] = build_handoff_payload(
            reason="Automatic escalation after exceeding max tool rounds",
            messages=messages,
            attempted_tools=attempted_tools,
            config=config,
            business_id=business_id,
            call_context=call_context,
            trigger="max_rounds_fallback",
        )
    messages.append({"role": "assistant", "content": FALLBACK_MESSAGE})
    return FALLBACK_MESSAGE, messages
