"""Tests for the thundering-herd simulation.

These assert the claim the folder is built on: jitter spreads retries out. If a
future change to ``retry.py`` quietly stops applying the jitter, these fail.
"""

from __future__ import annotations

import statistics

import pytest

from simulate import MODES, make_factory, simulate

SEEDS = range(5)


def mean_peak(mode: str) -> float:
    return statistics.mean(simulate(make_factory(mode), seed=s).retry_peak for s in SEEDS)


def test_simulation_is_deterministic_for_a_seed() -> None:
    a = simulate(make_factory("full"), seed=11)
    b = simulate(make_factory("full"), seed=11)

    assert a.retry_peak == b.retry_peak
    assert a.retry_collisions == b.retry_collisions
    assert a.attempts == b.attempts


def test_different_seeds_actually_move_the_numbers() -> None:
    peaks = {simulate(make_factory("full"), seed=s).retry_peak for s in range(8)}
    assert len(peaks) > 1


def test_without_jitter_every_client_retries_at_the_same_instant() -> None:
    out = simulate(make_factory("none"), seed=0)

    # 0.1 / 0.3 / 0.7 / 1.5 s: four retry waves of the full client set.
    assert out.retry_peak == out.clients
    assert out.retry_collisions == 4 * (out.clients * (out.clients - 1) // 2)
    assert out.amplification == 5.0  # 1 initial call + 4 retries, all identical


def test_jitter_cuts_the_peak_retry_wave_by_at_least_half() -> None:
    baseline = mean_peak("none")
    for mode in ("full", "equal", "decorrelated"):
        assert mean_peak(mode) < baseline / 2, mode


def test_jitter_cuts_collisions_by_an_order_of_magnitude() -> None:
    baseline = statistics.mean(
        simulate(make_factory("none"), seed=s).retry_collisions for s in SEEDS
    )
    jittered = statistics.mean(
        simulate(make_factory("full"), seed=s).retry_collisions for s in SEEDS
    )
    assert jittered < baseline / 5


def test_decorrelated_spreads_better_than_full_jitter() -> None:
    assert mean_peak("decorrelated") < mean_peak("full")


def test_full_jitter_costs_extra_calls_but_not_too_many() -> None:
    none_calls = simulate(make_factory("none"), seed=0).amplification
    full_calls = simulate(make_factory("full"), seed=0).amplification

    # Full jitter can draw a near-zero delay, so it retries more often before
    # the dependency recovers. That is the price of the spread, and it is real.
    assert full_calls > none_calls
    assert full_calls < 2 * none_calls


def test_every_client_recovers_within_the_attempt_budget() -> None:
    for mode in MODES:
        out = simulate(make_factory(mode), seed=3)
        assert max(out.attempts) < 30


def test_initial_burst_is_identical_across_strategies() -> None:
    # Backoff cannot fix the t=0 burst; the harness must not pretend it does.
    assert {simulate(make_factory(m), seed=0).first_peak for m in MODES} == {500}


def test_failures_are_not_swallowed_when_the_budget_runs_out() -> None:
    with pytest.raises(TimeoutError):
        simulate(make_factory("none", max_attempts=2), recovery=10.0, seed=0)


def test_wider_buckets_merge_waves_and_raise_the_peak() -> None:
    narrow = simulate(make_factory("full"), seed=0, bucket=0.005).retry_peak
    wide = simulate(make_factory("full"), seed=0, bucket=0.200).retry_peak
    assert wide > narrow
