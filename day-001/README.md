# Day 001 — Token bucket rate limiter

**What:** a thread-safe token bucket that never blocks the caller.

## The design decision

Most rate limiters you find online call `time.sleep()` internally. I did not,
and that is the whole point of this file.

| Choice | Why | What I gave up |
|--------|-----|----------------|
| Caller waits, not the limiter | Works from sync **and** async code — a blocking `sleep` inside an `asyncio` task stalls the whole loop | The caller has to write the retry loop |
| Injectable `clock` | Tests run in microseconds instead of real seconds; no `sleep` in CI | One extra parameter on every call site |
| `time.monotonic` by default | A system clock change must not hand out free tokens | Slightly less convenient for absolute-time reasoning |
| Raise on `n > capacity` | A request that can never succeed is a bug, not a "no" | Caller must handle `ValueError` |

## The subtle bug I guarded against

If the clock goes **backwards** (NTP correction, VM snapshot restore), naive code
computes a negative `elapsed` and then *subtracts* tokens. `_refill_locked` returns
early on `elapsed <= 0` instead. There is a test for it.

## Run it

```bash
cd day-001
python -m pytest -q
```

## Numbers

- 8 tests, no sleeps, total runtime ~5 ms.
- Concurrency test: 16 threads × 100 attempts against capacity 50 → exactly 50
  grants. A plain `if tokens > 0: tokens -= 1` fails this one.
