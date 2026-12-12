# Day 005 — Idempotency keys on SQLite

**What:** a keyed memory of "already done". A retried request replays the stored
response instead of running the work again, even when the retry arrives from
another thread, another process, or another worker that outlived a crash.
52 test functions / 54 cases, ~1.1 s, no dependencies, no sleeping.

## The problem

Day 003 made the client patient. Day 004 stopped it from hammering a dead
dependency. Neither makes `POST /payments` safe to send twice — and at-least-once
delivery means it *will* be sent twice. The client is not being rude; the network
dropped the response.

So the server has to remember. The client picks a key, the server stores the
answer under it, and the second request reads the answer instead of doing the
work. That is a small amount of code and a large number of ways to get it wrong.

## The design decisions

| Choice | Why | What I gave up |
|--------|-----|----------------|
| **Reserve, then execute** — `INSERT` an `in_progress` row first, work second, `UPDATE` to `completed` third | The primary key is the only serialisation point. "Check, then insert" has a window between the two statements where two workers both decide they are the first | Every request costs a write before it does anything. Roughly one extra fsync per call |
| The finalising `UPDATE` is **guarded by an owner token** | A worker that stalled past its lease can come back and write a stale result over a fresher one. The token makes "this row is mine" verifiable at write time, not assumed | A UUID per attempt, and a new failure mode (`LeaseLost`) that callers must handle |
| **Wall clock**, not `time.monotonic` | The row is shared with other processes; they have to agree on what "now" means. Monotonic clocks are per-boot and per-machine | Clock skew between machines makes leases slightly wrong. Acceptable; they are seconds, not years |
| **Expiry means forgotten** — an expired key is reclaimed *before* the payload check | Keeps one rule: after the TTL the key behaves exactly as if `purge()` had run. Otherwise you get "replay works, but a new payload is refused", which is incoherent | A client that reuses a key after 25 h with a different body gets a fresh execution instead of an error. That is what a purge would have done anyway |
| Different payload on a live key → `KeyReused` | Serving it would return the answer to a question the client did not ask. Silent corruption, and the client would never know | A buggy client sees an error instead of "it worked". Correct, but it moves the failure to them |
| **A raised `work()` releases the key** | A crash or a 500 must not burn the key for the rest of the TTL | If `work()` had a partial side effect, the retry repeats it. See the dual-write note below — this is the honest hole in the whole design |
| `PRAGMA synchronous = FULL` | A lost `completed` row *is* a duplicated side effect on the next retry. That is the exact failure this module exists to prevent | ~10x the fsync cost of `NORMAL`. If you would rather have throughput, change it and write down why |
| `max_body_bytes = 64 KiB` | Storing a 10 MB response in a key table is how you get a 40 GB database nobody can back up | Responses over the limit raise `ResponseTooLarge` and the key is released. Store a pointer to the payload instead |
| Second caller gets `RequestInFlight`, not a wait | Waiting means polling or a condition variable shared across processes. Both are more machinery than one sitting justifies | The client has to retry. `retry_after` tells it how long |

## Two bugs the process caught

**1. The owner guard had no test.** I wrote
`test_late_result_raises_lease_lost_and_does_not_overwrite`, watched it pass, and
assumed the token was covered. Then I deleted `AND owner = ?` from the finalising
`UPDATE` and the whole suite still passed — because in that test the row was
already `completed`, so the `state = 'in_progress'` clause rejected the write on
its own. The guard was protecting a narrower window: the key has been stolen but
the thief has not finished yet, so the row is *still* `in_progress`. Added
`test_stalled_worker_cannot_finalise_a_key_that_was_stolen` for exactly that, and
the mutation is now caught.

Worth stating plainly: a green test suite proved nothing about that line until
something tried to break it. Five mutations, all caught now — no in-flight check,
no release on exception, no fingerprint check, no expiry reclaim, no owner guard.

**2. `replays` was being reset on reclaim.** The counter is how you decide whether
the TTL is right. Clearing it every time the TTL fires deletes the evidence at the
exact moment it becomes interesting. Now it accumulates for the life of the key
while the result fields are cleared.

## What the demo shows

`python day-005/demo.py` — four scenarios, virtual clock, milliseconds.

```
1. three retries of the same charge
   attempt 1: 201 ch_1   executed
   attempt 2: 201 ch_1   replayed
   attempt 3: 201 ch_1   replayed
   real charges taken: 1

2. same key, different amount
   refused: key 'key-abc' is already bound to a different request payload

3. stalled worker, lease taken over
   worker A claimed key-slow and stalled
   6s later the lease expired
   worker B took over and stored ch_B
   worker A returned late: LeaseLost
   stored answer is still ch_B
```

Scenario 3 is the one that matters. A finishes *after* B and is told its answer is
no longer wanted — the stored result stays B's.

## Layout

| File | What |
|------|------|
| `idempotency.py` | `IdempotencyStore`, `Response`, `Result`, `fingerprint`, six error types |
| `test_idempotency.py` | 52 functions: replay, key reuse, both lease paths, TTL edges, threads, two connections on one file, limits |
| `demo.py` | the timeline above |

## How to run

```bash
python -m pytest day-005 -q
python day-005/demo.py
```

## What this does not do

- **No dual-write protection.** `work()` does the side effect; `_complete()` then
  commits the record. If the process dies in between, the effect is real and the
  key is not marked done — after the lease expires, the retry repeats it. Fixing
  this properly means the side effect and the key commit in one transaction
  (same database), or the downstream service honouring the same key. This module
  narrows the window; it does not close it. Do not read it as a guarantee.
- **No encryption.** Response bodies sit in plaintext in the SQLite file. Never
  store a PAN or a token here; store a reference.
- **No waiting.** `RequestInFlight` is the answer to a concurrent duplicate. A
  `wait=` mode needs cross-process signalling that I did not want to fake.
- **No async.** `asyncio` would want its own admit/record pair around `await`.
- **No cross-key transactions.** Two keys, two rows, two commits.

Day 006 is request-id propagation through `contextvars` into a JSON log formatter
— the piece that makes any of this debuggable in production.
