# Day 002 — LRU cache from scratch

**What:** a bounded LRU cache built from a `dict` and a doubly linked list.
No `OrderedDict`, no `functools`, no dependency. `O(1)` lookup, `O(1)` recency
update, `O(1)` eviction. Thread-safe. Benchmarked against `functools.lru_cache`.

## The design decision

Two structures, one job each. The dict answers *"is this key here?"* in O(1). The
linked list answers *"which key is least recent?"* in O(1). Neither can do the
other's job, so both exist and the node object is shared between them — the dict
points at the node, not at the value. One node, two indexes, no copying.

| Choice | Why | What I gave up |
|--------|-----|----------------|
| Sentinel `head`/`tail` nodes | Removes every `if node.prev is None` branch from the splice code. That is where hand-written linked lists usually break | Two extra objects per cache |
| One non-reentrant lock | Public methods never call each other while holding it, so `RLock` is dead weight | A caller who subclasses and calls `get` inside `put` will deadlock |
| `factory` runs outside the lock | Holding a lock across arbitrary user code is how cache-aside deadlocks. Two threads racing a cold key can both compute it; last write wins | Duplicate computation on a cold key, no dedup |
| `peek` / `in` / `iter` do not promote | Reading a cache to inspect it is not the same as using it. A `for key in cache` that reorders the cache is a trap | Two more methods to remember |
| Bounded by entry count | Simple, predictable, no `sys.getsizeof` walking | A 10 MB value and a 10-byte value cost the same slot |
| Stats inside the same lock | Hit/miss counters cannot drift from the contents | Two extra attribute writes per access |

## What is actually hard here

Not the algorithm — it is four pointer assignments. The hard part is that the dict
and the list can disagree. Every mutation path (`put`, `get`, `invalidate`,
eviction) has to keep three invariants:

1. `len(_map) == number of nodes between head and tail`
2. every node's `key` is in `_map` and maps back to that node
3. `capacity` is never exceeded, not even for one instruction

`test_matches_reference_model` runs 2000 random operations against a deliberately
dumb list-based LRU and compares the full recency order after **every** operation.
A single missed splice fails it immediately.

## Numbers

`python bench.py`, 300k accesses, Zipf-ish key stream, Python 3.13 on a Windows
box that was doing other things. The absolute numbers move ±30% between runs;
the ratios are stable enough to quote.

| workload | dict.get | `functools.lru_cache` | `LRUCache.get_or_compute` |
|----------|---------:|----------------------:|--------------------------:|
| hot (256 keys, cap 1024) | ~60 ns | ~110–180 ns | ~900–1300 ns (≈8x) |
| churning (8192 keys, cap 512) | ~60 ns | ~120–145 ns | ~1200–1300 ns (≈9x) |

**The stdlib is faster and it should be — it is C.** A pure-Python LRU that beats
it on a single-threaded hit loop means the benchmark is broken.

What I actually checked is not the speed, it is the *behaviour*: on both workloads
the hit count, miss count, eviction count and final resident size match
`functools.lru_cache` exactly (8412 evictions on the churning run, both of them).
Same semantics, my code.

Where the ~900 ns goes: a lock acquire/release, three Python-level method calls,
and the counter writes. `get` alone on a warm cache is ~900 ns; the dict lookup
inside it is 60 ns. That is the price of doing this in Python, not a flaw in the
data structure.

## Run it

```bash
cd day-002
python -m pytest -q     # 24 tests, ~0.2 s
python bench.py         # numbers above
```

## If I were to keep going

- Move the counters out of the lock (they are metrics, not invariants) and lose
  exactness for speed.
- Segment the lock, or use a `dict` + per-key timestamp with lazy eviction, for
  read-heavy multi-core loads — a global lock makes this cache a bottleneck at
  maybe 2–3M ops/s regardless of the data structure.
