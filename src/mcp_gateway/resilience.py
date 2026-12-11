"""Timeouts, concurrency, rate limiting and circuit breaker.

Each downstream server gets one `ServerResilience` holding four coordinated
knobs:

- **timeout** — per-call `asyncio.timeout`; a timed-out call feeds the breaker.
- **semaphore** — bounds concurrent in-flight calls per server.
- **rate limiter** — token bucket; refuses once the burst is exhausted.
- **circuit breaker** — three states (closed, open, half-open). Trips after N
  consecutive failures, refuses calls until the reset window elapses, then
  lets one probe through.

These wrap arbitrary async coroutines, so the registry can delegate
`session.call_tool(...)` without knowing any of this exists.
"""
from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeVar

from .config import ResilienceConfig

T = TypeVar("T")


class RateLimited(Exception):
    """Caller exceeded the configured rate limit."""


class CircuitOpen(Exception):
    """The circuit is open for this server; the call was not attempted."""


class ResponseTooLarge(Exception):
    """A downstream response exceeded the configured byte ceiling."""


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class TokenBucket:
    """Simple async token bucket. Not fair, but monotonic."""

    def __init__(self, rate_per_s: float, burst: int, *, clock: Callable[[], float] = time.monotonic):
        self._rate = rate_per_s
        self._burst = burst
        self._tokens: float = float(burst)
        self._last = clock()
        self._clock = clock
        self._lock = asyncio.Lock()

    async def try_acquire(self) -> bool:
        async with self._lock:
            now = self._clock()
            elapsed = max(0.0, now - self._last)
            self._tokens = min(self._burst, self._tokens + elapsed * self._rate)
            self._last = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return True
            return False


@dataclass
class _BreakerState:
    state: CircuitState = CircuitState.CLOSED
    consecutive_failures: int = 0
    opened_at: float = 0.0


class CircuitBreaker:
    """Simple circuit breaker with half-open probes."""

    def __init__(
        self,
        failure_threshold: int,
        reset_s: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._threshold = failure_threshold
        self._reset_s = reset_s
        self._clock = clock
        self._state = _BreakerState()
        self._lock = asyncio.Lock()

    @property
    def state(self) -> CircuitState:
        return self._state.state

    async def before(self) -> None:
        async with self._lock:
            if self._state.state == CircuitState.OPEN:
                if self._clock() - self._state.opened_at >= self._reset_s:
                    self._state.state = CircuitState.HALF_OPEN
                else:
                    raise CircuitOpen("circuit is open")

    async def on_success(self) -> None:
        async with self._lock:
            self._state.state = CircuitState.CLOSED
            self._state.consecutive_failures = 0

    async def on_failure(self) -> None:
        async with self._lock:
            self._state.consecutive_failures += 1
            if self._state.state == CircuitState.HALF_OPEN:
                self._state.state = CircuitState.OPEN
                self._state.opened_at = self._clock()
                return
            if self._state.consecutive_failures >= self._threshold:
                self._state.state = CircuitState.OPEN
                self._state.opened_at = self._clock()


class ServerResilience:
    """Bundle of timeouts, concurrency, rate limit and breaker for one server."""

    def __init__(self, cfg: ResilienceConfig):
        self.cfg = cfg
        self.semaphore = asyncio.Semaphore(cfg.max_concurrency)
        self.bucket = TokenBucket(cfg.rate_limit_per_s, cfg.rate_burst)
        self.breaker = CircuitBreaker(
            cfg.circuit_failure_threshold, cfg.circuit_reset_s
        )

    async def run(self, coro_factory: Callable[[], Awaitable[T]]) -> T:
        """Execute an async factory with all four protections.

        `coro_factory` is called *after* rate limit + breaker gate pass and
        *inside* the semaphore, so it never counts suppressed calls against
        the concurrency budget.
        """
        if not await self.bucket.try_acquire():
            raise RateLimited("rate limit exceeded")
        await self.breaker.before()
        async with self.semaphore:
            try:
                async with asyncio.timeout(self.cfg.timeout_s):
                    result = await coro_factory()
            except Exception:
                await self.breaker.on_failure()
                raise
            else:
                await self.breaker.on_success()
                return result


def exponential_backoff(attempt: int, base: float = 0.1, cap: float = 2.0) -> float:
    """Full-jitter exponential backoff. `attempt` is 1-indexed."""
    high = min(cap, base * (2 ** (attempt - 1)))
    return random.uniform(0.0, high)
