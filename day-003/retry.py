"""Retry with exponential backoff and jitter. Standard library only.

The clock and the RNG are injectable, so the tests never sleep and never depend
on a random seed they do not control.
"""

from __future__ import annotations

import functools
import random
import time
from dataclasses import dataclass
from typing import Callable, Tuple, Type

JITTER_MODES = ("none", "full", "equal", "decorrelated")


@dataclass(frozen=True)
class RetryPolicy:
    """How many times to try, how long to wait in between, and how to spread out.

    ``max_attempts`` counts the *first* call, so ``max_attempts=3`` means one
    initial call plus at most two retries.
    """

    max_attempts: int = 3
    base_delay: float = 0.1
    factor: float = 2.0
    max_delay: float = 30.0
    jitter: str = "full"
    retry_on: Tuple[Type[BaseException], ...] = (Exception,)
    give_up: Callable[[BaseException], bool] | None = None
    on_retry: Callable[[BaseException, int, float], None] | None = None
    sleep: Callable[[float], None] = time.sleep
    rand: Callable[[], float] = random.random

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay < 0:
            raise ValueError("base_delay must be >= 0")
        if self.max_delay < 0:
            raise ValueError("max_delay must be >= 0")
        if self.factor < 1:
            raise ValueError("factor must be >= 1")
        if self.jitter not in JITTER_MODES:
            raise ValueError(f"jitter must be one of {JITTER_MODES}, got {self.jitter!r}")
        if not isinstance(self.retry_on, tuple) or not self.retry_on:
            raise ValueError("retry_on must be a non-empty tuple of exception classes")

    def next_delay(self, attempt: int, prev: float) -> float:
        """Delay after failed attempt number ``attempt`` (1-based).

        ``prev`` is the delay actually slept before this attempt; only the
        decorrelated strategy uses it.
        """
        raw = self.base_delay * self.factor ** (attempt - 1)
        if raw > self.max_delay:
            raw = self.max_delay

        if self.jitter == "none":
            return raw
        if self.jitter == "full":
            return raw * self.rand()
        if self.jitter == "equal":
            return raw * (0.5 + 0.5 * self.rand())
        # decorrelated: min(cap, uniform(base, prev * 3))
        upper = max(prev * 3.0, self.base_delay)
        return min(self.max_delay, self.base_delay + self.rand() * (upper - self.base_delay))


def _call_with_retry(
    fn: Callable[..., object],
    args: tuple,
    kwargs: dict,
    policy: RetryPolicy,
) -> object:
    prev = policy.base_delay
    attempt = 1
    while True:
        try:
            return fn(*args, **kwargs)
        except policy.retry_on as exc:
            if policy.give_up is not None and policy.give_up(exc):
                raise
            if attempt >= policy.max_attempts:
                raise
            delay = policy.next_delay(attempt, prev)
            if policy.on_retry is not None:
                policy.on_retry(exc, attempt, delay)
            prev = delay
            # A zero delay is a legitimate outcome of full jitter; sleeping for
            # zero is a no-op that would still show up as a call in the logs.
            if delay > 0:
                policy.sleep(delay)
            attempt += 1


def retry(
    func: Callable[..., object] | None = None,
    /,
    *,
    policy: RetryPolicy | None = None,
    **overrides: object,
) -> Callable[..., object]:
    """Decorate ``func`` with retries.

    Usable bare (``@retry``), with a prebuilt policy (``@retry(policy=p)``), or
    with keyword overrides (``@retry(max_attempts=5, jitter="equal")``).
    """

    if policy is not None and overrides:
        raise TypeError("pass either policy= or keyword overrides, not both")

    def decorate(fn: Callable[..., object]) -> Callable[..., object]:
        pol = policy if policy is not None else RetryPolicy(**overrides)  # type: ignore[arg-type]

        @functools.wraps(fn)
        def wrapper(*args: object, **kwargs: object) -> object:
            return _call_with_retry(fn, args, kwargs, pol)

        wrapper.retry_policy = pol  # type: ignore[attr-defined]
        return wrapper

    if func is None:
        return decorate
    return decorate(func)
