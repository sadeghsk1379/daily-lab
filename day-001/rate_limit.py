"""Token bucket rate limiter.

Thread-safe, monotonic clock, and it never sleeps. The caller decides whether to
wait — that keeps the limiter usable from both sync and async code, and makes it
testable without patching ``time``.
"""

from __future__ import annotations

import threading
import time
from typing import Callable


class TokenBucket:
    """A classic token bucket.

    Tokens accrue at ``rate`` per second up to ``capacity``. A request of ``n``
    tokens is allowed only if the bucket currently holds at least ``n``.

    The clock is injectable so tests do not have to sleep.
    """

    __slots__ = ("_capacity", "_rate", "_clock", "_tokens", "_last", "_lock")

    def __init__(
        self,
        capacity: float,
        rate: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be > 0")
        if rate <= 0:
            raise ValueError("rate must be > 0")
        self._capacity = float(capacity)
        self._rate = float(rate)
        self._clock = clock
        self._tokens = float(capacity)
        self._last = clock()
        self._lock = threading.Lock()

    # -- internals ---------------------------------------------------------

    def _refill_locked(self) -> None:
        """Top the bucket up. Caller must hold ``self._lock``."""
        now = self._clock()
        elapsed = now - self._last
        if elapsed <= 0:
            # Clock went backwards (or did not move). Do not mint tokens for it.
            return
        self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
        self._last = now

    # -- public API --------------------------------------------------------

    @property
    def capacity(self) -> float:
        return self._capacity

    @property
    def rate(self) -> float:
        return self._rate

    def tokens(self) -> float:
        """Current token count. Useful for metrics, not for decisions."""
        with self._lock:
            self._refill_locked()
            return self._tokens

    def try_acquire(self, n: float = 1.0) -> bool:
        """Take ``n`` tokens if available. Never blocks."""
        if n <= 0:
            raise ValueError("n must be > 0")
        if n > self._capacity:
            raise ValueError("n cannot exceed capacity; it could never be satisfied")
        with self._lock:
            self._refill_locked()
            if self._tokens >= n:
                self._tokens -= n
                return True
            return False

    def time_until(self, n: float = 1.0) -> float:
        """Seconds to wait before ``try_acquire(n)`` would succeed. 0 if now."""
        if n <= 0:
            raise ValueError("n must be > 0")
        if n > self._capacity:
            raise ValueError("n cannot exceed capacity; it could never be satisfied")
        with self._lock:
            self._refill_locked()
            missing = n - self._tokens
            if missing <= 0:
                return 0.0
            return missing / self._rate
