"""Unit tests for the agent dialogue loop using a scripted fake LLM client."""
import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from receptionist.agent import FALLBACK_MESSAGE, run_agent_turn
from receptionist.config import load_business_config
from receptionist.llm import LLMResponse, ToolCall


class FakeLLMClient:
    def __init__(self, script: list[LLMResponse]) -> None:
        # Stores pre-scripted responses to emulate LLM dialogue turns without network access.
        self.script = list(script)
        self.history: list[dict] = []

    def complete(self, messages: list[dict], tools: list[dict] | None = None) -> LLMResponse:
        # Records completion parameters and pops the next response from the script.
        self.history.append({"messages": list(messages), "tools": tools})
        if self.script:
            return self.script.pop(0)
        return LLMResponse(content="Default fallback", tool_calls=[])


@pytest.fixture
def salon_config():
    # Loads salon business configuration for agent loop tests.
    config_path = Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml"
    return load_business_config(config_path)


def test_agent_calls_booking_with_right_arguments(salon_config, monkeypatch):
    # Verifies that tool calls emitted by the model execute with proper arguments and return results.
    tz = ZoneInfo(salon_config.business.timezone)
    now = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=tz)

    recorded_calls: list[dict] = []

    def mock_check_availability(config, service, date, now_param, business_id=None, conn=None):
        # Captures passed parameters and returns a canned availability slot list.
        recorded_calls.append({"service": service, "date": date})
        return [datetime.datetime(2026, 12, 1, 10, 0, tzinfo=tz)]

    monkeypatch.setattr("receptionist.tools.do_check_availability", mock_check_availability)

    script = [
        LLMResponse(
            content=None,
            tool_calls=[
                ToolCall(
                    id="call_check_1",
                    name="check_availability",
                    arguments=json.dumps({"service": "Haircut", "date": "2026-12-01"}),
                )
            ],
        ),
        LLMResponse(content="We have several slots available for a Haircut on Tuesday.", tool_calls=[]),
    ]

    client = FakeLLMClient(script)
    messages: list[dict] = [{"role": "user", "content": "When can I get a haircut tomorrow?"}]

    reply, updated_messages = run_agent_turn(messages, client, salon_config, now)

    assert "several slots available" in reply
    assert len(recorded_calls) == 1
    assert recorded_calls[0] == {"service": "Haircut", "date": "2026-12-01"}

    # Verify tool response was recorded in the message history
    tool_msgs = [m for m in updated_messages if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    tool_data = json.loads(tool_msgs[0]["content"])
    assert tool_data["ok"] is True
    assert tool_data["service"] == "Haircut"
    assert tool_data["available_slots"] == ["2026-12-01 10:00"]


def test_agent_book_rejected_when_not_confirmed(salon_config):
    # Verifies that booking is rejected when customer_confirmed is false or omitted.
    tz = ZoneInfo(salon_config.business.timezone)
    now = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=tz)

    script = [
        LLMResponse(
            content=None,
            tool_calls=[
                ToolCall(
                    id="call_book_unconfirmed",
                    name="book",
                    arguments=json.dumps({
                        "service": "Haircut",
                        "start": "2026-12-01T10:00:00",
                        "name": "Alice Smith",
                        "phone": "+919876543210",
                        "customer_confirmed": False,
                    }),
                )
            ],
        ),
        LLMResponse(content="Please confirm if you would like me to book this slot.", tool_calls=[]),
    ]

    client = FakeLLMClient(script)
    messages: list[dict] = [{"role": "user", "content": "Book 10 AM for Alice"}]

    reply, updated_messages = run_agent_turn(messages, client, salon_config, now)

    assert "Please confirm" in reply
    tool_msgs = [m for m in updated_messages if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    tool_data = json.loads(tool_msgs[0]["content"])
    assert tool_data["ok"] is False
    assert tool_data["error"] == "customer_not_confirmed"


def test_agent_handles_malformed_arguments(salon_config):
    # Ensures malformed or non-JSON arguments return a structured error without crashing the loop.
    tz = ZoneInfo(salon_config.business.timezone)
    now = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=tz)

    script = [
        LLMResponse(
            content=None,
            tool_calls=[
                ToolCall(
                    id="call_bad_json",
                    name="book",
                    arguments="{broken json syntax:",
                )
            ],
        ),
        LLMResponse(content="I ran into a problem reading your request details.", tool_calls=[]),
    ]

    client = FakeLLMClient(script)
    messages: list[dict] = [{"role": "user", "content": "Book it please"}]

    reply, updated_messages = run_agent_turn(messages, client, salon_config, now)

    assert "problem reading your request" in reply
    tool_msgs = [m for m in updated_messages if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    tool_data = json.loads(tool_msgs[0]["content"])
    assert tool_data["ok"] is False
    assert tool_data["error"] == "malformed_arguments"


def test_agent_loop_stops_at_six_rounds(salon_config, monkeypatch):
    # Verifies that an infinite tool-calling cycle safely terminates at 6 rounds with a fallback message.
    tz = ZoneInfo(salon_config.business.timezone)
    now = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=tz)

    monkeypatch.setattr(
        "receptionist.tools.do_check_availability",
        lambda *args, **kwargs: [datetime.datetime(2026, 12, 1, 10, 0, tzinfo=tz)],
    )

    infinite_script = [
        LLMResponse(
            content=None,
            tool_calls=[
                ToolCall(
                    id=f"call_{i}",
                    name="check_availability",
                    arguments=json.dumps({"service": "Haircut", "date": "2026-12-01"}),
                )
            ],
        )
        for i in range(10)
    ]

    client = FakeLLMClient(infinite_script)
    messages: list[dict] = [{"role": "user", "content": "Keep checking availability forever"}]

    reply, updated_messages = run_agent_turn(messages, client, salon_config, now)

    assert reply == FALLBACK_MESSAGE
    assert len(client.history) == 6
    assistant_msgs = [m for m in updated_messages if m.get("role") == "assistant"]
    assert len(assistant_msgs) == 7
    assert assistant_msgs[-1]["content"] == FALLBACK_MESSAGE


def test_agent_plain_text_reply_empty_tool_calls(salon_config):
    # Confirms that a plain-text model reply with empty tool_calls list does not crash the loop.
    tz = ZoneInfo(salon_config.business.timezone)
    now = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=tz)

    script = [
        LLMResponse(content="Hello! How can I help you today?", tool_calls=[]),
    ]

    client = FakeLLMClient(script)
    messages: list[dict] = [{"role": "user", "content": "Hello"}]

    reply, updated_messages = run_agent_turn(messages, client, salon_config, now)
    assert reply == "Hello! How can I help you today?"
    assert len(updated_messages) == 2
    assert updated_messages[1]["role"] == "assistant"
    assert updated_messages[1]["content"] == "Hello! How can I help you today?"


def test_agent_plain_text_reply_null_tool_calls(salon_config):
    # Confirms that a plain-text model reply with tool_calls set to None does not crash the loop.
    tz = ZoneInfo(salon_config.business.timezone)
    now = datetime.datetime(2026, 12, 1, 9, 0, tzinfo=tz)

    script = [
        LLMResponse(content="Welcome to our salon!", tool_calls=None),
    ]

    client = FakeLLMClient(script)
    messages: list[dict] = [{"role": "user", "content": "Hi"}]

    reply, updated_messages = run_agent_turn(messages, client, salon_config, now)
    assert reply == "Welcome to our salon!"
    assert len(updated_messages) == 2
    assert updated_messages[1]["role"] == "assistant"
    assert updated_messages[1]["content"] == "Welcome to our salon!"
