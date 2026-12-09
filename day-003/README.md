# Day 003 — Retry with exponential backoff and jitter

**What:** a `@retry` decorator with capped exponential backoff, four jitter
strategies, injectable clock and RNG. Plus a simulation that runs 500 callers
against one dead dependency and measures how badly the retries collide.

No dependency. The tests never sleep.

## The problem

Backoff alone does not fix a retry storm — it *synchronises* it. Every caller
fails at the same instant, waits the same amount, and comes back at the same
instant, just as a tighter crowd. Backoff spaces the waves; only jitter breaks
them up. That distinction is the whole point of the folder, so the simulation
measures it instead of asserting it in a comment.

## The design decision

| Choice | Why | What I gave up |
|--------|-----|----------------|
| Re-raise the original exception, no `RetryError` wrapper | Callers keep their existing `except ValueError`. A wrapper forces everyone to unwrap to find out what actually broke | The attempt count is not in the exception. Use `on_retry` to log it |
| Sleep and RNG injected through the policy | Tests are deterministic and finish in under a second; the simulation gets a virtual clock | Every caller must build a policy object, `@retry` alone can't be told "don't really sleep" |
| Policy is a frozen dataclass, validated in `__post_init__` | A typo like `jitter="ful"` fails at import time, not after the first 500 production failures | Rebuilding a policy per call is wasteful; share one |
| `retry_on` is a tuple of types, default `(Exception,)` | `except` semantics, subclasses included — no surprise | Retrying every exception by default is wrong for `TypeError`; the default is convenient, not correct. Pass an explicit tuple in real code |
| Only exceptions trigger a retry | Keeps one code path. No `retry_if(result)` predicate | Retrying on a `False`/`None` return needs a wrapper function |
| Zero delay skips the sleep call | Full jitter legitimately draws 0; a no-op `sleep(0)` still shows up in logs and mocks | The sleeper records nothing for that attempt, so counts are "waits", not "retries" |
| Four strategies: `none`, `full`, `equal`, `decorrelated` | `none` is the control group. `full` is the safe default. `equal` keeps a floor under the delay. `decorrelated` ignores the attempt number entirely | More modes than most people need; three of them exist to be measured |

## What the simulation actually shows

`python simulate.py` — 500 callers, dependency down for 1.5 s, 10 ms buckets,
seeds 0–9, attempt budget 30 (nobody ran out). Seeded, so these numbers repeat
exactly.

| jitter | busiest retry bucket | share of all callers | retry collisions | calls per caller |
|--------|---------------------:|---------------------:|-----------------:|-----------------:|
| none | 500.0 ± 0.0 | 100.0% | 499,000 | 5.00 |
| full | 81.2 ± 4.3 | 16.2% | 35,565 | 6.59 |
| equal | 110.6 ± 4.5 | 22.1% | 44,035 | 6.00 |
| decorrelated | 39.8 ± 3.4 | 8.0% | 15,076 | 5.55 |

Three things I did not expect to be this clear:

1. **The t=0 burst is untouchable.** All 500 callers hit the dependency in the
   same 10 ms window in *every* mode, because they were already awake before any
   backoff existed. Jitter fixes the retries, not the initial load. A real system
   needs admission control or a queue in front; no decorator can save you there.
   The test `test_initial_burst_is_identical_across_strategies` pins that down so
   nobody "fixes" the simulation by hiding it.
2. **Full jitter costs 32% more calls** (6.59 vs 5.00). Drawing a delay from
   `[0, raw]` means half the draws are shorter than the fixed delay, so callers
   reach the recovery point in more steps. That is the price of the spread, and
   it is a fair price at 8–16% of peak.
3. **Decorrelated wins on spread, loses on predictability.** It gave the flattest
   load here, but it is stateful per caller (depends on the previous delay, not
   the attempt number), so you cannot reason about it from the attempt count and
   you cannot reproduce a caller's schedule from logs alone. `full` is the
   default for that reason.

The `none` row is the control: 4 retry waves × 124,750 pairs = 499,000 collisions
exactly, which is what the closed form says it should be.

## What the tests caught

`make_factory` originally hardcoded `max_attempts=30` and then merged the
caller's overrides — so `make_factory("none", max_attempts=2)` raised
`TypeError: got multiple values for keyword argument`. The test that expected the
simulation to propagate a `TimeoutError` when the budget runs out found it. The
precedence is now explicit: defaults, then caller overrides, then the per-client
`sleep`/`rand`.

## Run it

```bash
cd day-003
python -m pytest -q      # 41 tests, ~0.7 s
python simulate.py       # table above
```

## If I were to keep going

- An async variant: `await asyncio.sleep` instead of `time.sleep`, and a jitter
  source that is not shared between tasks (a single `random.Random` across
  threads is reproducible only while the GIL holds; across processes it is
  useless anyway).
- A retry budget per caller, not per call — the classic failure is retrying at
  every layer of a 4-hop call chain and multiplying the load by 16.
- Respect `Retry-After` when the server sends one. Client-side jitter is a guess;
  the server already knows when it will be ready.
