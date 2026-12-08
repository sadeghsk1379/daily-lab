"""LRU cache built from a dict and a doubly linked list.

No ``OrderedDict``, no ``functools``, no third-party anything. The point is to
own the mechanism: ``O(1)`` lookup from the dict, ``O(1)`` recency reordering
from the list, and a recency order the dict cannot give you.

Layout, newest on the left::

    head <-> [most recent] <-> ... <-> [least recent] <-> tail

Both ``head`` and ``tail`` are permanent sentinels. That is the one trick that
removes almost every ``is None`` branch from the list surgery.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Iterator, NamedTuple

_MISSING = object()


class _Node:
    """One cache entry. ``__slots__`` because with 100k entries it matters."""

    __slots__ = ("key", "value", "prev", "next")

    def __init__(self, key: Any = None, value: Any = None) -> None:
        self.key = key
        self.value = value
        self.prev: _Node | None = None
        self.next: _Node | None = None


class Stats(NamedTuple):
    hits: int
    misses: int
    evictions: int
    size: int
    capacity: int

    @property
    def lookups(self) -> int:
        return self.hits + self.misses

    @property
    def hit_rate(self) -> float:
        total = self.lookups
        return self.hits / total if total else 0.0


class LRUCache:
    """A bounded mapping that evicts the least recently used key.

    ``capacity`` is the hard ceiling on entries, never on bytes. Recency is
    updated by :meth:`get`, :meth:`getitem` and :meth:`put`; inspection methods
    (:meth:`peek`, :meth:`__contains__`, :meth:`__iter__`) deliberately do not
    touch the order — reading a cache to see what is inside should not be the
    same act as using it.
    """

    __slots__ = (
        "_capacity",
        "_map",
        "_head",
        "_tail",
        "_lock",
        "_hits",
        "_misses",
        "_evictions",
    )

    def __init__(self, capacity: int) -> None:
        if isinstance(capacity, bool) or not isinstance(capacity, int):
            raise TypeError(f"capacity must be an int, got {type(capacity).__name__}")
        if capacity < 1:
            raise ValueError(f"capacity must be >= 1, got {capacity}")

        self._capacity = capacity
        self._map: dict[Any, _Node] = {}

        self._head = _Node()
        self._tail = _Node()
        self._head.next = self._tail
        self._tail.prev = self._head

        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0
        self._evictions = 0

    # -- list surgery (caller must hold the lock) --------------------------

    def _detach(self, node: _Node) -> None:
        node.prev.next = node.next
        node.next.prev = node.prev
        node.prev = None
        node.next = None

    def _push_front(self, node: _Node) -> None:
        first = self._head.next
        node.prev = self._head
        node.next = first
        self._head.next = node
        first.prev = node

    def _touch(self, node: _Node) -> None:
        """Mark ``node`` as most recently used."""
        if self._head.next is node:
            return
        self._detach(node)
        self._push_front(node)

    def _evict_lru(self) -> None:
        victim = self._tail.prev
        if victim is self._head:  # empty
            return
        self._detach(victim)
        del self._map[victim.key]
        self._evictions += 1

    # -- public API --------------------------------------------------------

    @property
    def capacity(self) -> int:
        return self._capacity

    def __len__(self) -> int:
        with self._lock:
            return len(self._map)

    def __contains__(self, key: Any) -> bool:
        with self._lock:
            return key in self._map

    def __getitem__(self, key: Any) -> Any:
        with self._lock:
            node = self._map.get(key)
            if node is None:
                self._misses += 1
                raise KeyError(key)
            self._hits += 1
            self._touch(node)
            return node.value

    def __setitem__(self, key: Any, value: Any) -> None:
        self.put(key, value)

    def __iter__(self) -> Iterator[Any]:
        """Keys from most to least recently used. Snapshot, not a live view."""
        with self._lock:
            keys = []
            node = self._head.next
            while node is not self._tail:
                keys.append(node.key)
                node = node.next
        return iter(keys)

    def __repr__(self) -> str:
        return f"<LRUCache capacity={self._capacity} size={len(self)}>"

    def get(self, key: Any, default: Any = None) -> Any:
        """Return the value and mark it recent, or ``default`` on a miss."""
        with self._lock:
            node = self._map.get(key)
            if node is None:
                self._misses += 1
                return default
            self._hits += 1
            self._touch(node)
            return node.value

    def peek(self, key: Any, default: Any = None) -> Any:
        """Read without changing recency and without touching the stats."""
        with self._lock:
            node = self._map.get(key)
            return default if node is None else node.value

    def put(self, key: Any, value: Any) -> None:
        """Insert or overwrite. Overwriting also promotes the key."""
        with self._lock:
            node = self._map.get(key)
            if node is not None:
                node.value = value
                self._touch(node)
                return
            if len(self._map) >= self._capacity:
                self._evict_lru()
            node = _Node(key, value)
            self._map[key] = node
            self._push_front(node)

    def get_or_compute(self, key: Any, factory: Callable[[Any], Any]) -> Any:
        """Cache-aside: return the cached value or compute it once and store it.

        ``factory`` runs **outside** the lock. Two threads racing on a cold key
        can both compute it; the loser's result is overwritten by whoever writes
        last. That is the price of not holding a lock across arbitrary user code
        — which is how cache-aside implementations deadlock.
        """
        with self._lock:
            node = self._map.get(key)
            if node is not None:
                self._hits += 1
                self._touch(node)
                return node.value
            self._misses += 1

        value = factory(key)  # no lock held here, on purpose
        self.put(key, value)
        return value

    def invalidate(self, key: Any) -> bool:
        """Drop one key. Returns whether it was there."""
        with self._lock:
            node = self._map.pop(key, None)
            if node is None:
                return False
            self._detach(node)
            return True

    def clear(self) -> None:
        """Empty the cache and reset the counters. Capacity is untouched."""
        with self._lock:
            self._map.clear()
            self._head.next = self._tail
            self._tail.prev = self._head
            self._hits = 0
            self._misses = 0
            self._evictions = 0

    def items(self) -> list[tuple[Any, Any]]:
        """``(key, value)`` pairs, most recently used first."""
        with self._lock:
            out = []
            node = self._head.next
            while node is not self._tail:
                out.append((node.key, node.value))
                node = node.next
            return out

    def stats(self) -> Stats:
        with self._lock:
            return Stats(self._hits, self._misses, self._evictions, len(self._map), self._capacity)
