"""Circuit breaker: closed / open / half-open, with a sliding failure window.

No dependencies. The clock is injectable, so tests never sleep and a simulation
can run a week of traffic in milliseconds.

The failure counter is a **time window**, not a consecutive-failure streak. A
streak resets on one lucky success, which is exactly what a flapping dependency
produces. A window asks the honest question: "how many calls died in the last
N seconds?"
"""

from __future__ import annotations

import functools
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Iterator


class State(str, Enum):
    """Breaker state. Subclasses ``str`` so logs and JSON stay readable."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class BreakerOpen(RuntimeError):
    """The call was rejected without being attempted.

    Deliberately a ``RuntimeError`` and not an ``Exception`` wrapper: callers
    that already catch ``RuntimeError`` keep working, and ``except BreakerOpen``
    is narrow enough to sit next to the real error handling.
    """

    def __init__(self, name: str, retry_after: float) -> None:
        self.name = name
        self.retry_after = retry_after
        super().__init__(
            f"circuit '{name}' is open; {retry_after:.2f}s until the next trial"
        )


@dataclass(frozen=True)
class BreakerConfig:
    """Tunables. Frozen and validated at construction, not at first failure."""

    failure_threshold: int = 5
    window_seconds: float = 60.0
    open_seconds: float = 30.0
    half_open_max_calls: int = 1
    success_threshold: int = 1

    def __post_init__(self) -> None:
        if self.failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if self.window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        if self.open_seconds <= 0:
            raise ValueError("open_seconds must be > 0")
        if self.half_open_max_calls < 1:
            raise ValueError("half_open_max_calls must be >= 1")
        if self.success_threshold < 1:
            raise ValueError("success_threshold must be >= 1")


class CircuitBreaker:
    """Thread-safe breaker around one dependency.

    Usage::

        db = CircuitBreaker("postgres")
        rows = db.call(conn.execute, "select 1")

        @db
        def fetch(): ...

        with db.guard():
            fetch()
    """

    def __init__(
        self,
        name: str = "default",
        *,
        config: BreakerConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
        failure_types: tuple[type[BaseException], ...] = (Exception,),
        on_state_change: Callable[[State, State, str], None] | None = None,
    ) -> None:
        self.name = name
        self.config = config or BreakerConfig()
        self._clock = clock
        self._failure_types = failure_types
        self._on_state_change = on_state_change

        self._lock = threading.RLock()
        self._state = State.CLOSED
        self._failures: deque[float] = deque()
        self._opened_at = 0.0
        self._half_open_inflight = 0
        self._half_open_successes = 0
        self._counters = {
            "calls": 0,
            "successes": 0,
            "failures": 0,
            "rejected": 0,
            "trips": 0,
        }

    # ------------------------------------------------------------- inspection ---

    @property
    def state(self) -> State:
        """Current state, with the open→half-open deadline applied."""
        with self._lock:
            self._refresh(self._clock())
            return self._state

    def stats(self) -> dict[str, Any]:
        """A snapshot. Safe to log; mutating the returned dict does nothing."""
        with self._lock:
            now = self._clock()
            self._refresh(now)
            self._prune(now)
            return {
                "name": self.name,
                "state": self._state.value,
                "failures_in_window": len(self._failures),
                "window_seconds": self.config.window_seconds,
                "retry_after": self._retry_after(now),
                **self._counters,
            }

    def reset(self) -> None:
        """Force back to closed and forget the window. For tests and manual ops."""
        with self._lock:
            self._failures.clear()
            self._half_open_inflight = 0
            self._half_open_successes = 0
            self._opened_at = 0.0
            self._set_state(State.CLOSED, "reset")

    # ------------------------------------------------------------------ calls ---

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run ``fn`` through the breaker, or fail fast if the circuit is open."""
        with self._lock:
            now = self._clock()
            self._refresh(now)
            admitted = self._admit(now)
            if not admitted:
                self._counters["rejected"] += 1
                raise BreakerOpen(self.name, self._retry_after(now))
            self._counters["calls"] += 1
            trial = self._state is State.HALF_OPEN

        try:
            result = fn(*args, **kwargs)
        except BaseException as exc:
            self._record(now=None, exc=exc, trial=trial)
            raise
        else:
            self._record(now=None, exc=None, trial=trial)
            return result

    def __call__(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        """Decorator form. Metadata is preserved so tracebacks stay useful."""

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            return self.call(fn, *args, **kwargs)

        wrapper.breaker = self  # type: ignore[attr-defined]
        return wrapper

    @contextmanager
    def guard(self) -> Iterator[None]:
        """Admit the block, or raise ``BreakerOpen`` before it starts.

        Exceptions escaping the block are recorded as failures. A clean exit is
        recorded as a success.
        """
        with self._lock:
            now = self._clock()
            self._refresh(now)
            if not self._admit(now):
                self._counters["rejected"] += 1
                raise BreakerOpen(self.name, self._retry_after(now))
            self._counters["calls"] += 1
            trial = self._state is State.HALF_OPEN

        try:
            yield
        except BaseException as exc:
            self._record(now=None, exc=exc, trial=trial)
            raise
        else:
            self._record(now=None, exc=None, trial=trial)

    # --------------------------------------------------------------- internals ---

    def _retry_after(self, now: float) -> float:
        if self._state is not State.OPEN:
            return 0.0
        return max(0.0, self.config.open_seconds - (now - self._opened_at))

    def _prune(self, now: float) -> None:
        """Drop failures that fell out of the trailing window."""
        cutoff = now - self.config.window_seconds
        failures = self._failures
        while failures and failures[0] <= cutoff:
            failures.popleft()

    def _refresh(self, now: float) -> None:
        """Apply the time-based open→half-open transition, if it is due."""
        if self._state is State.OPEN:
            if now - self._opened_at >= self.config.open_seconds:
                self._half_open_inflight = 0
                self._half_open_successes = 0
                self._set_state(State.HALF_OPEN, "cool-down elapsed")

    def _admit(self, now: float) -> bool:
        """Decide whether one call may proceed right now."""
        if self._state is State.CLOSED:
            return True
        if self._state is State.OPEN:
            return False
        if self._half_open_inflight >= self.config.half_open_max_calls:
            return False
        self._half_open_inflight += 1
        return True

    def _record(self, *, now: float | None, exc: BaseException | None, trial: bool) -> None:
        with self._lock:
            now = self._clock() if now is None else now
            # The open→half-open deadline may have passed while the call ran.
            if self._state is State.OPEN and trial is False:
                self._refresh(now)

            counts_as_failure = (
                exc is not None
                and isinstance(exc, self._failure_types)
                # A breaker that is already open is not a failing dependency.
                # Without this, wrapping an inner breaker in an outer one makes
                # the outer one trip on the inner one's rejections.
                and not isinstance(exc, BreakerOpen)
            )

            if trial and self._state is State.HALF_OPEN:
                self._half_open_inflight = max(0, self._half_open_inflight - 1)

            if exc is None:
                self._counters["successes"] += 1
                if self._state is State.HALF_OPEN:
                    self._half_open_successes += 1
                    if self._half_open_successes >= self.config.success_threshold:
                        self._failures.clear()
                        self._set_state(State.CLOSED, "trials passed")
                return

            if not counts_as_failure:
                # An excluded exception (a validation error, say) is neither a
                # success nor a failure. In half-open it must not hold the slot.
                return

            self._counters["failures"] += 1
            if self._state is State.HALF_OPEN:
                # One failed trial is enough: the dependency is still broken.
                self._failures.clear()
                self._failures.append(now)
                self._trip(now, "trial failed")
                return

            self._failures.append(now)
            self._prune(now)
            if len(self._failures) >= self.config.failure_threshold:
                self._trip(now, f"{len(self._failures)} failures in "
                                f"{self.config.window_seconds:g}s")

    def _trip(self, now: float, reason: str) -> None:
        self._opened_at = now
        self._counters["trips"] += 1
        self._set_state(State.OPEN, reason)

    def _set_state(self, new: State, reason: str) -> None:
        old = self._state
        if old is new:
            return
        self._state = new
        if self._on_state_change is not None:
            self._on_state_change(old, new, reason)
