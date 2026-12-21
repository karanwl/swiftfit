"""Process-local wake signal for the lite deployment's in-process worker.

WHY THIS EXISTS. The worker's normal idle loop polls the queue every
WORKER_POLL_SECONDS. On a dedicated Postgres that is free; on Neon's free tier
every poll is a query, every query keeps compute awake for its 5-minute
suspend window, and 100 compute-hours a month is gone in about 16 days. The
lite worker therefore sleeps until something it could claim may exist.

HOW "SOMETHING TO CLAIM" IS DETECTED. Runs are enqueued from more than a dozen
call sites (ORM inserts, ORM status flips, Core UPDATEs in the reaper and the
external-tailoring replay). Hooking each one would be a list that silently
goes stale. Instead the engine is watched: any statement that WRITES ROWS to
`agent_runs` marks the connection, and the COMMIT of that connection wakes the
worker. A wake only means "look now" — the claim decides what is runnable —
so a spurious wake costs one query on a database that is already awake,
because a write was just committed to it.

THE ROWCOUNT CHECK IS LOAD-BEARING. A claim that finds nothing issues no write,
but if it ever did (an UPDATE matching zero rows), waking on it would make an
idle worker wake itself forever. Only writes that changed at least one row
count.

Single process only. A run enqueued by another process does not reach this
signal, which is why the lite deployment requires APP_ROLE=all with one
uvicorn worker, and why the idle wait still has a (long) timeout.
"""

from __future__ import annotations

import re
import threading

from sqlalchemy import event
from sqlalchemy.engine import Engine

_condition = threading.Condition()
_generation = 0

_AGENT_RUNS_WRITE = re.compile(
    r"^\s*(INSERT\s+INTO|UPDATE)\s+\"?agent_runs\"?\b", re.IGNORECASE
)
_MARK = "agent_runs_written"


def notify() -> None:
    """Wake every waiting worker slot."""

    global _generation
    with _condition:
        _generation += 1
        _condition.notify_all()


def generation() -> int:
    with _condition:
        return _generation


def wait(seen: int, timeout: float) -> int:
    """Block until a wake newer than `seen`, or `timeout` seconds.

    Returns the current generation. Passing the generation read BEFORE the
    claim closes the race where a run is enqueued between an empty claim and
    the wait: the generation has already moved, so the wait returns at once.
    """

    with _condition:
        _condition.wait_for(lambda: _generation != seen, timeout=timeout)
        return _generation


#: A committed agent_runs write on THIS thread whose wake has not been sent.
#: Moved here at the engine's `commit` event, which fires BEFORE the DBAPI
#: commit; sent once the commit has really happened (the Session's
#: `after_commit`, or the pool check-in that follows a Core transaction).
#: Waking at the engine event would let a slot claim on another connection
#: before the row is visible, find nothing, and sleep through the run.
_pending = threading.local()


def _after_cursor_execute(conn, cursor, statement, _parameters, _context, _executemany):
    match = _AGENT_RUNS_WRITE.match(statement or "")
    if not match:
        return
    # AN INSERT ALWAYS COUNTS. Its rowcount is not trustworthy here: with
    # RETURNING, SQLite reports 0 until the rows are fetched. An insert that
    # wrote nothing does not happen in this app, so there is nothing to filter.
    #
    # AN UPDATE COUNTS ONLY IF IT CHANGED A ROW — this is the guard against an
    # idle worker waking itself. -1 means "unknown" and counts.
    if match.group(1).upper().startswith("INSERT"):
        conn.info[_MARK] = True
        return
    rowcount = getattr(cursor, "rowcount", -1)
    if rowcount is None or rowcount != 0:
        conn.info[_MARK] = True


def _on_commit(conn) -> None:
    if conn.info.pop(_MARK, False):
        _pending.value = True


def _on_rollback(conn) -> None:
    conn.info.pop(_MARK, None)


def _flush_pending(*_args) -> None:
    if getattr(_pending, "value", False):
        _pending.value = False
        notify()


_installed: set[int] = set()
_session_hooked = False


def install(engine: Engine) -> None:
    """Attach the listeners to `engine` (idempotent)."""

    global _session_hooked
    if id(engine) in _installed:
        return
    event.listen(engine, "after_cursor_execute", _after_cursor_execute)
    event.listen(engine, "commit", _on_commit)
    event.listen(engine, "rollback", _on_rollback)
    event.listen(engine.pool, "checkin", _flush_pending)
    if not _session_hooked:
        from sqlalchemy.orm import Session

        event.listen(Session, "after_commit", _flush_pending)
        _session_hooked = True
    _installed.add(id(engine))
