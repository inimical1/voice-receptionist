"""Sliding-window per-client rate limiting with optional Redis distributed backend."""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from collections import deque
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("receptionist.ratelimit")


def _env_int(name: str, default: int) -> int:
    # Parses a positive integer environment setting with a safe default.
    try:
        value = int(os.environ.get(name, "").strip())
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


class RateLimiter:
    """Fixed-window (sliding log) per-key limiter kept in memory."""

    backend: str = "memory"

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


class RedisRateLimiter(RateLimiter):
    """Distributed sliding-window rate limiter backed by Redis sorted sets with safe memory fallback."""

    backend: str = "redis"

    def __init__(self, redis_url: str | None = None, redis_client: Any = None, key_prefix: str = "les:rl:") -> None:
        super().__init__()
        self.redis_url = (redis_url or os.environ.get("REDIS_URL", "")).strip()
        self.key_prefix = key_prefix
        self._redis = redis_client
        if self._redis is None and self.redis_url:
            try:
                import redis  # type: ignore[import-not-found]
                self._redis = redis.Redis.from_url(self.redis_url, decode_responses=True, socket_timeout=1.0)
            except Exception as exc:
                logger.warning("Redis rate limiter unavailable (%s); falling back to in-memory limiter.", exc)
                self._redis = None
                self.backend = "memory"

    def allow(self, key: str, limit: int, window_s: float = 60.0, now: float | None = None) -> bool:
        # Uses an atomic Redis pipeline (ZREMRANGEBYSCORE + ZCARD + ZADD + EXPIRE) across workers.
        if self._redis is None:
            return super().allow(key, limit=limit, window_s=window_s, now=now)
        ts = time.time() if now is None else float(now)
        cutoff = ts - window_s
        rkey = f"{self.key_prefix}{key}"
        member = f"{ts:.6f}:{uuid.uuid4().hex[:8]}"
        try:
            pipe = self._redis.pipeline()
            pipe.zremrangebyscore(rkey, "-inf", cutoff)
            pipe.zcard(rkey)
            pipe.zadd(rkey, {member: ts})
            pipe.expire(rkey, max(1, int(window_s) + 1))
            results = pipe.execute()
            count_before = int(results[1])
            if count_before >= limit:
                try:
                    self._redis.zrem(rkey, member)
                except Exception:
                    pass
                return False
            return True
        except Exception as exc:
            logger.warning("Redis rate limiter error (%s); falling back to in-memory check.", exc)
            return super().allow(key, limit=limit, window_s=window_s, now=now)


def create_rate_limiter() -> RateLimiter:
    # Returns a Redis-backed limiter when REDIS_URL is configured, otherwise in-memory.
    url = os.environ.get("REDIS_URL", "").strip()
    if url:
        return RedisRateLimiter(redis_url=url)
    return RateLimiter()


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


_default_limiter = create_rate_limiter()
limiter = _default_limiter
