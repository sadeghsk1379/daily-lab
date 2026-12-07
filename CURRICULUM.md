# Curriculum — 60 days

Each task is scoped to **one sitting (30–90 min)** and produces something that runs.
Order matters: later days reuse earlier code.

Difficulty: `●○○` easy · `●●○` medium · `●●●` hard

---

## Track 1 — Python internals & primitives

| # | Task | Deliverable | Diff |
|:-:|------|-------------|:----:|
| 01 | Token bucket rate limiter, thread-safe, injectable clock | `rate_limit.py` + tests | ●●○ |
| 02 | LRU cache from scratch: doubly linked list + dict, no `OrderedDict` | `lru.py` + benchmark vs `functools.lru_cache` | ●●○ |
| 03 | Retry decorator with exponential backoff **and jitter**; prove jitter reduces collisions | `retry.py` + simulation | ●●○ |
| 04 | Circuit breaker: closed / open / half-open, with failure window | `breaker.py` | ●●● |
| 05 | Idempotency key store backed by SQLite; replay returns the original result | `idempotency.py` | ●●○ |
| 06 | Request-id propagation through `contextvars` into a JSON log formatter | `logging_ctx.py` | ●○○ |
| 07 | Stream a 1 GB CSV to JSONL without loading it into memory; measure RSS | `stream_convert.py` | ●●○ |
| 08 | Transaction context manager that reports rows touched and rolls back on exception | `txn.py` | ●●○ |
| 09 | Typed config loader: env + `.env`, validated at startup, fails loud | `config.py` | ●○○ |
| 10 | Re-implement `functools.partial` argument binding; benchmark against stdlib | `binder.py` | ●●○ |

## Track 2 — Django / DRF patterns

| # | Task | Deliverable | Diff |
|:-:|------|-------------|:----:|
| 11 | Soft-delete manager + queryset + admin integration | `softdelete/` | ●●○ |
| 12 | Cursor pagination for a ledger endpoint with stable ordering under concurrent inserts | `pagination.py` | ●●● |
| 13 | Object-level permission class with zero N+1 queries (assert query count) | `permissions.py` | ●●○ |
| 14 | Middleware: per-request timing + slow-query log with a threshold | `timing.py` | ●○○ |
| 15 | Make ledger rows immutable at the DB level — prove an UPDATE fails | migration + test | ●●● |
| 16 | Zero-downtime migration: add a NOT NULL column to a 1M-row table | migration + notes | ●●● |
| 17 | Reproduce a lost-update race with two threads, then fix it with `select_for_update` | `race/` | ●●● |
| 18 | Idempotent `create()` at model level: unique constraint + retry on conflict | `idempotent_model.py` | ●●○ |
| 19 | Take one endpoint from ~120 queries to 3; keep the query-count test in CI | `optimize/` | ●●● |
| 20 | Locale-aware serialization: Persian digits, Jalali dates, thousand separators | `serializers.py` | ●●○ |

## Track 3 — Concurrency & reliability

| # | Task | Deliverable | Diff |
|:-:|------|-------------|:----:|
| 21 | `asyncio` bounded worker pool with backpressure | `pool.py` | ●●○ |
| 22 | Producer/consumer queue with graceful shutdown and no lost items | `queue.py` | ●●○ |
| 23 | Benchmark a counter with and without a lock; write down what the GIL actually guarantees | `gil_bench/` | ●●○ |
| 24 | Cross-process file lock that works on Windows **and** Linux | `filelock.py` | ●●● |
| 25 | Reproduce a deadlock with two locks in opposite order, then fix it by ordering | `deadlock/` | ●●○ |
| 26 | Graceful shutdown: drain in-flight work on SIGTERM within a deadline | `shutdown.py` | ●●● |
| 27 | Health endpoint that checks dependencies with per-check timeouts | `health.py` | ●●○ |
| 28 | Bulkhead: isolate a slow dependency so it cannot starve the rest | `bulkhead.py` | ●●● |
| 29 | Simulate a retry storm; add jitter; show the before/after load curve | `retry_storm/` | ●●○ |
| 30 | Sync vs async I/O: 1000 requests, both, measured and plotted | `io_bench/` | ●●○ |

## Track 4 — Algorithms & data structures

| # | Task | Deliverable | Diff |
|:-:|------|-------------|:----:|
| 31 | Consistent hashing ring with virtual nodes; measure key movement on resize | `ring.py` | ●●● |
| 32 | Bloom filter; measure false-positive rate vs theory | `bloom.py` | ●●○ |
| 33 | Trie with prefix autocomplete; profile memory per node | `trie.py` | ●●○ |
| 34 | Top-K with a bounded heap vs full sort — benchmark both | `topk.py` | ●○○ |
| 35 | Union-Find with path compression + union by rank; prove it's near-constant | `unionfind.py` | ●●○ |
| 36 | Sliding-window rate limiter; compare with token bucket under burst | `sliding.py` | ●●○ |
| 37 | Interval merge + conflict detection for a booking system | `intervals.py` | ●●○ |
| 38 | Debounce and throttle for an event stream (leading vs trailing) | `debounce.py` | ●○○ |
| 39 | Binary search on the answer: minimize the maximum load (job scheduling) | `schedule.py` | ●●● |
| 40 | LCS diff producing a minimal patch, applied to two real files | `diff.py` | ●●● |

## Track 5 — Data & SQL

| # | Task | Deliverable | Diff |
|:-:|------|-------------|:----:|
| 41 | Running balance with a window function — no loops, no Python | `balance.sql` + seed data | ●●○ |
| 42 | Recursive CTE for an org tree / bill of materials | `tree.sql` | ●●○ |
| 43 | `EXPLAIN ANALYZE`: build the index that takes 800 ms to 8 ms | `index_lab/` | ●●○ |
| 44 | Partial unique index that ignores soft-deleted rows | migration | ●●○ |
| 45 | Time-series rollup with a materialized view + refresh strategy | `rollup.sql` | ●●● |
| 46 | Safe bulk upsert (`ON CONFLICT`) that is idempotent on replay | `upsert.py` | ●●○ |
| 47 | Reconciliation script: find and report mismatched rows between two sources | `reconcile.py` | ●●○ |
| 48 | SQLite → Postgres migration with row-count and checksum verification | `migrate.py` | ●●● |

## Track 6 — Money, testing, ops

| # | Task | Deliverable | Diff |
|:-:|------|-------------|:----:|
| 49 | Integer-money library: IRR formatting, no floats, property-tested | `money.py` | ●●○ |
| 50 | Double-entry ledger with invariants enforced by tests (sum to zero, no overdraft) | `ledger.py` | ●●● |
| 51 | Property-based testing with Hypothesis on the ledger | `test_props.py` | ●●○ |
| 52 | Mutation testing: measure test *quality*, not coverage | `mutation/` | ●●● |
| 53 | Golden-file tests for a report generator | `golden/` | ●○○ |
| 54 | Multi-stage Dockerfile: take an image from 1.2 GB to under 150 MB | `Dockerfile` | ●●○ |
| 55 | GitHub Actions CI with matrix + cache, finishing in under 2 minutes | `.github/workflows/ci.yml` | ●●○ |
| 56 | pre-commit: ruff, mypy, and a secret scanner | `.pre-commit-config.yaml` | ●○○ |
| 57 | Load test with Locust: find the knee of the curve and write it down | `loadtest/` | ●●○ |
| 58 | Backup and restore drill: a script that proves the backup is restorable | `backup.py` | ●●○ |
| 59 | Feature flags without a SaaS: DB-backed, cached, with a kill switch | `flags.py` | ●●○ |
| 60 | Write a real postmortem for one bug from this repo, with a timeline | `postmortem.md` | ●○○ |

---

## After day 60

The curriculum ends; the habit does not. From day 61 the rule is: **one commit a
day, into whichever project is currently alive.** Small refactors, a bug fix, a
test that was missing, a paragraph of docs that was wrong. All of it counts. None
of it is filler.
