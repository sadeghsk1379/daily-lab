# Day 004 — Circuit breaker

**What:** a thread-safe circuit breaker with three states, a sliding failure
window, capped concurrent trials in half-open, injectable clock, and a listener
for state changes. 27 test cases, 0.19 s, no dependencies, no sleeping.

## The problem

A retry policy (day 003) makes one caller polite. It does nothing for ten
thousand callers hitting a dependency that is already dead — the retries are
just a slower flood. A breaker is the other half: it stops calling, so the
dependency can breathe and the caller fails in microseconds instead of
30-second timeouts.

The interesting part is not "open after N failures". It is the two things that
are easy to get wrong:

1. **What counts as N failures.** A consecutive streak resets on one lucky
   success, which is exactly what a flapping dependency produces — the breaker
   never trips and you keep hammering it. A *time window* asks the honest
   question: how many calls died in the last 60 seconds?
2. **How you come back.** Reopening all at once is a thundering herd. Half-open
   lets a couple of probes through; if they pass, close; if one fails, back to
   open.

## The design decisions

| Choice | Why | What I gave up |
|--------|-----|----------------|
| Sliding **time window**, not a consecutive-failure counter | Survives a flapping dependency: one success cannot erase a burst | A genuinely rare failure every 50 s still trips it. That is arguably correct, but it is a different policy than the streak version |
| State is **computed from the clock**, not driven by a timer thread | No background thread to leak, no `Timer` to cancel, and the breaker is still correct if the process was asleep for an hour | `state` is a property that can mutate the object — a read has a side effect. Documented, and it is why `state` takes the lock |
| One failed half-open trial reopens immediately, ignoring `failure_threshold` | A trial is not a normal call. It is the one probe that already passed the gate, so its failure is the strongest signal available | A single unlucky probe on a healthy dependency costs another full `open_seconds` of downtime |
| `half_open_max_calls` caps concurrency, not rate | It bounds how much load reaches a dependency that is presumed broken; a rate cap would still let 1 000 probes through per minute | Not a true rate limiter. Pair it with day 001 if you need both |
| Rejections are **not** recorded as failures | Otherwise a breaker under load would feed itself and could never close | The window no longer tells you the true failure rate under rejection; `stats()["rejected"]` does |
| `failure_types` defaults to `(Exception,)` | `except` semantics, no surprise for a quick script | **This is a footgun.** A `ValueError` from a bad request trips the breaker. In real code pass `(ConnectionError, TimeoutError)`. `test_default_counts_every_exception_which_is_a_footgun` pins the behaviour so nobody "fixes" it by accident |
| Raises `BreakerOpen(RuntimeError)` | Fail fast and cheap; narrow enough to catch precisely | Not a subclass of the wrapped dependency's exception, so existing `except ConnectionError` blocks won't catch a rejection. Intentional — they are different events |
| Listener is a plain callable, called under the lock | Transitions are never missed or reordered | A slow listener blocks every caller. Log, do not do I/O there |

## A bug the tests caught

`BreakerOpen` is a `RuntimeError`, and `RuntimeError` is an `Exception`. So with
the default `failure_types=(Exception,)`, a **nested** breaker tripped its
parent: the outer breaker saw the inner one's rejection and counted it as a real
failure. Two breakers in series would both latch open on one outage and neither
would recover cleanly.

`test_breaker_open_is_never_counted_as_a_failure` failed. The fix is one clause
in `_record` — `and not isinstance(exc, BreakerOpen)` — plus a comment saying
why, because it looks redundant until you know.

This is the kind of thing that only shows up when you compose the pieces. The
test was written to check composition, not to check the bug.

## What the demo shows

`python demo.py` — one request per second for 120 s, dependency dead for the
first 40 s, virtual clock, so it runs in milliseconds.

```
  t=    4s   closed    -> open       (5 failures in 60s)
  t=   19s   open      -> half_open  (cool-down elapsed)
  t=   19s   half_open -> open       (trial failed)
  t=   34s   open      -> half_open  (cool-down elapsed)
  t=   34s   half_open -> open       (trial failed)
  t=   49s   open      -> half_open  (cool-down elapsed)
  t=   50s   half_open -> closed     (trials passed)

requests admitted   78
requests rejected   42   (35% of the load)
real failures seen  7
times tripped       3
```

Seven real failures over a 40-second outage instead of forty. The retries at
19 s and 34 s are the probes — each one is a single call, not a wave.

## Layout

| File | What |
|------|------|
| `breaker.py` | `CircuitBreaker`, `BreakerConfig`, `State`, `BreakerOpen` |
| `test_breaker.py` | 23 test functions / 27 cases: thresholds, window edges, both half-open paths, thread races |
| `demo.py` | the timeline above |

## How to run

```bash
python -m pytest day-004 -q
python day-004/demo.py
```

## What this does not do

- **No fallback.** No `fallback=` hook returning a cached value on rejection.
  Small addition, but it changes the call signature and I did not need it.
- **No async.** `asyncio` would need its own admit/record pair around `await`,
  and a different lock story. Out of scope for one sitting.
- **No metrics export.** `stats()` returns a dict; wiring it to Prometheus is
  the caller's job.
- **No persistence.** State is per process. Five workers means five independent
  breakers — usually fine, occasionally surprising.

Tomorrow (day 005) is an idempotency key store on SQLite, which is the other half
of "make retries safe".
