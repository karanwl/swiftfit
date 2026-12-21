from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

from app.models.tables import AgentRun, Application, JobPosting, JobRecord  # noqa: E402

# THE RUN HAS TO NAME ITS JOB.
# A tailoring run stores the company and the role title as free text and
# nothing else, so the page that shows a finished resume could not say which
# saved job it belongs to — which is what "Mark as applied" on the tailor page
# needs before it can move a stage. The link is `Application.tailored_run_id`,
# and these read it back out through the endpoint the page already polls.


def _run(session, user_id, run_id="r1", *, status="completed"):
    session.add(AgentRun(
        id=run_id, user_id=user_id, kind="tailoring", status=status,
        company="Acme", role_title="Data Analyst", input={}, result={"latex": "x"},
    ))
    session.commit()


def _application(session, user_id, *, run_id="r1", job_id="j1", status="tailored"):
    # COMMITTED IN TWO STEPS. `applications` carries composite foreign keys to
    # both `jobs` and `agent_runs`; flushed together, SQLite is free to insert
    # the application first and refuse it.
    session.add(JobPosting(
        id="p1", identity_key="url:p1", title="Data Analyst", company="Acme",
        url="https://ex.com/p1", source="greenhouse", description="A job. " * 40,
    ))
    session.add(JobRecord(id=job_id, user_id=user_id, posting_id="p1", status="selected"))
    session.commit()
    session.add(Application(
        id="a1", user_id=user_id, job_id=job_id, status=status, tailored_run_id=run_id,
    ))
    session.commit()


def test_status_names_the_job_and_the_stage(client, register, db_sessions):
    headers, user_id = register("run-job@example.com")
    with db_sessions() as session:
        _run(session, user_id)
        _application(session, user_id)

    body = client.get("/api/agent/runs/r1/status", headers=headers).json()

    assert body["job_id"] == "j1"
    assert body["application_status"] == "tailored"


def test_an_applied_run_says_so(client, register, db_sessions):
    # What keeps the tailor page from offering to apply to a job that is
    # already out with an employer.
    headers, user_id = register("run-applied@example.com")
    with db_sessions() as session:
        _run(session, user_id)
        _application(session, user_id, status="applied")

    body = client.get("/api/agent/runs/r1/status", headers=headers).json()

    assert body["application_status"] == "applied"


def test_a_run_with_no_application_still_returns_its_resume(client, register, db_sessions):
    # LEFT JOIN, not inner. A run whose application was deleted loses the
    # controls that need a job id and nothing else — it must not 404, and it
    # must still carry the document.
    headers, user_id = register("run-orphan@example.com")
    with db_sessions() as session:
        _run(session, user_id)

    response = client.get("/api/agent/runs/r1/status", headers=headers)

    assert response.status_code == 200
    assert response.json()["job_id"] == ""
    assert response.json()["has_result"] is True


def test_a_poll_that_skips_the_result_still_names_the_job(client, register, db_sessions):
    # The page polls with `include_result=false` for the whole of a run, and
    # asks for the document once at the end. The job link has to survive both
    # column lists or the control appears a beat late.
    headers, user_id = register("run-poll@example.com")
    with db_sessions() as session:
        _run(session, user_id, status="running")
        _application(session, user_id, status="tailored")

    body = client.get(
        "/api/agent/runs/r1/status?include_result=false", headers=headers
    ).json()

    assert body["job_id"] == "j1"
    assert "result" not in body


# ── The other endpoint that describes the same run ───────────────────────────
#
# The tailor page caches the run under one key and writes EVERY mutation's
# response over it — saving the resume, the layout, the LaTeX, a revision. All
# of those answer with `get_run`, which had no application join, so an edit
# blanked `job_id` and "Mark as applied" vanished from a page whose whole
# purpose is to end in applying. Only a refetch brought it back.


def test_the_run_detail_names_the_job_too(client, register, db_sessions):
    headers, user_id = register("detail-job@example.com")
    with db_sessions() as session:
        _run(session, user_id)
        _application(session, user_id)

    body = client.get("/api/agent/runs/r1", headers=headers).json()

    assert body["job_id"] == "j1"
    assert body["application_status"] == "tailored"


def test_saving_an_edit_does_not_drop_the_job_link(client, register, db_sessions):
    """The reported bug, at the endpoint that caused it.

    The response to a save is what the page keeps; if it omits the link, the
    control disappears the moment somebody edits a word.
    """

    headers, user_id = register("save-keeps-job@example.com")
    with db_sessions() as session:
        _run(session, user_id)
        _application(session, user_id)

    saved = client.post(
        "/api/agent/runs/r1/resume",
        headers=headers,
        json={"resume": {"name": "Sam Rivera", "summary": "Edited."}},
    )

    assert saved.status_code == 200, saved.text
    assert saved.json()["job_id"] == "j1", "an edit blanked the job the resume was written for"
    assert saved.json()["application_status"] == "tailored"


def test_saving_a_layout_does_not_drop_the_job_link(client, register, db_sessions):
    # A LAYOUT SAVE NEEDS A STRUCTURED DOCUMENT to re-lay out — without the
    # artifact the endpoint refuses with a 400 and never reaches the serializer.
    from app.models.tables import AgentArtifact

    headers, user_id = register("layout-keeps-job@example.com")
    with db_sessions() as session:
        _run(session, user_id)
        _application(session, user_id)
        session.add(AgentArtifact(run_id="r1", name="final_resume", data={
            "name": "Sam Rivera",
            "summary": "An analyst.",
            "experience": [{"company": "Acme", "title": "Analyst", "bullets": ["Did a thing."]}],
            "skills": [{"label": "Data", "items": "SQL"}],
        }))
        session.commit()

    saved = client.post(
        "/api/agent/runs/r1/layout",
        headers=headers,
        json={"hidden_sections": ["skills"]},
    )

    assert saved.status_code == 200, saved.text
    assert saved.json()["job_id"] == "j1"


def test_the_two_descriptions_of_a_run_agree(client, register, db_sessions):
    """The guard that keeps this from happening again.

    Two endpoints describe one run and the client caches both under one key, so
    a field on one and not the other is a field that blinks.
    """

    headers, user_id = register("agree@example.com")
    with db_sessions() as session:
        _run(session, user_id)
        _application(session, user_id)

    status = client.get("/api/agent/runs/r1/status", headers=headers).json()
    detail = client.get("/api/agent/runs/r1", headers=headers).json()

    for key in ("job_id", "application_status", "file_role", "company"):
        assert key in detail and key in status, f"{key} is missing from one description"
        assert detail.get(key) == status.get(key), (
            f"{key} differs: detail={detail.get(key)!r} status={status.get(key)!r}"
        )


def test_a_run_with_no_application_reports_an_empty_link_not_a_missing_one(
    client, register, db_sessions
):
    # An absent key and an empty one read the same in Python and differently in
    # the client, which does `String(data?.job_id ?? "")` over a cache it
    # overwrites wholesale. The key has to be there.
    headers, user_id = register("detail-orphan@example.com")
    with db_sessions() as session:
        _run(session, user_id)

    body = client.get("/api/agent/runs/r1", headers=headers).json()

    assert body["job_id"] == ""
    assert body["application_status"] == ""


# NOT TESTED, BECAUSE THE SCHEMA FORBIDS IT: an application belonging to one
# user cannot name another user's run. `applications` carries a COMPOSITE
# foreign key on (tailored_run_id, user_id) into `agent_runs`, so the insert is
# refused. The user filter in `application_link` mirrors that constraint rather
# than guarding a case that can occur.
