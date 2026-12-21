from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.services.career_tools import get_recent_applications
from app.models.tables import AgentRun, Application, InterviewPrep, JobRecord

def _db():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for table in (Application.__table__, JobRecord.__table__, AgentRun.__table__, InterviewPrep.__table__):
        table.create(engine)
    return sessionmaker(bind=engine, autocommit=False, autoflush=False)()

def test_interview_application_never_falls_off_the_list_limit():
    db = _db()
    base = datetime(2026, 7, 1, tzinfo=timezone.utc)
    db.add(Application(id="old-interview", user_id=1, job_id=None, status="interview", created_at=base))
    for index in range(5):
        db.add(Application(id=f"new-{index}", user_id=1, job_id=None, status="interested",
                           created_at=base + timedelta(days=index + 1)))
    db.commit()

    listed = get_recent_applications(db, 1, limit=3)
    ids = [item["id"] for item in listed]

    assert "old-interview" in ids
    created = [item["created_at"] for item in listed]
    assert created == sorted(created, reverse=True)

def test_stored_status_is_never_rewritten_by_the_list_read():
    db = _db()
    db.add(Application(id="a1", user_id=1, job_id=None, status="interested", tailored_run_id="r1",
                       created_at=datetime(2026, 7, 1, tzinfo=timezone.utc)))
    db.add(AgentRun(id="r1", user_id=1, status="completed", kind="tailoring", company="", role_title="",
                    job_url="", input={}))
    db.commit()

    listed = get_recent_applications(db, 1)

    assert listed[0]["status"] == "interested"
    assert db.get(Application, "a1").status == "interested"
