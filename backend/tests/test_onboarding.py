"""Lite onboarding: a resume, then a resume length. No job discovery steps."""

from __future__ import annotations

from app.services.profile import career_profile

RESUME = (
    "Jane Doe\nSenior Data Analyst, Northwind, 2020-2025\n"
    "Built reporting for the logistics team and owned the warehouse data model.\n"
    "Skills: SQL, Power BI, Python, dbt\n"
    "Education: BSc Statistics\n"
) * 3


def _fake_parse(monkeypatch):

    def fake_call_json(agent, prompt, config, **kwargs):
        assert kwargs.get("task") == "resume_parsing"
        return {
            "candidate": {"name": "Jane Doe"},
            "skills": ["SQL", "Power BI", "Python", "dbt"],
            "experience": [
                {"title": "Senior Data Analyst", "company": "Northwind", "dates": "2020-2025",
                 "highlights": ["Built reporting for the logistics team"]}
            ],
            "projects": [],
            "education": [{"degree": "BSc Statistics", "school": "X", "dates": "2016"}],
            "certifications": [],
        }

    monkeypatch.setattr(career_profile, "call_json", fake_call_json)


def test_status_starts_at_zero_and_names_the_first_step(client, register, ai_not_ready):
    headers, _ = register("fresh@example.com")
    body = client.get("/api/workspace/onboarding", headers=headers).json()
    assert body["complete"] is False
    assert body["completed_count"] == 0
    # Reading the resume is itself a model call, so the provider comes first.
    assert body["next_step"] == "ai"
    # Asked, not derived: a resume shape has a working default, so this step
    # keys on the user having been offered the choice rather than on a stored
    # value. See the note in onboarding_status.
    assert [step["id"] for step in body["steps"]] == ["ai", "resume", "resume_shape"]


def test_status_reports_the_first_unfinished_step_so_a_user_can_resume(client, register, monkeypatch):

    _fake_parse(monkeypatch)
    headers, _ = register("partial@example.com")
    assert client.post(
        "/api/workspace/onboarding/resume", headers=headers, json={"resume_text": RESUME}
    ).status_code == 200

    body = client.get("/api/workspace/onboarding", headers=headers).json()
    steps = {step["id"]: step["complete"] for step in body["steps"]}
    assert steps == {"ai": True, "resume": True, "resume_shape": False}
    assert body["next_step"] == "resume_shape"
    assert body["complete"] is False


def test_reading_the_status_never_reaches_a_provider(client, register, monkeypatch):

    import app.services.llm as llm

    def _explode(*args, **kwargs):
        raise AssertionError("onboarding made an LLM call")

    monkeypatch.setattr(llm, "call_json", _explode, raising=False)
    monkeypatch.setattr(llm, "call_text", _explode, raising=False)

    headers, _ = register("nollm@example.com")
    assert client.get("/api/workspace/onboarding", headers=headers).status_code == 200
    assert client.get("/api/workspace/onboarding/review", headers=headers).status_code == 200


def test_the_discovery_steps_are_gone(client, register):

    headers, _ = register("gone@example.com")
    for path in (
        "/api/workspace/onboarding/titles",
        "/api/workspace/onboarding/location",
        "/api/workspace/onboarding/ideal-role",
        "/api/workspace/onboarding/questions",
    ):
        assert client.post(path, headers=headers, json={}).status_code in (404, 405), path


def test_the_resume_step_parses_without_going_through_the_agent(client, register, monkeypatch):

    _fake_parse(monkeypatch)
    headers, _ = register("resume@example.com")

    response = client.post(
        "/api/workspace/onboarding/resume", headers=headers, json={"resume_text": RESUME}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    steps = {step["id"]: step["complete"] for step in body["onboarding"]["steps"]}
    assert steps["resume"] is True
    # Nothing about target titles comes back any more: lite does not search.
    assert "suggested_target_titles" not in body


def test_a_resume_too_thin_to_parse_is_refused_before_it_is_paid_for(client, register, monkeypatch):

    called = []
    monkeypatch.setattr(
        career_profile, "call_json", lambda *a, **k: called.append(1) or {}
    )
    headers, _ = register("thin@example.com")

    response = client.post(
        "/api/workspace/onboarding/resume", headers=headers, json={"resume_text": "Jane Doe"}
    )

    assert response.status_code == 400
    assert called == []
