"""The agentic writer gate: thin or resubmitted drafts go back, at most twice.

Measured 2026-10-17: one connected assistant submitted a word-for-word
identical 3+3-bullet draft to three different jobs. See `agentic_gate`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models.tables import AgentArtifact, AgentRun, AgentRunCheckpoint
from app.services.resumes.tailoring.stages import agentic_gate as G
from app.services.resumes.tailoring.stages.layout import RetryableTailoringStageError
from tests.test_agentic_depth_floors import BASE, PLAN

KEY = "writer-key"


class FakeRuntime:
    def __init__(self, sessions, run_id, external=True):
        self.sessions, self.run_id, self.external_executor = sessions, run_id, external
        self.shape = None
        self.events: list[tuple[str, str, str]] = []

    def _cached_call_plan(self, agent, stable, variable):
        return {"key": KEY}

    def artifact(self, name, data, kind="json"):
        with self.sessions() as db:
            row = db.query(AgentArtifact).filter_by(run_id=self.run_id, name=name).one_or_none()
            if row:
                row.data = data
            else:
                db.add(AgentArtifact(run_id=self.run_id, name=name, kind=kind, data=data))
            db.commit()
        return data

    def event(self, agent, status, message, data=None):
        self.events.append((agent, status, message))


def _draft(acme: int, beta: int = 2, project: int = 2, offset: int = 0) -> dict:
    return {"resume": {
        "experience": [
            {"company": "Acme Corp", "title": "Senior Engineer",
             "bullets": [f"Acme contribution number {i + offset} for this posting." for i in range(acme)]},
            {"company": "Beta Inc", "title": "Engineer",
             "bullets": [f"Beta contribution number {i + offset} for this posting." for i in range(beta)]},
        ],
        "projects": {"items": [
            {"name": "Route Planner", "bullets": [f"Route planner detail {i + offset}." for i in range(project)]},
        ]},
    }}


@pytest.fixture
def run(db_sessions, register, monkeypatch):
    monkeypatch.setattr(G._layout, "SessionLocal", db_sessions)
    _, user_id = register("agentic-gate@example.com")

    def make(company: str, *, role_title: str = "Engineer", answered: bool = True) -> str:
        import uuid
        run_id = uuid.uuid4().hex
        with db_sessions() as db:
            db.add(AgentRun(id=run_id, user_id=user_id, kind="tailoring_external", status="running",
                            company=company, role_title=role_title, job_url=f"https://jobs/{company}"))
            if answered:
                db.add(AgentRunCheckpoint(run_id=run_id, step_key=KEY, agent=G.WRITER_AGENT, data={"output": {}}))
            db.commit()
        return run_id

    return make


def test_a_thin_draft_is_sent_back_twice_then_accepted(db_sessions, run):
    runtime = FakeRuntime(db_sessions, run("Acme Jobs"))
    state = {"base_resume": BASE}
    for attempt in (1, 2):
        with pytest.raises(RetryableTailoringStageError) as raised:
            G.enforce(runtime, state, _draft(acme=3), PLAN, "s", "v")
        assert raised.value.reason == "draft_below_depth_floor"
        assert "Acme Corp has 3, needs at least 5" in raised.value.feedback
    # Bounded: the third thin answer is accepted and the run continues.
    G.enforce(runtime, state, _draft(acme=3), PLAN, "s", "v")
    assert "continuing with it" in runtime.events[-1][2]
    # Stable on replay: an accepted key is never re-judged.
    G.enforce(runtime, state, _draft(acme=0), PLAN, "s", "v")


def test_a_draft_meeting_the_floors_passes_first_time(db_sessions, run):
    runtime = FakeRuntime(db_sessions, run("Acme Jobs"))
    G.enforce(runtime, {"base_resume": BASE}, _draft(acme=5), PLAN, "s", "v")
    assert not runtime.events


def test_another_jobs_draft_resubmitted_is_sent_back(db_sessions, run):
    first = run("Justworks", answered=False)
    with db_sessions() as db:
        db.add(AgentArtifact(run_id=first, name="draft_resume", data=_draft(acme=5)["resume"]))
        db.commit()
    runtime = FakeRuntime(db_sessions, run("Affirm"))
    with pytest.raises(RetryableTailoringStageError) as raised:
        G.enforce(runtime, {"base_resume": BASE}, _draft(acme=5), PLAN, "s", "v")
    assert raised.value.reason == "draft_resubmitted_from_another_job"
    assert "identical to the draft you submitted" in raised.value.feedback and "Justworks" in raised.value.feedback
    # A genuinely different draft for the same plan passes.
    G.enforce(runtime, {"base_resume": BASE}, _draft(acme=5, offset=50), PLAN, "s", "v")


def test_a_sibling_draft_written_after_this_answer_never_counts(db_sessions, run):
    runtime = FakeRuntime(db_sessions, run("Affirm"))
    later = run("Justworks", answered=False)
    with db_sessions() as db:
        db.add(AgentArtifact(run_id=later, name="draft_resume", data=_draft(acme=5)["resume"],
                             created_at=datetime.now(timezone.utc) + timedelta(minutes=5)))
        db.commit()
    G.enforce(runtime, {"base_resume": BASE}, _draft(acme=5), PLAN, "s", "v")


def test_the_model_api_route_is_never_gated(db_sessions, run):
    runtime = FakeRuntime(db_sessions, run("Acme Jobs"), external=False)
    G.enforce(runtime, {"base_resume": BASE}, _draft(acme=0), PLAN, "s", "v")
    assert not runtime.events
