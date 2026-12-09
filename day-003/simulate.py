"""Thundering-herd simulation driven by the real retry decorator.

Scenario: ``clients`` callers hit the same dependency at t=0, the dependency is
down until ``recovery`` seconds, every failed call is retried with a backoff.
No shared state, no lock: each client only knows its own clock, so the only
thing that can separate the retries is the jitter.

Two things are measured separately, because they are not the same problem:

* the **initial** burst at t=0 — every caller is already awake, backoff cannot
  help, and pretending otherwise would be a rigged benchmark;
* the **retries** — this is what a backoff strategy actually controls. A retry
  "collision" is a pair of retries landing in the same time bucket. With zero
  jitter every client retries at exactly the same instants: that is the storm.
"""

from __future__ import annotations

import random
import statistics
from dataclasses import dataclass
from typing import Callable, List

from retry import RetryPolicy, retry

PolicyFactory = Callable[..., RetryPolicy]


@dataclass(frozen=True)
class Outcome:
    clients: int
    attempts: List[int]
    first_peak: int
    retry_peak: int
    retry_collisions: int
    total_attempts: int

    @property
    def amplification(self) -> float:
        """Total calls to the dependency divided by the number of callers."""
        return self.total_attempts / self.clients

    @property
    def worst_bucket_share(self) -> float:
        """Fraction of all callers retrying inside the busiest time window."""
        return self.retry_peak / self.clients


def simulate(
    policy_factory: PolicyFactory,
    *,
    clients: int = 500,
    recovery: float = 1.5,
    bucket: float = 0.01,
    seed: int = 0,
) -> Outcome:
    rng = random.Random(seed)
    retries: List[float] = []
    firsts: List[float] = []
    attempts: List[int] = []

    for _ in range(clients):
        clock = [0.0]
        mine: List[float] = []

        def sleep(delay: float, clock=clock) -> None:
            clock[0] += delay

        def call(clock=clock, mine=mine) -> float:
            mine.append(clock[0])
            if clock[0] < recovery:
                raise TimeoutError("dependency down")
            return clock[0]

        policy = policy_factory(sleep=sleep, rand=rng.random)
        retry(policy=policy)(call)()

        firsts.append(mine[0])
        retries.extend(mine[1:])
        attempts.append(len(mine))

    def counts_of(stamps: List[float]) -> dict[int, int]:
        counts: dict[int, int] = {}
        for t in stamps:
            counts[int(t / bucket)] = counts.get(int(t / bucket), 0) + 1
        return counts

    retry_counts = counts_of(retries)
    return Outcome(
        clients=clients,
        attempts=attempts,
        first_peak=max(counts_of(firsts).values()) if firsts else 0,
        retry_peak=max(retry_counts.values()) if retry_counts else 0,
        retry_collisions=sum(n * (n - 1) // 2 for n in retry_counts.values()),
        total_attempts=len(firsts) + len(retries),
    )


def make_factory(jitter: str, **extra: object) -> PolicyFactory:
    """Builds a factory for one jitter mode.

    Precedence, lowest to highest: the defaults below, ``extra`` (the caller's
    overrides), then the ``sleep``/``rand`` the simulation injects per client.
    """

    def factory(**runtime: object) -> RetryPolicy:
        cfg: dict = {
            "max_attempts": 30,
            "base_delay": 0.1,
            "factor": 2.0,
            "max_delay": 2.0,
            "jitter": jitter,
        }
        cfg.update(extra)
        cfg.update(runtime)
        return RetryPolicy(**cfg)

    return factory


MODES = ("none", "full", "equal", "decorrelated")


def main() -> None:
    seeds = range(10)
    print(f"{'jitter':<14}{'retry peak':>20}{'worst bucket':>15}{'collisions':>13}{'calls':>8}")
    print("-" * 70)
    for mode in MODES:
        peaks, shares, coll, amps = [], [], [], []
        for seed in seeds:
            out = simulate(make_factory(mode), seed=seed)
            peaks.append(out.retry_peak)
            shares.append(out.worst_bucket_share * 100)
            coll.append(out.retry_collisions)
            amps.append(out.amplification)
        print(
            f"{mode:<14}"
            f"{statistics.mean(peaks):>9.1f} +/- {statistics.stdev(peaks):<6.1f}"
            f"{statistics.mean(shares):>13.1f}%"
            f"{statistics.mean(coll):>13,.0f}"
            f"{statistics.mean(amps):>8.2f}"
        )
    print(
        "\n500 clients, dependency down 1.5 s, 10 ms buckets, seeds 0-9, "
        "attempt budget 30 (nobody exhausted it)."
    )
    print("'calls' is total calls to the dependency per caller.")


if __name__ == "__main__":
    main()
