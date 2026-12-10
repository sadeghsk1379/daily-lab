"""Tests for the circuit breaker. The clock is a counter, so nothing waits."""

from __future__ import annotations

import threading
import time

import pytest

from breaker import BreakerConfig, BreakerOpen, CircuitBreaker, State


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def boom(*_args: object, **_kwargs: object) -> None:
    raise ConnectionError("dependency is down")


def ok(value: object = "ok") -> object:
    return value


def make(
    *, failure_types: tuple[type[BaseException], ...] = (Exception,), **kwargs: object
) -> tuple[CircuitBreaker, FakeClock]:
    clock = FakeClock()
    config = BreakerConfig(**kwargs)  # type: ignore[arg-type]
    return (
        CircuitBreaker("test", config=config, clock=clock, failure_types=failure_types),
        clock,
    )


# ------------------------------------------------------------------ closed ---


def test_closed_passes_the_result_through() -> None:
    cb, _ = make()
    assert cb.call(lambda: 42) == 42
    assert cb.state is State.CLOSED


def test_trips_exactly_at_the_threshold() -> None:
    cb, _ = make(failure_threshold=3)
    for _ in range(2):
        with pytest.raises(ConnectionError):
            cb.call(boom)
    assert cb.state is State.CLOSED, "must not trip one failure early"
    with pytest.raises(ConnectionError):
        cb.call(boom)
    assert cb.state is State.OPEN


def test_failures_older_than_the_window_are_forgotten() -> None:
    cb, clock = make(failure_threshold=3, window_seconds=60)
    for _ in range(2):
        with pytest.raises(ConnectionError):
            cb.call(boom)

    clock.advance(61)
    for _ in range(2):
        with pytest.raises(ConnectionError):
            cb.call(boom)

    assert cb.state is State.CLOSED, "four failures spread over 121s is not a burst"
    assert cb.stats()["failures_in_window"] == 2


def test_window_is_sliding_not_fixed() -> None:
    cb, clock = make(failure_threshold=4, window_seconds=30)
    for i in range(4):
        clock.advance(10)  # t = 10, 20, 30, 40
        with pytest.raises(ConnectionError):
            cb.call(boom)
    # t=40: the failure at t=10 (cutoff 10) is on the boundary and gets pruned,
    # so only three remain and the breaker is still closed.
    assert cb.state is State.CLOSED
    assert cb.stats()["failures_in_window"] == 3


# -------------------------------------------------------------------- open ---


def test_open_rejects_without_calling_the_dependency() -> None:
    cb, _ = make(failure_threshold=1)
    with pytest.raises(ConnectionError):
        cb.call(boom)

    calls = {"n": 0}

    def counted() -> None:
        calls["n"] += 1

    with pytest.raises(BreakerOpen):
        cb.call(counted)
    assert calls["n"] == 0, "a rejected call must not touch the dependency"


def test_rejection_reports_the_remaining_cooldown() -> None:
    cb, clock = make(failure_threshold=1, open_seconds=30)
    with pytest.raises(ConnectionError):
        cb.call(boom)

    clock.advance(10)
    with pytest.raises(BreakerOpen) as info:
        cb.call(ok)
    assert info.value.retry_after == pytest.approx(20.0)
    assert info.value.name == "test"

    clock.advance(20)
    assert cb.call(ok) == "ok", "the cooldown must expire on its own"


def test_open_to_half_open_is_lazy() -> None:
    cb, clock = make(failure_threshold=1, open_seconds=30)
    with pytest.raises(ConnectionError):
        cb.call(boom)

    clock.advance(29.9)
    assert cb.state is State.OPEN
    clock.advance(0.2)
    assert cb.state is State.HALF_OPEN


def test_rejections_are_not_recorded_as_failures() -> None:
    """If rejections counted, the breaker could never close again."""
    cb, clock = make(failure_threshold=1, open_seconds=10)
    with pytest.raises(ConnectionError):
        cb.call(boom)

    for _ in range(20):
        with pytest.raises(BreakerOpen):
            cb.call(ok)

    clock.advance(11)
    assert cb.call(ok) == "ok"
    assert cb.state is State.CLOSED
    assert cb.stats()["failures"] == 1


# --------------------------------------------------------------- half-open ---


def test_half_open_success_closes_the_circuit() -> None:
    cb, clock = make(failure_threshold=1, open_seconds=10)
    with pytest.raises(ConnectionError):
        cb.call(boom)
    clock.advance(10)

    assert cb.call(ok) == "ok"
    assert cb.state is State.CLOSED
    assert cb.stats()["failures_in_window"] == 0


def test_one_failed_trial_reopens_immediately() -> None:
    """Below the threshold, but a trial is not a normal call."""
    cb, clock = make(failure_threshold=5, open_seconds=10)
    for _ in range(5):
        with pytest.raises(ConnectionError):
            cb.call(boom)
    clock.advance(10)
    assert cb.state is State.HALF_OPEN

    with pytest.raises(ConnectionError):
        cb.call(boom)
    assert cb.state is State.OPEN, "one bad trial is enough evidence"

    clock.advance(9)
    assert cb.state is State.OPEN
    clock.advance(2)
    assert cb.state is State.HALF_OPEN


def test_half_open_caps_concurrent_trials() -> None:
    """The whole point of half-open: a trickle of traffic, not the full load."""
    cb, clock = make(failure_threshold=1, open_seconds=10, half_open_max_calls=2)
    with pytest.raises(ConnectionError):
        cb.call(boom)
    clock.advance(10)

    entered: list[int] = []
    lock = threading.Lock()
    release = threading.Event()
    results: list[str] = []

    def slow() -> None:
        with lock:
            entered.append(1)
        release.wait(2.0)

    def worker() -> None:
        try:
            cb.call(slow)
            results.append("ok")
        except BreakerOpen:
            results.append("rejected")

    pool = [threading.Thread(target=worker) for _ in range(4)]
    for t in pool:
        t.start()

    deadline = time.monotonic() + 2.0
    while len(entered) < 2 and time.monotonic() < deadline:
        time.sleep(0.005)
    time.sleep(0.05)  # let the two remaining callers be rejected

    assert len(entered) == 2, "only half_open_max_calls may enter"
    assert results.count("rejected") == 2

    release.set()
    for t in pool:
        t.join(timeout=2.0)
    assert len(results) == 4


def test_success_threshold_requires_several_good_trials() -> None:
    cb, clock = make(
        failure_threshold=1, open_seconds=10, success_threshold=3, half_open_max_calls=1
    )
    with pytest.raises(ConnectionError):
        cb.call(boom)
    clock.advance(10)

    assert cb.call(ok) == "ok"
    assert cb.state is State.HALF_OPEN, "one success is not proof"
    assert cb.call(ok) == "ok"
    assert cb.state is State.HALF_OPEN
    assert cb.call(ok) == "ok"
    assert cb.state is State.CLOSED


# ------------------------------------------------------------ failure types ---


def test_default_counts_every_exception_which_is_a_footgun() -> None:
    """Documented, not fixed: narrow the tuple in real code."""
    cb, _ = make(failure_threshold=1)

    def bad_input() -> None:
        raise ValueError("caller bug")

    with pytest.raises(ValueError):
        cb.call(bad_input)
    assert cb.state is State.OPEN, "the default is convenient, not correct"


def test_unlisted_exception_is_not_a_failure() -> None:
    cb, _ = make(failure_threshold=2, failure_types=(ConnectionError,))

    def bad_input() -> None:
        raise ValueError("caller bug, not an outage")

    for _ in range(10):
        with pytest.raises(ValueError):
            cb.call(bad_input)

    assert cb.state is State.CLOSED
    assert cb.stats()["failures"] == 0


def test_excluded_exception_releases_its_half_open_slot() -> None:
    cb, clock = make(
        failure_threshold=1,
        open_seconds=10,
        half_open_max_calls=1,
        failure_types=(ConnectionError,),
    )
    with pytest.raises(ConnectionError):
        cb.call(boom)
    clock.advance(10)

    def bad_input() -> None:
        raise ValueError("nope")

    with pytest.raises(ValueError):
        cb.call(bad_input)

    assert cb.state is State.HALF_OPEN
    assert cb.call(ok) == "ok", "the slot must not be stuck after a non-failure"
    assert cb.state is State.CLOSED


def test_breaker_open_is_never_counted_as_a_failure() -> None:
    """A nested breaker must not trip its parent."""
    inner, _ = make(failure_threshold=1)
    with pytest.raises(ConnectionError):
        inner.call(boom)

    outer = CircuitBreaker("outer", config=BreakerConfig(failure_threshold=1))
    with pytest.raises(BreakerOpen):
        outer.call(inner.call, ok)
    assert outer.state is State.CLOSED


# ------------------------------------------------------------ ergonomics/API ---


def test_listener_sees_every_transition() -> None:
    seen: list[tuple[str, str, str]] = []
    clock = FakeClock()
    cb = CircuitBreaker(
        "listened",
        config=BreakerConfig(failure_threshold=1, open_seconds=10),
        clock=clock,
        on_state_change=lambda old, new, why: seen.append((old.value, new.value, why)),
    )

    with pytest.raises(ConnectionError):
        cb.call(boom)
    clock.advance(10)
    cb.call(ok)

    assert [s[:2] for s in seen] == [("closed", "open"), ("open", "half_open"),
                                     ("half_open", "closed")]
    assert "failure" in seen[0][2]


def test_decorator_form_preserves_metadata() -> None:
    cb, _ = make()
    decorated = cb(lambda: None)  # noqa: E731
    assert decorated.__name__ == "<lambda>"

    @cb
    def fetch_rows() -> list[int]:
        """Docstring survives."""
        return [1, 2, 3]

    assert fetch_rows() == [1, 2, 3]
    assert fetch_rows.__doc__ == "Docstring survives."
    assert fetch_rows.breaker is cb  # type: ignore[attr-defined]


def test_guard_records_success_and_failure() -> None:
    cb, _ = make(failure_threshold=2)

    with cb.guard():
        pass
    assert cb.stats()["successes"] == 1

    with pytest.raises(ConnectionError):
        with cb.guard():
            raise ConnectionError("down")
    assert cb.stats()["failures"] == 1
    assert cb.state is State.CLOSED


def test_reset_clears_the_window_and_the_state() -> None:
    cb, _ = make(failure_threshold=1)
    with pytest.raises(ConnectionError):
        cb.call(boom)
    assert cb.state is State.OPEN

    cb.reset()
    assert cb.state is State.CLOSED
    assert cb.stats()["failures_in_window"] == 0


def test_stats_are_a_snapshot() -> None:
    cb, _ = make(failure_threshold=2)
    with pytest.raises(ConnectionError):
        cb.call(boom)

    snap = cb.stats()
    snap["state"] = "tampered"
    snap["failures"] = 999

    assert cb.state is State.CLOSED
    assert cb.stats()["failures"] == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"failure_threshold": 0},
        {"window_seconds": 0},
        {"open_seconds": -1},
        {"half_open_max_calls": 0},
        {"success_threshold": 0},
    ],
)
def test_config_is_validated_at_construction(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        BreakerConfig(**kwargs)  # type: ignore[arg-type]


# ------------------------------------------------------------- concurrency ---


def test_concurrent_callers_trip_once_and_never_lose_a_call() -> None:
    cb, _ = make(failure_threshold=5, window_seconds=600)
    threads = 8
    per_thread = 50
    executed = {"n": 0}
    lock = threading.Lock()

    def counted_boom() -> None:
        with lock:
            executed["n"] += 1
        raise ConnectionError("down")

    def worker() -> None:
        for _ in range(per_thread):
            try:
                cb.call(counted_boom)
            except (ConnectionError, BreakerOpen):
                pass

    pool = [threading.Thread(target=worker) for _ in range(threads)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()

    stats = cb.stats()
    assert stats["state"] == "open"
    assert stats["trips"] == 1, "racing threads must not re-trip an open breaker"
    # In-flight calls admitted before the first failure landed are allowed to
    # execute; everything after is rejected. No call may vanish.
    assert 5 <= executed["n"] <= 5 + threads - 1
    assert stats["rejected"] == threads * per_thread - stats["calls"]
    assert stats["calls"] == executed["n"]
