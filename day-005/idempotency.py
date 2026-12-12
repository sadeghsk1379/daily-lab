"""Idempotency keys on SQLite: a retried request replays the original answer.

No dependencies. The clock is injectable, so tests never sleep.

A retry policy (day 003) and a breaker (day 004) make the *client* well behaved.
Neither one makes a ``POST /payments`` safe to send twice. That is a different
problem: the server has to remember what it already did, keyed by something the
client chooses, and answer the second request from that memory instead of doing
the work again.

The shape here is *reserve, then execute*:

1. ``INSERT`` a row in state ``in_progress``. The primary key makes this the one
   and only serialisation point — the database decides who owns the key, not
   the application.
2. Do the work with no lock held.
3. ``UPDATE`` the row to ``completed`` **guarded by the owner token**. If the
   token changed, someone else took the key over while we were working and our
   result must not overwrite theirs.

Step 3's guard is the part that is easy to skip and expensive to skip. Without
it, a worker that stalled past its lease comes back and writes a stale result
over a fresher one.

The clock is wall-clock (``time.time``), not monotonic, on purpose: the row is
shared with other processes and they have to agree on what "now" means.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

__all__ = [
    "IdempotencyStore",
    "Response",
    "Result",
    "IdempotencyError",
    "KeyReused",
    "RequestInFlight",
    "LeaseLost",
    "ResponseTooLarge",
    "InvalidKey",
    "fingerprint",
]

_IN_PROGRESS = "in_progress"
_COMPLETED = "completed"
_MAX_KEY_LEN = 255
_MAX_SETTLE_ROUNDS = 3

_SCHEMA = """
CREATE TABLE IF NOT EXISTS idempotency (
    key          TEXT    PRIMARY KEY,
    fingerprint  TEXT    NOT NULL,
    state        TEXT    NOT NULL,
    owner        TEXT,
    lease_until  REAL,
    attempts     INTEGER NOT NULL DEFAULT 1,
    takeovers    INTEGER NOT NULL DEFAULT 0,
    status       INTEGER,
    body         TEXT,
    content_type TEXT,
    created_at   REAL    NOT NULL,
    completed_at REAL,
    expires_at   REAL,
    replays      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idempotency_expires_at ON idempotency (expires_at);
"""


# --------------------------------------------------------------------------- #
# errors
# --------------------------------------------------------------------------- #


class IdempotencyError(Exception):
    """Base class for every refusal this module makes."""


class KeyReused(IdempotencyError):
    """The key was already used for a *different* request.

    Never retry this. A client that reuses a key with a new payload has a bug,
    and serving it would be a silent data corruption: the client would get back
    the answer to a question it did not ask.
    """

    def __init__(self, key: str) -> None:
        super().__init__(
            f"key {key!r} is already bound to a different request payload"
        )
        self.key = key


class RequestInFlight(IdempotencyError):
    """Another worker holds the key and its lease has not expired yet."""

    def __init__(self, key: str, retry_after: float) -> None:
        super().__init__(
            f"key {key!r} is being processed by another worker; "
            f"retry in {retry_after:.1f}s"
        )
        self.key = key
        self.retry_after = retry_after


class LeaseLost(IdempotencyError):
    """Our result arrived too late: the key was taken over while we worked.

    The work *did* happen. It just cannot be recorded, because a newer attempt
    already owns the key. Callers should treat this as "not my answer to give"
    rather than "failed" — the side effect is real and already visible.
    """

    def __init__(self, key: str) -> None:
        super().__init__(
            f"lease on key {key!r} was taken over before the result was stored"
        )
        self.key = key


class ResponseTooLarge(IdempotencyError):
    """The response is too big to keep. Store a pointer instead."""

    def __init__(self, size: int, limit: int) -> None:
        super().__init__(
            f"response body is {size} bytes, limit is {limit}; "
            "store a reference to the payload, not the payload"
        )
        self.size = size
        self.limit = limit


class InvalidKey(ValueError):
    """The idempotency key is empty, not a string, or absurdly long."""


# --------------------------------------------------------------------------- #
# values
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Response:
    """What gets stored and replayed. Deliberately small.

    ``body`` must be JSON-serialisable; that is checked when it is stored, not
    when the caller builds it, because the store is the thing that has to live
    with the consequence.
    """

    status: int
    body: Any
    content_type: str = "application/json"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "body": self.body,
            "content_type": self.content_type,
        }


@dataclass(frozen=True)
class Result:
    """A response plus where it came from.

    ``replayed`` is not decoration. A caller that logs "payment captured" on a
    replay is lying in its own audit trail.
    """

    response: Response
    replayed: bool


def fingerprint(request: Any) -> str:
    """A stable hash of the request payload.

    Two payloads that differ only in dict insertion order hash the same, which
    is the point: the same logical request must be replayable regardless of how
    the client serialised it.

    ``bytes`` are hashed raw, and the two branches are domain-separated so that
    ``b'{"a":1}'`` and ``{"a": 1}`` never collide.
    """
    if isinstance(request, (bytes, bytearray, memoryview)):
        return hashlib.sha256(b"raw\0" + bytes(request)).hexdigest()

    try:
        payload = json.dumps(
            request,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
    except (TypeError, ValueError) as exc:
        raise TypeError(
            "request must be JSON-serialisable or bytes; "
            f"got {type(request).__name__}: {exc}"
        ) from exc
    return hashlib.sha256(b"json\0" + payload.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# store
# --------------------------------------------------------------------------- #


class IdempotencyStore:
    """A keyed memory of "already done", backed by one SQLite file.

    Safe to share between threads (one lock) and between processes (SQLite's
    own locking plus ``INSERT`` on a primary key).
    """

    def __init__(
        self,
        path: str = ":memory:",
        *,
        ttl: float = 86_400.0,
        in_flight_ttl: float = 60.0,
        max_body_bytes: int = 65_536,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if in_flight_ttl <= 0:
            raise ValueError("in_flight_ttl must be positive")
        if max_body_bytes <= 0:
            raise ValueError("max_body_bytes must be positive")

        self._path = path
        self._ttl = float(ttl)
        self._in_flight_ttl = float(in_flight_ttl)
        self._max_body_bytes = int(max_body_bytes)
        self._clock = clock
        self._lock = threading.Lock()

        self._conn = sqlite3.connect(
            path,
            check_same_thread=False,
            isolation_level=None,  # autocommit; we do not want implicit transactions
            timeout=5.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 5000")
        if path != ":memory:":
            # Readers do not block the writer. Costs a -wal file next to the db.
            self._conn.execute("PRAGMA journal_mode = WAL")
        # FULL, not NORMAL. A lost "completed" row is a duplicated side effect on
        # the next retry, which is the exact failure this module exists to stop.
        self._conn.execute("PRAGMA synchronous = FULL")
        self._conn.executescript(_SCHEMA)

    # -- lifecycle ---------------------------------------------------------- #

    def __enter__(self) -> IdempotencyStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- public API --------------------------------------------------------- #

    def execute(
        self,
        key: str,
        request: Any,
        work: Callable[[], Response],
        *,
        ttl: float | None = None,
    ) -> Result:
        """Run ``work`` at most once per ``(key, request)``.

        Raises:
            InvalidKey: the key is unusable.
            KeyReused: same key, different payload.
            RequestInFlight: a live lease owns the key right now.
            LeaseLost: ``work`` finished but the key had been taken over.
            ResponseTooLarge: the result cannot be stored.

        If ``work`` raises, the reservation is released and the exception
        propagates, so the next attempt is free to try again. See the README for
        why that is a decision and not an oversight.
        """
        self._check_key(key)
        fp = fingerprint(request)

        for _ in range(_MAX_SETTLE_ROUNDS):
            now = self._clock()
            token = uuid.uuid4().hex

            if self._try_claim(key, fp, token, now):
                return self._run(key, token, work, ttl)

            row = self._fetch(key)
            if row is None:
                continue  # purged between our INSERT and our SELECT; go again

            # Expiry means "forgotten". Reclaim before the payload check so that
            # an expired key behaves exactly as if purge() had already run.
            if row["state"] == _COMPLETED and (row["expires_at"] or 0.0) <= now:
                if self._reclaim_expired(key, fp, token, now):
                    return self._run(key, token, work, ttl)
                continue

            if row["fingerprint"] != fp:
                raise KeyReused(key)

            if row["state"] == _COMPLETED:
                self._bump_replay(key)
                return Result(self._decode(row), True)

            lease_until = row["lease_until"] or 0.0
            if lease_until > now:
                raise RequestInFlight(key, lease_until - now)
            if self._steal(key, row["owner"], token, now):
                return self._run(key, token, work, ttl)

        raise IdempotencyError(
            f"key {key!r} could not be settled after {_MAX_SETTLE_ROUNDS} rounds"
        )

    def purge(self, now: float | None = None) -> int:
        """Delete completed rows past their TTL. Returns how many.

        Stale ``in_progress`` rows are deliberately left alone: the next caller
        that wants that key reclaims it. Deleting them here would race a worker
        that is merely slow.
        """
        at = self._clock() if now is None else now
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM idempotency WHERE state = ? AND expires_at <= ?",
                (_COMPLETED, at),
            )
        return cur.rowcount

    def stats(self) -> dict[str, int]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT COUNT(*)                                   AS total,
                       COALESCE(SUM(state = 'in_progress'), 0)    AS in_progress,
                       COALESCE(SUM(state = 'completed'), 0)      AS completed,
                       COALESCE(SUM(replays), 0)                  AS replays,
                       COALESCE(SUM(takeovers), 0)                AS takeovers,
                       COALESCE(SUM(attempts), 0)                 AS attempts
                FROM idempotency
                """
            ).fetchone()
        return {k: int(row[k]) for k in row.keys()}

    def get(self, key: str) -> Result | None:
        """Look without executing. ``replayed`` is always True when present."""
        row = self._fetch(key)
        if row is None or row["state"] != _COMPLETED:
            return None
        return Result(self._decode(row), True)

    # -- internals ---------------------------------------------------------- #

    def _check_key(self, key: Any) -> None:
        if not isinstance(key, str):
            raise InvalidKey(f"key must be a str, got {type(key).__name__}")
        if not key.strip():
            raise InvalidKey("key must not be empty")
        if len(key) > _MAX_KEY_LEN:
            raise InvalidKey(f"key is {len(key)} chars, limit is {_MAX_KEY_LEN}")

    def _run(
        self,
        key: str,
        token: str,
        work: Callable[[], Response],
        ttl: float | None,
    ) -> Result:
        try:
            response = work()
            if not isinstance(response, Response):
                raise TypeError(
                    "work() must return a Response, got "
                    f"{type(response).__name__}"
                )
        except BaseException:
            # A crashed attempt must not burn the key forever. The cost: if the
            # work had a partial side effect, the retry will repeat it.
            self._release(key, token)
            raise

        self._complete(key, token, response, ttl)
        return Result(response, False)

    def _try_claim(self, key: str, fp: str, token: str, now: float) -> bool:
        try:
            with self._lock:
                self._conn.execute(
                    """
                    INSERT INTO idempotency
                        (key, fingerprint, state, owner, lease_until,
                         attempts, takeovers, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, 0, ?)
                    """,
                    (key, fp, _IN_PROGRESS, token, now + self._in_flight_ttl, now),
                )
        except sqlite3.IntegrityError:
            return False
        return True

    def _fetch(self, key: str) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM idempotency WHERE key = ?", (key,)
            ).fetchone()

    def _reclaim_expired(self, key: str, fp: str, token: str, now: float) -> bool:
        # The result fields are cleared — this is a new generation of the key.
        # `replays` is not: it counts how often this key saved a call over its
        # whole life, which is the number you tune the TTL with. Resetting it
        # here would erase the evidence every time the TTL fired.
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE idempotency
                   SET fingerprint = ?, state = ?, owner = ?, lease_until = ?,
                       status = NULL, body = NULL, content_type = NULL,
                       completed_at = NULL, expires_at = NULL,
                       attempts = attempts + 1, takeovers = takeovers + 1
                 WHERE key = ? AND state = ? AND expires_at <= ?
                """,
                (fp, _IN_PROGRESS, token, now + self._in_flight_ttl,
                 key, _COMPLETED, now),
            )
        return cur.rowcount == 1

    def _steal(self, key: str, old_owner: str | None, token: str, now: float) -> bool:
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE idempotency
                   SET owner = ?, lease_until = ?,
                       attempts = attempts + 1, takeovers = takeovers + 1
                 WHERE key = ? AND owner IS ? AND state = ? AND lease_until <= ?
                """,
                (token, now + self._in_flight_ttl, key, old_owner,
                 _IN_PROGRESS, now),
            )
        return cur.rowcount == 1

    def _complete(
        self, key: str, token: str, response: Response, ttl: float | None
    ) -> None:
        try:
            payload = json.dumps(
                response.body, ensure_ascii=False, separators=(",", ":")
            )
        except (TypeError, ValueError) as exc:
            self._release(key, token)
            raise TypeError(
                f"response body is not JSON-serialisable: {exc}"
            ) from exc

        size = len(payload.encode("utf-8"))
        if size > self._max_body_bytes:
            self._release(key, token)
            raise ResponseTooLarge(size, self._max_body_bytes)

        now = self._clock()
        expires_at = now + (self._ttl if ttl is None else float(ttl))
        with self._lock:
            cur = self._conn.execute(
                """
                UPDATE idempotency
                   SET state = ?, status = ?, body = ?, content_type = ?,
                       completed_at = ?, expires_at = ?, owner = NULL,
                       lease_until = NULL
                 WHERE key = ? AND owner = ? AND state = ?
                """,
                (_COMPLETED, response.status, payload, response.content_type,
                 now, expires_at, key, token, _IN_PROGRESS),
            )
        if cur.rowcount != 1:
            raise LeaseLost(key)

    def _release(self, key: str, token: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM idempotency WHERE key = ? AND owner = ? AND state = ?",
                (key, token, _IN_PROGRESS),
            )

    def _bump_replay(self, key: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE idempotency SET replays = replays + 1 WHERE key = ?",
                (key,),
            )

    @staticmethod
    def _decode(row: sqlite3.Row) -> Response:
        return Response(
            status=int(row["status"]),
            body=json.loads(row["body"]),
            content_type=row["content_type"] or "application/json",
        )
