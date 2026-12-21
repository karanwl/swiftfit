

from __future__ import annotations

import uuid

import pytest

import app.worker as worker
from sqlalchemy import text as sa_text
from app.models.tables import AgentRun, User
from app.services.runs import run_dispatch

#: What a worker with no WORKER_LANES set serves.
ALL_KINDS = list(run_dispatch.ALL_KINDS)


@pytest.fixture
def queued(db_sessions):

    import app.db as db_module

    original = db_module.SessionLocal
    worker_original = worker.SessionLocal
    db_module.SessionLocal = db_sessions
    worker.SessionLocal = db_sessions
    try:
        with db_sessions() as session:
            session.add(User(id=1, email="w@example.com", password_hash="x", email_verified=True))
            session.add(User(id=2, email="v@example.com", password_hash="x", email_verified=True))
            session.commit()

        def _make(kind: str, user_id: int = 1) -> str:
            run_id = uuid.uuid4().hex
            with db_sessions() as session:
                session.add(AgentRun(id=run_id, user_id=user_id, kind=kind, status="queued", input={}))
                session.commit()
            return run_id

        yield _make
    finally:
        db_module.SessionLocal = original
        worker.SessionLocal = worker_original


@pytest.fixture
def handler(monkeypatch):

    def _install(kind: str, fn):
        monkeypatch.setitem(run_dispatch.HANDLERS, kind, fn)
    return _install


def _status(db_sessions, run_id: str) -> AgentRun:
    with db_sessions() as session:
        run = session.get(AgentRun, run_id)
        session.expunge(run)
        return run


def test_a_successful_run_is_completed_and_its_claim_released(db_sessions, queued, handler):
    run_id = queued("interview_prep")

    def _ok(run):
        # Handlers get a DETACHED run and open their own session — nothing may
        # hold one open across the work. See services/run_dispatch.
        with db_sessions() as session:
            fresh = session.get(AgentRun, run.id)
            fresh.status = "completed"
            session.commit()

    handler("interview_prep", _ok)
    assert worker._run_once("w1", 0, ALL_KINDS) is True

    run = _status(db_sessions, run_id)
    assert run.status == "completed"
    assert run.claimed_by is None and run.lease_until is None


def test_an_empty_queue_reports_no_work(db_sessions, queued):
    assert worker._run_once("w1", 0, ALL_KINDS) is False


def test_a_raising_handler_requeues_rather_than_losing_the_run(db_sessions, queued, handler):

    run_id = queued("interview_prep")
    handler("interview_prep", lambda run: (_ for _ in ()).throw(RuntimeError("provider exploded")))

    assert worker._run_once("w1", 0, ALL_KINDS) is True
    run = _status(db_sessions, run_id)
    assert run.status == "queued"
    assert run.attempts == 1
    assert run.claimed_by is None
    assert "provider exploded" not in (run.error or ""), "a retryable failure must not surface yet"


def test_a_run_that_keeps_failing_is_eventually_given_up_on(db_sessions, queued, handler, monkeypatch):

    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "worker_max_attempts", 2, raising=False)
    monkeypatch.setattr(get_settings(), "worker_poll_seconds", 0.0, raising=False)
    run_id = queued("interview_prep")
    handler("interview_prep", lambda run: (_ for _ in ()).throw(RuntimeError("always broken")))

    for _ in range(4):
        with db_sessions() as session:  # clear any backoff so the retry is claimable
            run = session.get(AgentRun, run_id)
            if run.status == "queued":
                from datetime import datetime, timezone

                run.available_at = datetime.now(timezone.utc)
                session.commit()
        worker._run_once("w1", 0, ALL_KINDS)

    run = _status(db_sessions, run_id)
    assert run.status == "failed"
    assert "always broken" in (run.error or "")


def test_an_unknown_kind_fails_immediately_without_burning_attempts(db_sessions, queued):

    run_id = queued("a_kind_from_the_future")

    # The worker only claims kinds it serves, so reach the failure path directly.
    with db_sessions() as session:
        run = session.get(AgentRun, run_id)
        run.status = "running"
        run.claimed_by = "w1"
        session.commit()
    worker._fail(run_id, "w1", "No handler for run kind 'a_kind_from_the_future'.")

    run = _status(db_sessions, run_id)
    assert run.status == "failed"
    assert run.attempts == 0
    assert "a_kind_from_the_future" in run.error


def test_the_worker_refuses_to_start_in_the_wrong_role(monkeypatch):

    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "app_role", "web", raising=False)
    assert worker.main() == 2


def test_no_connection_is_held_across_the_work(db_sessions, queued, handler):

    import threading

    from sqlalchemy import event

    engine = db_sessions.kw["bind"]
    checked_out = {"n": 0}
    # THIS THREAD ONLY. The counter is a delta that starts at zero when the
    # listener attaches, so any connection checked out BEFORE that and returned
    # during the window drives it negative - and there are two sources of
    # exactly that: `_Heartbeat` opens its own short sessions on a background
    # thread by design, and the pool reclaims connections left by earlier
    # tests' threads (visible as the cross-thread sqlite3.ProgrammingError
    # closes). CI read -1 and failed a test whose subject was never those
    # threads. `_run_once` claims, detaches and runs the handler inline, so the
    # question the name asks - does the WORKER hold a connection across the
    # work - is answered by this thread and nothing else.
    worker_thread = threading.get_ident()

    def _out(*_a):
        if threading.get_ident() == worker_thread:
            checked_out["n"] += 1

    def _in(*_a):
        if threading.get_ident() == worker_thread:
            checked_out["n"] -= 1

    event.listen(engine, "checkout", _out)
    event.listen(engine, "checkin", _in)
    try:
        queued("interview_prep")
        observed: dict = {}
        handler("interview_prep", lambda run: observed.setdefault("held", checked_out["n"]))
        worker._run_once("w1", 0, ALL_KINDS)
    finally:
        event.remove(engine, "checkout", _out)
        event.remove(engine, "checkin", _in)

    assert observed.get("held") == 0, (
        f"{observed.get('held')} connection(s) held while the handler ran — "
        "a multi-minute run would hold them for its whole duration"
    )


def test_the_held_connection_check_can_still_fail(db_sessions, queued, handler):
    """The thread filter must not have turned the guard above into a no-op.

    Same instrumentation, with a session deliberately held open across the
    handler: the counter has to see it. Without this, a filter that excluded
    everything would look exactly like a passing test.
    """

    import threading

    from sqlalchemy import event

    engine = db_sessions.kw["bind"]
    checked_out = {"n": 0}
    worker_thread = threading.get_ident()

    def _out(*_a):
        if threading.get_ident() == worker_thread:
            checked_out["n"] += 1

    def _in(*_a):
        if threading.get_ident() == worker_thread:
            checked_out["n"] -= 1

    event.listen(engine, "checkout", _out)
    event.listen(engine, "checkin", _in)
    held = db_sessions()
    try:
        held.execute(sa_text("SELECT 1"))          # forces the checkout
        queued("interview_prep")
        observed: dict = {}
        handler("interview_prep", lambda run: observed.setdefault("held", checked_out["n"]))
        worker._run_once("w1", 0, ALL_KINDS)
    finally:
        held.close()
        event.remove(engine, "checkout", _out)
        event.remove(engine, "checkin", _in)

    assert observed.get("held") == 1, (
        "the guard above no longer detects a connection held across the handler"
    )


# ---------------------------------------------------------------------------
# Lanes: which kinds this process will claim at all


def _lanes(monkeypatch, value: str) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "worker_lanes", value, raising=False)


def test_an_unset_lane_list_serves_everything(monkeypatch):
    """The single-unit deployment, and what the tests run."""

    _lanes(monkeypatch, "")
    lanes, kinds = worker.served_kinds()
    assert set(kinds) == set(run_dispatch.ALL_KINDS)


def test_lanes_are_read_as_a_list(monkeypatch):

    _lanes(monkeypatch, " generation , background ")
    lanes, kinds = worker.served_kinds()
    assert lanes == ["generation", "background"]
    assert "tailoring" in kinds


def test_a_kind_with_no_handler_is_never_served(monkeypatch):
    """A lane may list a kind with no dispatch entry; it is never served.

    Claiming one would take a slot, fail to find a handler, and fail the run.
    """

    _lanes(monkeypatch, "generation")
    _lane_names, kinds = worker.served_kinds()
    assert all(kind in run_dispatch.HANDLERS for kind in kinds)


def test_a_misspelled_lane_refuses_to_start(monkeypatch):
    """Not ignored: a typo would otherwise produce a worker that serves
    nothing, which looks exactly like a queue that is not moving."""

    _lanes(monkeypatch, "generaton")
    with pytest.raises(SystemExit) as raised:
        worker.served_kinds()
    assert "generaton" in str(raised.value)
