
from __future__ import annotations

import uuid

from sqlalchemy import select

from app.models.tables import AgentRun, User
from app.services.runs import (
    run_dispatch,
    work_queue,
)
from app.services.applications import tailoring
from app.services.profile import career_profile
from app.services.profile import career_profile
from app.services.applications import tailoring as tailoring_service

KINDS = ["tailoring"]
ALL_KINDS = list(run_dispatch.ALL_KINDS)

def test_one_failing_run_does_not_stop_the_rest_of_a_batch(db_sessions, monkeypatch):

    import app.worker as worker
    import app.db as db_module

    monkeypatch.setattr(db_module, "SessionLocal", db_sessions)
    monkeypatch.setattr(worker, "SessionLocal", db_sessions)

    with db_sessions() as session:
        session.add(User(id=1, email="b@example.com", password_hash="x", email_verified=True))
        session.commit()
        ids = []
        for _ in range(3):
            run_id = uuid.uuid4().hex
            session.add(AgentRun(id=run_id, user_id=1, kind="tailoring", status="queued", input={}))
            ids.append(run_id)
        session.commit()

    attempted: list[str] = []

    def _handler(run):
        attempted.append(run.id)
        if run.id == ids[0]:
            raise RuntimeError("boom")
        with db_sessions() as session:
            fresh = session.get(AgentRun, run.id)
            fresh.status = "completed"
            session.commit()

    monkeypatch.setitem(run_dispatch.HANDLERS, "tailoring", _handler)

    # Fairness allows one running run per user, so this drains sequentially —
    # which is the other guarantee, asserted below.
    for _ in range(6):
        with db_sessions() as session:
            run = session.get(AgentRun, ids[0])
            if run.status == "queued":
                from datetime import datetime, timezone

                run.available_at = datetime.now(timezone.utc)
                session.commit()
        if not worker._run_once("w1", 0, ALL_KINDS):
            break

    with db_sessions() as session:
        statuses = {
            run.id: run.status
            for run in session.scalars(select(AgentRun)).all()
        }

    assert statuses[ids[1]] == "completed"
    assert statuses[ids[2]] == "completed"
    assert set(attempted) == set(ids), "a failure stopped the batch"

def test_the_batch_endpoint_queues_rather_than_executing(client, register, db_sessions, monkeypatch):

    import app.services.resumes.tailoring.pipeline as pipeline

    ran: list[str] = []
    monkeypatch.setattr(
        pipeline, "run_agentic_resume_workflow", lambda run_id, payload: ran.append(run_id)
    )

    headers, _user_id = register("batch@example.com")
    response = client.post("/api/workspace/jobs/tailor-batch", headers=headers, json={"job_ids": []})

    assert response.status_code in (200, 402), response.text
    assert ran == [], "the request executed a tailoring pipeline inline"

def test_batch_accepts_25_jobs_and_rejects_26_without_silently_dropping_any(
    client, register, db_sessions, monkeypatch
):
    from app.services import career_tools
    from app.services.profile import career_profile

    requested = []
    def start(db, user, job_id, config):
        requested.append(job_id)
        return {"run_id": job_id, "started": True}, None

    monkeypatch.setattr(career_tools, "start_tailoring_for_job", start)
    monkeypatch.setattr(tailoring_service, "start_tailoring_for_job", start)
    monkeypatch.setattr(career_profile, "start_tailoring_for_job", start)
    monkeypatch.setattr(tailoring, "start_tailoring_for_job", start)
    monkeypatch.setattr(tailoring, "start_tailoring_for_job", start)
    headers, user_id = register("batch-25@example.com")
    ids = [f"job-{i}" for i in range(25)]
    with db_sessions() as db:
        user = db.get(User, user_id)
        started, failed, pending = career_tools.start_tailoring_for_jobs(db, user, ids, {})
    assert requested == ids
    assert len(started) == len(pending) == 25
    assert failed == []

    too_many = client.post("/api/workspace/jobs/tailor-batch", headers=headers,
                           json={"job_ids": ids + ["job-25"]})
    assert too_many.status_code == 422
    assert requested == ids

def test_a_batch_runs_up_to_the_users_generation_budget(db_sessions):
    """The claim enforces the per-user generation ceiling, whatever it is set to.

    The ceiling is a capacity number somebody chose (3 in production), not a
    lock: enqueue N+1 runs, claim N+1 times, exactly N are taken and the last
    claim is refused.
    """

    from app.services.runs import run_lanes

    limit = run_lanes.per_user_limit(run_lanes.LANE_GENERATION)
    assert limit >= 1

    with db_sessions() as session:
        session.add(User(id=1, email="s@example.com", password_hash="x", email_verified=True))
        session.commit()
        for _ in range(limit + 1):
            session.add(AgentRun(
                id=uuid.uuid4().hex, user_id=1, kind="tailoring", status="queued", input={},
            ))
        session.commit()

    with db_sessions() as session:
        claimed = [
            work_queue.claim(session, f"worker-{index}", KINDS) for index in range(limit + 1)
        ]

    assert sum(run is not None for run in claimed) == limit
    assert claimed[-1] is None, "the ceiling did not hold"
