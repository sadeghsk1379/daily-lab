"""Tests for the hand-rolled LRU cache.

The two that matter most:
  * ``test_matches_reference_model`` — 2000 random ops against a dumb list-based
    LRU; if my linked list has an off-by-one in the splice, this catches it.
  * ``test_hit_miss_sequence_matches_functools`` — same access pattern as
    ``functools.lru_cache``, same hit/miss counts. Same semantics, my code.
"""

from __future__ import annotations

import functools
import random
import threading

import pytest

from lru import LRUCache


class ReferenceLRU:
    """O(n) LRU. Wrong tool for production, perfect oracle for a test."""

    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        self.entries: list[tuple[object, object]] = []  # oldest first

    def _find(self, key):
        for i, (k, _) in enumerate(self.entries):
            if k == key:
                return i
        return -1

    def get(self, key, default=None):
        i = self._find(key)
        if i < 0:
            return default
        k, v = self.entries.pop(i)
        self.entries.append((k, v))
        return v

    def put(self, key, value) -> None:
        i = self._find(key)
        if i >= 0:
            self.entries.pop(i)
        elif len(self.entries) >= self.capacity:
            self.entries.pop(0)
        self.entries.append((key, value))


# -- construction ---------------------------------------------------------


def test_capacity_must_be_a_positive_int():
    with pytest.raises(ValueError):
        LRUCache(0)
    with pytest.raises(ValueError):
        LRUCache(-3)
    with pytest.raises(TypeError):
        LRUCache(2.5)
    with pytest.raises(TypeError):
        LRUCache(True)


def test_starts_empty():
    c = LRUCache(3)
    assert len(c) == 0
    assert list(c) == []
    assert c.items() == []


# -- basic get / put ------------------------------------------------------


def test_put_then_get():
    c = LRUCache(3)
    c.put("a", 1)
    assert c.get("a") == 1
    assert c["a"] == 1


def test_missing_key():
    c = LRUCache(3)
    assert c.get("nope") is None
    assert c.get("nope", "fallback") == "fallback"
    with pytest.raises(KeyError):
        c["nope"]


def test_stored_none_is_distinguishable_with_getitem():
    c = LRUCache(2)
    c.put("a", None)
    assert c["a"] is None
    assert "a" in c
    assert c.get("a", "sentinel") is None


def test_non_hashable_key_raises():
    c = LRUCache(2)
    with pytest.raises(TypeError):
        c.put(["list"], 1)


# -- eviction order -------------------------------------------------------


def test_evicts_least_recently_used():
    c = LRUCache(2)
    c.put("a", 1)
    c.put("b", 2)
    c.get("a")  # a is now the most recent
    c.put("c", 3)  # b must go
    assert "b" not in c
    assert "a" in c and "c" in c
    assert len(c) == 2


def test_overwrite_promotes_and_does_not_evict():
    c = LRUCache(2)
    c.put("a", 1)
    c.put("b", 2)
    c.put("a", 99)  # overwrite, promotes a, evicts nobody
    assert len(c) == 2
    assert c.peek("a") == 99
    c.put("c", 3)  # now b is the LRU
    assert "b" not in c
    assert [k for k, _ in c.items()] == ["c", "a"]


def test_capacity_one():
    c = LRUCache(1)
    c.put("a", 1)
    c.put("b", 2)
    assert len(c) == 1
    assert "a" not in c
    assert c.get("b") == 2


def test_never_exceeds_capacity_under_churn():
    c = LRUCache(5)
    for i in range(500):
        c.put(i, i)
        assert len(c) <= 5
    assert len(c) == 5


# -- inspection does not reorder -----------------------------------------


def test_peek_does_not_promote():
    c = LRUCache(2)
    c.put("a", 1)
    c.put("b", 2)
    assert c.peek("a") == 1  # a is still the LRU
    c.put("c", 3)
    assert "a" not in c


def test_contains_does_not_promote():
    c = LRUCache(2)
    c.put("a", 1)
    c.put("b", 2)
    assert "a" in c
    c.put("c", 3)
    assert "a" not in c


def test_iteration_is_newest_first():
    c = LRUCache(3)
    for k in "abc":
        c.put(k, k)
    assert list(c) == ["c", "b", "a"]
    assert c.items() == [("c", "c"), ("b", "b"), ("a", "a")]


def test_iteration_is_a_snapshot():
    c = LRUCache(3)
    c.put("a", 1)
    it = iter(c)
    c.put("b", 2)
    assert list(it) == ["a"]  # the iterator did not change under us


# -- stats ----------------------------------------------------------------


def test_stats_count_hits_misses_evictions():
    c = LRUCache(2)
    c.put("a", 1)
    c.put("b", 2)
    c.get("a")  # hit
    c.get("zzz")  # miss
    c.put("c", 3)  # evicts b
    s = c.stats()
    assert (s.hits, s.misses, s.evictions) == (1, 1, 1)
    assert s.hit_rate == pytest.approx(0.5)
    assert (s.size, s.capacity) == (2, 2)


def test_peek_does_not_touch_stats():
    c = LRUCache(2)
    c.put("a", 1)
    c.peek("a")
    c.peek("missing")
    assert c.stats().lookups == 0


def test_clear_resets_everything():
    c = LRUCache(2)
    c.put("a", 1)
    c.get("a")
    c.clear()
    assert len(c) == 0
    assert list(c) == []
    assert c.stats().lookups == 0
    c.put("b", 2)  # still usable
    assert c["b"] == 2


def test_invalidate():
    c = LRUCache(3)
    c.put("a", 1)
    assert c.invalidate("a") is True
    assert c.invalidate("a") is False
    assert len(c) == 0


# -- get_or_compute -------------------------------------------------------


def test_get_or_compute_caches_the_result():
    calls = []

    def factory(key):
        calls.append(key)
        return key * 2

    c = LRUCache(4)
    assert c.get_or_compute(3, factory) == 6
    assert c.get_or_compute(3, factory) == 6
    assert calls == [3]


def test_get_or_compute_does_not_cache_exceptions():
    calls = []

    def factory(key):
        calls.append(key)
        raise RuntimeError("backend down")

    c = LRUCache(4)
    with pytest.raises(RuntimeError):
        c.get_or_compute("k", factory)
    with pytest.raises(RuntimeError):
        c.get_or_compute("k", factory)
    assert len(calls) == 2
    assert "k" not in c


def test_get_or_compute_respects_capacity():
    c = LRUCache(2)
    for i in range(10):
        c.get_or_compute(i, lambda k: k)
    assert len(c) == 2


# -- the real tests -------------------------------------------------------


def test_matches_reference_model():
    rng = random.Random(1234)
    cap = 4
    cache = LRUCache(cap)
    ref = ReferenceLRU(cap)

    for _ in range(2000):
        key = rng.randrange(cap * 3)
        if rng.random() < 0.5:
            assert cache.get(key, "MISS") == ref.get(key, "MISS")
        else:
            value = f"v{rng.randrange(100)}"
            cache.put(key, value)
            ref.put(key, value)

        expected = [k for k, _ in reversed(ref.entries)]
        assert [k for k, _ in cache.items()] == expected


def test_hit_miss_sequence_matches_functools():
    rng = random.Random(99)
    pattern = [rng.randrange(20) for _ in range(500)]

    @functools.lru_cache(maxsize=5)
    def stdlib(x):
        return x * 10

    mine = LRUCache(5)
    for key in pattern:
        stdlib(key)  # miss -> compute -> store
        mine.get_or_compute(key, lambda k: k * 10)  # same thing, my code

    info = stdlib.cache_info()
    s = mine.stats()
    assert (s.hits, s.misses) == (info.hits, info.misses)


# -- concurrency ----------------------------------------------------------


def test_concurrent_access_keeps_invariants():
    c = LRUCache(16)
    errors: list[BaseException] = []

    def worker(seed: int) -> None:
        rng = random.Random(seed)
        try:
            for _ in range(2000):
                k = rng.randrange(64)
                if rng.random() < 0.5:
                    c.get(k)
                else:
                    c.put(k, k * k)
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assert below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert len(c) == 16
    assert len(c.items()) == 16
    # The list and the dict must still agree on membership, or we corrupted it.
    assert {k for k, _ in c.items()} == set(c._map)
