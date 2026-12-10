"""A 120-second outage, replayed on a virtual clock.

Run it: `python demo.py`

One caller, one request per second, against a dependency that is dead for the
first 40 seconds and healthy afterwards. The point of the run is the shape of
the traffic: the breaker stops hammering a dead dependency, then reopens the
gate slowly instead of all at once.
"""

from __future__ import annotations

from breaker import BreakerConfig, BreakerOpen, CircuitBreaker, State


class VirtualClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


DOWN_UNTIL = 40.0
TOTAL_SECONDS = 120


def dependency(t: float) -> str:
    if t < DOWN_UNTIL:
        raise ConnectionError("connection refused")
    return "200 OK"


def main() -> None:
    clock = VirtualClock()
    log: list[str] = []

    def on_change(old: State, new: State, why: str) -> None:
        log.append(f"  t={clock.now:5.0f}s   {old.value:9} -> {new.value:9}  ({why})")

    cb = CircuitBreaker(
        "payments-api",
        config=BreakerConfig(
            failure_threshold=5,
            window_seconds=60,
            open_seconds=15,
            half_open_max_calls=1,
            success_threshold=2,
        ),
        clock=clock,
        failure_types=(ConnectionError,),
        on_state_change=on_change,
    )

    attempted = rejected = 0
    for second in range(TOTAL_SECONDS):
        clock.now = float(second)
        try:
            cb.call(dependency, clock.now)
            attempted += 1
        except ConnectionError:
            attempted += 1
        except BreakerOpen:
            rejected += 1

    stats = cb.stats()
    print("timeline of state changes")
    print("-" * 64)
    print("\n".join(log))
    print("-" * 64)
    print(f"seconds simulated   {TOTAL_SECONDS}")
    print(f"requests admitted   {attempted}")
    print(f"requests rejected   {rejected}   ({rejected / TOTAL_SECONDS:.0%} of the load)")
    print(f"real failures seen  {stats['failures']}")
    print(f"times tripped       {stats['trips']}")
    print(f"final state         {stats['state']}")
    print()
    print(
        "The dependency was dead for 40s. The breaker spent most of that time\n"
        "rejecting instead of dialling a dead port, and needed two clean trials\n"
        "before it let the full load back in."
    )


if __name__ == "__main__":
    main()
