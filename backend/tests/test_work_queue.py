

from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.tables import AgentRun, User
from app.services.runs import (
    run_lanes,
    work_queue,
)
from app.services.applications import tailoring
from app.services.profile import career_profile
from app.services.applications import tailoring as tailoring_service

ALL_KINDS = ["tailoring", "match_rebuild", "job_search", "engagement_learning"]


def _user(session, user_id: int) -> User:
    user = User(id=user_id, email=f"u{user_id}@example.com", password_hash="x", email_verified=True)
    session.add(user)
    session.commit()
    return user


def _queued(session, user_id: int, *, kind="tailoring", priority=0, run_id=None) -> str:
    run = AgentRun(
        id=run_id or uuid.uuid4().hex,
        user_id=user_id,
        status="queued",
        kind=kind,
        input={"kind": kind},
        priority=priority,
    )
    session.add(run)
    session.commit()
    return run.id


# ---------------------------------------------------------------------------
# Claiming


def test_two_workers_never_claim_the_same_run(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)

    with db_sessions() as a, db_sessions() as b:
        first = work_queue.claim(a, "worker-a", ALL_KINDS)
        second = work_queue.claim(b, "worker-b", ALL_KINDS)

    assert first is not None and first.id == run_id
    assert second is None, "a second worker took a run that was already claimed"


def test_a_claim_marks_the_run_running_and_records_the_lease(db_sessions):
    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)

    with db_sessions() as session:
        work_queue.claim(session, "worker-a", ALL_KINDS)

    with db_sessions() as session:
        run = session.get(AgentRun, run_id)
        assert run.status == "running"
        assert run.claimed_by == "worker-a"
        assert run.attempts == 1
        assert run.lease_until is not None


def test_priority_is_claimed_before_age(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        _user(session, 2)
        _queued(session, 1, kind="tailoring", priority=work_queue.PRIORITY_BACKGROUND)
        time.sleep(0.01)
        wanted = _queued(session, 2, kind="tailoring", priority=work_queue.PRIORITY_INTERACTIVE)

    with db_sessions() as session:
        claimed = work_queue.claim(session, "worker-a", ALL_KINDS)
    assert claimed.id == wanted


def test_a_worker_only_claims_kinds_it_serves(db_sessions):
    with db_sessions() as session:
        _user(session, 1)
        _queued(session, 1, kind="tailoring")

    with db_sessions() as session:
        assert work_queue.claim(session, "worker-a", ["match_rebuild"]) is None
        assert work_queue.claim(session, "worker-a", ["tailoring"]) is not None


def test_a_run_scheduled_for_later_is_not_claimed_yet(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        run = session.get(AgentRun, run_id)
        run.available_at = datetime.now(timezone.utc) + timedelta(minutes=5)
        session.commit()

    with db_sessions() as session:
        assert work_queue.claim(session, "worker-a", ALL_KINDS) is None


# ---------------------------------------------------------------------------
# Fairness


def test_a_users_rerank_no_longer_blocks_their_tailoring(db_sessions):
    """The bug this budget exists for.

    `match_rebuild` is enqueued at PRIORITY_INTERACTIVE and takes as long as
    the reranker does. Under the old fleet-wide per-user mutex it was claimed
    first and then held the user's only slot for its whole duration, so their
    resume could not start until their matches finished. They are unrelated
    work that happens to share an account.
    """

    with db_sessions() as session:
        _user(session, 1)
        _queued(session, 1, kind="match_rebuild", priority=work_queue.PRIORITY_INTERACTIVE)
        tailoring = _queued(session, 1, kind="tailoring")

    with db_sessions() as session:
        first = work_queue.claim(session, "worker-a", ALL_KINDS)
        assert first is not None and first.kind == "match_rebuild"
        second = work_queue.claim(session, "worker-b", ALL_KINDS)
        assert second is not None and second.id == tailoring, (
            "a running rerank blocked the same user's tailoring"
        )


def test_one_user_cannot_exceed_their_generation_budget(db_sessions):

    limit = run_lanes.per_user_limit(run_lanes.LANE_GENERATION)
    with db_sessions() as session:
        _user(session, 1)
        for _ in range(limit + 1):
            _queued(session, 1, kind="tailoring")

    claimed = []
    with db_sessions() as session:
        for index in range(limit + 1):
            run = work_queue.claim(session, f"worker-{index}", ALL_KINDS)
            if run is not None:
                claimed.append(run.id)

    assert len(claimed) == limit, (
        f"one account took {len(claimed)} generation slots against a ceiling of {limit}"
    )


def test_the_budget_is_read_at_claim_time_not_at_import(db_sessions, monkeypatch):
    """An operator raising the ceiling should not need to restart the fleet."""

    from app.core import config

    with db_sessions() as session:
        _user(session, 1)
        for _ in range(2):
            _queued(session, 1, kind="tailoring")

        monkeypatch.setattr(
            config.get_settings(), "user_max_concurrent_generation", 1, raising=False
        )
        assert work_queue.claim(session, "worker-a", ALL_KINDS) is not None
        assert work_queue.claim(session, "worker-b", ALL_KINDS) is None

        monkeypatch.setattr(
            config.get_settings(), "user_max_concurrent_generation", 2, raising=False
        )
        assert work_queue.claim(session, "worker-c", ALL_KINDS) is not None


def test_a_busy_user_does_not_block_everybody_else(db_sessions):

    limit = run_lanes.per_user_limit(run_lanes.LANE_GENERATION)
    with db_sessions() as session:
        _user(session, 1)
        _user(session, 2)
        for _ in range(limit):
            _queued(session, 1, kind="tailoring")
        time.sleep(0.01)
        wanted = _queued(session, 2, kind="tailoring")

    with db_sessions() as session:
        for index in range(limit):
            assert work_queue.claim(session, f"worker-{index}", ALL_KINDS) is not None
        spare = work_queue.claim(session, "worker-spare", ALL_KINDS)

    assert spare is not None and spare.id == wanted, (
        "a user at their own ceiling blocked a different account"
    )


def test_a_worker_serving_one_lane_ignores_the_others(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        _queued(session, 1, kind="match_rebuild", priority=work_queue.PRIORITY_INTERACTIVE)
        tailoring = _queued(session, 1, kind="tailoring")

    generation_kinds = run_lanes.kinds_for_lanes([run_lanes.LANE_GENERATION])
    with db_sessions() as session:
        claimed = work_queue.claim(session, "worker-gen", generation_kinds)
        assert claimed is not None and claimed.id == tailoring, (
            "a generation worker claimed interactive work, or refused its own"
        )


def test_a_batch_for_one_user_runs_strictly_in_order(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        first = _queued(session, 1, kind="tailoring")
        time.sleep(0.01)
        second = _queued(session, 1, kind="tailoring")

    order = []
    for worker in ("a", "b", "c"):
        with db_sessions() as session:
            run = work_queue.claim(session, worker, ALL_KINDS)
            if run is None:
                continue
            order.append(run.id)
            work_queue.finish(session, run.id, worker)
            fresh = session.get(AgentRun, run.id)
            fresh.status = "completed"
            session.commit()

    assert order == [first, second]


# ---------------------------------------------------------------------------
# Leases, heartbeats, recovery


def test_a_heartbeat_extends_the_lease(db_sessions):
    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        work_queue.claim(session, "worker-a", ALL_KINDS)
        before = session.get(AgentRun, run_id).lease_until

    time.sleep(0.01)
    with db_sessions() as session:
        assert work_queue.heartbeat(session, run_id, "worker-a") is True
        after = session.get(AgentRun, run_id).lease_until
    assert after > before


def test_a_heartbeat_from_the_wrong_worker_is_refused(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        work_queue.claim(session, "worker-a", ALL_KINDS)
        assert work_queue.heartbeat(session, run_id, "worker-b") is False


def test_a_heartbeat_after_the_run_finished_is_not_a_lost_claim(db_sessions):

    for status in ("completed", "failed", "cancelled"):
        with db_sessions() as session:
            session.query(AgentRun).delete()
            session.query(User).delete()
            session.commit()
            _user(session, 1)
            run_id = _queued(session, 1)
            work_queue.claim(session, "worker-a", ALL_KINDS)
            # What the run body does on its way out.
            session.get(AgentRun, run_id).status = status
            session.commit()

            assert work_queue.heartbeat(session, run_id, "worker-a") is True, (
                f"a {status} run still held by this worker read as a lost claim"
            )


def test_a_run_taken_by_another_worker_is_still_a_lost_claim(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        work_queue.claim(session, "worker-a", ALL_KINDS)
        # The reaper decided worker-a was dead and worker-b took over.
        run = session.get(AgentRun, run_id)
        run.claimed_by = "worker-b"
        run.status = "completed"
        session.commit()

        assert work_queue.heartbeat(session, run_id, "worker-a") is False


def test_a_requeued_run_is_still_a_lost_claim(db_sessions):
    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        work_queue.claim(session, "worker-a", ALL_KINDS)
        run = session.get(AgentRun, run_id)
        run.status, run.claimed_by = "queued", None
        session.commit()

        assert work_queue.heartbeat(session, run_id, "worker-a") is False


def test_an_expired_lease_returns_the_run_to_the_queue(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        work_queue.claim(session, "worker-a", ALL_KINDS)
        run = session.get(AgentRun, run_id)
        run.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.commit()

        requeued, failed = work_queue.reclaim_expired(session)
        assert (requeued, failed) == (1, 0)
        session.expire_all()
        run = session.get(AgentRun, run_id)
        assert run.status == "queued"
        assert run.claimed_by is None

        recovered = work_queue.claim(session, "worker-b", ALL_KINDS)
        assert recovered is not None and recovered.id == run_id


def test_a_run_that_keeps_killing_its_worker_eventually_fails(db_sessions):

    from app.core.config import get_settings

    max_attempts = get_settings().worker_max_attempts
    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        run = session.get(AgentRun, run_id)
        run.status = "running"
        run.claimed_by = "worker-a"
        run.attempts = max_attempts
        run.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.commit()

        requeued, failed = work_queue.reclaim_expired(session)
        assert (requeued, failed) == (0, 1)
        session.expire_all()
        assert session.get(AgentRun, run_id).status == "failed"


def test_a_run_left_running_with_no_lease_is_recovered(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        run = session.get(AgentRun, run_id)
        run.status = "running"
        run.lease_until = None
        run.updated_at = datetime.now(timezone.utc) - timedelta(hours=1)
        session.commit()

        assert work_queue.reclaim_orphans(session) == 1
        session.expire_all()
        assert session.get(AgentRun, run_id).status == "queued"


def test_release_backs_off_before_retrying(db_sessions):
    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        work_queue.claim(session, "worker-a", ALL_KINDS)

        assert work_queue.release(session, run_id, "worker-a", "provider timeout") is True
        session.expire_all()
        run = session.get(AgentRun, run_id)
        assert run.status == "queued"
        assert run.available_at > datetime.now(timezone.utc).replace(tzinfo=run.available_at.tzinfo)
        # ...and it is genuinely not claimable yet.
        assert work_queue.claim(session, "worker-b", ALL_KINDS) is None


def test_a_rate_limit_defers_to_the_provider_reset_without_burning_attempts(db_sessions):
    """A 429 defers the run to the provider's reset time, not a 2s backoff,
    and never counts toward `attempts`, so a token window cannot exhaust a run."""
    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        work_queue.claim(session, "worker-a", ALL_KINDS)
        run = session.get(AgentRun, run_id)
        run.attempts = 2  # already near the ceiling
        session.commit()

        reset_seconds = 90.0
        defer_until = datetime.now(timezone.utc) + timedelta(seconds=reset_seconds)
        assert work_queue.release(
            session, run_id, "worker-a", "429: rate limited",
            error_class="rate_limited", defer_until=defer_until,
        ) is True

        session.expire_all()
        run = session.get(AgentRun, run_id)
        assert run.status == "queued"
        assert run.attempts == 2, "a rate-limit deferral must not burn an attempt"
        assert run.rate_limit_deferrals == 1
        assert run.last_error_class == "rate_limited"
        # Deferred to the reset instant, not the 2-4s exponential backoff.
        available = run.available_at
        if available.tzinfo is None:
            available = available.replace(tzinfo=timezone.utc)
        delta = (available - datetime.now(timezone.utc)).total_seconds()
        assert delta > 60, f"deferred only {delta}s, expected ~90s to the provider reset"


def test_rate_limit_deferrals_are_bounded_so_an_outage_cannot_defer_forever(db_sessions):
    from app.core.config import get_settings

    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        work_queue.claim(session, "worker-a", ALL_KINDS)
        run = session.get(AgentRun, run_id)
        run.rate_limit_deferrals = get_settings().run_max_rate_limit_deferrals - 1
        session.commit()

        assert work_queue.release(
            session, run_id, "worker-a", "429", error_class="rate_limited",
            defer_until=datetime.now(timezone.utc) + timedelta(seconds=60),
        ) is False
        session.expire_all()
        assert session.get(AgentRun, run_id).status == "failed"


def test_releasing_a_run_the_pipeline_already_failed_drops_its_checkpoints(db_sessions, monkeypatch):
    # A terminal verdict raised inside the pipeline (PositioningUnreachableError,
    # CustomPromptContractError) marks the row failed before the worker's
    # release sees it. Nothing resumes into a failed run; the checkpoints
    # used to wait for the sweep.
    import app.services.runs.run_checkpoint as run_checkpoint

    monkeypatch.setattr(run_checkpoint, "SessionLocal", db_sessions)
    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        work_queue.claim(session, "worker-a", ALL_KINDS)
        run_checkpoint.save(run_id, "d" * 64, "writer", {"v": 1})
        run = session.get(AgentRun, run_id)
        run.status = "failed"
        run.error = "A recruiter would read this resume as something else."
        session.commit()

        assert work_queue.release(session, run_id, "worker-a", "PositioningUnreachableError: ...") is False
        session.expire_all()
        run = session.get(AgentRun, run_id)
        assert run.status == "failed"
        assert run.error.startswith("A recruiter would read"), "release must not overwrite the pipeline's message"
        assert run.claimed_by is None and run.lease_until is None
        assert run_checkpoint.load(run_id, "d" * 64) is None


def test_finish_clears_the_claim_without_touching_the_status(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1)
        work_queue.claim(session, "worker-a", ALL_KINDS)
        run = session.get(AgentRun, run_id)
        run.status = "completed"
        session.commit()

        work_queue.finish(session, run_id, "worker-a")
        session.expire_all()
        run = session.get(AgentRun, run_id)
        assert run.status == "completed"
        assert run.claimed_by is None and run.lease_until is None


# ---------------------------------------------------------------------------
# The singleton invariant


def test_the_database_refuses_a_second_live_run_of_a_singleton_kind(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        _queued(session, 1, kind="match_rebuild")
        with pytest.raises(IntegrityError):
            _queued(session, 1, kind="match_rebuild")


def test_completed_runs_of_the_same_kind_are_unlimited(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        for _ in range(3):
            run = AgentRun(
                id=uuid.uuid4().hex, user_id=1, status="completed",
                kind="match_rebuild", input={},
            )
            session.add(run)
        session.commit()
        assert len(session.scalars(select(AgentRun)).all()) == 3


def test_tailoring_is_exempt_from_the_singleton_rule(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        _queued(session, 1, kind="tailoring")
        _queued(session, 1, kind="tailoring")
        assert len(session.scalars(select(AgentRun)).all()) == 2


# ---------------------------------------------------------------------------
# Depth and admission


def test_the_queue_stops_accepting_past_its_ceiling(db_sessions, monkeypatch):

    from app.core import config

    with db_sessions() as session:
        _user(session, 1)
        _queued(session, 1, kind="tailoring")
        _queued(session, 1, kind="tailoring")

        settings = config.get_settings()
        monkeypatch.setattr(settings, "queue_max_depth", 2, raising=False)
        assert work_queue.accepting(session, "tailoring") is False
        monkeypatch.setattr(settings, "queue_max_depth", 10, raising=False)
        assert work_queue.accepting(session, "tailoring") is True


def test_the_snapshot_reports_head_of_line_age_not_just_depth(db_sessions):

    with db_sessions() as session:
        _user(session, 1)
        run_id = _queued(session, 1, kind="tailoring")
        run = session.get(AgentRun, run_id)
        run.created_at = datetime.now(timezone.utc) - timedelta(minutes=10)
        session.commit()

        snapshot = {(row["kind"], row["status"]): row for row in work_queue.queue_snapshot(session)}
        entry = snapshot[("tailoring", "queued")]
        assert entry["count"] == 1
        assert entry["oldest_age_seconds"] > 500


# ---------------------------------------------------------------------------
# Concurrency, for real


def test_concurrent_workers_claim_each_run_exactly_once(db_sessions):

    with db_sessions() as session:
        for user_id in range(1, 9):
            _user(session, user_id)
            _queued(session, user_id, kind="tailoring")

    claimed: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(8)

    def _worker(name: str) -> None:
        barrier.wait()
        with db_sessions() as session:
            run = work_queue.claim(session, name, ALL_KINDS)
        if run is not None:
            with lock:
                claimed.append(run.id)

    threads = [threading.Thread(target=_worker, args=(f"w{i}",)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert len(claimed) == len(set(claimed)), "the same run was claimed twice"


# ---------------------------------------------------------------------------
# The polling contract, which is the other half of the load story


def test_the_status_poll_reports_readiness_without_hydrating_the_result(
    client, register, db_sessions, monkeypatch
):

    import app.api.agent as agent_api

    headers, user_id = register("poller@example.com")
    with db_sessions() as session:
        session.add(AgentRun(
            id="r-poll", user_id=user_id, kind="match_rebuild", status="running",
            input={}, result={"first_result_ready": True, "corpus_ready": True, "matches": [1, 2, 3]},
        ))
        session.commit()

    hydrated: list[int] = []
    original = agent_api.hydrate_agent_result
    monkeypatch.setattr(
        agent_api, "hydrate_agent_result",
        lambda db, uid, result: hydrated.append(1) or original(db, uid, result),
    )

    response = client.get(
        "/api/agent/runs/r-poll/status?include_result=false&after_sequence=0", headers=headers
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["first_result_ready"] is True
    assert body["corpus_ready"] is True
    assert "result" not in body or not body.get("result")
    assert hydrated == [], "the hot poll hydrated the result"


# ---------------------------------------------------------------------------
# The one background job that deliberately did NOT move to the queue


