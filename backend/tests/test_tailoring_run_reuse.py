

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

from sqlalchemy import select  # noqa: E402

from app.services.career_tools import (  # noqa: E402
    _active_tailoring_run,
    start_tailoring_for_job,
)
from app.services.resumes.normalized_storage import save_resume_source  # noqa: E402
from app.models.tables import AgentRun, Application, JobPosting, JobRecord, User  # noqa: E402

LONG_JD = "We need a data analyst who can do many things well. " * 5


def _job(session, user_id, *, job_id="j1", posting_id="p1"):
    session.add(JobPosting(
        id=posting_id, identity_key=f"url:{posting_id}", title="Data Analyst",
        company="Acme", location="Toronto, ON", url=f"https://ex.com/{posting_id}",
        source="greenhouse", description=LONG_JD,
    ))
    session.add(JobRecord(id=job_id, user_id=user_id, posting_id=posting_id, status="interested"))
    session.commit()
    return session.get(JobRecord, job_id)


def _prepared_user(register, db_sessions, email="tailor@example.com"):

    _, user_id = register(email)
    session = db_sessions()
    save_resume_source(session, user_id, "Sam Rivera — Operations Coordinator. " * 20)
    session.commit()
    session.close()
    return user_id


def test_active_tailoring_run_is_none_with_no_link():
    # Not persisted — _active_tailoring_run reads the field, nothing else.
    assert _active_tailoring_run(None, Application(tailored_run_id=None)) is None


def test_a_second_start_reuses_the_first_runs_id_instead_of_replacing_it(register, db_sessions):
    user_id = _prepared_user(register, db_sessions)
    session = db_sessions()
    user = session.get(User, user_id)
    job = _job(session, user_id)

    first_result, _ = start_tailoring_for_job(session, user, job.id, {})
    second_result, _ = start_tailoring_for_job(session, user, job.id, {})

    assert first_result["started"] is True
    assert second_result["started"] is False
    assert second_result["run_id"] == first_result["run_id"]

    application = session.scalar(select(Application).where(Application.job_id == job.id))
    # The field a THIRD, later-finishing call to save_application_resume_latex
    # will look up — must still be the run that is actually still executing.
    assert application.tailored_run_id == first_result["run_id"]
    assert session.scalar(select(AgentRun).where(AgentRun.status == "queued")) is not None
    # SCOPED TO `tailoring`, because `agent_runs` is the work queue now and the
    # first call legitimately queues a second row of a DIFFERENT kind: adopting
    # the job fires engagement learning, which used to be a fire-and-forget
    # thread and is now a queued run like everything else. What must not happen
    # — a second TAILORING run for the same application — is what this asserts.
    tailoring_runs = session.scalars(
        select(AgentRun).where(AgentRun.kind == "tailoring")
    ).all()
    assert len(tailoring_runs) == 1, "must not create a second tailoring run"


def test_a_stale_run_is_reaped_instead_of_reused(register, db_sessions):
    user_id = _prepared_user(register, db_sessions)
    session = db_sessions()
    user = session.get(User, user_id)
    job = _job(session, user_id)

    first_result, _ = start_tailoring_for_job(session, user, job.id, {})
    stuck_run = session.get(AgentRun, first_result["run_id"])
    # A run past its ABSOLUTE deadline is abandoned, not one whose updated_at is
    # merely old: waiting in the queue no longer counts as "stale". The deadline
    # is what the web path now reads, so this is the field the test must move.
    stuck_run.deadline_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    session.commit()

    second_result, _ = start_tailoring_for_job(session, user, job.id, {})

    assert second_result["started"] is True
    assert second_result["run_id"] != first_result["run_id"]
    session.expire_all()
    assert session.get(AgentRun, first_result["run_id"]).status == "failed"


def test_a_completed_run_is_not_treated_as_active(register, db_sessions):

    user_id = _prepared_user(register, db_sessions)
    session = db_sessions()
    user = session.get(User, user_id)
    job = _job(session, user_id)

    first_result, _ = start_tailoring_for_job(session, user, job.id, {})
    session.get(AgentRun, first_result["run_id"]).status = "completed"
    session.commit()

    second_result, _ = start_tailoring_for_job(session, user, job.id, {})

    assert second_result["started"] is True
    assert second_result["run_id"] != first_result["run_id"]
