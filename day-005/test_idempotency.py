"""Tests for the idempotency store. No sleeps, no network, no flakiness."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import FrozenInstanceError

import pytest

from idempotency import (
    IdempotencyError,
    IdempotencyStore,
    InvalidKey,
    KeyReused,
    LeaseLost,
    RequestInFlight,
    Response,
    ResponseTooLarge,
    Result,
    fingerprint,
)

REQ = {"amount": 500, "currency": "IRR"}


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


class Clock:
    """Wall clock the test controls. The store only ever calls it."""

    def __init__(self, t: float = 1_700_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def counting(calls: list[int], body: object = None, status: int = 200):
    """Work function that records each real execution."""

    def work() -> Response:
        calls.append(1)
        payload = {"n": len(calls)} if body is None else body
        return Response(status, payload)

    return work


def blocked(started: threading.Event, release: threading.Event, body: object = None):
    """Work function that parks until the test lets it finish."""

    def work() -> Response:
        started.set()
        if not release.wait(5.0):
            raise AssertionError("test deadlock: release was never set")
        return Response(201, {"who": "slow"} if body is None else body)

    return work


def run_in_thread(fn) -> tuple[threading.Thread, dict]:
    box: dict = {}

    def wrapper() -> None:
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 - we assert on it later
            box["error"] = exc

    thread = threading.Thread(target=wrapper, daemon=True)
    thread.start()
    return thread, box


# --------------------------------------------------------------------------- #
# the happy path
# --------------------------------------------------------------------------- #


def test_first_call_runs_the_work():
    store = IdempotencyStore()
    calls: list[int] = []

    result = store.execute("k1", REQ, counting(calls))

    assert calls == [1]
    assert result.replayed is False
    assert result.response.status == 200
    assert result.response.body == {"n": 1}


def test_replay_returns_the_stored_response_without_running_work():
    store = IdempotencyStore()
    calls: list[int] = []

    first = store.execute("k1", REQ, counting(calls))
    second = store.execute("k1", REQ, counting(calls))

    assert calls == [1], "the work must run exactly once"
    assert second.replayed is True
    assert second.response == first.response


def test_replay_preserves_status_content_type_and_nested_body():
    store = IdempotencyStore()
    body = {"id": 42, "lines": [{"sku": "A", "qty": 2}], "ok": True}

    store.execute("k1", REQ, lambda: Response(207, body, "application/vnd.api+json"))
    replayed = store.execute("k1", REQ, lambda: pytest.fail("must not run"))

    assert replayed.response.status == 207
    assert replayed.response.content_type == "application/vnd.api+json"
    assert replayed.response.body == body


def test_unicode_body_survives_the_round_trip():
    store = IdempotencyStore()
    body = {"note": "پرداخت انجام شد ✓", "city": "تهران"}

    store.execute("k1", REQ, lambda: Response(200, body))
    replayed = store.execute("k1", REQ, lambda: pytest.fail("must not run"))

    assert replayed.response.body == body


def test_three_retries_of_the_same_request_run_the_work_once():
    store = IdempotencyStore()
    calls: list[int] = []

    results = [store.execute("pay-1", REQ, counting(calls)) for _ in range(3)]

    assert calls == [1]
    assert [r.replayed for r in results] == [False, True, True]


def test_stats_tracks_replays_and_attempts():
    store = IdempotencyStore()
    store.execute("a", REQ, counting([]))
    store.execute("a", REQ, counting([]))
    store.execute("a", REQ, counting([]))
    store.execute("b", {"x": 1}, counting([]))

    stats = store.stats()
    assert stats["total"] == 2
    assert stats["completed"] == 2
    assert stats["replays"] == 2
    assert stats["attempts"] == 2


# --------------------------------------------------------------------------- #
# fingerprints and key reuse
# --------------------------------------------------------------------------- #


def test_fingerprint_ignores_dict_key_order():
    assert fingerprint({"a": 1, "b": 2}) == fingerprint({"b": 2, "a": 1})


def test_fingerprint_changes_with_the_payload():
    assert fingerprint({"a": 1}) != fingerprint({"a": 2})


def test_fingerprint_is_a_64_char_hex_digest():
    fp = fingerprint(REQ)
    assert len(fp) == 64
    assert int(fp, 16) >= 0


def test_bytes_and_json_do_not_collide():
    assert fingerprint(b'{"a":1}') != fingerprint({"a": 1})


def test_bytes_payload_is_accepted():
    store = IdempotencyStore()
    calls: list[int] = []

    store.execute("k1", b"\x00\x01raw", counting(calls))
    replayed = store.execute("k1", b"\x00\x01raw", counting(calls))

    assert calls == [1]
    assert replayed.replayed is True


def test_non_serialisable_payload_is_rejected_loudly():
    with pytest.raises(TypeError, match="JSON-serialisable or bytes"):
        fingerprint({1, 2, 3})


def test_same_key_different_payload_raises_key_reused():
    store = IdempotencyStore()
    store.execute("k1", REQ, counting([]))

    with pytest.raises(KeyReused):
        store.execute("k1", {"amount": 999, "currency": "IRR"}, counting([]))


def test_key_reused_does_not_run_the_work():
    store = IdempotencyStore()
    calls: list[int] = []
    store.execute("k1", REQ, counting(calls))

    with pytest.raises(KeyReused):
        store.execute("k1", {"amount": 999}, counting(calls))

    assert calls == [1]


def test_key_reused_is_an_idempotency_error():
    store = IdempotencyStore()
    store.execute("k1", REQ, counting([]))

    with pytest.raises(IdempotencyError):
        store.execute("k1", {"other": True}, counting([]))


# --------------------------------------------------------------------------- #
# key validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bad", ["", "   ", "\t\n"])
def test_empty_key_is_rejected(bad):
    store = IdempotencyStore()
    with pytest.raises(InvalidKey):
        store.execute(bad, REQ, counting([]))


def test_non_string_key_is_rejected():
    store = IdempotencyStore()
    with pytest.raises(InvalidKey):
        store.execute(1234, REQ, counting([]))  # type: ignore[arg-type]


def test_overlong_key_is_rejected():
    store = IdempotencyStore()
    with pytest.raises(InvalidKey, match="limit is 255"):
        store.execute("x" * 256, REQ, counting([]))


def test_key_of_exactly_the_limit_is_accepted():
    store = IdempotencyStore()
    result = store.execute("x" * 255, REQ, counting([]))
    assert result.replayed is False


def test_invalid_key_is_a_value_error():
    store = IdempotencyStore()
    with pytest.raises(ValueError):
        store.execute("", REQ, counting([]))


# --------------------------------------------------------------------------- #
# failure handling: the key must not be burned
# --------------------------------------------------------------------------- #


def test_work_exception_propagates_unchanged():
    store = IdempotencyStore()

    class Boom(RuntimeError):
        pass

    def work() -> Response:
        raise Boom("gateway died")

    with pytest.raises(Boom, match="gateway died"):
        store.execute("k1", REQ, work)


def test_work_exception_releases_the_key_for_a_retry():
    store = IdempotencyStore()
    calls: list[int] = []

    def flaky() -> Response:
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError("first attempt dies")
        return Response(200, {"ok": True})

    with pytest.raises(TimeoutError):
        store.execute("k1", REQ, flaky)

    result = store.execute("k1", REQ, flaky)

    assert calls == [1, 1], "the retry must be allowed to run"
    assert result.replayed is False
    assert result.response.body == {"ok": True}


def test_failed_attempt_leaves_no_row_behind():
    store = IdempotencyStore()

    def work() -> Response:
        raise ValueError("nope")

    with pytest.raises(ValueError):
        store.execute("k1", REQ, work)

    assert store.stats()["total"] == 0
    assert store.get("k1") is None


def test_non_response_return_value_is_rejected_and_released():
    store = IdempotencyStore()

    with pytest.raises(TypeError, match="must return a Response"):
        store.execute("k1", REQ, lambda: {"status": 200})  # type: ignore[arg-type]

    assert store.stats()["total"] == 0


def test_non_serialisable_body_is_rejected_and_released():
    store = IdempotencyStore()

    with pytest.raises(TypeError, match="not JSON-serialisable"):
        store.execute("k1", REQ, lambda: Response(200, {1, 2, 3}))

    assert store.get("k1") is None
    assert store.execute("k1", REQ, counting([])).replayed is False


def test_oversized_body_is_rejected():
    store = IdempotencyStore(max_body_bytes=32)

    with pytest.raises(ResponseTooLarge) as info:
        store.execute("k1", REQ, lambda: Response(200, {"blob": "x" * 200}))

    assert info.value.limit == 32
    assert info.value.size > 32


def test_oversized_body_is_not_stored_and_the_key_is_free():
    store = IdempotencyStore(max_body_bytes=32)

    with pytest.raises(ResponseTooLarge):
        store.execute("k1", REQ, lambda: Response(200, {"blob": "x" * 200}))

    assert store.stats()["total"] == 0
    assert store.execute("k1", REQ, counting([])).replayed is False


def test_body_exactly_at_the_limit_is_accepted():
    store = IdempotencyStore(max_body_bytes=10)
    # {"a":"xx"} is exactly 10 bytes with the compact separators we use.
    assert len(json.dumps({"a": "xx"}, separators=(",", ":"))) == 10
    result = store.execute("k1", REQ, lambda: Response(200, {"a": "xx"}))
    assert result.replayed is False


# --------------------------------------------------------------------------- #
# in-flight: one owner at a time
# --------------------------------------------------------------------------- #


def test_second_caller_is_rejected_while_the_first_is_still_working():
    store = IdempotencyStore(in_flight_ttl=60.0)
    started, release = threading.Event(), threading.Event()

    thread, box = run_in_thread(lambda: store.execute("k1", REQ, blocked(started, release)))
    assert started.wait(5.0), "the first worker never started"

    try:
        with pytest.raises(RequestInFlight):
            store.execute("k1", REQ, counting([]))
    finally:
        release.set()
        thread.join(5.0)

    assert "error" not in box
    assert box["result"].replayed is False


def test_in_flight_reports_how_long_to_wait():
    store = IdempotencyStore(in_flight_ttl=30.0)
    started, release = threading.Event(), threading.Event()

    thread, _ = run_in_thread(lambda: store.execute("k1", REQ, blocked(started, release)))
    assert started.wait(5.0)

    try:
        with pytest.raises(RequestInFlight) as info:
            store.execute("k1", REQ, counting([]))
        assert 0 < info.value.retry_after <= 30.0
    finally:
        release.set()
        thread.join(5.0)


def test_in_flight_is_an_idempotency_error():
    store = IdempotencyStore(in_flight_ttl=60.0)
    started, release = threading.Event(), threading.Event()

    thread, _ = run_in_thread(lambda: store.execute("k1", REQ, blocked(started, release)))
    assert started.wait(5.0)

    try:
        with pytest.raises(IdempotencyError):
            store.execute("k1", REQ, counting([]))
    finally:
        release.set()
        thread.join(5.0)


def test_expired_lease_lets_the_next_caller_take_over():
    clock = Clock()
    store = IdempotencyStore(clock=clock, in_flight_ttl=10.0)
    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    thread, _ = run_in_thread(lambda: store.execute("k1", REQ, blocked(started, release)))
    assert started.wait(5.0)

    clock.advance(11.0)
    takeover = store.execute("k1", REQ, counting(calls))

    release.set()
    thread.join(5.0)

    assert takeover.replayed is False
    assert takeover.response.body == {"n": 1}
    assert calls == [1]


def test_takeover_is_counted_in_stats():
    clock = Clock()
    store = IdempotencyStore(clock=clock, in_flight_ttl=10.0)
    started, release = threading.Event(), threading.Event()

    thread, _ = run_in_thread(lambda: store.execute("k1", REQ, blocked(started, release)))
    assert started.wait(5.0)
    clock.advance(11.0)
    store.execute("k1", REQ, counting([]))
    release.set()
    thread.join(5.0)

    assert store.stats()["takeovers"] == 1


def test_late_result_raises_lease_lost_and_does_not_overwrite():
    clock = Clock()
    store = IdempotencyStore(clock=clock, in_flight_ttl=10.0)
    started, release = threading.Event(), threading.Event()

    thread, box = run_in_thread(
        lambda: store.execute("k1", REQ, blocked(started, release, body={"who": "slow"}))
    )
    assert started.wait(5.0)

    clock.advance(11.0)
    store.execute("k1", REQ, lambda: Response(201, {"who": "fast"}))
    release.set()
    thread.join(5.0)

    assert isinstance(box["error"], LeaseLost)
    assert store.get("k1").response.body == {"who": "fast"}


def test_stalled_worker_cannot_finalise_a_key_that_was_stolen():
    """The narrow case the owner guard exists for.

    Both workers are still running, so the row is still ``in_progress`` — the
    state check alone would let the stalled worker write. Only the owner token
    stops it.
    """
    clock = Clock()
    store = IdempotencyStore(clock=clock, in_flight_ttl=10.0)
    started_a, release_a = threading.Event(), threading.Event()
    started_b, release_b = threading.Event(), threading.Event()

    thread_a, box_a = run_in_thread(
        lambda: store.execute("k1", REQ, blocked(started_a, release_a, {"who": "a"}))
    )
    assert started_a.wait(5.0)

    clock.advance(11.0)
    thread_b, box_b = run_in_thread(
        lambda: store.execute("k1", REQ, blocked(started_b, release_b, {"who": "b"}))
    )
    assert started_b.wait(5.0), "the takeover never started"

    release_a.set()
    thread_a.join(5.0)
    assert isinstance(box_a["error"], LeaseLost)

    assert store.stats()["in_progress"] == 1, "b still owns the row"

    release_b.set()
    thread_b.join(5.0)
    assert "error" not in box_b
    assert store.get("k1").response.body == {"who": "b"}


# --------------------------------------------------------------------------- #
# TTL: expiry means "forgotten"
# --------------------------------------------------------------------------- #


def test_live_key_is_replayed_before_its_ttl():
    clock = Clock()
    store = IdempotencyStore(clock=clock, ttl=100.0)
    calls: list[int] = []
    store.execute("k1", REQ, counting(calls))

    clock.advance(99.0)
    assert store.execute("k1", REQ, counting(calls)).replayed is True
    assert calls == [1]


def test_expired_key_runs_the_work_again():
    clock = Clock()
    store = IdempotencyStore(clock=clock, ttl=100.0)
    calls: list[int] = []
    store.execute("k1", REQ, counting(calls))

    clock.advance(101.0)
    result = store.execute("k1", REQ, counting(calls))

    assert result.replayed is False
    assert calls == [1, 1]
    assert result.response.body == {"n": 2}


def test_expired_key_accepts_a_different_payload():
    """Expiry is forgetfulness: the key behaves as if it had been purged."""
    clock = Clock()
    store = IdempotencyStore(clock=clock, ttl=100.0)
    store.execute("k1", REQ, counting([]))

    clock.advance(101.0)
    result = store.execute("k1", {"different": True}, counting([]))

    assert result.replayed is False


def test_replay_counter_survives_expiry():
    """replays is a lifetime counter: it is what you tune the TTL with."""
    clock = Clock()
    store = IdempotencyStore(clock=clock, ttl=100.0)
    calls: list[int] = []
    store.execute("k1", REQ, counting(calls))
    store.execute("k1", REQ, counting(calls))
    store.execute("k1", REQ, counting(calls))

    clock.advance(101.0)
    store.execute("k1", REQ, counting(calls))

    assert calls == [1, 1]
    assert store.stats()["replays"] == 2
    assert store.stats()["attempts"] == 2


def test_per_call_ttl_override():
    clock = Clock()
    store = IdempotencyStore(clock=clock, ttl=100.0)
    calls: list[int] = []
    store.execute("k1", REQ, counting(calls), ttl=5.0)

    clock.advance(6.0)
    assert store.execute("k1", REQ, counting(calls)).replayed is False
    assert calls == [1, 1]


def test_purge_removes_expired_rows():
    clock = Clock()
    store = IdempotencyStore(clock=clock, ttl=10.0)
    store.execute("a", REQ, counting([]))
    store.execute("b", REQ, counting([]))

    clock.advance(11.0)
    assert store.purge() == 2
    assert store.stats()["total"] == 0


def test_purge_keeps_live_rows():
    clock = Clock()
    store = IdempotencyStore(clock=clock, ttl=100.0)
    store.execute("a", REQ, counting([]))

    clock.advance(50.0)
    assert store.purge() == 0
    assert store.stats()["total"] == 1


def test_purge_never_touches_in_flight_rows():
    clock = Clock()
    store = IdempotencyStore(clock=clock, in_flight_ttl=10.0)
    started, release = threading.Event(), threading.Event()

    thread, _ = run_in_thread(lambda: store.execute("k1", REQ, blocked(started, release)))
    assert started.wait(5.0)

    clock.advance(1_000.0)
    assert store.purge() == 0
    assert store.stats()["in_progress"] == 1

    release.set()
    thread.join(5.0)


# --------------------------------------------------------------------------- #
# get(): look without executing
# --------------------------------------------------------------------------- #


def test_get_returns_the_completed_result():
    store = IdempotencyStore()
    store.execute("k1", REQ, counting([]))

    found = store.get("k1")
    assert found is not None
    assert found.replayed is True
    assert found.response.body == {"n": 1}


def test_get_returns_none_for_an_unknown_key():
    store = IdempotencyStore()
    assert store.get("nope") is None


# --------------------------------------------------------------------------- #
# threads and processes
# --------------------------------------------------------------------------- #


def test_eight_threads_racing_one_key_execute_the_work_once():
    store = IdempotencyStore(in_flight_ttl=300.0)
    calls: list[int] = []
    guard = threading.Lock()
    barrier = threading.Barrier(8)
    results: list = []
    refusals: list = []

    def work() -> Response:
        with guard:
            calls.append(1)
        return Response(200, {"ok": True})

    def hammer() -> None:
        barrier.wait(5.0)
        try:
            results.append(store.execute("k1", REQ, work))
        except RequestInFlight as exc:
            refusals.append(exc)

    threads = [threading.Thread(target=hammer, daemon=True) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10.0)

    assert calls == [1], "the work ran more than once"
    assert len(results) + len(refusals) == 8
    assert all(r.response.body == {"ok": True} for r in results)
    assert sum(1 for r in results if not r.replayed) == 1


def test_two_stores_on_one_file_share_the_memory(tmp_path):
    path = str(tmp_path / "idem.db")
    first = IdempotencyStore(path)
    second = IdempotencyStore(path)

    first.execute("k1", REQ, counting([]))
    replayed = second.execute("k1", REQ, lambda: pytest.fail("must not run"))

    assert replayed.replayed is True
    assert replayed.response.body == {"n": 1}
    first.close()
    second.close()


def test_two_stores_on_one_file_do_not_both_work_on_the_same_key(tmp_path):
    path = str(tmp_path / "idem.db")
    owner = IdempotencyStore(path, in_flight_ttl=60.0)
    other = IdempotencyStore(path, in_flight_ttl=60.0)
    started, release = threading.Event(), threading.Event()

    thread, _ = run_in_thread(lambda: owner.execute("k1", REQ, blocked(started, release)))
    assert started.wait(5.0)

    try:
        with pytest.raises(RequestInFlight):
            other.execute("k1", REQ, counting([]))
    finally:
        release.set()
        thread.join(5.0)

    owner.close()
    other.close()


def test_context_manager_closes_the_connection():
    with IdempotencyStore() as store:
        store.execute("k1", REQ, counting([]))

    with pytest.raises(sqlite3.ProgrammingError):
        store.stats()


# --------------------------------------------------------------------------- #
# value objects
# --------------------------------------------------------------------------- #


def test_response_to_dict():
    response = Response(404, {"error": "gone"}, "application/problem+json")
    assert response.to_dict() == {
        "status": 404,
        "body": {"error": "gone"},
        "content_type": "application/problem+json",
    }


def test_response_defaults_to_json():
    assert Response(200, {}).content_type == "application/json"


def test_result_is_frozen():
    result = Result(Response(200, {}), False)
    with pytest.raises(FrozenInstanceError):
        result.replayed = True  # type: ignore[misc]
