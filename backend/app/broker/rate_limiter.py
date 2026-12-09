"""Async sliding-window / paced rate limiter enforcing Kiwoom's 5 req/s REST ceiling."""

from __future__ import annotations

import asyncio
import time
from collections import deque


class AsyncTokenBucketLimiter:
    """Async FIFO sliding-window rate limiter safe for concurrent asyncio tasks."""

    def __init__(self, rate: int = 5, per_seconds: float = 1.0) -> None:
        if rate <= 0 or per_seconds <= 0:
            raise ValueError("rate and per_seconds must be positive")
        self._rate = int(rate)
        self._per_seconds = float(per_seconds)
        self._timestamps: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Reserve a FIFO slot ensuring at most `rate` calls per `per_seconds` window."""
        async with self._lock:
            now = time.monotonic()
            while self._timestamps and now - self._timestamps[0] >= self._per_seconds:
                self._timestamps.popleft()

            if len(self._timestamps) >= self._rate:
                earliest = self._timestamps[0]
                wait_seconds = (earliest + self._per_seconds) - now
                if wait_seconds > 0:
                    await asyncio.sleep(wait_seconds)
                now = time.monotonic()
                while self._timestamps and now - self._timestamps[0] >= self._per_seconds:
                    self._timestamps.popleft()

            self._timestamps.append(now)
