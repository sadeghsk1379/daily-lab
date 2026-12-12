"""python day-005/demo.py — four scenarios against the real store, no sleeps.

1. A client retries the same charge three times. One charge.
2. A buggy client reuses the key with a different amount. Refused.
3. A worker stalls past its lease; a second worker takes over; the first one
   comes back late and is told its answer is no longer wanted.
4. The key expires, so the same request is allowed to run again.
"""

from __future__ import annotations

import threading

from idempotency import IdempotencyStore, KeyReused, LeaseLost, Response


class Clock:
    def __init__(self, t: float = 1_700_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def line(title: str) -> None:
    print(f"\n{title}")


def main() -> None:
    clock = Clock()
    store = IdempotencyStore(clock=clock, in_flight_ttl=5.0, ttl=3_600.0)
    charged: list[str] = []

    # -- 1 ------------------------------------------------------------------ #
    line("1. three retries of the same charge")

    def charge() -> Response:
        charge_id = f"ch_{len(charged) + 1}"
        charged.append(charge_id)
        return Response(201, {"charge_id": charge_id, "amount": 500})

    for attempt in range(1, 4):
        result = store.execute("key-abc", {"amount": 500}, charge)
        tag = "replayed" if result.replayed else "executed"
        print(
            f"   attempt {attempt}: {result.response.status} "
            f"{result.response.body['charge_id']:6s} {tag}"
        )
    print(f"   real charges taken: {len(charged)}")

    # -- 2 ------------------------------------------------------------------ #
    line("2. same key, different amount")
    try:
        store.execute("key-abc", {"amount": 5_000}, charge)
    except KeyReused as exc:
        print(f"   refused: {exc}")

    # -- 3 ------------------------------------------------------------------ #
    line("3. stalled worker, lease taken over")
    started_a, release_a = threading.Event(), threading.Event()
    box: dict = {}

    def worker_a() -> None:
        def work() -> Response:
            started_a.set()
            release_a.wait(5.0)
            return Response(201, {"charge_id": "ch_A"})

        try:
            store.execute("key-slow", {"amount": 500}, work)
        except LeaseLost as exc:
            box["error"] = exc

    thread = threading.Thread(target=worker_a, daemon=True)
    thread.start()
    started_a.wait(5.0)
    print("   worker A claimed key-slow and stalled")

    clock.advance(6.0)
    print("   6s later the lease expired")
    takeover = store.execute(
        "key-slow", {"amount": 500}, lambda: Response(201, {"charge_id": "ch_B"})
    )
    print(f"   worker B took over and stored {takeover.response.body['charge_id']}")

    release_a.set()
    thread.join(5.0)
    print(f"   worker A returned late: {type(box.get('error')).__name__}")
    stored = store.get("key-slow")
    print(f"   stored answer is still {stored.response.body['charge_id']}")

    # -- 4 ------------------------------------------------------------------ #
    line("4. the key expires")
    clock.advance(3_601.0)
    again = store.execute("key-abc", {"amount": 500}, charge)
    print(
        f"   replayed={again.replayed} charge_id={again.response.body['charge_id']} "
        "(a fresh charge, because the key was forgotten)"
    )

    # -- summary ------------------------------------------------------------ #
    line("stats")
    for name, value in store.stats().items():
        print(f"   {name:12s} {value}")


if __name__ == "__main__":
    main()
