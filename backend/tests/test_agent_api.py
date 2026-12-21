"""SwiftFit with no AI key: the person's own agent does the model work.

Pins the agent-first contract:
  * the HTTP tool API serves exactly the MCP tools, with schemas in the shapes
    function-calling agents consume, and only to a valid, unrevoked key;
  * a key's permissions limit what it can call;
  * an agent can get a resume in without any model on SwiftFit's side;
  * connecting an agent answers onboarding's "who does the AI work?" step.
"""

from __future__ import annotations

import pytest

from app.services import runtime_config

RESUME = {
    "name": "Sam Rivera",
    "contact": ["sam.rivera@example.com", "Toronto, ON"],
    "summary": "Operations coordinator who runs scheduling and inventory for a building supplier.",
    "skills": {"section_title": "Skills", "groups": [{"title": "Tools", "items": ["Excel", "SQL"]}]},
    "experience": [
        {
            "title": "Operations Coordinator",
            "company": "Northgate Building Supplies",
            "dates": "2022 - 2025",
            "bullets": ["Scheduled 40 weekly deliveries across three crews."],
        }
    ],
    "education": [{"school": "Lakeshore College", "degree": "Diploma, Business", "dates": "2020"}],
}


@pytest.fixture
def no_ai(monkeypatch, ai_not_ready, db_sessions):
    """SwiftFit has no model; saved settings read through the test database."""

    import app.db

    monkeypatch.setattr(app.db, "SessionLocal", db_sessions)
    runtime_config.reset_cache()
    yield
    runtime_config.reset_cache()


def _key(client, **body) -> str:
    response = client.post("/api/settings/api-keys", json={"name": "my script", **body})
    assert response.status_code == 200, response.text
    created = response.json()
    assert created["key"].startswith("sfk_")
    return created["key"]


def _call(client, key: str | None, tool: str, arguments: dict | None = None):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return client.post(f"/api/v1/tools/{tool}", json=arguments or {}, headers=headers)


def test_the_api_lists_exactly_the_connectors_tools(client):
    server = client.app.state.mcp_server
    names = {tool.name for tool in server._tool_manager.list_tools()}

    listed = client.get("/api/v1/tools").json()["tools"]
    assert {tool["name"] for tool in listed} == names
    assert "save_structured_resume" in names

    openai = client.get("/api/v1/tools", params={"format": "openai"}).json()["tools"]
    first = openai[0]
    assert first["type"] == "function"
    assert first["function"]["parameters"]["type"] == "object"

    anthropic = client.get("/api/v1/tools", params={"format": "anthropic"}).json()["tools"]
    assert all("input_schema" in tool for tool in anthropic)

    instructions = client.get("/api/v1/instructions").json()["instructions"]
    assert "save_structured_resume" in instructions


def test_calls_need_a_valid_key(client):
    assert _call(client, None, "get_account").status_code == 401
    assert _call(client, "sfk_not-a-real-key", "get_account").status_code == 401

    key = _key(client)
    ok = _call(client, key, "get_account")
    assert ok.status_code == 200, ok.text
    assert ok.json()["tool"] == "get_account"
    assert "setup" in ok.json()["result"]


def test_a_revoked_key_stops_working_and_is_never_shown_again(client):
    key = _key(client)
    listed = client.get("/api/settings/api-keys").json()["keys"]
    assert len(listed) == 1
    assert key not in str(listed)
    assert key.startswith(listed[0]["prefix"])

    client.delete(f"/api/settings/api-keys/{listed[0]['id']}")
    assert _call(client, key, "get_account").status_code == 401
    assert client.get("/api/settings/api-keys").json()["keys"] == []


def test_a_key_can_only_call_what_its_permissions_allow(client):
    key = _key(client, permissions=["applications:read"])
    assert _call(client, key, "list_applications").status_code == 200
    refused = _call(client, key, "save_structured_resume", {"resume": RESUME})
    assert refused.status_code == 403
    assert "not allowed" in refused.json()["error"]


def test_unknown_tools_and_arguments_are_refused_plainly(client):
    key = _key(client)
    assert _call(client, key, "tailor_resume").status_code == 404
    bad = _call(client, key, "set_resume_length", {"length": "one_page", "font": "huge"})
    assert bad.status_code == 400
    assert "font" in bad.json()["error"]


def test_with_no_model_an_agent_still_gets_the_resume_in(no_ai, client):
    key = _key(client)
    # SwiftFit cannot read text without a model: it says so and hands the text back.
    text = "Sam Rivera\nOperations Coordinator, Northgate Building Supplies, 2022 - 2025\n" * 4
    refused = _call(client, key, "save_resume", {"resume_text": text})
    assert refused.status_code == 400
    assert "save_structured_resume" in refused.json()["error"]
    assert "Northgate Building Supplies" in refused.json()["error"]

    saved = _call(client, key, "save_structured_resume", {"resume": RESUME})
    assert saved.status_code == 200, saved.text
    result = saved.json()["result"]
    assert result["saved"] is True and result["roles"] == 1
    assert "resume" in result["setup"]["done"]

    stored = client.get("/api/workspace/resume").json()["resume"]
    assert stored["name"] == "Sam Rivera"
    assert stored["experience"][0]["company"] == "Northgate Building Supplies"


def test_a_structured_resume_needs_a_name_and_a_role_or_school(client):
    nameless = client.post("/api/workspace/resume/structured", json={"resume": {**RESUME, "name": ""}})
    assert nameless.status_code == 422
    empty = client.post(
        "/api/workspace/resume/structured", json={"resume": {"name": "Sam Rivera", "experience": [], "education": []}}
    )
    assert empty.status_code == 422


def test_connecting_an_agent_completes_the_ai_step(no_ai, client):
    def ai_step():
        steps = client.get("/api/workspace/onboarding").json()["steps"]
        return next(step for step in steps if step["id"] == "ai")["complete"]

    assert ai_step() is False
    assert client.get("/api/settings/ai").json()["mode"] == ""
    _key(client)
    assert client.get("/api/settings/ai").json()["mode"] == "agent"
    assert ai_step() is True


def test_the_person_can_choose_agent_mode_directly(no_ai, client):
    assert client.put("/api/settings/ai/mode", json={"mode": "nobody"}).status_code == 400
    body = client.put("/api/settings/ai/mode", json={"mode": "agent"}).json()
    assert body["mode"] == "agent"
    assert body["ready"] is False
    assert get_account_has_ai(client) is False


def get_account_has_ai(client) -> bool:
    key = _key(client)
    return _call(client, key, "get_account").json()["result"]["swiftfit_has_ai"]


def test_backend_fallback_is_refused_when_swiftfit_has_no_model(no_ai, client):
    response = client.post(
        "/api/agent/runs/external/start", json={"job_id": "any", "allow_backend_fallback": True}
    )
    assert response.status_code == 409
    assert "fall back" in response.json()["detail"]
