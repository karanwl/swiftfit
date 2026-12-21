"""Settings → AI provider, and the rule that no model work starts without one.

SwiftFit has no key of its own. These pin three things: any key the person
gives is enough to route every task, a local server needs an address but no
key, and tailoring or resume reading is refused up front, not halfway through.
"""

from __future__ import annotations

import pytest

from app.core.config import get_settings
from app.services import runtime_config
from app.services.metering import pricing


@pytest.fixture
def no_keys(monkeypatch, real_ai_ready, db_sessions):
    """No key in the environment and none saved, whatever the machine has."""

    import app.db

    # Saved settings are read through their own session, not the request's.
    monkeypatch.setattr(app.db, "SessionLocal", db_sessions)

    settings = get_settings()
    for field in (
        "anthropic_api_key", "openai_api_key", "groq_api_key", "openrouter_api_key",
        "deepseek_api_key", "deepinfra_api_key", "selfhost_api_key", "selfhost_base_url",
    ):
        monkeypatch.setattr(settings, field, None)
    runtime_config.reset_cache()
    yield
    runtime_config.reset_cache()


def test_nothing_configured_is_not_ready(no_keys):
    assert pricing.ai_ready() is False


def test_any_single_key_routes_every_task(no_keys, monkeypatch):
    monkeypatch.setattr(get_settings(), "openai_api_key", "sk-test")

    assert pricing.ai_ready() is True
    assert pricing.route_for("resume_tailoring") == ("openai", pricing.PROVIDER_MODELS["openai"]["strong"])
    assert pricing.route_for("resume_parsing") == ("openai", pricing.PROVIDER_MODELS["openai"]["fast"])


def test_the_saved_choice_wins_and_splits_fast_from_strong(no_keys, client):
    response = client.put(
        "/api/settings/ai",
        json={"provider": "deepseek", "api_key": "sk-deep", "fast_model": "small-one", "strong_model": "big-one"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ready"] is True
    assert body["active"]["provider"] == "deepseek"
    assert pricing.route_for("resume_tailoring") == ("deepseek", "big-one")
    assert pricing.route_for("job_fit") == ("deepseek", "small-one")
    # The key is stored, and never handed back.
    assert "sk-deep" not in response.text
    assert next(p for p in body["providers"] if p["id"] == "deepseek")["has_key"] is True


def test_a_local_server_needs_an_address_and_a_model_but_no_key(no_keys, client):
    refused = client.put("/api/settings/ai", json={"provider": "selfhost", "strong_model": "llama3.1"})
    assert refused.status_code == 400
    assert "address" in refused.json()["detail"]

    nameless = client.put("/api/settings/ai", json={"provider": "selfhost", "base_url": "http://localhost:11434/v1"})
    assert nameless.status_code == 400

    saved = client.put(
        "/api/settings/ai",
        json={"provider": "selfhost", "base_url": "http://localhost:11434/v1/", "strong_model": "llama3.1"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["ready"] is True
    assert pricing.route_for("resume_tailoring") == ("selfhost", "llama3.1")
    assert pricing.server_base_url_for("selfhost") == "http://localhost:11434/v1"


def test_a_hosted_provider_without_a_key_is_refused(no_keys, client):
    response = client.put("/api/settings/ai", json={"provider": "anthropic"})
    assert response.status_code == 400
    assert pricing.ai_ready() is False


def test_removing_the_only_key_makes_it_not_ready(no_keys, client):
    client.put("/api/settings/ai", json={"provider": "groq", "api_key": "gsk-test"})
    assert pricing.ai_ready() is True
    assert client.delete("/api/settings/ai/keys/groq").json()["ready"] is False


def test_the_check_reports_honestly_when_nothing_is_set(no_keys, client):
    body = client.post("/api/settings/ai/test").json()
    assert body["ok"] is False


def test_reading_a_resume_is_refused_before_any_model_call(client, ai_not_ready, monkeypatch):
    import app.services.profile.career_profile as career_profile

    def _explode(*args, **kwargs):
        raise AssertionError("a model was called with no provider set up")

    monkeypatch.setattr(career_profile, "call_json", _explode, raising=False)
    response = client.post("/api/workspace/onboarding/resume", json={"resume_text": "x" * 400})
    assert response.status_code == 409
    assert "AI provider" in response.json()["detail"]


def test_tailoring_is_refused_before_a_run_is_queued(client, db_sessions, monkeypatch):
    from app.models.tables import AgentRun

    saved = client.post(
        "/api/workspace/jobs/from-link/save",
        json={
            "url": "https://jobs.example.com/analyst-1",
            "title": "Analyst",
            "company": "Acme",
            "description": "We are hiring an analyst to own reporting across the business. " * 10,
        },
    )
    assert saved.status_code == 200, saved.text
    job_id = saved.json()["job"]["id"]

    from app.services.resumes.normalized_storage import save_resume_source

    user_id = client.get("/api/auth/me").json()["id"]
    with db_sessions() as db:
        save_resume_source(db, user_id, "Sam Rivera — Operations Coordinator. " * 20)
        db.commit()

    monkeypatch.setattr(pricing, "ai_ready", lambda: False)
    response = client.post(f"/api/workspace/jobs/{job_id}/tailor", json={})
    assert response.status_code == 409, response.text
    assert "AI provider" in response.json()["detail"]
    with db_sessions() as db:
        assert db.query(AgentRun).count() == 0


def test_saving_your_own_prompt_switches_to_extended_and_clearing_it_switches_back(client, db_sessions):
    from app.services.resumes import resume_shape

    user_id = client.get("/api/auth/me").json()["id"]
    assert client.put("/api/settings", json={"tailoring_prompt": "Lead with outcomes."}).status_code == 200
    with db_sessions() as db:
        assert resume_shape.admin_tailoring_mode(db, user_id) == "extended"
    assert client.put("/api/settings", json={"tailoring_prompt": ""}).status_code == 200
    with db_sessions() as db:
        assert resume_shape.admin_tailoring_mode(db, user_id) == "strict"
