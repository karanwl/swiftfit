"""End-to-end graph exercise with an agent answering every issued MCP call."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest

from app.core.config import get_settings
from app.models.tables import AgentRun, ExternalTailoringStep, FINAL_RESUME_ARTIFACT, AgentArtifact, Application
from tests.test_assistant_connector import _call, _connect
from tests.test_external_tailoring import _job, _save_resume
from tests.test_simple_tailoring_pipeline import AUDIT_PASS, JOB_INTENT, POSITIONING_PLAN, SAMPLE_RESUME
from app.services.resumes.tailoring.stages import layout

@pytest.fixture
def connector(monkeypatch):
    monkeypatch.setattr(get_settings(), "allow_assistant_connector", True)

def test_graph_reaches_completed_artifact_without_backend_inference(client, connector, register, db_sessions, monkeypatch):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.career_tools.SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.profile.career_profile.SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.applications.tailoring.SessionLocal", db_sessions)
    monkeypatch.setattr(pipeline, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("backend inference")))
    monkeypatch.setattr(layout, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("backend inference")))
    owner, user_id = register("full-external@example.com")
    base = (
        "Taylor Candidate | taylor@example.com | Toronto, ON\n"
        "Operations Analyst at Acme (2022-Present), Toronto. Rebuilt the weekly reporting pack. "
        "Improved customer service reporting using Excel. " * 5
    )
    _save_resume(db_sessions, user_id, base)
    job_id = _job(db_sessions, user_id, title="Operations Analyst", description=(
        "Seeking an operations analyst who improves reporting, operational performance and tested process improvements. " * 3
    ))
    access = _connect(client, owner)["access_token"]
    state = _call(client, access, "start_agent_tailoring", job_id=job_id)
    initial_run_id = state["run_id"]
    seen = []
    answers = {
        "job_intent_analyzer": JOB_INTENT,
        "resume_positioning_planner": POSITIONING_PLAN,
        "plan_and_write_tailored_resume": SAMPLE_RESUME,
        "resume_polisher": SAMPLE_RESUME,
        "resume_filler": SAMPLE_RESUME,
        "resume_positioning_auditor": AUDIT_PASS,
        "resume_positioning_repair": SAMPLE_RESUME,
        "resume_writer_repair": SAMPLE_RESUME,
        "resume_schema_repair": SAMPLE_RESUME,
        "project_restore": SAMPLE_RESUME,
        "resume_exchange": SAMPLE_RESUME,
        "resume_headliner": {"name_skills": ["Excel"], "entries": []},
    }
    for _ in range(24):
        if state["status"] != "waiting_for_agent":
            break
        stage = state["current_stage"]
        seen.append(stage["agent"])
        assert stage["agent"] in answers, stage
        state = _call(
            client, access, "submit_agent_tailoring_stage", run_id=state["run_id"],
            version=stage["version"], output=copy.deepcopy(answers[stage["agent"]]),
        )
        if len(seen) == 1:
            # A different OAuth assistant takes over without any of the first
            # host's tool results in its conversation. The stage must be whole.
            access = _connect(client, owner)["access_token"]
            recovered = _call(client, access, "get_agent_tailoring_stage", run_id=initial_run_id)
            assert recovered["current_stage"]["version"] == state["current_stage"]["version"]
            assert "[[UNCHANGED " not in recovered["current_stage"]["request"]["prompt"]
            state = recovered
    assert state["status"] == "completed", (state, seen)
    assert "job_intent_analyzer" in seen and "resume_positioning_planner" in seen
    assert "plan_and_write_tailored_resume" in seen and "resume_polisher" in seen
    # Headlines are on by default, and the assistant writes them too.
    assert "resume_headliner" in seen
    with db_sessions() as db:
        run = db.get(AgentRun, state["run_id"])
        assert run.status == "completed" and run.attempts == 0
        assert db.query(AgentArtifact).filter_by(run_id=run.id, name=FINAL_RESUME_ARTIFACT).one().data
    assert state["resume_text"].strip() and state["pdf_url"] and state["docx_url"]
    pdf = client.get(urlparse(state["pdf_url"]).path)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    docx = client.get(urlparse(state["docx_url"]).path)
    assert docx.status_code == 200 and docx.content[:2] == b"PK"

    # Simulate a process crash between the durable terminal transition and
    # the application's promotion; the scheduler repairs the gap.
    from app.services.integrations.external_tailoring import reconcile_completed
    with db_sessions() as db:
        app = db.query(Application).filter_by(tailored_run_id=state["run_id"]).one()
        app.status = "interested"
        db.commit()
        assert reconcile_completed(db) == 1
        db.expire_all()
        assert db.query(Application).filter_by(tailored_run_id=state["run_id"]).one().status == "tailored"
        assert reconcile_completed(db) == 0


def test_consented_fallback_completes_same_run_through_provider_worker(
    client, connector, register, db_sessions, monkeypatch,
):
    from app.services.integrations import external_tailoring
    from app.services.resumes.tailoring import pipeline
    from app.services.runs import run_dispatch, work_queue
    from app.services.resumes.tailoring.stages import layout

    for path in (
        "app.services.integrations.external_tailoring.SessionLocal",
        "app.services.career_tools.SessionLocal",
        "app.services.profile.career_profile.SessionLocal",
        "app.services.applications.tailoring.SessionLocal",
    ):
        monkeypatch.setattr(path, db_sessions)
    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.db.SessionLocal", db_sessions)
    owner, user_id = register("fallback-full@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    started = _call(client, access, "start_agent_tailoring", job_id=job_id,
                    allow_backend_fallback=True)
    run_id = started["run_id"]
    # The assistant answered one stage before disconnecting. The fallback must
    # still finish the SAME run instead of leaving two applications or ledgers.
    advanced = _call(client, access, "submit_agent_tailoring_stage", run_id=run_id,
                     version=started["current_stage"]["version"], output=JOB_INTENT)
    assert advanced["status"] == "waiting_for_agent"
    with db_sessions() as db:
        step = db.get(ExternalTailoringStep, run_id)
        step.stage_deadline_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
        assert external_tailoring.expire_abandoned(db) == 1
        claimed = work_queue.claim(db, "fallback-full-worker", ["tailoring_external"])
        assert claimed and claimed.id == run_id

    answers = {
        "job_intent_analyzer": JOB_INTENT,
        "resume_positioning_planner": POSITIONING_PLAN,
        "plan_and_write_tailored_resume": SAMPLE_RESUME,
        "resume_polisher": SAMPLE_RESUME,
        "resume_filler": SAMPLE_RESUME,
        "resume_positioning_auditor": AUDIT_PASS,
        "resume_positioning_repair": SAMPLE_RESUME,
        "resume_writer_repair": SAMPLE_RESUME,
        "resume_schema_repair": SAMPLE_RESUME,
        "project_restore": SAMPLE_RESUME,
        "resume_exchange": SAMPLE_RESUME,
        "resume_headliner": {"name_skills": ["Excel"], "entries": []},
    }
    called = []
    def fake_model(**kw):
        agent = kw["system_message"].split("You are the ", 1)[1].split(" in an agentic", 1)[0]
        called.append((agent, kw["provider"]))
        return json.dumps(copy.deepcopy(answers[agent]))
    monkeypatch.setattr(layout, "generate_text", fake_model)
    monkeypatch.setattr(run_dispatch, "_config_for", lambda _user: {})
    with db_sessions() as db:
        run_dispatch.execute(db.get(AgentRun, run_id))
    with db_sessions() as db:
        run = db.get(AgentRun, run_id)
        assert run.status == "completed", run.error
        assert db.query(AgentArtifact).filter_by(run_id=run_id, name=FINAL_RESUME_ARTIFACT).one().data
    assert called and all(provider != "external_mcp" for _, provider in called)
    assert _call(client, access, "get_tailored_resume", run_id=run_id)["resume_text"].strip()
