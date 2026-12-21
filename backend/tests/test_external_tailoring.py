"""Real HTTP and MCP handoffs for the graph's externally executed model calls."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import uuid

import pytest

from app.core.config import get_settings
from app.models.tables import AgentRun, ExternalTailoringStep, JobPosting, JobRecord
from app.services.integrations.external_tailoring import KIND
from tests.test_assistant_connector import _call, _connect
from tests.test_simple_tailoring_pipeline import AUDIT_PASS, JOB_INTENT, POSITIONING_PLAN, SAMPLE_RESUME
from app.services.resumes.tailoring.stages import layout

@pytest.fixture
def connector(monkeypatch):
    monkeypatch.setattr(get_settings(), "allow_assistant_connector", True)


RESUME = (
    "Jordan Doe | jordan@example.com\n"
    "Senior Data Analyst, Example Logistics, 2020-2025. "
    "Built reporting for the logistics team using SQL, dbt and Power BI. "
    "Designed warehouse data validation and automated dashboards. " * 3
)


def _job(db_sessions, user_id, *, title="Analytics Engineer", description=""):
    with db_sessions() as db:
        posting = JobPosting(
            id=uuid.uuid4().hex, identity_key=uuid.uuid4().hex, source="manual",
            title=title, company="Example Co", url=f"https://example.com/jobs/{uuid.uuid4().hex}",
            description=description or ("Build SQL and dbt warehouse models, test data quality and support dashboards. " * 3),
        )
        db.add(posting)
        db.flush()
        job = JobRecord(id=uuid.uuid4().hex, user_id=user_id, posting_id=posting.id, status="found")
        db.add(job)
        db.commit()
        return job.id


def _save_resume(db_sessions, user_id, text=RESUME):
    from app.services.resumes.normalized_storage import save_resume_source
    with db_sessions() as db:
        save_resume_source(db, user_id, text)
        db.commit()


def test_optional_schema_repair_pauses_instead_of_coercing_without_agent():
    from app.services.resumes.tailoring.pipeline import ExternalStagePending, enforce_final_schema

    class Runtime:
        run_id = "schema-repair-probe"
        def event(self, *_args, **_kwargs):
            pass
        def call_json_cached(self, *_args, **_kwargs):
            raise ExternalStagePending(self.run_id)

    with pytest.raises(ExternalStagePending):
        enforce_final_schema(Runtime(), {"resume": {}}, custom=False)


def test_mcp_external_run_persists_and_fences_stale_answers(client, connector, register, db_sessions, monkeypatch):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app import db as app_db

    monkeypatch.setattr(app_db, "SessionLocal", db_sessions)
    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    monkeypatch.setattr(pipeline, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("backend model called")))
    monkeypatch.setattr(layout, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("backend model called")))
    headers, user_id = register("external-agent@example.com")
    job_id = _job(db_sessions, user_id)
    _save_resume(db_sessions, user_id)
    access = _connect(client, headers)["access_token"]

    started = _call(client, access, "start_agent_tailoring", job_id=job_id)
    assert started["status"] == "waiting_for_agent"
    assert started["current_stage"]["agent"] == "job_intent_analyzer"
    assert started["stage_map"][-1]["executed_by"] == "SwiftFit"
    run_id = started["run_id"]
    with db_sessions() as db:
        run = db.get(AgentRun, run_id)
        assert run.kind == KIND and run.status == "running" and run.attempts == 0
        assert db.get(ExternalTailoringStep, run_id).version == 1

    assert _call(client, access, "get_agent_tailoring_stage", run_id=run_id)["current_stage"] == started["current_stage"]
    assert started["current_stage"]["expires_at"]
    from app.services.runs.work_queue import reclaim_orphans
    with db_sessions() as db:
        run = db.get(AgentRun, run_id)
        run.updated_at = datetime.now(timezone.utc) - timedelta(hours=1)
        db.commit()
        assert reclaim_orphans(db) == 0
        assert db.get(AgentRun, run_id).status == "running"
    wrong = client.post(f"/api/agent/runs/{run_id}/external", headers=headers, json={"version": 2, "output": {"hello": "world"}})
    assert wrong.status_code == 409
    # A valid JSON object is accepted at the transport boundary; the graph's
    # required-contract gate, not the assistant, decides if it is sufficient.
    response = client.post(
        f"/api/agent/runs/{run_id}/external", headers=headers,
        json={"version": 1, "output": {"header_title": "Analytics Engineer"}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] != "completed"
    # A rejected answer is a newly issued (versioned) correction stage.
    first_deadline = datetime.fromisoformat(started["current_stage"]["expires_at"])
    corrected_deadline = datetime.fromisoformat(response.json()["current_stage"]["expires_at"])
    assert corrected_deadline > first_deadline
    with db_sessions() as db:
        assert db.get(AgentRun, run_id).attempts == 0

    corrected = _call(
        client, access, "submit_agent_tailoring_stage", run_id=run_id,
        version=response.json()["current_stage"]["version"], output=JOB_INTENT,
    )
    assert corrected["current_stage"]["agent"] == "resume_positioning_planner"
    assert corrected["current_stage"]["version"] == 3
    assert datetime.fromisoformat(corrected["current_stage"]["expires_at"]) > corrected_deadline
    repeated = client.post(
        f"/api/agent/runs/{run_id}/external", headers=headers,
        json={"version": 2, "output": JOB_INTENT},
    )
    assert repeated.status_code == 200
    assert repeated.json()["current_stage"] == corrected["current_stage"]
    planned = client.post(
        f"/api/agent/runs/{run_id}/external", headers=headers,
        json={"version": 3, "output": POSITIONING_PLAN},
    )
    assert planned.status_code == 200, planned.text
    assert planned.json()["current_stage"]["agent"] == "plan_and_write_tailored_resume"
    drafted = client.post(
        f"/api/agent/runs/{run_id}/external", headers=headers,
        json={"version": planned.json()["current_stage"]["version"], "output": SAMPLE_RESUME},
    )
    assert drafted.status_code == 200, drafted.text
    assert drafted.json()["status"] == "waiting_for_agent"
    assert drafted.json()["current_stage"]["agent"] in {
        "resume_polisher", "resume_writer_repair", "resume_schema_repair",
    }


def test_crashed_replay_resumes_from_persisted_answer(
    client, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    owner, user_id = register("crash-replay-agent@example.com")
    _save_resume(db_sessions, user_id)
    started = client.post("/api/agent/runs/external/start", headers=owner,
                          json={"job_id": _job(db_sessions, user_id)})
    assert started.status_code == 200, started.text
    run_id = started.json()["run_id"]
    original = pipeline.run_agentic_resume_workflow

    class SimulatedProcessDeath(BaseException):
        pass

    def die_after_answer_persisted(_run_id, _payload):
        raise SimulatedProcessDeath()

    monkeypatch.setattr(pipeline, "run_agentic_resume_workflow", die_after_answer_persisted)
    from app.services.integrations import external_tailoring
    # Invoke the service directly for the simulated process death: propagating
    # BaseException through an ASGI TestClient kills its event-loop portal.
    with pytest.raises(SimulatedProcessDeath), db_sessions() as db:
        external_tailoring.submit(db, run_id, user_id, 1, JOB_INTENT)
    with db_sessions() as db:
        step = db.get(ExternalTailoringStep, run_id)
        assert step.phase == "advancing" and step.version == 1
        step.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    monkeypatch.setattr(pipeline, "run_agentic_resume_workflow", original)
    resumed = client.get(f"/api/agent/runs/{run_id}/external", headers=owner)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["current_stage"]["agent"] == "resume_positioning_planner"
    assert resumed.json()["current_stage"]["version"] == 2
    with db_sessions() as db:
        assert db.get(AgentRun, run_id).attempts == 0


def test_pasted_link_uses_agent_executed_path_without_backend_model(
    client, connector, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    monkeypatch.setattr(pipeline, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("backend model called")))
    monkeypatch.setattr(layout, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("backend model called")))
    owner, user_id = register("external-link-agent@example.com")
    _save_resume(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    saved = _call(
        client, access, "save_external_job",
        url="https://example.com/careers/analyst", title="Analytics Engineer", company="Example Co",
        job_description="Build SQL and dbt warehouse models and validate dashboards for operations teams. " * 3,
    )
    started = _call(client, access, "start_agent_tailoring", job_id=saved["job_id"])
    assert started["status"] == "waiting_for_agent"
    assert started["current_stage"]["agent"] == "job_intent_analyzer"
    with db_sessions() as db:
        run = db.get(AgentRun, started["run_id"])
        assert run.kind == KIND and run.job_url == "https://example.com/careers/analyst"
        assert run.attempts == 0


def test_concurrent_stage_submissions_have_one_winner(client, register, db_sessions, monkeypatch):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    owner, user_id = register("racing-agent@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    started = client.post("/api/agent/runs/external/start", headers=owner, json={"job_id": job_id})
    assert started.status_code == 200, started.text
    run_id = started.json()["run_id"]

    def submit(value):
        return client.post(f"/api/agent/runs/{run_id}/external", headers=owner,
                           json={"version": 1, "output": {"header_title": value}})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, ["First", "Second"]))
    assert sorted(response.status_code for response in responses) == [200, 409]
    with db_sessions() as db:
        step = db.get(ExternalTailoringStep, run_id)
        assert step.phase == "waiting" and step.version == 2
        assert step.prior_version == 1
        assert db.get(AgentRun, run_id).attempts == 0


def test_abandoned_wait_expires_without_consuming_a_worker(client, register, db_sessions, monkeypatch):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app.services.integrations.external_tailoring import expire_abandoned
    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    owner, user_id = register("abandoned-agent@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    started = client.post("/api/agent/runs/external/start", headers=owner, json={"job_id": job_id})
    assert started.status_code == 200, started.text
    run_id = started.json()["run_id"]
    with db_sessions() as db:
        step = db.get(ExternalTailoringStep, run_id)
        deadline = step.stage_deadline_at.replace(tzinfo=timezone.utc) if step.stage_deadline_at.tzinfo is None else step.stage_deadline_at
        assert timedelta(minutes=9, seconds=50) < deadline - datetime.now(timezone.utc) <= timedelta(minutes=10)
        assert step.stage_issued_at is not None
        step.stage_deadline_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
        assert expire_abandoned(db) == 1
        assert expire_abandoned(db) == 0
        assert db.get(AgentRun, run_id).status == "failed"
        assert db.get(AgentRun, run_id).attempts == 0
    assert client.post(f"/api/agent/runs/{run_id}/external", headers=owner,
                       json={"version": 1, "output": JOB_INTENT}).status_code == 409


def test_consented_abandoned_stage_transfers_once_to_backend_worker(
    client, connector, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.runs import run_dispatch, work_queue
    from app.services.integrations import external_tailoring
    from app.services.resumes.tailoring.stages import layout

    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr(external_tailoring, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.db.SessionLocal", db_sessions)
    owner, user_id = register("fallback-agent@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    started = _call(client, access, "start_agent_tailoring", job_id=job_id,
                    allow_backend_fallback=True)
    run_id = started["run_id"]
    assert "model worker" in started["message"]
    with db_sessions() as db:
        step = db.get(ExternalTailoringStep, run_id)
        step.stage_deadline_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
        assert external_tailoring.expire_abandoned(db) == 1
        assert external_tailoring.expire_abandoned(db) == 0
        run = db.get(AgentRun, run_id)
        assert run.kind == KIND and run.status == "queued"
        assert run.input["_allow_backend_fallback"] is True
        assert run.input["_backend_fallback_active"] is True
        assert run.deadline_at is not None
        assert db.get(ExternalTailoringStep, run_id).phase == "transferred"
    # The old assistant cannot submit, renew or take over the worker's job.
    assert client.post(f"/api/agent/runs/{run_id}/external", headers=owner,
                       json={"version": 1, "output": JOB_INTENT}).status_code == 409
    assert client.post(f"/api/agent/runs/{run_id}/external/heartbeat", headers=owner,
                       json={"version": 1}).status_code == 409
    assert "model worker" in _call(client, access, "get_agent_tailoring_stage", run_id=run_id)["message"]
    with db_sessions() as db:
        claimed = work_queue.claim(db, "fallback-worker", [KIND])
        assert claimed is not None and claimed.id == run_id
        assert claimed.status == "running" and claimed.claimed_by == "fallback-worker"
    invoked = []
    def completed(_run_id, payload):
        invoked.append((_run_id, payload.job_description, payload.llm_config))
        with db_sessions() as db:
            db.get(AgentRun, _run_id).status = "completed"
            db.commit()
    monkeypatch.setattr(pipeline, "run_agentic_resume_workflow", completed)
    monkeypatch.setattr(run_dispatch, "_config_for", lambda _user_id: {
        "tier": "standard", "provider": "openai", "apiKeys": {"openai": "personal-key"},
        "taskModels": {"resume_tailoring": {"provider": "openai", "model": "user-model"}},
    })
    with db_sessions() as db:
        run_dispatch.execute(db.get(AgentRun, run_id))
    assert invoked and invoked[0][0] == run_id
    assert invoked[0][2] == {"tier": "standard"}  # No personal key or provider override.
    assert client.get(f"/api/agent/runs/{run_id}/status", headers=owner).json()["status"] == "completed"


def test_expiry_never_kills_a_graph_replay_that_has_accepted_an_answer(
    client, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app.services.integrations.external_tailoring import expire_abandoned

    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    owner, user_id = register("replay-not-stage-timeout@example.com")
    _save_resume(db_sessions, user_id)
    run_id = client.post("/api/agent/runs/external/start", headers=owner,
                         json={"job_id": _job(db_sessions, user_id)}).json()["run_id"]
    with db_sessions() as db:
        step = db.get(ExternalTailoringStep, run_id)
        step.phase = "advancing"
        step.stage_deadline_at = datetime.now(timezone.utc) - timedelta(hours=1)
        step.lease_until = datetime.now(timezone.utc) + timedelta(minutes=5)
        db.commit()
        assert expire_abandoned(db) == 0
        assert db.get(AgentRun, run_id).status == "running"


def test_same_job_start_cannot_silently_change_fallback_consent(
    client, connector, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.integrations import external_tailoring
    from app.services.resumes.tailoring.stages import layout

    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr(external_tailoring, "SessionLocal", db_sessions)
    owner, user_id = register("fallback-consent-change@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    started = _call(client, access, "start_agent_tailoring", job_id=job_id)
    assert _call(client, access, "start_agent_tailoring", job_id=job_id)["run_id"] == started["run_id"]
    refused = client.post("/api/agent/runs/external/start", headers=owner,
                          json={"job_id": job_id, "allow_backend_fallback": True})
    assert refused.status_code == 409 and "consent choice" in refused.text
    with db_sessions() as db:
        assert db.get(AgentRun, started["run_id"]).input["_allow_backend_fallback"] is False
    _call(client, access, "cancel_agent_tailoring_run", run_id=started["run_id"])
    consented = _call(client, access, "start_agent_tailoring", job_id=job_id,
                      allow_backend_fallback=True)
    opt_out = client.post("/api/agent/runs/external/start", headers=owner,
                          json={"job_id": job_id, "allow_backend_fallback": False})
    assert opt_out.status_code == 409 and "consent choice" in opt_out.text
    with db_sessions() as db:
        assert db.get(AgentRun, consented["run_id"]).input["_allow_backend_fallback"] is True


def test_cancel_after_fallback_handoff_prevents_provider_claim(
    client, connector, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.integrations import external_tailoring
    from app.services.resumes.tailoring.stages import layout
    from app.services.runs import work_queue

    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr(external_tailoring, "SessionLocal", db_sessions)
    owner, user_id = register("fallback-cancel@example.com")
    _save_resume(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    started = _call(client, access, "start_agent_tailoring",
                    job_id=_job(db_sessions, user_id), allow_backend_fallback=True)
    run_id = started["run_id"]
    with db_sessions() as db:
        db.get(ExternalTailoringStep, run_id).stage_deadline_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
        assert external_tailoring.expire_abandoned(db) == 1
    cancelled = _call(client, access, "cancel_agent_tailoring_run", run_id=run_id)
    assert cancelled["status"] == "cancelled"
    with db_sessions() as db:
        assert work_queue.claim(db, "late-worker", [KIND]) is None
        assert db.get(AgentRun, run_id).status == "cancelled"


def test_scheduler_recovers_an_expired_advancing_lease_without_an_agent_read(
    client, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.integrations import external_tailoring
    from app.services.resumes.tailoring.stages import layout
    from app.services.runs import scheduler

    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr(external_tailoring, "SessionLocal", db_sessions)
    monkeypatch.setattr(scheduler, "SessionLocal", db_sessions)
    owner, user_id = register("replay-watchdog@example.com")
    _save_resume(db_sessions, user_id)
    run_id = client.post("/api/agent/runs/external/start", headers=owner,
                         json={"job_id": _job(db_sessions, user_id)}).json()["run_id"]
    with db_sessions() as db:
        step = db.get(ExternalTailoringStep, run_id)
        step.phase = "advancing"
        step.lease_token = "dead-driver"
        step.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        step.stage_deadline_at = None
        db.commit()
    observed = []
    def recovered(_id, token):
        observed.append((_id, token))
        with db_sessions() as db:
            step = db.get(ExternalTailoringStep, _id)
            assert step.phase == "advancing" and step.lease_token == token
            step.phase = "waiting"
            step.lease_token = ""
            step.lease_until = None
            step.stage_deadline_at = datetime.now(timezone.utc) + timedelta(minutes=10)
            db.commit()
    monkeypatch.setattr(external_tailoring, "drive", recovered)
    with db_sessions() as db:
        assert external_tailoring.recover_abandoned_replays(db) == 1
        assert external_tailoring.recover_abandoned_replays(db) == 0
    assert observed and observed[0][0] == run_id and observed[0][1] != "dead-driver"


def test_unrecoverable_advancing_replay_reaches_terminal_failure(
    client, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.integrations import external_tailoring
    from app.services.resumes.tailoring.stages import layout

    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr(external_tailoring, "SessionLocal", db_sessions)
    owner, user_id = register("replay-terminal@example.com")
    _save_resume(db_sessions, user_id)
    run_id = client.post("/api/agent/runs/external/start", headers=owner,
                         json={"job_id": _job(db_sessions, user_id)}).json()["run_id"]
    with db_sessions() as db:
        step = db.get(ExternalTailoringStep, run_id)
        step.phase = "advancing"
        step.lease_token = "crashed-driver"
        step.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.get(AgentRun, run_id).attempts = 5
        db.commit()
        assert external_tailoring.recover_abandoned_replays(db) == 1
        assert external_tailoring.recover_abandoned_replays(db) == 0
        assert db.get(AgentRun, run_id).status == "failed"
        assert db.get(ExternalTailoringStep, run_id).phase == "failed"


def test_scheduler_wakes_for_the_next_pending_agent_stage(
    client, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app.services.runs import scheduler

    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    monkeypatch.setattr(scheduler, "SessionLocal", db_sessions)
    owner, user_id = register("stage-scheduler@example.com")
    _save_resume(db_sessions, user_id)
    started = client.post("/api/agent/runs/external/start", headers=owner,
                          json={"job_id": _job(db_sessions, user_id)}).json()
    now = datetime.now(timezone.utc)
    from app.models.tables import SchedulerLease
    with db_sessions() as db:
        db.get(ExternalTailoringStep, started["run_id"]).stage_deadline_at = now + timedelta(seconds=100)
        db.merge(SchedulerLease(name="data_retention", lease_until=now + timedelta(hours=1)))
        db.commit()
    wake = scheduler._next_scheduler_wake(now)
    assert timedelta(seconds=95) < wake - now < timedelta(seconds=105)


def test_stage_read_renews_idle_window_and_late_answer_cannot_restart_it(
    client, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    owner, user_id = register("stage-deadline@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    started = client.post("/api/agent/runs/external/start", headers=owner, json={"job_id": job_id}).json()
    run_id = started["run_id"]
    assert started["current_stage"]["hard_expires_at"]
    with db_sessions() as db:
        step = db.get(ExternalTailoringStep, run_id)
        step.stage_deadline_at = datetime.now(timezone.utc) + timedelta(seconds=20)
        db.commit()
    # A read is a sign of life: the idle window is renewed.
    read = client.get(f"/api/agent/runs/{run_id}/external", headers=owner)
    assert read.status_code == 200
    renewed = datetime.fromisoformat(read.json()["current_stage"]["expires_at"])
    assert renewed > datetime.now(timezone.utc) + timedelta(minutes=9)
    # An overdue stage is never revived, by a read or by a late answer.
    with db_sessions() as db:
        step = db.get(ExternalTailoringStep, run_id)
        step.stage_deadline_at = datetime.now(timezone.utc) - timedelta(microseconds=1)
        db.commit()
    refused = client.post(f"/api/agent/runs/{run_id}/external", headers=owner,
                          json={"version": 1, "output": JOB_INTENT})
    assert refused.status_code == 409
    assert "stopped working" in client.get(f"/api/agent/runs/{run_id}/external", headers=owner).json()["message"]
    with db_sessions() as db:
        assert db.get(AgentRun, run_id).status == "failed"
        assert db.get(ExternalTailoringStep, run_id).phase == "failed"
    restarted = client.post("/api/agent/runs/external/start", headers=owner, json={"job_id": job_id})
    assert restarted.status_code == 200, restarted.text
    assert restarted.json()["run_id"] != run_id


def test_heartbeat_renews_but_never_past_the_hard_deadline(
    client, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app.services.integrations.external_tailoring import STAGE_MAX_DURATION

    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    owner, user_id = register("stage-heartbeat@example.com")
    _save_resume(db_sessions, user_id)
    run_id = client.post("/api/agent/runs/external/start", headers=owner,
                         json={"job_id": _job(db_sessions, user_id)}).json()["run_id"]
    now = datetime.now(timezone.utc)
    with db_sessions() as db:
        step = db.get(ExternalTailoringStep, run_id)
        step.stage_deadline_at = now + timedelta(seconds=30)
        db.commit()
    beat = client.post(f"/api/agent/runs/{run_id}/external/heartbeat", headers=owner, json={"version": 1})
    assert beat.status_code == 200, beat.text
    assert datetime.fromisoformat(beat.json()["expires_at"]) > now + timedelta(minutes=9)
    # Near the hard cap, a renewal stops at the cap.
    with db_sessions() as db:
        step = db.get(ExternalTailoringStep, run_id)
        step.stage_issued_at = now - STAGE_MAX_DURATION + timedelta(minutes=3)
        step.stage_deadline_at = now + timedelta(seconds=30)
        db.commit()
    capped = client.post(f"/api/agent/runs/{run_id}/external/heartbeat", headers=owner, json={"version": 1}).json()
    hard = datetime.fromisoformat(capped["hard_expires_at"])
    assert datetime.fromisoformat(capped["expires_at"]) == hard
    assert hard < now + timedelta(minutes=4)
    # A stale version cannot renew the stage that replaced it.
    stale = client.post(f"/api/agent/runs/{run_id}/external/heartbeat", headers=owner, json={"version": 2})
    assert stale.status_code == 409


def test_cancel_during_rejected_stage_finishes_instead_of_trapping_run(
    client, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app.services.runs import run_state
    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    owner, user_id = register("cancel-rejected-agent@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    started = client.post("/api/agent/runs/external/start", headers=owner, json={"job_id": job_id})
    assert started.status_code == 200, started.text
    run_id = started.json()["run_id"]

    def cancel_during_graph(_run_id, _payload):
        with db_sessions() as db:
            assert run_state.request_cancel(db, _run_id) == "cancelled"
        raise pipeline.RetryableTailoringStageError("job_intent_analyzer", "incomplete_contract")

    monkeypatch.setattr(pipeline, "run_agentic_resume_workflow", cancel_during_graph)
    response = client.post(f"/api/agent/runs/{run_id}/external", headers=owner,
                           json={"version": 1, "output": {"header_title": "incomplete"}})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"
    with db_sessions() as db:
        assert db.get(ExternalTailoringStep, run_id).phase == "cancelled"
        assert db.get(AgentRun, run_id).status == "cancelled"
    assert client.post(f"/api/agent/runs/{run_id}/external", headers=owner,
                       json={"version": 1, "output": JOB_INTENT}).status_code == 409


def test_external_stage_owner_and_cancel(client, register, db_sessions, monkeypatch):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    owner, user_id = register("owner-agent@example.com")
    other, _ = register("other-agent@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    started = client.post("/api/agent/runs/external/start", headers=owner, json={"job_id": job_id})
    assert started.status_code == 200, started.text
    run_id = started.json()["run_id"]
    assert client.get(f"/api/agent/runs/{run_id}/external", headers=other).status_code == 404
    assert client.post(f"/api/agent/runs/{run_id}/external", headers=other,
                       json={"version": 1, "output": {"a": 1}}).status_code == 404
    cancelled = client.post(f"/api/agent/runs/{run_id}/cancel", headers=owner)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    refused = client.post(f"/api/agent/runs/{run_id}/external", headers=owner,
                          json={"version": 1, "output": {"a": 1}})
    assert refused.status_code == 409


def test_another_oauth_assistant_discovers_and_continues_same_run(
    client, connector, register, db_sessions, monkeypatch,
):
    """A new OAuth client has none of the first client's prompt history."""
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app.services.integrations import external_transport

    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    monkeypatch.setattr(pipeline, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("backend inference")))
    monkeypatch.setattr(layout, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("backend inference")))
    owner, user_id = register("takeover@example.com")
    outsider, _ = register("takeover-outsider@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    first = _connect(client, owner)
    second = _connect(client, owner)
    assert first["client_id"] != second["client_id"]
    started = _call(client, first["access_token"], "start_agent_tailoring", job_id=job_id)
    run_id = started["run_id"]
    advanced = _call(client, first["access_token"], "submit_agent_tailoring_stage",
                     run_id=run_id, version=1, output=JOB_INTENT)
    assert advanced["current_stage"]["version"] == 2
    assert external_transport.MARKER_PREFIX in advanced["current_stage"]["request"]["prompt"]

    # No run ID was communicated: the second OAuth client finds the account's
    # pending run rather than having to start a duplicate or use the first token.
    available = _call(client, second["access_token"], "list_agent_tailoring_runs")
    assert any(row["id"] == run_id for row in available["runs"])
    stranger = _connect(client, outsider)["access_token"]
    assert all(row["id"] != run_id for row in _call(client, stranger, "list_agent_tailoring_runs")["runs"])
    assert client.get(f"/api/agent/runs/{run_id}/external", headers=outsider).status_code == 404

    recovered = _call(client, second["access_token"], "get_agent_tailoring_stage", run_id=run_id)
    assert recovered["current_stage"]["version"] == 2
    assert external_transport.MARKER_PREFIX not in recovered["current_stage"]["request"]["prompt"]
    # Starting for the same saved job is also a full-context takeover, not a
    # fresh run or a reference to the first assistant's private conversation.
    reused = _call(client, second["access_token"], "start_agent_tailoring", job_id=job_id)
    assert reused["run_id"] == run_id
    assert reused["current_stage"] == recovered["current_stage"]
    next_stage = _call(client, second["access_token"], "submit_agent_tailoring_stage",
                       run_id=run_id, version=2, output=POSITIONING_PLAN)
    assert next_stage["current_stage"]["version"] == 3
    assert next_stage["current_stage"]["agent"] == "plan_and_write_tailored_resume"
    assert client.post(f"/api/agent/runs/{run_id}/external", headers=owner,
                       json={"version": 2, "output": {"stale": True}}).status_code == 409
    with db_sessions() as db:
        assert db.get(AgentRun, run_id).kind == KIND
        assert db.get(AgentRun, run_id).attempts == 0
