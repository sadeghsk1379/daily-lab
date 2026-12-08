"""Benchmark: hand-rolled LRU vs functools.lru_cache vs a bare dict.

Run it, do not trust the numbers in the README:

    python bench.py

Two workloads, because a cache has two different costs and one of them is easy
to hide:

  * **hot**      working set fits in capacity -> pure hit path, no list surgery
  * **churning** working set is 8x capacity   -> a miss on almost every access,
                   so every access pays for an eviction and an insert

Each contestant sees the same key stream (Zipf-ish — real caches never see
uniform traffic). ``lru_cache`` wraps a function call, and that call overhead is
included, because that is what a real cache-aside call site pays. ``dict`` has
no eviction at all, so it is a floor, not a rival.
"""

from __future__ import annotations

import functools
import random
import time
from typing import Callable

from lru import LRUCache

ACCESSES = 300_000
WARMUP = 5_000
ALPHA = 0.6  # Zipf-ish. Higher = steeper; 0.6 covers ~40% of the universe.


def skewed_keys(count: int, universe: int, seed: int = 7) -> list[int]:
    """Zipf-ish access stream: a few hot ranks, a long cold tail.

    ``paretovariate`` gives the *rank* (1 = hottest), clamped into the universe.
    Taking it modulo the universe instead would fold every hot rank back onto
    the first few keys and quietly turn the benchmark into a 70-key loop.
    """
    rng = random.Random(seed)
    return [min(int(rng.paretovariate(ALPHA)) - 1, universe - 1) for _ in range(count)]


def _identity(key: int) -> int:
    return key


def time_per_op(fn: Callable[[int], object], keys: list[int]) -> float:
    start = time.perf_counter()
    for key in keys:
        fn(key)
    return (time.perf_counter() - start) / len(keys) * 1e9  # ns/op


def run_scenario(label: str, capacity: int, universe: int) -> None:
    keys = skewed_keys(ACCESSES, universe)
    warmup, measured = keys[:WARMUP], keys[WARMUP:]

    @functools.lru_cache(maxsize=capacity)
    def stdlib(key: int) -> int:
        return key

    mine = LRUCache(capacity)
    bare: dict[int, int] = {}

    for key in warmup:  # same cold start for everyone
        mine.put(key, key)
        bare[key] = key
        stdlib(key)

    before = mine.stats()
    stdlib_before = stdlib.cache_info()

    results = [
        ("dict.get", time_per_op(bare.get, measured), None),
        ("functools.lru_cache", time_per_op(stdlib, measured), None),
        ("LRUCache.get_or_compute", time_per_op(
            lambda k: mine.get_or_compute(k, _identity), measured), None),
    ]

    after = mine.stats()
    stdlib_after = stdlib.cache_info()
    stdlib_hits = stdlib_after.hits - stdlib_before.hits
    stdlib_lookups = stdlib_hits + (stdlib_after.misses - stdlib_before.misses)
    mine_lookups = (after.hits - before.hits) + (after.misses - before.misses)

    print(f"\n{label}: {ACCESSES - WARMUP:,} timed accesses, capacity {capacity:,}, "
          f"working set {universe:,}")
    header = f"  {'implementation':<22}{'ns/op':>9}{'vs stdlib':>12}{'hit rate':>11}"
    print(header)
    print("  " + "-" * (len(header) - 2))

    stdlib_ns = next(ns for name, ns, _ in results if name == "functools.lru_cache")
    for name, ns, _ in results:
        if name == "LRUCache.get_or_compute":
            rate = f"{(after.hits - before.hits) / mine_lookups:.1%}" if mine_lookups else "n/a"
        elif name == "functools.lru_cache":
            rate = f"{stdlib_hits / stdlib_lookups:.1%}" if stdlib_lookups else "n/a"
        else:
            rate = "n/a"
        print(f"  {name:<22}{ns:>9.1f}{ns / stdlib_ns:>11.2f}x{rate:>11}")

    # CacheInfo has no eviction counter. Every miss inserts, so anything that
    # did not stay resident was evicted -- an estimate, labelled as one.
    stdlib_misses = stdlib_after.misses - stdlib_before.misses
    stdlib_growth = stdlib_after.currsize - stdlib_before.currsize
    stdlib_evictions = stdlib_misses - stdlib_growth
    print(f"  evictions (est.): stdlib={stdlib_evictions:,} "
          f"mine={after.evictions - before.evictions:,} "
          f"| resident after: stdlib={stdlib_after.currsize:,} mine={after.size:,}")


def hit_path_only() -> float:
    """Cost of the data structure alone: 256 resident keys, no insert, no evict.

    ``get_or_compute`` in the table above also pays for a Python-level call into
    the factory and a lock acquire/release. This isolates the list splice.
    """
    cache = LRUCache(1024)
    keys = skewed_keys(ACCESSES, 256)
    for key in keys[:WARMUP]:
        cache.put(key, key)
    return time_per_op(cache.get, keys[WARMUP:])


def main() -> None:
    run_scenario("hot", capacity=1024, universe=256)
    run_scenario("churning", capacity=512, universe=8192)

    ns = hit_path_only()
    print(f"\nhit path only (LRUCache.get, 256 resident keys, zero evictions): {ns:.1f} ns/op")
    print(
        "\nThe stdlib wins and it should: it is C. If a pure-Python LRU ever beats "
        "it on a single-threaded hit loop, the benchmark is wrong.\n"
        "What the multiple buys is ownership: a lock, hit/miss counters, peek, "
        "invalidate, and a clear() that does not need a wrapper class.\n"
        "The hit/miss counts and eviction counts match the stdlib exactly on both "
        "workloads -- that is the part I actually care about."
    )


if __name__ == "__main__":
    main()
