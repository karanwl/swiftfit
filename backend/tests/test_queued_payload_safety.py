

from __future__ import annotations

import json

from app.core.secrets import MASK_SENTINEL
from app.models.tables import AgentRun, User
from app.schemas import AgentRunCreate
from app.services.runs import run_dispatch

SECRET = "sk-live-do-not-store-me-0123456789"


def _flatten(value) -> str:
    return json.dumps(value, default=str)


def test_no_provider_key_reaches_agent_run_input(db_sessions):

    from app.services.resumes.tailoring.pipeline import create_agent_run

    with db_sessions() as session:
        session.add(User(id=1, email="k@example.com", password_hash="x", email_verified=True))
        session.commit()

        run = create_agent_run(session, 1, AgentRunCreate(
            company="Acme",
            role_title="Analyst",
            job_description="x" * 200,
            base_resume="y" * 200,
            llm_config={
                "provider": "openrouter",
                "model": "some-model",
                "apiKey": SECRET,
                "embeddingsApiKey": SECRET,
                "apiKeys": {"openrouter": SECRET, "anthropic": SECRET},
            },
        ))
        stored = _flatten(session.get(AgentRun, run.id).input)

    assert SECRET not in stored, "a provider key was persisted on the run"
    assert MASK_SENTINEL in stored, "the config was dropped rather than masked"
    # The non-secret half survives, because the ops panel shows it.
    assert "openrouter" in stored and "some-model" in stored


def test_the_worker_rederives_the_config_rather_than_reading_the_run(db_sessions, monkeypatch):

    seen: dict = {}

    def _fake_merged(db, user_id, _request):
        seen["user_id"] = user_id
        return {"apiKey": SECRET}

    monkeypatch.setattr(
        "app.services.career_tools.merged_llm_config", _fake_merged
    )
    monkeypatch.setattr(
        "app.services.profile.career_profile.merged_llm_config", _fake_merged
    )
    monkeypatch.setattr(
        "app.services.applications.tailoring.merged_llm_config", _fake_merged
    )
    with db_sessions() as session:
        session.add(User(id=7, email="r@example.com", password_hash="x", email_verified=True))
        session.commit()

    import app.db as db_module

    monkeypatch.setattr(db_module, "SessionLocal", db_sessions)
    config = run_dispatch._config_for(7)

    assert seen["user_id"] == 7
    assert config["apiKey"] == SECRET


def test_every_dispatchable_kind_has_a_handler():

    for kind in run_dispatch.ALL_KINDS:
        assert kind in run_dispatch.HANDLERS


def test_an_unknown_kind_raises_its_own_error(db_sessions):

    import pytest

    run = AgentRun(id="x", user_id=1, kind="something_new", input={})
    with pytest.raises(run_dispatch.UnknownRunKind):
        run_dispatch.execute(run)
