

from __future__ import annotations

import os
from datetime import datetime, timezone

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

import pytest  # noqa: E402

from app.models.tables import (  # noqa: E402
    AgentArtifact,
    AgentRun,
    Application,
    InterviewPrep,
    JobPosting,
    JobRecord,
)

LONG_JD = "We need a data analyst. " * 400
LATEX = r"\documentclass{article}\begin{document}Sam\end{document}"


def _application(session, user_id, *, app_id="a1", description=LONG_JD, latex=LATEX,
                 status="applied", **columns):

    session.add(JobPosting(
        id=f"p-{app_id}", identity_key=f"url:{app_id}", title="Data Analyst",
        company="Acme", location="Toronto, ON", url=f"https://ex.com/{app_id}",
        source="greenhouse", description=description, salary_text="$90k-$110k",
    ))
    session.add(JobRecord(
        id=f"j-{app_id}", user_id=user_id, posting_id=f"p-{app_id}",
        status="applied", semantic_match=82.0, fit=True, fit_reason="Strong SQL overlap.",
    ))
    session.commit()
    application = Application(
        id=app_id, user_id=user_id, job_id=f"j-{app_id}", status=status,
        notes="Referred by Sam.", resume_latex=latex, **columns,
    )
    session.add(application)
    session.commit()
    return application


def _export(client, headers):
    response = client.get("/api/workspace/applications/export", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_the_whole_job_description_is_exported(client, db_sessions, register):

    headers, user_id = register("export@example.com")
    session = db_sessions()
    _application(session, user_id)
    session.close()

    body = _export(client, headers)

    assert body["applications"][0]["job"]["description"] == LONG_JD
    assert len(body["applications"][0]["job"]["description"]) > 600


def test_the_resume_latex_is_exported(client, db_sessions, register):

    headers, user_id = register("export@example.com")
    session = db_sessions()
    _application(session, user_id)
    session.close()

    body = _export(client, headers)

    assert body["applications"][0]["resume"]["latex"] == LATEX


def test_a_resume_from_before_it_moved_onto_the_application_still_exports(
    client, db_sessions, register
):

    headers, user_id = register("export@example.com")
    session = db_sessions()
    session.add(AgentRun(id="r1", user_id=user_id, kind="tailoring", status="succeeded"))
    session.commit()
    session.add(AgentArtifact(run_id="r1", name="resume_latex", data={"text": LATEX}))
    session.commit()
    _application(session, user_id, latex="", tailored_run_id="r1")
    session.close()

    body = _export(client, headers)

    assert body["applications"][0]["resume"]["latex"] == LATEX


def test_export_carries_interview_prep(client, db_sessions, register):
    headers, user_id = register("export@example.com")
    session = db_sessions()
    _application(session, user_id)
    session.add(InterviewPrep(
        user_id=user_id, application_id="a1", job_id="j-a1",
        pack={"questions": ["Why Acme?"]},
    ))
    session.commit()
    session.close()

    body = _export(client, headers)

    assert body["applications"][0]["interview_prep"]["pack"] == {"questions": ["Why Acme?"]}


def test_an_application_with_no_prep_says_so_rather_than_omitting_the_key(
    client, db_sessions, register
):

    headers, user_id = register("export@example.com")
    session = db_sessions()
    _application(session, user_id)
    session.close()

    body = _export(client, headers)

    assert body["applications"][0]["interview_prep"] is None


def test_skipped_postings_are_not_exported(client, db_sessions, register):

    headers, user_id = register("export@example.com")
    session = db_sessions()
    _application(session, user_id, app_id="kept")
    _application(session, user_id, app_id="passed", status="skip")
    session.close()

    body = _export(client, headers)

    assert [item["id"] for item in body["applications"]] == ["kept"]


def test_export_never_crosses_accounts(client, db_sessions, register):

    mine, my_id = register("mine@example.com")
    _theirs, their_id = register("theirs@example.com")
    session = db_sessions()
    _application(session, my_id, app_id="mine")
    _application(session, their_id, app_id="theirs")
    session.close()

    body = _export(client, mine)

    assert [item["id"] for item in body["applications"]] == ["mine"]
    assert body["account"]["email"] == "mine@example.com"


def test_export_is_not_read_as_an_application_id(client, db_sessions, register):

    headers, _ = register("export@example.com")

    body = _export(client, headers)

    assert body["export_version"] >= 1
    assert body["applications"] == []


def test_the_counts_describe_what_is_actually_in_the_file(client, db_sessions, register):

    headers, user_id = register("export@example.com")
    session = db_sessions()
    _application(session, user_id, app_id="full")
    _application(session, user_id, app_id="bare", description="", latex="")
    session.close()

    body = _export(client, headers)

    assert body["counts"] == {"applications": 2, "with_resume": 1, "with_description": 1}


def test_export_does_not_scale_its_query_count_with_applications(
    client, db_sessions, register
):

    from sqlalchemy import event

    headers, user_id = register("export@example.com")
    session = db_sessions()
    for i in range(12):
        _application(session, user_id, app_id=f"a{i}")
    session.close()

    counted = []
    probe = db_sessions()
    event.listen(probe.get_bind(), "before_cursor_execute",
                 lambda *a, **k: counted.append(1))
    from app.models.tables import User
    from app.services.applications.export import export_applications

    export_applications(probe, probe.get(User, user_id))
    probe.close()

    assert len(counted) <= 8, f"{len(counted)} queries for 12 applications"
