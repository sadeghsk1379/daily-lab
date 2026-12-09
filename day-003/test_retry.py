"""Tests for the retry decorator. No test sleeps for real."""

from __future__ import annotations

import random

import pytest

from retry import JITTER_MODES, RetryPolicy, retry


class Sleeper:
    """Records delays instead of waiting for them."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def flaky(fail_times: int, exc: type[BaseException] = ValueError, value: object = "ok"):
    """Returns a function that raises ``exc`` for its first ``fail_times`` calls."""
    calls = {"n": 0}

    def fn(*args: object, **kwargs: object) -> object:
        calls["n"] += 1
        if calls["n"] <= fail_times:
            raise exc(f"attempt {calls['n']}")
        return value

    fn.calls = calls  # type: ignore[attr-defined]
    return fn


def policy(sleeper: Sleeper, **kwargs: object) -> RetryPolicy:
    base = dict(max_attempts=3, base_delay=0.1, factor=2.0, jitter="none", sleep=sleeper)
    base.update(kwargs)
    return RetryPolicy(**base)  # type: ignore[arg-type]


# --- control flow -----------------------------------------------------------


def test_success_first_try_does_not_sleep() -> None:
    sleeper = Sleeper()
    fn = flaky(0)

    assert retry(policy=policy(sleeper))(fn)() == "ok"
    assert sleeper.delays == []
    assert fn.calls["n"] == 1


def test_retries_until_success_with_exact_backoff() -> None:
    sleeper = Sleeper()
    fn = flaky(2)

    assert retry(policy=policy(sleeper))(fn)() == "ok"
    assert fn.calls["n"] == 3
    assert sleeper.delays == [0.1, 0.2]


def test_exhausting_attempts_reraises_the_original_exception() -> None:
    sleeper = Sleeper()
    fn = flaky(99)

    with pytest.raises(ValueError) as caught:
        retry(policy=policy(sleeper))(fn)()

    assert str(caught.value) == "attempt 3"
    assert fn.calls["n"] == 3
    # Three attempts means two waits: the last failure must not sleep first.
    assert sleeper.delays == [0.1, 0.2]


def test_max_attempts_one_never_retries() -> None:
    sleeper = Sleeper()
    fn = flaky(99)

    with pytest.raises(ValueError):
        retry(policy=policy(sleeper, max_attempts=1))(fn)()

    assert fn.calls["n"] == 1
    assert sleeper.delays == []


def test_delay_is_capped() -> None:
    sleeper = Sleeper()
    fn = flaky(99)

    with pytest.raises(ValueError):
        retry(policy=policy(sleeper, max_attempts=6, base_delay=0.1, factor=10.0, max_delay=0.5))(fn)()

    assert sleeper.delays == [0.1, 0.5, 0.5, 0.5, 0.5]


def test_arguments_and_return_value_are_forwarded() -> None:
    sleeper = Sleeper()

    @retry(policy=policy(sleeper))
    def add(a: int, b: int = 0, *, scale: int = 1) -> int:
        return (a + b) * scale

    assert add(2, 3, scale=10) == 50


# --- exception selection ----------------------------------------------------


def test_only_listed_exception_types_are_retried() -> None:
    sleeper = Sleeper()
    fn = flaky(1, exc=KeyError)

    with pytest.raises(KeyError):
        retry(policy=policy(sleeper, retry_on=(ValueError,)))(fn)()

    assert fn.calls["n"] == 1
    assert sleeper.delays == []


def test_retry_on_matches_subclasses() -> None:
    sleeper = Sleeper()
    fn = flaky(1, exc=TimeoutError)  # TimeoutError is an OSError

    assert retry(policy=policy(sleeper, retry_on=(OSError,)))(fn)() == "ok"
    assert sleeper.delays == [0.1]


def test_give_up_predicate_stops_retrying_early() -> None:
    sleeper = Sleeper()
    fn = flaky(99)

    def fatal(exc: BaseException) -> bool:
        return "attempt 2" in str(exc)

    with pytest.raises(ValueError):
        retry(policy=policy(sleeper, max_attempts=10, give_up=fatal))(fn)()

    assert fn.calls["n"] == 2
    assert sleeper.delays == [0.1]


def test_on_retry_hook_sees_the_failure_and_the_delay() -> None:
    sleeper = Sleeper()
    seen: list[tuple[str, int, float]] = []

    retry(policy=policy(sleeper, on_retry=lambda e, a, d: seen.append((str(e), a, d))))(
        flaky(2)
    )()

    assert seen == [("attempt 1", 1, 0.1), ("attempt 2", 2, 0.2)]


# --- jitter maths -----------------------------------------------------------


@pytest.mark.parametrize("mode", JITTER_MODES)
def test_next_delay_never_exceeds_the_cap(mode: str) -> None:
    p = RetryPolicy(jitter=mode, base_delay=1.0, factor=3.0, max_delay=5.0, rand=random.Random(7).random)
    prev = 1.0
    for attempt in range(1, 12):
        delay = p.next_delay(attempt, prev)
        assert 0.0 <= delay <= 5.0
        prev = delay


def test_no_jitter_is_exactly_exponential() -> None:
    p = RetryPolicy(jitter="none", base_delay=0.1, factor=2.0, max_delay=100.0)
    assert [p.next_delay(a, 0.0) for a in (1, 2, 3, 4)] == [0.1, 0.2, 0.4, 0.8]


def test_full_jitter_spans_zero_to_raw_and_averages_half() -> None:
    p = RetryPolicy(jitter="full", base_delay=1.0, factor=1.0, rand=random.Random(0).random)
    samples = [p.next_delay(1, 1.0) for _ in range(5000)]
    assert min(samples) < 0.01
    assert max(samples) > 0.99
    assert 0.48 < sum(samples) / len(samples) < 0.52


def test_equal_jitter_stays_in_the_upper_half() -> None:
    p = RetryPolicy(jitter="equal", base_delay=1.0, factor=1.0, rand=random.Random(0).random)
    samples = [p.next_delay(1, 1.0) for _ in range(5000)]
    assert min(samples) >= 0.5
    assert max(samples) <= 1.0
    assert 0.72 < sum(samples) / len(samples) < 0.78


def test_decorrelated_jitter_widens_as_previous_delay_grows() -> None:
    p = RetryPolicy(jitter="decorrelated", base_delay=0.1, max_delay=10.0, rand=random.Random(1).random)
    narrow = [p.next_delay(1, 0.1) for _ in range(2000)]
    wide = [p.next_delay(1, 1.0) for _ in range(2000)]

    assert all(0.1 <= d <= 0.3 for d in narrow)
    assert all(0.1 <= d <= 3.0 for d in wide)
    assert sum(wide) / len(wide) > sum(narrow) / len(narrow)


def test_zero_delay_is_not_slept_on() -> None:
    sleeper = Sleeper()
    # full jitter with a rand that always returns 0 -> delay is exactly 0
    p = policy(sleeper, jitter="full", rand=lambda: 0.0, max_attempts=3)

    assert retry(policy=p)(flaky(2))() == "ok"
    assert sleeper.delays == []


# --- policy validation ------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_attempts": 0},
        {"base_delay": -1},
        {"max_delay": -1},
        {"factor": 0.5},
        {"jitter": "gaussian"},
        {"retry_on": ()},
        {"retry_on": ValueError},
    ],
)
def test_bad_policies_are_rejected_at_construction(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(**kwargs)


def test_policy_and_overrides_cannot_be_mixed() -> None:
    with pytest.raises(TypeError):
        retry(policy=RetryPolicy(), max_attempts=4)


# --- decorator forms --------------------------------------------------------


def test_bare_decorator_uses_defaults() -> None:
    @retry
    def always_ok() -> str:
        return "yes"

    assert always_ok() == "yes"
    assert always_ok.retry_policy == RetryPolicy()  # type: ignore[attr-defined]


def test_keyword_overrides_build_a_policy() -> None:
    @retry(max_attempts=7, jitter="equal")
    def noop() -> None:
        return None

    assert noop.retry_policy.max_attempts == 7  # type: ignore[attr-defined]
    assert noop.retry_policy.jitter == "equal"  # type: ignore[attr-defined]


def test_metadata_is_preserved() -> None:
    @retry(max_attempts=2)
    def documented(x: int) -> int:
        """Docstring survives."""
        return x

    assert documented.__name__ == "documented"
    assert documented.__doc__ == "Docstring survives."
