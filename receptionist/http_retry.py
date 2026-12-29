"""Exponential-backoff HTTP retry helpers for REST STT, TTS, LLM, and external integrations."""
from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any, Callable

import httpx

logger = logging.getLogger("receptionist.http_retry")

RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
RETRYABLE_EXCEPTIONS = (
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.RemoteProtocolError,
    httpx.ReadError,
)


def _compute_delay(attempt: int, base_delay: float, max_delay: float, retry_after: str | None = None) -> float:
    # Computes jittered exponential backoff delay, honoring numeric Retry-After headers when present.
    if retry_after:
        try:
            ra = float(retry_after.strip())
            if 0 < ra <= max_delay:
                return ra
        except ValueError:
            pass
    exp = min(max_delay, base_delay * (2 ** attempt))
    return exp * (0.75 + random.random() * 0.5)


def request_with_retry(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    max_retries: int = 3,
    base_delay: float = 0.25,
    max_delay: float = 4.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    **kwargs: Any,
) -> httpx.Response:
    # Executes a synchronous httpx request with exponential-backoff retries on 429/5xx and network errors.
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            resp = client.request(method, url, **kwargs)
            if resp.status_code not in RETRYABLE_STATUS_CODES or attempt == max_retries:
                return resp
            delay = _compute_delay(attempt, base_delay, max_delay, resp.headers.get("Retry-After"))
            logger.warning(
                "HTTP %s %s returned %d (attempt %d/%d); retrying in %.2fs",
                method,
                url,
                resp.status_code,
                attempt + 1,
                max_retries + 1,
                delay,
            )
            sleep_fn(delay)
        except RETRYABLE_EXCEPTIONS as exc:
            last_exc = exc
            if attempt == max_retries:
                raise
            delay = _compute_delay(attempt, base_delay, max_delay)
            logger.warning(
                "HTTP %s %s failed (%s, attempt %d/%d); retrying in %.2fs",
                method,
                url,
                type(exc).__name__,
                attempt + 1,
                max_retries + 1,
                delay,
            )
            sleep_fn(delay)
    assert last_exc is not None
    raise last_exc


async def async_request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    max_retries: int = 3,
    base_delay: float = 0.25,
    max_delay: float = 4.0,
    sleep_fn: Callable[[float], Any] = asyncio.sleep,
    **kwargs: Any,
) -> httpx.Response:
    # Executes an async httpx request with exponential-backoff retries on 429/5xx and network errors.
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            resp = await client.request(method, url, **kwargs)
            if resp.status_code not in RETRYABLE_STATUS_CODES or attempt == max_retries:
                return resp
            delay = _compute_delay(attempt, base_delay, max_delay, resp.headers.get("Retry-After"))
            logger.warning(
                "Async HTTP %s %s returned %d (attempt %d/%d); retrying in %.2fs",
                method,
                url,
                resp.status_code,
                attempt + 1,
                max_retries + 1,
                delay,
            )
            await sleep_fn(delay)
        except RETRYABLE_EXCEPTIONS as exc:
            last_exc = exc
            if attempt == max_retries:
                raise
            delay = _compute_delay(attempt, base_delay, max_delay)
            logger.warning(
                "Async HTTP %s %s failed (%s, attempt %d/%d); retrying in %.2fs",
                method,
                url,
                type(exc).__name__,
                attempt + 1,
                max_retries + 1,
                delay,
            )
            await sleep_fn(delay)
    assert last_exc is not None
    raise last_exc
