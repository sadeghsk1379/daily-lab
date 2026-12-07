"""Tests for the token bucket. No sleeps: the clock is a plain list."""

import threading

import pytest

from rate_limit import TokenBucket


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_starts_full():
    clock = FakeClock()
    bucket = TokenBucket(capacity=5, rate=1, clock=clock)
    assert bucket.tokens() == 5


def test_drains_then_refuses():
    clock = FakeClock()
    bucket = TokenBucket(capacity=3, rate=1, clock=clock)

    assert [bucket.try_acquire() for _ in range(3)] == [True, True, True]
    assert bucket.try_acquire() is False


def test_refills_at_the_declared_rate():
    clock = FakeClock()
    bucket = TokenBucket(capacity=10, rate=2, clock=clock)  # 2 tokens / second
    for _ in range(10):
        bucket.try_acquire()

    clock.advance(1.5)  # 3 tokens
    assert bucket.tokens() == pytest.approx(3.0)
    assert bucket.try_acquire(3) is True
    assert bucket.try_acquire() is False


def test_never_exceeds_capacity():
    clock = FakeClock()
    bucket = TokenBucket(capacity=5, rate=1, clock=clock)
    clock.advance(10_000)  # idle for hours
    assert bucket.tokens() == 5


def test_time_until_is_honest():
    clock = FakeClock()
    bucket = TokenBucket(capacity=4, rate=2, clock=clock)
    bucket.try_acquire(4)

    assert bucket.time_until(1) == pytest.approx(0.5)
    clock.advance(0.5)
    assert bucket.time_until(1) == 0.0


def test_clock_going_backwards_does_not_mint_tokens():
    clock = FakeClock()
    bucket = TokenBucket(capacity=5, rate=1, clock=clock)
    bucket.try_acquire(5)
    clock.advance(-30)
    assert bucket.tokens() == 0


def test_bad_arguments_are_rejected():
    with pytest.raises(ValueError):
        TokenBucket(capacity=0, rate=1)
    with pytest.raises(ValueError):
        TokenBucket(capacity=1, rate=0)

    bucket = TokenBucket(capacity=2, rate=1)
    with pytest.raises(ValueError):
        bucket.try_acquire(0)
    with pytest.raises(ValueError):
        bucket.try_acquire(3)  # can never be satisfied


def test_concurrent_callers_never_overspend():
    """16 threads, 100 attempts each, capacity 50 -> exactly 50 successes."""
    bucket = TokenBucket(capacity=50, rate=1e-9)  # effectively no refill
    granted = []
    lock = threading.Lock()

    def worker():
        local = 0
        for _ in range(100):
            if bucket.try_acquire():
                local += 1
        with lock:
            granted.append(local)

    threads = [threading.Thread(target=worker) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(granted) == 50
