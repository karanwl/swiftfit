from __future__ import annotations

import importlib
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.services.career_tools import _canonical_job_url
from app.services.resumes.normalized_storage import (
    load_parsed_resume,
    load_resume_risks,
    replace_resume_risks,
    store_parsed_resume,
)
from app.db import Base
from app.models.tables import (
    AgentArtifact,
    AgentEvent,
    AgentRun,
    Application,
    CareerProfile,
    CompanyBoard,
    JobPosting,
    JobRecord,
    ResumeDocument,
    User,
)
from app.services.runs.agent_events import next_agent_event_sequence
from app.services import data_retention
from app.services.resumes.resume_storage import save_application_resume_latex


def _session():

    import tempfile

    handle, path = tempfile.mkstemp(prefix="agentic-retention-test-", suffix=".sqlite")
    os.close(handle)
    engine = create_engine(
        f"sqlite+pysqlite:///{path}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autocommit=False, autoflush=False)()


def _users(db):
    db.add_all(
        [
            User(id=1, email="one@example.com", password_hash="x"),
            User(id=2, email="two@example.com", password_hash="x"),
        ]
    )
    db.commit()


def test_resume_and_risks_round_trip_relationally():
    db = _session()
    _users(db)
    profile = CareerProfile(user_id=1)
    db.add(profile)
    db.flush()

    replace_resume_risks(
        profile,
        [{"key": "gap:1", "kind": "gap", "label": "Gap", "period": "2024", "note": "", "dismissed": False}],
    )
    store_parsed_resume(
        db,
        1,
        {
            "candidate": {"name": "Taylor"},
            "skills": ["SQL"],
            "experience": [{"title": "Analyst", "company": "Acme", "dates": "2024", "highlights": ["Built reports"]}],
            "projects": [],
            "education": [],
            "certifications": ["AWS"],
        },
        "source resume",
    )
    db.commit()

    assert load_resume_risks(profile)[0]["key"] == "gap:1"
    parsed = load_parsed_resume(db, 1)
    assert parsed["candidate"]["name"] == "Taylor"
    assert parsed["experience"][0]["highlights"] == ["Built reports"]
    assert parsed["certifications"] == ["AWS"]


def test_global_posting_is_shared_while_match_state_stays_user_specific():
    db = _session()
    _users(db)
    posting = JobPosting(
        id="posting",
        identity_key="url:shared",
        url="https://example.com/jobs/shared",
        url_hash="shared",
        title="Analyst",
    )
    first = JobRecord(id="first", user_id=1, posting=posting, status="selected")
    second = JobRecord(id="second", user_id=2, posting=posting, status="rejected")
    db.add_all([first, second])
    db.commit()

    assert db.scalar(select(JobPosting).where(JobPosting.url_hash == "shared")) is posting
    assert first.posting_id == second.posting_id
    assert first.status == "selected"
    assert second.status == "rejected"


def test_database_allows_only_one_resume_per_user():
    db = _session()
    _users(db)
    db.add_all(
        [
            ResumeDocument(user_id=1),
            ResumeDocument(user_id=1),
        ]
    )
    with __import__("pytest").raises(IntegrityError):
        db.commit()
    db.rollback()


def test_tracked_application_prevents_job_match_deletion():
    db = _session()
    _users(db)
    posting = JobPosting(id="posting", identity_key="url:protected", url_hash="protected")
    job = JobRecord(id="protected-job", user_id=1, posting=posting)
    db.add(job)
    db.flush()
    db.add(Application(id="application", user_id=1, job_id=job.id))
    db.commit()

    db.delete(job)
    with __import__("pytest").raises(IntegrityError):
        db.commit()
    db.rollback()
    assert db.get(Application, "application") is not None


def test_application_is_the_single_mutable_tailored_resume_source():
    db = _session()
    _users(db)
    run = AgentRun(id="resume-run", user_id=1, status="completed", kind="tailoring")
    app = Application(id="resume-app", user_id=1, tailored_run_id=run.id)
    db.add_all([run, app])
    db.flush()

    save_application_resume_latex(db, run.id, "first latex")
    save_application_resume_latex(
        db,
        run.id,
        "manually edited latex",
        manually_edited=True,
    )
    db.commit()

    saved = db.get(Application, app.id)
    assert saved.resume_latex == "manually edited latex"
    assert saved.manual_latex_saved is True
    assert saved.resume_updated_at is not None


def test_cross_user_tailored_run_is_rejected_by_database():
    db = _session()
    _users(db)
    db.add(AgentRun(id="owned-run", user_id=1, status="completed"))
    db.commit()
    db.add(Application(id="wrong-owner", user_id=2, tailored_run_id="owned-run"))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    else:
        raise AssertionError("cross-user tailored run was accepted")


def test_url_identity_and_event_sequences_are_stable():
    canonical_a, hash_a = _canonical_job_url(
        "HTTPS://Example.COM/jobs/1/?utm_source=email&ref=feed"
    )
    canonical_b, hash_b = _canonical_job_url("https://example.com/jobs/1")
    assert canonical_a == canonical_b
    assert hash_a == hash_b

    db = _session()
    _users(db)
    db.add(AgentRun(id="run", user_id=1, status="running"))
    db.commit()
    first = next_agent_event_sequence(db, "run")
    second = next_agent_event_sequence(db, "run")
    db.add_all(
        [
            AgentEvent(run_id="run", sequence=first, agent="a", status="running"),
            AgentEvent(run_id="run", sequence=second, agent="b", status="completed"),
        ]
    )
    db.commit()
    assert (first, second) == (0, 1)


def test_retention_prunes_transient_rows_but_keeps_tracked_work(monkeypatch):
    db = _session()
    _users(db)
    old = datetime.now(timezone.utc) - timedelta(days=400)
    transient_job = JobRecord(id="transient", user_id=1, url="https://x/transient", url_hash="t", updated_at=old)
    tracked_job = JobRecord(id="tracked", user_id=1, url="https://x/tracked", url_hash="k", updated_at=old)
    corpus_posting = JobPosting(
        id="shared-corpus-posting",
        identity_key="url:shared-corpus-posting",
        url_hash="shared-corpus-posting",
        title="Product Manager",
        company="Example",
        description="A live posting no user has saved yet.",
        created_at=old,
    )
    transient_run = AgentRun(id="transient-run", user_id=1, status="completed", updated_at=old)
    tracked_run = AgentRun(id="tracked-run", user_id=1, status="completed", updated_at=old)
    db.add_all(
        [
            transient_job,
            tracked_job,
            corpus_posting,
            transient_run,
            tracked_run,
        ]
    )
    db.flush()
    db.add(Application(id="app", user_id=1, job_id=tracked_job.id, tailored_run_id=tracked_run.id))
    db.add(AgentEvent(run_id=tracked_run.id, sequence=1, agent="writer", status="completed", created_at=old))
    db.add(AgentArtifact(run_id=tracked_run.id, name="trace", kind="json", data={"large": True}, updated_at=old))
    db.commit()
    transient_job_id = transient_job.id
    tracked_job_id = tracked_job.id
    transient_run_id = transient_run.id
    tracked_run_id = tracked_run.id
    corpus_posting_id = corpus_posting.id

    factory = sessionmaker(bind=db.get_bind(), autocommit=False, autoflush=False)
    monkeypatch.setattr(data_retention, "SessionLocal", factory)
    monkeypatch.setattr(
        data_retention,
        "get_settings",
        lambda: SimpleNamespace(
            data_retention_enabled=True,
            agent_trace_retention_days=1,
            agent_event_retention_days=1,
            agent_artifact_retention_days=1,
            agent_replay_artifact_retention_days=1,
            automated_run_retention_days=1,
            untracked_job_retention_days=1,
        ),
    )
    data_retention.run_data_retention(datetime.now(timezone.utc))

    db.expire_all()
    assert db.get(JobRecord, transient_job_id) is None
    assert db.get(AgentRun, transient_run_id) is None
    assert db.get(JobRecord, tracked_job_id) is not None
    assert db.get(AgentRun, tracked_run_id) is not None
    assert db.get(JobPosting, corpus_posting_id) is not None
    assert db.scalar(select(AgentEvent).where(AgentEvent.run_id == tracked_run_id)) is None
    assert db.scalar(select(AgentArtifact).where(AgentArtifact.run_id == tracked_run_id)) is None


def test_one_day_transient_cutoff_cannot_age_past_24_hours():
    now = datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc)

    cutoff = data_retention._transient_cutoff(now, 1)

    assert cutoff == now - timedelta(hours=18)
    assert now - cutoff + timedelta(hours=data_retention.RETENTION_SWEEP_HOURS) == timedelta(hours=24)

