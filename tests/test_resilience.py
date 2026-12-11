"""Tests for timeout / semaphore / rate limit / circuit breaker primitives."""
from __future__ import annotations

import asyncio

import pytest

from mcp_gateway.config import ResilienceConfig
from mcp_gateway.resilience import (
    CircuitBreaker,
    CircuitOpen,
    CircuitState,
    RateLimited,
    ServerResilience,
    TokenBucket,
    exponential_backoff,
)


# ---- token bucket -------------------------------------------------------


async def test_bucket_refuses_when_empty() -> None:
    now = [0.0]
    b = TokenBucket(rate_per_s=10.0, burst=2, clock=lambda: now[0])
    assert await b.try_acquire() is True
    assert await b.try_acquire() is True
    assert await b.try_acquire() is False  # burst exhausted


async def test_bucket_refills_over_time() -> None:
    now = [0.0]
    b = TokenBucket(rate_per_s=10.0, burst=1, clock=lambda: now[0])
    assert await b.try_acquire() is True
    assert await b.try_acquire() is False
    now[0] = 0.2  # 0.2s * 10/s = 2 tokens of refill
    assert await b.try_acquire() is True


# ---- circuit breaker ----------------------------------------------------


async def test_breaker_trips_after_threshold() -> None:
    now = [0.0]
    br = CircuitBreaker(failure_threshold=3, reset_s=10.0, clock=lambda: now[0])
    for _ in range(2):
        await br.before()
        await br.on_failure()
    assert br.state == CircuitState.CLOSED
    await br.before()
    await br.on_failure()
    assert br.state == CircuitState.OPEN
    with pytest.raises(CircuitOpen):
        await br.before()


async def test_breaker_half_open_probe() -> None:
    now = [0.0]
    br = CircuitBreaker(failure_threshold=1, reset_s=5.0, clock=lambda: now[0])
    await br.before()
    await br.on_failure()
    assert br.state == CircuitState.OPEN
    now[0] = 6.0  # reset elapsed
    await br.before()
    assert br.state == CircuitState.HALF_OPEN
    await br.on_success()
    assert br.state == CircuitState.CLOSED


async def test_breaker_half_open_failure_reopens() -> None:
    now = [0.0]
    br = CircuitBreaker(failure_threshold=1, reset_s=5.0, clock=lambda: now[0])
    await br.before()
    await br.on_failure()
    now[0] = 6.0
    await br.before()
    await br.on_failure()
    assert br.state == CircuitState.OPEN


# ---- server resilience --------------------------------------------------


async def test_run_success() -> None:
    r = ServerResilience(ResilienceConfig(timeout_s=1.0, max_concurrency=4, rate_limit_per_s=100, rate_burst=100))
    assert await r.run(lambda: asyncio.sleep(0, result=42)) == 42


async def test_run_rate_limited() -> None:
    r = ServerResilience(
        ResilienceConfig(timeout_s=1.0, max_concurrency=4, rate_limit_per_s=1, rate_burst=1)
    )
    assert await r.run(lambda: asyncio.sleep(0, result="ok")) == "ok"
    with pytest.raises(RateLimited):
        await r.run(lambda: asyncio.sleep(0, result="ok"))


async def test_run_timeout_trips_breaker() -> None:
    r = ServerResilience(
        ResilienceConfig(
            timeout_s=0.05,
            max_concurrency=4,
            rate_limit_per_s=100,
            rate_burst=100,
            circuit_failure_threshold=1,
        ),
    )
    with pytest.raises(TimeoutError):
        await r.run(lambda: asyncio.sleep(1.0))
    with pytest.raises(CircuitOpen):
        await r.run(lambda: asyncio.sleep(0, result="x"))


async def test_run_concurrency_limited() -> None:
    r = ServerResilience(
        ResilienceConfig(
            timeout_s=5.0,
            max_concurrency=2,
            rate_limit_per_s=1000,
            rate_burst=1000,
        ),
    )
    in_flight = 0
    peak = 0

    async def slow() -> int:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.05)
        in_flight -= 1
        return 1

    await asyncio.gather(*(r.run(slow) for _ in range(6)))
    assert peak <= 2


def test_exponential_backoff_bounds() -> None:
    for attempt in range(1, 6):
        b = exponential_backoff(attempt, base=0.1, cap=1.0)
        assert 0.0 <= b <= 1.0
