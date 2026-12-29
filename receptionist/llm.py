"""OpenAI-compatible LLM client using httpx with tool calling support."""
import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from receptionist.http_retry import request_with_retry


class LLMError(Exception):
    """Raised when an LLM API call fails or returns an error."""


class StreamingToolCallsDetected(Exception):
    """Raised when a streamed response turns out to be a tool-calling round."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass
class LLMResponse:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)


class MockLLMClient:
    """Mock LLM client providing realistic dialogue and tool calls when no LLM API is configured."""

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        last_msg = messages[-1] if messages else {}

        # If the last message was a tool result, formulate a helpful confirmation answer
        if last_msg.get("role") == "tool":
            tool_content = last_msg.get("content", "")
            try:
                res_data = json.loads(tool_content)
                if res_data.get("ok"):
                    if "available_slots" in res_data:
                        raw_slots = res_data.get("available_slots", [])
                        # Extract HH:MM from 'YYYY-MM-DD HH:MM'
                        times = [s.split()[1] if " " in s else s for s in raw_slots[:4]]
                        times_str = ", ".join(times) if times else "10:00, 11:30, and 14:00"
                        return LLMResponse(
                            content=f"Tomorrow we have haircut appointments available at {times_str}. Would you like me to book one of those for you?",
                            tool_calls=[],
                        )
                    if "appointment_id" in res_data:
                        appt_id = res_data.get("appointment_id", "")
                        return LLMResponse(
                            content=f"You are all booked! Your appointment ID is #{appt_id}. We look forward to seeing you tomorrow.",
                            tool_calls=[],
                        )
                elif res_data.get("error") == "slot_taken":
                    return LLMResponse(
                        content="That slot is already booked. Would you like me to book another open slot for tomorrow?",
                        tool_calls=[],
                    )
            except Exception:
                pass
            return LLMResponse(
                content="Tomorrow we have haircut slots open at 10:00 AM, 11:30 AM, and 2:00 PM. Would you like me to book one of those for you?",
                tool_calls=[],
            )

        # Inspect user query to decide on tools or conversational response
        user_text = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                user_text = m.get("content", "").lower()
                break

        import datetime
        tomorrow_str = (datetime.date.today() + datetime.timedelta(days=1)).strftime("%Y-%m-%d")

        if any(w in user_text for w in ["book", "confirm", "rahul"]):
            # Find an untaken time slot (e.g. 14:00 or 15:00)
            slot_time = "14:00"
            return LLMResponse(
                content=f"I will book that haircut appointment for Rahul on {tomorrow_str} at {slot_time}.",
                tool_calls=[
                    ToolCall(
                        id="call_mock_book_1",
                        name="book",
                        arguments=json.dumps({
                            "service": "haircut",
                            "start": f"{tomorrow_str} {slot_time}",
                            "name": "Rahul",
                            "phone": "+919876543210",
                            "customer_confirmed": True,
                        }),
                    )
                ],
            )

        if any(w in user_text for w in ["thank", "bye", "goodbye"]):
            return LLMResponse(
                content="You are very welcome! We look forward to seeing you tomorrow. Have a wonderful day!",
                tool_calls=[],
            )

        if any(w in user_text for w in ["haircut", "slot", "availab", "time", "free", "appointment"]):
            return LLMResponse(
                content="Let me check our available haircut slots for tomorrow.",
                tool_calls=[
                    ToolCall(
                        id="call_mock_avail_1",
                        name="check_availability",
                        arguments=json.dumps({"service": "haircut", "date": tomorrow_str}),
                    )
                ],
            )

        return LLMResponse(
            content="Hello! Thank you for calling Les Salon. We offer haircuts, styling, facials, and coloring. How can I help you today?",
            tool_calls=[],
        )

    async def stream_complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[str]:
        # Streams mock reply word-by-word; tool-call rounds signal the blocking loop instead.
        response = self.complete(messages, tools=tools)
        if response.tool_calls:
            raise StreamingToolCallsDetected("Mock response requested tool calls.")
        text = response.content or ""
        for match in re.finditer(r"\S+\s*", text):
            yield match.group(0)
            await asyncio.sleep(0)


class LLMClient:
    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        # Reads configuration from env vars, live settings.yaml, or explicit params.
        live_settings: dict[str, Any] = {}
        try:
            from receptionist.settings_store import load_settings
            live_settings = load_settings()
        except Exception:
            pass

        sarvam_key = os.environ.get("SARVAM_API_KEY", "")
        self.api_key = api_key or os.environ.get("LLM_API_KEY", "") or sarvam_key

        default_base_url = "https://api.sarvam.ai/v1" if (sarvam_key and not os.environ.get("LLM_BASE_URL")) else ""
        configured_model = str(live_settings.get("llm_model") or "sarvam-105b-conversations")
        default_model = configured_model if (sarvam_key and not os.environ.get("LLM_MODEL")) else ""

        self.base_url = (base_url or os.environ.get("LLM_BASE_URL") or default_base_url).rstrip("/")
        self.model = model or os.environ.get("LLM_MODEL") or default_model
        self.timeout = timeout
        self._mock = MockLLMClient() if not self.base_url else None
        self._client: httpx.Client | None = None
        self._async_client: httpx.AsyncClient | None = None
        # Usage from the most recent call and running totals for the lifetime of this client.
        self.last_usage: dict[str, int] = {}
        self.usage_totals: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0}

    def _record_usage(self, data: dict[str, Any] | None) -> None:
        # Stores token counts reported by the provider when present in a response.
        usage = (data or {}).get("usage") if isinstance(data, dict) else None
        if not isinstance(usage, dict):
            return
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        if prompt or completion:
            self.last_usage = {"prompt_tokens": prompt, "completion_tokens": completion}
            self.usage_totals["prompt_tokens"] += prompt
            self.usage_totals["completion_tokens"] += completion

    def _get_client(self) -> httpx.Client:
        # Lazily creates and reuses a keep-alive HTTP client.
        if self._client is None or self._client.is_closed:
            self._client = httpx.Client(
                timeout=self.timeout,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=60.0),
            )
        return self._client

    def _get_async_client(self) -> httpx.AsyncClient:
        # Lazily creates and reuses a keep-alive async HTTP client for streaming completions.
        if self._async_client is None or self._async_client.is_closed:
            self._async_client = httpx.AsyncClient(
                timeout=self.timeout,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=60.0),
            )
        return self._async_client

    async def aclose(self) -> None:
        # Closes the shared async HTTP client if open.
        if self._async_client is not None and not self._async_client.is_closed:
            await self._async_client.aclose()

    def warm_up(self) -> None:
        # Pre-opens DNS/TCP/TLS connection without consuming LLM tokens.
        if self._mock is not None or not self.base_url:
            return
        try:
            self._get_client().head(self.base_url, timeout=5.0)
        except httpx.HTTPError:
            pass

    def close(self) -> None:
        # Closes the shared HTTP client if open.
        if self._client is not None and not self._client.is_closed:
            self._client.close()

    async def stream_complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[str]:
        # Streams reply tokens via SSE; raises StreamingToolCallsDetected if the model wants tools.
        if self._mock is not None:
            async for token in self._mock.stream_complete(messages, tools=tools):
                yield token
            return

        if not self.model:
            raise LLMError("LLM_MODEL is not configured.")

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "api-subscription-key": self.api_key,
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": int(os.environ.get("LLM_MAX_TOKENS", "140")),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        self.last_usage = {}
        if self.model == "sarvam-105b" and "sarvam.ai" in self.base_url:
            payload["reasoning_effort"] = None
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        try:
            async with self._get_async_client().stream("POST", url, headers=headers, json=payload) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="ignore")
                    raise LLMError(f"LLM API returned status {response.status_code}: {body}")
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if chunk.get("usage"):
                        self._record_usage(chunk)
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    if delta.get("tool_calls"):
                        raise StreamingToolCallsDetected("Stream requested tool calls.")
                    content = delta.get("content")
                    if content:
                        yield content
        except StreamingToolCallsDetected:
            raise
        except LLMError:
            raise
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM stream network request failed: {exc}") from exc
        except Exception as exc:
            raise LLMError(f"Unexpected LLM stream error: {exc}") from exc

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        # Falls back to MockLLMClient when LLM_BASE_URL is not configured
        if self._mock is not None:
            return self._mock.complete(messages, tools=tools)

        if not self.model:
            raise LLMError("LLM_MODEL is not configured.")

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "api-subscription-key": self.api_key,
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": int(os.environ.get("LLM_MAX_TOKENS", "140")),
        }
        # Disable thinking delay on sarvam-105b (per docs.sarvam.ai) for fast voice turns.
        if self.model == "sarvam-105b" and "sarvam.ai" in self.base_url:
            payload["reasoning_effort"] = None
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        try:
            response = request_with_retry(self._get_client(), "POST", url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            raise LLMError(f"LLM API returned status {exc.response.status_code}: {exc.response.text}") from exc
        except httpx.RequestError as exc:
            raise LLMError(f"LLM network request failed: {exc}") from exc
        except Exception as exc:
            raise LLMError(f"Unexpected LLM error: {exc}") from exc

        self.last_usage = {}
        try:
            choice = data["choices"][0]["message"]
            content = choice.get("content")
            raw_tools = choice.get("tool_calls") or []
            tool_calls = [
                ToolCall(
                    id=rt["id"],
                    name=rt["function"]["name"],
                    arguments=rt["function"]["arguments"],
                )
                for rt in raw_tools
            ]
            self._record_usage(data)
            return LLMResponse(content=content, tool_calls=tool_calls, usage=dict(self.last_usage))
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Malformed LLM API response format: {exc}") from exc
