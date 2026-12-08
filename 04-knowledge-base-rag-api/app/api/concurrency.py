"""Bound concurrent ask execution with a short wait queue."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from app.api.errors import ApiError
from app.texts.api import ERROR_CONCURRENCY


class AskConcurrencyGate:
    """Limit active asks and reject overflow after a bounded queue wait."""

    def __init__(
        self,
        *,
        max_active: int,
        queue_size: int,
        queue_timeout_seconds: float,
    ) -> None:
        """Retain gate limits without starting work."""
        self._max_active = max(1, max_active)
        self._queue_size = max(0, queue_size)
        self._queue_timeout = max(0.1, queue_timeout_seconds)
        self._semaphore = asyncio.Semaphore(self._max_active)
        self._waiting = 0
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[None]:
        """Enter the ask critical section or raise a retryable 429."""
        async with self._lock:
            available = self._semaphore._value  # noqa: SLF001 - intentional capacity probe
            if available <= 0 and self._waiting >= self._queue_size:
                raise ApiError(
                    "CONCURRENCY_LIMIT",
                    ERROR_CONCURRENCY,
                    status_code=429,
                    retryable=True,
                )
            self._waiting += 1
        try:
            try:
                await asyncio.wait_for(
                    self._semaphore.acquire(),
                    timeout=self._queue_timeout,
                )
            except TimeoutError as exc:
                raise ApiError(
                    "CONCURRENCY_LIMIT",
                    ERROR_CONCURRENCY,
                    status_code=429,
                    retryable=True,
                ) from exc
            try:
                yield
            finally:
                self._semaphore.release()
        finally:
            async with self._lock:
                self._waiting = max(0, self._waiting - 1)
