"""Agent dialogue turn loop with tool calling and round limits."""
import datetime
from collections.abc import Callable
from typing import Any

import psycopg

from receptionist.config import BusinessConfig
from receptionist.llm import LLMClient
from receptionist.tools import execute_tool_call, get_tool_definitions

MAX_ROUNDS = 6
FALLBACK_MESSAGE = (
    "I apologize, but I am having trouble completing this request right now. "
    "Let me connect you with a member of our team."
)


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
    # Runs the agent conversation loop until a text reply is produced or the round limit is reached.
    tools = get_tool_definitions()

    for _ in range(MAX_ROUNDS):
        response = client.complete(messages, tools=tools)

        if not response.tool_calls:
            text = response.content or ""
            messages.append({"role": "assistant", "content": text})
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
            result_str = execute_tool_call(
                tc.name,
                tc.arguments,
                config,
                now,
                business_id=business_id,
                conn=conn,
                call_context=call_context,
            )
            if on_tool_call:
                on_tool_call(tc.name, tc.arguments, result_str)

            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": result_str,
            })

    messages.append({"role": "assistant", "content": FALLBACK_MESSAGE})
    return FALLBACK_MESSAGE, messages
