"""Lightweight in-process per-client rate limiting for public and call-start routes."""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware


def _env_int(name: str, default: int) -> int:
    # Parses a positive integer environment setting with a safe default.
    try:
        value = int(os.environ.get(name, "").strip())
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


class RateLimiter:
    """Fixed-window (sliding log) per-key limiter kept in memory."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window_s: float = 60.0, now: float | None = None) -> bool:
        # Records a hit for key if it is under the limit within the sliding window.
        ts = time.monotonic() if now is None else now
        cutoff = ts - window_s
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(ts)
            return True

    def reset(self) -> None:
        # Clears all recorded hits (used by tests).
        with self._lock:
            self._hits.clear()


def client_ip(request: Request) -> str:
    # Resolves the caller IP; X-Forwarded-For is only trusted when TRUST_PROXY=1.
    if os.environ.get("TRUST_PROXY", "").strip().lower() in {"1", "true", "yes", "on"}:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


# Route prefix -> (limit, window_seconds, env var for overriding limit)
RATE_RULES: dict[str, tuple[int, float, str]] = {
    "/api/auth/login": (20, 60.0, "RATE_LIMIT_AUTH_PER_MIN"),
    "/api/auth/register": (20, 60.0, "RATE_LIMIT_AUTH_PER_MIN"),
    "/api/livekit/token": (30, 60.0, "RATE_LIMIT_CALLS_PER_MIN"),
    "/ws/call": (30, 60.0, "RATE_LIMIT_CALLS_PER_MIN"),
}


def _rule_for(path: str) -> tuple[str, int, float] | None:
    # Returns (bucket_key, limit, window) for a request path, or None when unlimited.
    for prefix, (default_limit, window, env_name) in RATE_RULES.items():
        if path == prefix or path.startswith(prefix + "/"):
            limit = _env_int(env_name, default_limit)
            return prefix, limit, window
    return None


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Applies per-IP sliding-window limits to configured sensitive routes."""

    def __init__(self, app: Any, limiter: RateLimiter | None = None) -> None:
        super().__init__(app)
        self.limiter = limiter if limiter is not None else _default_limiter

    async def dispatch(self, request: Request, call_next: Any) -> Any:
        rule = _rule_for(request.url.path)
        if rule is not None:
            bucket, limit, window = rule
            key = f"{bucket}:{client_ip(request)}"
            if not self.limiter.allow(key, limit=limit, window_s=window):
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Too many requests. Please wait a moment and try again."},
                    headers={"Retry-After": str(int(window))},
                )
        return await call_next(request)


_default_limiter = RateLimiter()
limiter = _default_limiter
