"""Async token-bucket rate limiter to enforce Kiwoom's 5 req/s REST ceiling."""

from __future__ import annotations

import asyncio
import time


class AsyncTokenBucketLimiter:
    """Thread/task-safe async token bucket limiter."""

    def __init__(self, rate: int = 5, per_seconds: float = 1.0) -> None:
        if rate <= 0 or per_seconds <= 0:
            raise ValueError("rate and per_seconds must be positive")
        self._capacity = float(rate)
        self._tokens = float(rate)
        self._refill_rate = float(rate) / per_seconds
        self._last_refill = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Wait until one request token is available."""
        while True:
            async with self._lock:
                now = time.monotonic()
                elapsed = now - self._last_refill
                if elapsed > 0:
                    self._tokens = min(
                        self._capacity, self._tokens + elapsed * self._refill_rate
                    )
                    self._last_refill = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait_seconds = (1.0 - self._tokens) / self._refill_rate
            await asyncio.sleep(wait_seconds)
