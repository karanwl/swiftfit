"""The assistant connector, driven the way Claude or ChatGPT drives it.

Every test here goes through HTTP only: discovery, client registration, the
authorize redirect, the consent page's API, the PKCE token exchange, and then
JSON-RPC to `/mcp`. Nothing calls the provider or a tool function directly, so a
passing suite means a real host can do the same thing.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.api import assistant_mcp
from app.core.config import get_settings
from app.models.tables import (
    FINAL_RESUME_ARTIFACT,
    AgentArtifact,
    AgentRun,
    Application,
    AssistantToken,
    JobPosting,
    JobRecord,
    User,
)
from app.services.profile import career_profile
from app.services.applications import tailoring
from app.services.profile import career_profile
from app.services.profile import career_profile
from app.services.applications import tailoring as tailoring_service

REDIRECT = "https://claude.ai/api/mcp/auth_callback"
RESUME_FIXTURE = Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}

RESUME = (
    "Jane Doe\njane@example.com\n\nSenior Data Analyst, Northwind (2020-2025)\n"
    "- Built reporting for the logistics team in SQL and Power BI\n"
    "- Modelled the warehouse in dbt\n\nBSc Statistics, X University (2016)\n"
) * 3

ASSISTANT_PARAGRAPH = (
    "Hands-on analytics role owning reporting and the warehouse data model for a logistics "
    "operation: building SQL and dbt models, maintaining Power BI dashboards for carrier and "
    "distribution performance, and automating data validation so operations teams trust the numbers."
)

PARSED_AND_ASKED = {
    # The resume parse ...
    "candidate": {"name": "Jane Doe"},
    "skills": ["SQL", "Power BI", "Python", "dbt"],
    "experience": [
        {"title": "Senior Data Analyst", "company": "Northwind", "dates": "2020-2025",
         "highlights": ["Built reporting for the logistics team"]}
    ],
    "projects": [],
    "education": [{"degree": "BSc Statistics", "school": "X", "dates": "2016"}],
    "certifications": [],
    "target_titles": [
        {"title": "Data Analyst", "confidence": 0.9, "reason": "Five years doing it"},
        {"title": "Analytics Engineer", "confidence": 0.6, "reason": "dbt and SQL"},
    ],
    "excluded_title_words": [],
    # ... the role interview ...
    "questions": [{"id": "keep", "question": "What do you want more of?", "options": ["Reporting", "Modelling"]}],
    # ... and the title refresh after the ideal role is written.
    "titles": [],
}

@pytest.fixture
def connector(monkeypatch):
    monkeypatch.setattr(get_settings(), "allow_assistant_connector", True)

@pytest.fixture
def agent_sessions(db_sessions, monkeypatch):
    """Agent-driven tailoring replays the graph in-request to publish its first
    stage; that replay opens its own sessions, which must be the test database."""
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.career_tools.SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.profile.career_profile.SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.applications.tailoring.SessionLocal", db_sessions)
    return db_sessions

@pytest.fixture
def no_model(monkeypatch):
    """One stub for every model call onboarding makes, so the suite stays offline."""

    from app.services import career_tools
    from app.services.profile import career_profile

    monkeypatch.setattr(career_tools, "call_json", lambda *a, **k: dict(PARSED_AND_ASKED))
    monkeypatch.setattr(career_profile, "call_json", lambda *a, **k: dict(PARSED_AND_ASKED))
    monkeypatch.setattr(career_profile, "call_json", lambda *a, **k: dict(PARSED_AND_ASKED))
    monkeypatch.setattr(tailoring, "call_json", lambda *a, **k: dict(PARSED_AND_ASKED))
    monkeypatch.setattr(tailoring, "call_json", lambda *a, **k: dict(PARSED_AND_ASKED))
    monkeypatch.setattr(career_profile, "call_json", lambda *a, **k: dict(PARSED_AND_ASKED))

def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge

def _register_client(client, name="Claude") -> str:
    response = client.post(
        "/register",
        json={
            "client_name": name,
            "redirect_uris": [REDIRECT],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["client_id"]

def _start(client, client_id: str) -> tuple[str, str]:
    """The authorize leg: returns the consent request id and the PKCE verifier."""

    verifier, challenge = _pkce()
    response = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": REDIRECT,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "st4te",
            "scope": "swiftfit",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text
    location = urlparse(response.headers["location"])
    assert location.path == "/connect/assistant"
    return parse_qs(location.query)["request"][0], verifier

def _connect(client, headers) -> dict:
    """The whole OAuth dance, as a host and a person perform it. Returns tokens."""

    client_id = _register_client(client)
    request_id, verifier = _start(client, client_id)
    approved = client.post(f"/api/connect/assistant/requests/{request_id}/approve", headers=headers)
    assert approved.status_code == 200, approved.text
    callback = urlparse(approved.json()["redirect_url"])
    query = parse_qs(callback.query)
    assert f"{callback.scheme}://{callback.netloc}{callback.path}" == REDIRECT
    assert query["state"] == ["st4te"]
    token = client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "redirect_uri": REDIRECT,
            "client_id": client_id,
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200, token.text
    return {**token.json(), "client_id": client_id, "code": query["code"][0], "verifier": verifier}

def _rpc(client, access: str, method: str, params: dict | None = None):
    response = client.post(
        "/mcp",
        headers={**MCP_HEADERS, "Authorization": f"Bearer {access}"},
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )
    assert response.status_code == 200, response.text
    return response.json()

def _call(client, access: str, tool: str, **arguments) -> dict:
    """A tool call. Returns the tool's structured result, or raises on a tool error."""

    body = _rpc(client, access, "tools/call", {"name": tool, "arguments": arguments})
    result = body["result"]
    if result.get("isError"):
        raise AssertionError(f"{tool} failed: {result['content'][0]['text']}")
    if result.get("structuredContent") is not None:
        structured = result["structuredContent"]
        return structured.get("result", structured) if set(structured) == {"result"} else structured
    return json.loads(result["content"][0]["text"])

def _table(result: dict) -> list[dict]:
    """A whole-list tool result, rows turned back into named fields."""

    return [dict(zip(result["columns"], row)) for row in result["jobs"]]

def _tool_error(client, access: str, tool: str, **arguments) -> str:
    body = _rpc(client, access, "tools/call", {"name": tool, "arguments": arguments})
    assert body["result"].get("isError"), body
    return body["result"]["content"][0]["text"]

# ── Off unless switched on ───────────────────────────────────────────────────

@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/mcp"),
        ("GET", "/.well-known/oauth-authorization-server"),
        ("GET", "/.well-known/oauth-protected-resource/mcp"),
        ("POST", "/register"),
        ("GET", "/authorize"),
        ("POST", "/token"),
        ("GET", "/api/connect/assistant/requests/x"),
        ("GET", "/api/connect/assistant/docs"),
    ],
)
def test_every_connector_route_is_absent_when_switched_off(client, method, path, monkeypatch):
    monkeypatch.setattr(get_settings(), "allow_assistant_connector", False)
    assert client.request(method, path).status_code == 404

# ── Discovery and sign-in ────────────────────────────────────────────────────

def test_connector_docs_explain_a_local_connection(client, connector):
    response = client.get("/api/connect/assistant/docs")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "claude mcp add --transport http swiftfit http://localhost:8000/mcp" in response.text
    assert "does not search for jobs" in response.text
    assert "swiftfit.app" not in response.text

def test_reviewer_login_is_disabled_without_operator_secrets(client, connector):
    assert client.post("/api/connect/assistant/reviewer-login", json={
        "request_id": "req", "email": "review@example.com", "password": "not-a-secret",
    }).status_code == 404

def test_a_host_can_discover_how_to_sign_in(client, connector):
    unauthenticated = client.post("/mcp", headers=MCP_HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert unauthenticated.status_code == 401
    assert "resource_metadata=" in unauthenticated.headers["www-authenticate"]

    resource = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"].endswith("/mcp")
    assert resource["scopes_supported"] == ["swiftfit"]
    assert client.get("/.well-known/oauth-protected-resource").json() == resource

    metadata = client.get("/.well-known/oauth-authorization-server").json()
    assert metadata["code_challenge_methods_supported"] == ["S256"]
    assert set(metadata["token_endpoint_auth_methods_supported"]) == {
        "none", "client_secret_post", "client_secret_basic"
    }
    for key in ("authorization_endpoint", "token_endpoint", "registration_endpoint", "revocation_endpoint"):
        assert metadata[key]
    # An unauthenticated MCP challenge leads to dynamic registration; a bare
    # client ID cannot authorize until the host has registered its callback.
    assert client.get("/authorize", params={"response_type": "code"}, follow_redirects=False).status_code == 400
    assert _register_client(client, name="Public MCP host")

def test_signing_in_creates_nothing_until_the_person_approves(client, connector, register):
    client_id = _register_client(client, name="Claude")
    request_id, _ = _start(client, client_id)

    described = client.get(f"/api/connect/assistant/requests/{request_id}")
    assert described.status_code == 200
    assert described.json()["client_name"] == "Claude"
    # What a person can actually check: where the code will go.
    assert described.json()["redirect_host"] == "claude.ai"

def test_approval_needs_the_header_not_a_cookie(client, connector, register):
    headers, _ = register("cookie@example.com")
    request_id, _ = _start(client, _register_client(client))
    token = headers["Authorization"].split(" ", 1)[1]

    client.cookies.set("ar_session", token)
    try:
        refused = client.post(f"/api/connect/assistant/requests/{request_id}/approve")
    finally:
        client.cookies.clear()
    assert refused.status_code == 401
    assert client.post(f"/api/connect/assistant/requests/{request_id}/approve", headers=headers).status_code == 200

def test_a_request_is_single_use(client, connector, register):
    headers, _ = register("once@example.com")
    request_id, _ = _start(client, _register_client(client))
    assert client.post(f"/api/connect/assistant/requests/{request_id}/approve", headers=headers).status_code == 200
    assert client.post(f"/api/connect/assistant/requests/{request_id}/approve", headers=headers).status_code == 409

def test_declining_sends_the_host_access_denied(client, connector):
    request_id, _ = _start(client, _register_client(client))
    denied = client.post(f"/api/connect/assistant/requests/{request_id}/deny")
    query = parse_qs(urlparse(denied.json()["redirect_url"]).query)
    assert query["error"] == ["access_denied"]
    assert query["state"] == ["st4te"]

def test_the_code_needs_the_matching_verifier(client, connector, register):
    headers, _ = register("pkce@example.com")
    client_id = _register_client(client)
    request_id, _verifier = _start(client, client_id)
    approved = client.post(f"/api/connect/assistant/requests/{request_id}/approve", headers=headers)
    code = parse_qs(urlparse(approved.json()["redirect_url"]).query)["code"][0]

    wrong = client.post(
        "/token",
        data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
              "client_id": client_id, "code_verifier": "x" * 50},
    )
    assert wrong.status_code == 400
    assert wrong.json()["error"] == "invalid_grant"

def test_a_replayed_code_revokes_what_it_issued(client, connector, register):
    headers, _ = register("replay@example.com")
    tokens = _connect(client, headers)
    replay = client.post(
        "/token",
        data={"grant_type": "authorization_code", "code": tokens["code"], "redirect_uri": REDIRECT,
              "client_id": tokens["client_id"], "code_verifier": tokens["verifier"]},
    )
    assert replay.status_code == 400
    blocked = client.post("/mcp", headers={**MCP_HEADERS, "Authorization": f"Bearer {tokens['access_token']}"},
                          json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert blocked.status_code == 401

def test_only_hashes_are_stored(client, connector, register, db_sessions):
    headers, _ = register("hashes@example.com")
    tokens = _connect(client, headers)
    with db_sessions() as db:
        stored = {row.token_hash for row in db.query(AssistantToken).all()}
    assert tokens["access_token"] not in stored
    assert tokens["refresh_token"] not in stored
    assert hashlib.sha256(tokens["access_token"].encode()).hexdigest() in stored

def test_refresh_rotates_and_a_spent_refresh_is_theft(client, connector, register):
    headers, _ = register("refresh@example.com")
    tokens = _connect(client, headers)
    form = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": tokens["client_id"]}

    rotated = client.post("/token", data=form)
    assert rotated.status_code == 200, rotated.text
    fresh = rotated.json()
    assert fresh["refresh_token"] != tokens["refresh_token"]
    assert _call(client, fresh["access_token"], "get_account")["email"] == "refresh@example.com"

    # The old refresh token coming back means two parties hold this grant.
    assert client.post("/token", data=form).status_code == 400
    assert client.post("/mcp", headers={**MCP_HEADERS, "Authorization": f"Bearer {fresh['access_token']}"},
                       json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401

def test_a_person_can_see_and_disconnect_an_assistant(client, connector, register):
    headers, _ = register("settings@example.com")
    tokens = _connect(client, headers)
    listed = client.get("/api/connect/assistant/connections", headers=headers).json()["connections"]
    assert [item["client_name"] for item in listed] == ["Claude"]

    assert client.delete(f"/api/connect/assistant/connections/{listed[0]['id']}", headers=headers).status_code == 200
    assert client.get("/api/connect/assistant/connections", headers=headers).json()["connections"] == []
    blocked = client.post("/mcp", headers={**MCP_HEADERS, "Authorization": f"Bearer {tokens['access_token']}"},
                          json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert blocked.status_code == 401

def test_account_owner_can_change_live_assistant_permissions(client, connector, register):
    owner, _ = register("owner-permissions@example.com")
    stranger, _ = register("stranger-permissions@example.com")
    tokens = _connect(client, owner)
    url = "/api/connect/assistant/connections"
    listing = client.get(url, headers=owner).json()
    connection = listing["connections"][0]
    target = f"{url}/{connection['id']}/permissions"
    assert set(connection["permissions"]) == set(listing["permissions"])
    assert len(connection["permissions"]) == 8
    assert client.put(target, headers=stranger, json={"permissions": []}).status_code == 404
    assert client.put(target, headers=owner, json={"permissions": ["admin"]}).status_code == 400
    assert client.put(target, headers=owner, json={"permissions": ["jobs:read", "jobs:read"]}).status_code == 400
    assert client.put(target, headers=owner, json={"permissions": ["applications:read"]}).status_code == 200
    assert client.get(url, headers=owner).json()["connections"][0]["permissions"] == ["applications:read"]
    access = tokens["access_token"]  # already issued before permissions changed
    assert "not allowed" in _tool_error(client, access, "get_account").lower()
    assert "not allowed" in _tool_error(client, access, "save_resume", text="test").lower()
    assert "applications" in _call(client, access, "list_applications")
    refreshed = client.post("/token", data={
        "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": tokens["client_id"],
    })
    assert refreshed.status_code == 200
    assert "not allowed" in _tool_error(client, refreshed.json()["access_token"], "get_account").lower()
    assert client.put(target, headers=owner, json={"permissions": []}).status_code == 200
    assert "not allowed" in _tool_error(client, access, "list_applications").lower()
    assert client.delete(f"{url}/{connection['id']}", headers=owner).status_code == 200
    assert client.put(target, headers=owner, json={"permissions": ["applications:read"]}).status_code == 404

# ── The MCP surface ──────────────────────────────────────────────────────────

def test_the_server_introduces_itself_and_lists_its_tools(client, connector, register):
    headers, _ = register("tools@example.com")
    access = _connect(client, headers)["access_token"]

    init = _rpc(client, access, "initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"},
    })
    assert init["result"]["serverInfo"]["name"] == "SwiftFit"
    instructions = init["result"]["instructions"]
    assert "get_account" in instructions
    assert "does not search for jobs" in instructions
    assert "never invent resume facts" in instructions.lower()
    assert "ONE\nstep at a time" not in instructions
    assert "get_membership_link" not in instructions
    assert set(assistant_mcp.SETUP_STEPS) == {"ai", "resume", "resume_shape"}
    assert "multiple" in assistant_mcp.SETUP_STEPS["resume_shape"].lower()
    assert "offer get_membership_link" not in init["result"]["instructions"]

    tools = {tool["name"]: tool for tool in _rpc(client, access, "tools/list")["result"]["tools"]}
    assert {
        "get_account", "save_resume", "set_resume_length",
        "save_external_job", "start_agent_tailoring", "cancel_agent_tailoring_run",
        "get_agent_tailoring_stage", "submit_agent_tailoring_stage", "extend_agent_tailoring_stage",
        "get_tailored_resume", "get_tailored_resume_fields", "replace_tailored_resume_text",
        "list_applications",
        "update_application_stage",
    } <= set(tools)
    # Lite has no job discovery, so none of its tools are offered.
    for retired in ("get_job_matches", "search_jobs", "refresh_job_batch", "refresh_job_matches",
                    "get_job_candidates", "get_job_details", "save_job", "dismiss_job",
                    "get_filters", "set_filters", "set_location", "set_target_titles",
                    "save_ideal_role", "get_role_questions", "get_setup_guide"):
        assert retired not in tools
        assert retired not in instructions
    assert tools["start_agent_tailoring"]["annotations"]["readOnlyHint"] is False
    assert tools["cancel_agent_tailoring_run"]["annotations"]["destructiveHint"] is True
    assert tools["cancel_agent_tailoring_run"]["annotations"]["idempotentHint"] is True
    # Tailoring is agent-executed only: no tool asks SwiftFit's model API to write a resume.
    assert {"tailor_resume", "tailor_resume_for_link", "set_scheduled_tailoring"}.isdisjoint(tools)
    for removed in ("tailor_resume", "tailor_resume_for_link", "set_scheduled_tailoring"):
        assert f" {removed}" not in init["result"]["instructions"].replace("`", " "), removed
    assert {"get_user_settings", "update_user_settings",
            "list_tailoring_prompts", "save_tailoring_prompt_preset",
            "delete_tailoring_prompt_preset"} <= set(tools)
    assert tools["get_user_settings"]["annotations"]["readOnlyHint"] is True
    assert tools["update_user_settings"]["annotations"]["readOnlyHint"] is False
    assert all(tool.get("title") and tool.get("annotations") and len(name) < 64 for name, tool in tools.items())
    for name in ("save_resume", "delete_tailoring_prompt_preset", "save_tailoring_prompt_preset"):
        assert tools[name]["annotations"]["destructiveHint"] is True
    assert "get_membership_link" not in tools
    assert "revise_tailored_resume" not in tools
    assert "revise_tailored_resume" not in init["result"]["instructions"]
    assert "llm_config" not in tools["update_user_settings"]["inputSchema"]["properties"]
    assert tools["get_user_settings"]["annotations"]["readOnlyHint"] is True
    for name in ("set_resume_length",
                 "update_user_settings",
                 "replace_tailored_resume_text", "update_application_stage"):
        assert tools[name]["annotations"]["destructiveHint"] is True, name
    assert "start_agent_tailoring_for_link" not in tools
    assert "job_id" in tools["start_agent_tailoring"]["inputSchema"]["properties"]
    assert "Call this first" not in tools["get_account"]["description"]

def test_settings_are_read_and_edited_without_overwriting_other_fields(client, connector, register, db_sessions):
    headers, user_id = register("preferences@example.com")
    access = _connect(client, headers)["access_token"]
    before = _call(client, access, "get_user_settings")
    assert before["tailoring_prompt"] == ""
    assert "scheduled_tailoring" not in before
    assert "llm_config" not in before and "base_resume" not in before
    assert "tailoring_prompt" in _tool_error(client, access, "update_user_settings")
    assert "llm_config" in _tool_error(client, access, "update_user_settings", llm_config={"apiKeys": {"openai": "secret"}})
    # A Strict account cannot set a custom prompt through the assistant either.
    # A local install has no operator but the person: saving a prompt is
    # allowed, and is what switches their runs to Extended.
    assert _call(client, access, "update_user_settings", tailoring_prompt="Emphasize results.")["tailoring_prompt"] == "Emphasize results."
    from app.services.resumes import resume_shape

    with db_sessions() as session:
        assert resume_shape.admin_tailoring_mode(session, user_id) == "extended"

    # The route, not the connector, owns validation, secret masking and storage.
    response = client.put("/api/settings", headers=headers, json={
        "base_resume": "My original resume", "tailoring_prompt": "Keep my achievements concise.",
        "llm_config": {"provider": "openai", "apiKeys": {"openai": "sk-test-private"}},
    })
    assert response.status_code == 200, response.text
    result = _call(client, access, "update_user_settings", tailoring_prompt="Emphasize measurable results.")
    assert result["tailoring_prompt"] == "Emphasize measurable results."
    assert "sk-test-private" not in json.dumps(result)
    visible = _call(client, access, "get_user_settings")
    assert "base_resume" not in visible and "llm_config" not in visible
    assert client.get("/api/settings", headers=headers).json()["llm_config"]["provider"] == "openai"
    assert client.get("/api/settings", headers=headers).json()["llm_config"]["apiKeys"]["openai"] != ""
    reset = _call(client, access, "update_user_settings", tailoring_prompt="")
    assert reset["tailoring_prompt"] == ""
    assert client.get("/api/settings", headers=headers).json()["base_resume"] == "My original resume"

def test_prompt_presets_follow_settings_routes_and_user_scope(client, connector, register, grant_extended):
    alice_headers, alice_id = register("schedule-alice@example.com")
    bob_headers, bob_id = register("schedule-bob@example.com")
    grant_extended(alice_id)
    grant_extended(bob_id)
    alice = _connect(client, alice_headers)["access_token"]
    bob = _connect(client, bob_headers)["access_token"]

    saved = _call(client, alice, "save_tailoring_prompt_preset", name="My style", body="Use short bullets.")
    preset = saved["presets"][0]
    assert preset["body"] == "Use short bullets."
    assert _call(client, alice, "list_tailoring_prompts")["presets"] == saved["presets"]
    assert _call(client, bob, "list_tailoring_prompts")["presets"] == []
    assert "no longer exists" in _tool_error(client, bob, "delete_tailoring_prompt_preset", preset_id=preset["id"])
    assert _call(client, alice, "get_user_settings")["tailoring_prompt"] == ""
    _call(client, alice, "update_user_settings", tailoring_prompt=preset["body"])
    assert _call(client, alice, "delete_tailoring_prompt_preset", preset_id=preset["id"])["presets"] == []
    assert _call(client, alice, "get_user_settings")["tailoring_prompt"] == "Use short bullets."


def test_retired_job_tools_cannot_be_called(client, connector, register):
    headers, _ = register("strict-matches@example.com")
    access = _connect(client, headers)["access_token"]
    for name in ("get_job_matches", "search_jobs", "refresh_job_batch", "refresh_job_matches"):
        assert "Unknown tool" in _tool_error(client, access, name)

def test_every_tool_rejects_unknown_arguments(client, connector, register):
    headers, _ = register("strict-tools@example.com")
    access = _connect(client, headers)["access_token"]
    for name, arguments in (
        ("get_account", {"unknown": True}),
        ("list_applications", {"limt": 5}),
        ("update_user_settings", {"tailoring_prompt": "Keep it short.", "unknown": True}),
    ):
        error = _tool_error(client, access, name, **arguments)
        assert "does not accept" in error and any(key in error for key in ("unknown", "keywrods", "limt"))


def _finished_run(db_sessions, user_id: int) -> dict:
    with db_sessions() as session:
        posting = JobPosting(
            id=f"posting-{uuid.uuid4().hex[:8]}", identity_key=uuid.uuid4().hex, source="greenhouse",
            title="Staff Backend Engineer", company="Acme", location="Remote (Canada)",
            url="https://boards.example.com/acme/staff", description="Own the billing service. " * 20,
        )
        session.add(posting)
        session.flush()
        job = JobRecord(id=f"job-{uuid.uuid4().hex[:8]}", user_id=user_id, posting_id=posting.id, status="found")
        run = AgentRun(
            id=f"run-{uuid.uuid4().hex[:8]}", user_id=user_id, status="completed", kind="tailoring",
            company="Acme", role_title="Staff Backend Engineer", job_url=posting.url, result={"kind": "tailoring"},
        )
        session.add_all([job, run])
        session.flush()
        session.add(Application(id=f"app-{uuid.uuid4().hex[:8]}", user_id=user_id, job_id=job.id,
                                status="tailored", tailored_run_id=run.id))
        session.add(AgentArtifact(run_id=run.id, name=FINAL_RESUME_ARTIFACT, kind="json",
                                  data=json.loads(RESUME_FIXTURE.read_text())))
        session.commit()
        return {"run_id": run.id, "job_id": job.id}

def test_a_tailored_resume_can_be_read_and_downloaded_from_the_chat(client, connector, register, db_sessions):
    headers, user_id = register("tailored@example.com")
    seeded = _finished_run(db_sessions, user_id)
    access = _connect(client, headers)["access_token"]

    resume = _call(client, access, "get_tailored_resume", run_id=seeded["run_id"])
    assert resume["status"] == "completed"
    assert resume["company"] == "Acme"
    assert resume["job_id"] == seeded["job_id"]
    assert resume["resume_text"].strip()
    assert resume["edit_url"].endswith(f"/tailor?run={seeded['run_id']}")
    assert resume["pdf_filename"] == "Resume_Sam_Acme_StaffBackendEngineer.pdf"
    assert resume["docx_filename"] == "Resume_Sam_Acme_StaffBackendEngineer.docx"
    assert urlparse(resume["pdf_url"]).path.endswith("/Resume_Sam_Acme_StaffBackendEngineer.pdf")
    assert urlparse(resume["docx_url"]).path.endswith("/Resume_Sam_Acme_StaffBackendEngineer.docx")

    # The link works with NO session at all — it is opened from a workspace.
    pdf = client.get(urlparse(resume["pdf_url"]).path)
    assert pdf.status_code == 200, pdf.text
    assert pdf.content.startswith(b"%PDF")
    assert resume["pdf_filename"] in pdf.headers["content-disposition"]
    assert pdf.headers["cache-control"] == "private, no-store"
    # Old opaque links remain valid until their token expires.
    assert client.get(urlparse(resume["pdf_url"]).path.rsplit("/", 1)[0]).status_code == 200
    docx = client.get(urlparse(resume["docx_url"]).path)
    assert docx.status_code == 200
    assert docx.content[:2] == b"PK"
    assert resume["docx_filename"] in docx.headers["content-disposition"]

    # And dies with the person's sessions.
    with db_sessions() as db:  # the account's sessions are revoked
        from app.models.tables import User

        db.get(User, user_id).token_version += 1
        db.commit()
    assert client.get(urlparse(resume["pdf_url"]).path).status_code == 410

def test_a_download_link_is_for_one_file_only(client, connector, register, db_sessions):
    headers, user_id = register("onefile@example.com")
    seeded = _finished_run(db_sessions, user_id)
    access = _connect(client, headers)["access_token"]
    link = urlparse(_call(client, access, "get_tailored_resume", run_id=seeded["run_id"])["pdf_url"]).path
    token_path, filename = link.rsplit("/", 1)
    assert client.get(token_path[:-3] + "AAA/" + filename).status_code in {404, 410}

def test_someone_elses_run_is_not_reachable(client, connector, register, db_sessions):
    headers, _ = register("mine@example.com")
    _other_headers, other_id = register("theirs@example.com")
    theirs = _finished_run(db_sessions, other_id)
    access = _connect(client, headers)["access_token"]
    message = _tool_error(client, access, "get_tailored_resume", run_id=theirs["run_id"])
    assert "not found" in message.lower()

def test_tailoring_through_the_connector_never_starts_a_server_run(client, connector, register, db_sessions, monkeypatch, agent_sessions):
    """The connector's only tailoring path is agent-executed: SwiftFit's own
    model worker is never queued, and the API-backed starter is never reached."""
    from app.services.resumes.normalized_storage import save_resume_source

    headers, user_id = register("tailor@example.com")
    seeded = _finished_run(db_sessions, user_id)
    with db_sessions() as session:
        save_resume_source(session, user_id, RESUME)
        session.commit()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("the connector must not start an API-backed tailoring run")

    monkeypatch.setattr("app.api.workspace.start_tailoring_for_job", forbidden)
    monkeypatch.setattr("app.services.career_tools.start_tailoring_for_job", forbidden)
    monkeypatch.setattr("app.services.applications.tailoring.start_tailoring_for_job", forbidden)
    monkeypatch.setattr("app.services.profile.career_profile.start_tailoring_for_job", forbidden)
    monkeypatch.setattr("app.services.applications.tailoring.start_tailoring_for_job", forbidden)
    access = _connect(client, headers)["access_token"]

    started = _call(client, access, "start_agent_tailoring", job_id=seeded["job_id"])
    assert started["status"] == "waiting_for_agent" and started["job_id"] == seeded["job_id"]
    with db_sessions() as session:
        run = session.get(AgentRun, started["run_id"])
        assert run.kind == "tailoring_external" and run.attempts == 0
    assert "Unknown tool" in _tool_error(client, access, "tailor_resume", job_id=seeded["job_id"])

def test_application_stage_moves_like_the_app_moves_it(client, connector, register, db_sessions):
    headers, user_id = register("stage@example.com")
    seeded = _finished_run(db_sessions, user_id)
    access = _connect(client, headers)["access_token"]

    before = _call(client, access, "list_applications")["applications"]
    assert before[0].get("submitted_at") is None
    _call(client, access, "update_application_stage", job_id=seeded["job_id"], stage="applied")
    apps = client.get("/api/workspace/applications", headers=headers).json()["applications"]
    assert [app["status"] for app in apps] == ["applied"]
    assert apps[0]["submission_source"] == "reported"
    first_date = apps[0]["submitted_at"]
    assert first_date
    listed = _call(client, access, "list_applications")["applications"]
    assert listed[0]["submitted_at"] == first_date
    _call(client, access, "update_application_stage", job_id=seeded["job_id"], stage="responded")
    assert _call(client, access, "list_applications")["applications"][0]["submitted_at"] == first_date
    _call(client, access, "update_application_stage", job_id=seeded["job_id"], stage="responded", submitted_on="2025-04-12")
    corrected = _call(client, access, "list_applications")["applications"][0]
    assert corrected["submitted_at"].startswith("2025-04-12")
    assert corrected["submission_source"] == "reported"
    invalid = client.post(
        f"/api/workspace/jobs/{seeded['job_id']}/select", headers=headers,
        json={"status": "interested", "submitted_on": "2025-04-12"},
    )
    assert invalid.status_code == 422
    assert _call(client, access, "list_applications")["applications"][0]["submitted_at"] == corrected["submitted_at"]

def test_redo_setup_replaces_resume_only_after_preview_and_preserves_undo(
    client, connector, register, no_model, db_sessions, monkeypatch
):
    headers, user_id = register("redo-resume@example.com")
    access = _connect(client, headers)["access_token"]
    _call(client, access, "save_resume", resume_text=RESUME)
    replacement = RESUME.replace("Northwind", "Contoso")
    attachment = base64.b64encode(replacement.encode()).decode()
    preview = _call(client, access, "preview_setup_changes", changes={},
                    file_base64=attachment, filename="new-resume.txt")
    assert "resume_text" not in str(preview)
    assert preview["proposed"]["resume"]["replacement_characters"] == len(replacement.strip())
    assert preview["unchanged"] == ["resume_length"]
    wrong_file = base64.b64encode(RESUME.replace("Northwind", "ExampleCorp").encode()).decode()
    assert "preview" in _tool_error(client, access, "apply_setup_changes", changes={},
                                    file_base64=wrong_file, filename="new-resume.txt",
                                    preview_token=preview["preview_token"], confirmed=True).lower()
    with db_sessions() as session:
        session.get(User, user_id).email_verified = False
        session.commit()
    assert "email" in _tool_error(client, access, "apply_setup_changes", changes={},
                                  file_base64=attachment, filename="new-resume.txt",
                                  preview_token=preview["preview_token"], confirmed=True).lower()
    with db_sessions() as session:
        session.get(User, user_id).email_verified = True
        session.commit()
    applied = _call(client, access, "apply_setup_changes", changes={},
                    file_base64=attachment, filename="new-resume.txt",
                    preview_token=preview["preview_token"], confirmed=True)
    assert applied["saved"] == ["resume_text"]
    assert applied["current"]["has_resume"] is True
    assert client.post("/api/workspace/resume/undo", headers=headers).status_code == 200

def test_an_attached_file_is_read_and_a_second_resume_replaces_the_first(
    client, connector, register, no_model, db_sessions
):
    headers, user_id = register("file@example.com")
    access = _connect(client, headers)["access_token"]

    encoded = base64.b64encode(RESUME.encode()).decode()
    first = _call(client, access, "save_resume", file_base64=encoded, filename="resume.txt")
    assert first["characters"] > 100
    assert first["setup"]["next_step"] == "resume_shape"

    # A second resume goes through the replace door, which snapshots the old
    # one so the app's Undo can bring it back.
    replaced = _call(client, access, "save_resume", resume_text=RESUME.replace("Northwind", "Contoso"))
    assert replaced["saved"] is True
    assert client.post("/api/workspace/resume/undo", headers=headers).status_code == 200

def test_an_empty_resume_is_refused_before_anything_is_written(client, connector, register):
    headers, _ = register("blank@example.com")
    access = _connect(client, headers)["access_token"]
    assert "resume" in _tool_error(client, access, "save_resume").lower()

def test_an_unfinished_resume_reports_progress(client, connector, register, db_sessions):
    from app.models.tables import AgentEvent

    headers, user_id = register("progress@example.com")
    with db_sessions() as session:
        session.add(AgentRun(id="run-busy", user_id=user_id, status="running", kind="tailoring",
                             company="Acme", role_title="Analyst", job_url="", input={}))
        session.flush()
        session.add(AgentEvent(run_id="run-busy", sequence=1, agent="writer", status="running",
                               message="Writing your experience section"))
        session.commit()
    access = _connect(client, headers)["access_token"]

    resume = _call(client, access, "get_tailored_resume", run_id="run-busy")
    assert resume["status"] == "running"
    assert resume["progress"] == "Writing your experience section"
    assert "resume_text" not in resume

def test_mcp_replaces_one_resume_field_and_updates_downloads(client, connector, register, db_sessions):
    headers, user_id = register("precise-edit@example.com")
    seeded = _finished_run(db_sessions, user_id)
    access = _connect(client, headers)["access_token"]
    run_id = seeded["run_id"]
    fields = _call(client, access, "get_tailored_resume_fields", run_id=run_id)["resume"]
    before = fields["summary"]
    changed = before + " Experienced in process documentation."

    response = _call(client, access, "replace_tailored_resume_text", run_id=run_id,
                     old_text=before, new_text=changed)
    assert response["status"] == "completed"
    assert changed in response["resume_text"]
    after = _call(client, access, "get_tailored_resume_fields", run_id=run_id)["resume"]
    assert after["summary"] == changed
    assert after["experience"][0]["bullets"] == fields["experience"][0]["bullets"]
    assert fields["projects"]["items"][0]["bullets"][0] in after["additional_sections"][0]["items"][0]["bullets"]
    assert changed in client.get(f"/api/agent/runs/{run_id}/resume.txt", headers=headers).text
    assert client.get(urlparse(response["pdf_url"]).path).content.startswith(b"%PDF")
    assert client.get(urlparse(response["docx_url"]).path).content.startswith(b"PK")
    with db_sessions() as session:
        artifact = session.query(AgentArtifact).filter_by(run_id=run_id, name=FINAL_RESUME_ARTIFACT).one()
        assert artifact.data["summary"] == changed

    assert "exactly one" in _tool_error(client, access, "replace_tailored_resume_text", run_id=run_id,
                                        old_text=before, new_text="stale").lower()
    assert "exactly one" in _tool_error(client, access, "replace_tailored_resume_text", run_id=run_id,
                                        old_text="Operations professional", new_text="Work").lower()
    assert _call(client, access, "get_tailored_resume_fields", run_id=run_id)["resume"] == after

    # After the first save the artifact is in the editor's normalized shape
    # (contact is an object, not the writer schema's list). A second edit must
    # validate that shape instead of rejecting every change as "invalid".
    bullet = after["experience"][0]["bullets"][0]
    rewritten = bullet + " Verified with the logistics team."
    again = _call(client, access, "replace_tailored_resume_text", run_id=run_id,
                  old_text=bullet, new_text=rewritten)
    assert rewritten in again["resume_text"]
    latest = _call(client, access, "get_tailored_resume_fields", run_id=run_id)["resume"]
    assert latest["summary"] == changed
    assert latest["experience"][0]["bullets"][0] == rewritten
    assert changed in client.get(f"/api/agent/runs/{run_id}/resume.txt", headers=headers).text
    assert rewritten in client.get(f"/api/agent/runs/{run_id}/resume.txt", headers=headers).text

    # A change normalized away cannot report success, and an invalid blank
    # name cannot overwrite the saved document.
    assert "would not appear" in _tool_error(client, access, "replace_tailored_resume_text", run_id=run_id,
                                             old_text=rewritten, new_text=rewritten + "  ").lower()
    assert "nonempty" in _tool_error(client, access, "replace_tailored_resume_text", run_id=run_id,
                                     old_text=latest["name"], new_text="  ").lower()
    assert _call(client, access, "get_tailored_resume_fields", run_id=run_id)["resume"] == latest

def test_precise_edit_rejects_duplicate_fields_without_writing(client, connector, register, db_sessions):
    headers, user_id = register("ambiguous-edit@example.com")
    run_id = _finished_run(db_sessions, user_id)["run_id"]
    with db_sessions() as session:
        artifact = session.query(AgentArtifact).filter_by(run_id=run_id, name=FINAL_RESUME_ARTIFACT).one()
        draft = dict(artifact.data)
        draft["resume"] = {**draft["resume"], "contact": ["same@example.com", "same@example.com"]}
        artifact.data = draft
        session.commit()
    access = _connect(client, headers)["access_token"]
    assert "exactly one" in _tool_error(client, access, "replace_tailored_resume_text", run_id=run_id,
                                        old_text="same@example.com", new_text="new@example.com").lower()
    assert _call(client, access, "get_tailored_resume_fields", run_id=run_id)["resume"]["contact"] == [
        "same@example.com", "same@example.com"
    ]

def test_precise_edit_enforces_owner_permissions_and_manual_latex_guard(client, connector, register, db_sessions):
    owner, user_id = register("precise-owner@example.com")
    other, _ = register("precise-other@example.com")
    run_id = _finished_run(db_sessions, user_id)["run_id"]
    access = _connect(client, owner)["access_token"]
    outsider = _connect(client, other)["access_token"]
    assert "not found" in _tool_error(client, outsider, "get_tailored_resume_fields", run_id=run_id).lower()
    assert "not found" in _tool_error(client, outsider, "replace_tailored_resume_text", run_id=run_id,
                                      old_text="x", new_text="y").lower()
    fields = _call(client, access, "get_tailored_resume_fields", run_id=run_id)["resume"]
    with db_sessions() as session:
        run = session.get(AgentRun, run_id)
        run.result = {**run.result, "manual_latex_saved": True}
        session.commit()
    assert "latex" in _tool_error(client, access, "replace_tailored_resume_text", run_id=run_id,
                                  old_text=fields["summary"], new_text="Replacement").lower()
    assert _call(client, access, "get_tailored_resume_fields", run_id=run_id)["resume"] == fields

def _seed_base_resume(db_sessions, user_id: int) -> dict:
    """A structured base resume, as the editor stores it, with known problems."""

    from app.services.resumes.normalized_storage import save_base_resume

    resume = {
        "name": "Jane Doe",
        "contact": {"email": "jane@personal.example", "phone": "", "location": "Toronto, ON", "links": []},
        "summary": "Data analyst building reporting for logistics teams.",
        "skills_section_title": "Skills",
        "skills": [{"label": "", "items": ["Python", "Tableau"]}],
        "experience": [{
            "title": "Data Analyst", "company": "Northwind", "location": "", "subtitle": "",
            "dates": "Jan 2023 - Present",
            "bullets": [
                "Impact: Built carrier delay reporting in Python for the logistics operations team across regions.",
                "Maintained dashboards for regional managers and answered their ad hoc data questions every week.",
            ],
        }],
        "education": [{"degree": "BSc Statistics", "school": "X University", "location": "",
                       "dates": "Sep 2016 - May 2020", "bullets": []}],
        "certifications": [], "additional_sections": [], "extra_sections": [],
    }
    with db_sessions() as session:
        save_base_resume(session, user_id, resume, None, create=True)
        session.commit()
        return resume

def test_the_assistant_gets_the_base_resume_into_shape_with_approval(client, connector, register, db_sessions):
    headers, user_id = register("shape@example.com")
    _seed_base_resume(db_sessions, user_id)
    access = _connect(client, headers)["access_token"]

    review = _call(client, access, "review_base_resume")
    assert review["ready_to_tailor"] is False
    codes = {f["code"] for f in review["findings"]}
    assert {"label_prefix", "thin_entry", "skill_unbacked", "contact_email"} <= codes
    assert "Every skill shown in a bullet" in review["rules"]
    assert review["account_email"] == "shape@example.com"
    first, second = review["resume"]["experience"][0]["bullets"]

    # The person answered the thin-role question; one draft is grounded in it,
    # one invents a number the answer never gave.
    answer = "I automated the weekly carrier report in Python; it saved the ops team about 5 hours a week."
    invented = _tool_error(client, access, "preview_base_resume_changes", changes=[{
        "id": "x", "op": "add_bullet", "ref": ["experience", 0], "basis": "user_answer", "source": answer,
        "text": "Automated the weekly carrier report in Python, saving the ops team 9 hours per week, measured.",
    }])
    assert '"9' in invented and "never invent" in invented

    changes = [
        {"id": "prefix", "op": "replace", "ref": ["experience", 0, "bullets", 0], "original": first,
         "text": "Built carrier delay reporting in Python for the logistics operations team across regions.",
         "reason": "label prefix"},
        {"id": "new", "op": "add_bullet", "ref": ["experience", 0], "basis": "user_answer", "source": answer,
         "text": "Automated the weekly carrier report in Python, saving the operations team about 5 hours per week, an estimate."},
        {"id": "email", "op": "replace", "ref": ["contact", "email"], "original": "jane@personal.example",
         "text": "shape@example.com"},
        {"id": "tableau", "op": "remove", "ref": ["skills", 0, "items", 1], "original": "Tableau"},
    ]
    preview = _call(client, access, "preview_base_resume_changes", changes=changes)
    shown = {c["id"]: c for c in preview["changes"]}
    assert shown["prefix"]["kind"] == "reworded" and shown["prefix"]["original"] == first
    assert shown["new"]["kind"] == "new" and shown["new"]["source"] == answer
    assert shown["tableau"]["kind"] == "removed"
    assert preview["preview_token"]

    # Previewing saved nothing.
    assert client.get("/api/workspace/resume", headers=headers).json()["resume"]["experience"][0]["bullets"] == [first, second]

    # Every change needs a decision; confirmation is required; the token is bound to the drafts.
    assert "has not decided" in _tool_error(
        client, access, "apply_base_resume_changes", changes=changes, preview_token=preview["preview_token"],
        confirmed=True, decisions=[{"id": "prefix", "decision": "approve"}],
    )
    all_decisions = [
        {"id": "prefix", "decision": "approve"},
        {"id": "new", "decision": "edit",
         "text": "Automated the weekly carrier report in Python, saving the operations team about 5 hours per week."},
        {"id": "email", "decision": "approve"},
        {"id": "tableau", "decision": "reject"},
    ]
    assert "approve, edit or reject" in _tool_error(
        client, access, "apply_base_resume_changes", changes=changes, preview_token=preview["preview_token"],
        decisions=all_decisions,
    ).lower()
    tampered = [dict(changes[0], text="Built something else entirely for the logistics team.")] + changes[1:]
    assert "preview them again" in _tool_error(
        client, access, "apply_base_resume_changes", changes=tampered, preview_token=preview["preview_token"],
        confirmed=True, decisions=all_decisions,
    ).lower()

    applied = _call(client, access, "apply_base_resume_changes", changes=changes,
                    preview_token=preview["preview_token"], confirmed=True, decisions=all_decisions)
    assert applied["saved"] is True
    assert {a["id"] for a in applied["applied"]} == {"prefix", "new", "email"}
    assert applied["rejected"] == [{"id": "tableau", "kind": "removed"}]

    saved = client.get("/api/workspace/resume", headers=headers).json()
    assert saved["resume"]["experience"][0]["bullets"] == [
        "Built carrier delay reporting in Python for the logistics operations team across regions.",
        second,
        "Automated the weekly carrier report in Python, saving the operations team about 5 hours per week.",
    ]
    assert saved["resume"]["contact"]["email"] == "shape@example.com"
    assert saved["resume"]["skills"][0]["items"] == ["Python", "Tableau"]  # rejected: kept
    # Tailoring reads `source_text`; the approved edits reach it.
    from app.services.resumes.normalized_storage import current_resume_text
    with db_sessions() as session:
        assert "saving the operations team about 5 hours" in current_resume_text(session, user_id)

    # The same preview cannot be applied twice: the resume it was bound to is gone.
    assert "preview them again" in _tool_error(
        client, access, "apply_base_resume_changes", changes=changes, preview_token=preview["preview_token"],
        confirmed=True, decisions=all_decisions,
    ).lower()

    # The app's one-step Undo reverses the whole batch.
    assert saved["can_undo"] is True
    undone = client.post("/api/workspace/resume/undo", headers=headers)
    assert undone.status_code == 200, undone.text
    restored = client.get("/api/workspace/resume", headers=headers).json()["resume"]
    assert restored["experience"][0]["bullets"] == [first, second]
    assert restored["contact"]["email"] == "jane@personal.example"

def test_base_resume_tools_respect_permissions_and_absent_resumes(client, connector, register, db_sessions):
    headers, user_id = register("noresume@example.com")
    access = _connect(client, headers)["access_token"]
    assert "no base resume" in _tool_error(client, access, "review_base_resume").lower()

    _seed_base_resume(db_sessions, user_id)
    tokens = client.get("/api/connect/assistant/connections", headers=headers)
    assert tokens.status_code == 200, tokens.text
    connection = tokens.json()["connections"][0]
    target = f"/api/connect/assistant/connections/{connection['id']}/permissions"
    assert client.put(target, headers=headers, json={"permissions": ["profile:read"]}).status_code == 200
    # Read-only: can review and preview, cannot save.
    assert _call(client, access, "review_base_resume")["findings"]
    message = _tool_error(client, access, "apply_base_resume_changes", changes=[
        {"id": "a", "op": "add_skill", "text": "SQL"}], decisions=[{"id": "a", "decision": "approve"}],
        preview_token="x", confirmed=True)
    assert "not allowed" in message.lower()

def _seed_opposed_orders(db_sessions, monkeypatch, user_id: int) -> None:
    """Three jobs the reranker ranks p1 > p2 > p3 and retrieval ranks p3 > p2 > p1."""

    from test_match_cache import _posting, _settle_build

    from app.services import career_tools
    from app.services.profile import career_profile
    from app.models.tables import CareerProfile, ResumeDocument

    with db_sessions() as session:
        session.add(CareerProfile(user_id=user_id, ideal_role_profile="Operations analytics in logistics, hands-on, mid-level."))
        session.add(ResumeDocument(user_id=user_id, candidate_name="T", source_text="PROFILE: analyst"))
        session.commit()
        postings = [_posting(session, f"p{n}", title=f"Analyst {n}") for n in (1, 2, 3)]
        posting = session.get(JobPosting, "p3")
        posting.description = (
            "You will own carrier performance reporting in SQL.\n\nBenefits\n"
            "We offer dental, vision and a generous 401k match.\n"
        ) * 3
        session.commit()

        def fake_compute(db, user, config, limit=None, *, rerank=True, **_kwargs):
            return {
                "entries": [
                    {"posting_id": p.id, "score": 90.0 - 10 * i, "local_score": 50.0 + 10 * i,
                     "promoted": True, "fit": {"jev": {"score": 9.0 - i}}}
                    for i, p in enumerate(postings)
                ],
                "reason": "", "reranked": 3, "confident_matches": 3, "occupation_rejected": 0,
                "shortlist": 3, "corpus": {"active": 3, "embedded": 3},
                "pipeline": {"ingest_enabled": False, "embedding_coverage": 1.0},
            }

        monkeypatch.setattr(career_tools, "compute_corpus_matches", fake_compute)
        monkeypatch.setattr(search, "compute_corpus_matches", fake_compute)
        monkeypatch.setattr(career_profile, "compute_corpus_matches", fake_compute)
        monkeypatch.setattr(tailoring, "compute_corpus_matches", fake_compute)
        monkeypatch.setattr(tailoring, "compute_corpus_matches", fake_compute)
        monkeypatch.setattr(ranking, "compute_corpus_matches", fake_compute)
        monkeypatch.setattr(career_tools, "_match_build_blocker", lambda *a, **k: None)
        monkeypatch.setattr(search, "_match_build_blocker", lambda *a, **k: None)
        monkeypatch.setattr(career_profile, "_match_build_blocker", lambda *a, **k: None)
        monkeypatch.setattr(tailoring, "_match_build_blocker", lambda *a, **k: None)
        monkeypatch.setattr(tailoring, "_match_build_blocker", lambda *a, **k: None)
        monkeypatch.setattr(ranking, "_match_build_blocker", lambda *a, **k: None)
        monkeypatch.setattr(career_tools, "start_background_match_build", lambda *a, **k: "test-run")
        monkeypatch.setattr(search, "start_background_match_build", lambda *a, **k: "test-run")
        monkeypatch.setattr(career_profile, "start_background_match_build", lambda *a, **k: "test-run")
        monkeypatch.setattr(tailoring, "start_background_match_build", lambda *a, **k: "test-run")
        monkeypatch.setattr(tailoring, "start_background_match_build", lambda *a, **k: "test-run")
        monkeypatch.setattr(ranking, "start_background_match_build", lambda *a, **k: "test-run")
        _settle_build(session, session.get(User, user_id))


def test_indeed_links_are_cleaned_without_touching_other_job_boards():
    dirty = (
        "https://www.indeed.com/viewjob?jk=29e250217fd6fd2f&from=mcp-claude-jobsearch"
        "&jrtk=1k41sgjuupqkq80p&xpse=abc"
    )
    clean = "https://www.indeed.com/viewjob?jk=29e250217fd6fd2f"
    assert assistant_mcp._indeed_job_url(dirty) == clean
    assert assistant_mcp._indeed_job_url("https://www.indeed.com/uie/clk?e=opaque&jk=29e250217fd6fd2f") == clean
    assert assistant_mcp._indeed_job_url("https://ca.indeed.com/m/viewjob?from=search&jk=29e250217fd6fd2f") == clean
    assert assistant_mcp._indeed_job_url("https://evilindeed.com/viewjob?jk=abc&from=x") == "https://evilindeed.com/viewjob?jk=abc&from=x"
    assert assistant_mcp._indeed_job_url("https://boards.example/jobs?id=1&source=mail") == "https://boards.example/jobs?id=1&source=mail"
    assert assistant_mcp._indeed_job_url("https://www.indeed.com/jobs?q=analyst&from=search") == "https://www.indeed.com/jobs?q=analyst&from=search"

def test_indeed_short_link_uses_only_first_redirect(monkeypatch):
    short = "https://to.indeed.com/aah9zj7h8pv4"
    target = "https://www.indeed.com/viewjob?jk=29e250217fd6fd2f"
    seen = []

    def respond(request):
        seen.append((request.method, str(request.url)))
        return httpx.Response(302, headers={"location": "https://www.indeed.com/uie/clk?e=opaque&jk=29e250217fd6fd2f&from=mcp-claude-jobsearch"})

    real_client = httpx.AsyncClient

    def client(*args, **kwargs):
        return real_client(*args, transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(assistant_mcp.httpx, "AsyncClient", client)
    assert asyncio.run(assistant_mcp._job_url(short)) == target
    assert seen == [("HEAD", short)]
    assert asyncio.run(assistant_mcp._job_url("https://other.example/aah9zj7h8pv4")) == "https://other.example/aah9zj7h8pv4"

    def blocked(request):
        return httpx.Response(403)

    def blocked_client(*args, **kwargs):
        return real_client(*args, transport=httpx.MockTransport(blocked), **kwargs)

    monkeypatch.setattr(assistant_mcp.httpx, "AsyncClient", blocked_client)
    assert asyncio.run(assistant_mcp._job_url(short)) == short

def _hold(db_sessions, user_id: int, posting_id: str, *, stage: str, group: str = "", title: str = "Analyst 9", **posting_fields) -> None:
    """A job this person already holds, on a posting outside their ranking."""

    with db_sessions() as session:
        session.add(JobPosting(
            id=posting_id, identity_key=f"url:{posting_id}", title=title, company="Example Logistics",
            location="Toronto, ON", url=f"https://jobs.example/{posting_id}", description="x" * 400,
            is_active=True, dedupe_group_id=group, **posting_fields,
        ))
        session.flush()
        job = JobRecord(id=f"job-{posting_id}", user_id=user_id, posting_id=posting_id, status="found")
        session.add(job)
        session.flush()
        session.add(Application(id=f"app-{posting_id}", user_id=user_id, job_id=job.id, status=stage))
        session.commit()

def _ids(client, headers, query: str) -> list[str]:
    return [m["posting_id"] for m in client.get(f"/api/workspace/matches?{query}", headers=headers).json()["matches"]]


def _give_facets(db_sessions, posting_id: str, **facets) -> None:
    with db_sessions() as session:
        posting = session.get(JobPosting, posting_id)
        for field, value in facets.items():
            setattr(posting, field, value)
        session.commit()


def _searchable(db_sessions, monkeypatch, user_id: int) -> None:
    """p1 Bank (old, onsite), p2 Bank (remote, mentions LLM), p3 Logistics (mentions LLM and intern)."""

    from datetime import datetime, timedelta, timezone

    _seed_opposed_orders(db_sessions, monkeypatch, user_id)
    with db_sessions() as session:
        p1, p2, p3 = (session.get(JobPosting, pid) for pid in ("p1", "p2", "p3"))
        p1.company, p1.work_arrangement = "Northbank Financial", "onsite"
        p1.posted_at = datetime.now(timezone.utc) - timedelta(days=60)
        p1.description = "Reconcile ledgers for the retail banking team. " * 10
        p2.company, p2.work_arrangement = "Northbank Financial", "remote"
        p2.description = "Build LLM evaluation pipelines for fraud review. " * 10
        p3.description = "Use an LLM to triage carrier exceptions. Intern position. " * 10
        session.commit()


OUTSIDE_URL = "https://careers.example.com/roles/applied-ai-engineer"
OUTSIDE_JD = ("Build retrieval-augmented generation systems in Python and ship them to production. " * 4).strip()

def test_outside_job_must_be_saved_before_tailoring(client, connector, register):
    headers, _ = register("outside-schema@example.com")
    access = _connect(client, headers)["access_token"]

    tools = {tool["name"]: tool for tool in _rpc(client, access, "tools/list")["result"]["tools"]}
    assert "start_agent_tailoring_for_link" not in tools
    assert set(tools["save_external_job"]["inputSchema"]["required"]) == {"url", "title", "company"}
    _tool_error(client, access, "start_agent_tailoring", url=OUTSIDE_URL,
                job_description=OUTSIDE_JD, title="Applied AI Engineer", company="Example Inc")
    _tool_error(client, access, "start_agent_tailoring")
    for missing in ("title", "company"):
        arguments = {"url": OUTSIDE_URL, "title": "Applied AI Engineer", "company": "Example Inc"}
        arguments.pop(missing)
        _tool_error(client, access, "save_external_job", **arguments)
    _tool_error(client, access, "save_external_job", url=OUTSIDE_URL,
                title=" ", company="Example Inc")

def test_an_outside_job_is_saved_and_tailored_without_fetching_the_page(client, connector, register, db_sessions, agent_sessions):
    from sqlalchemy import select

    from app.services.resumes.normalized_storage import save_resume_source

    headers, user_id = register("outside@example.com")
    with db_sessions() as session:
        save_resume_source(session, user_id, "Jane Doe - Python engineer building LLM systems. " * 20)
        session.commit()
    access = _connect(client, headers)["access_token"]

    # The suite refuses every outbound fetch (conftest); passing proves none was made.
    saved = _call(client, access, "save_external_job", url=OUTSIDE_URL,
                  job_description=OUTSIDE_JD, title="Applied AI Engineer", company="Example Inc")
    started = _call(client, access, "start_agent_tailoring", job_id=saved["job_id"])
    assert started["run_id"] and started["job_id"] == saved["job_id"]
    assert started["status"] == "waiting_for_agent"

    with db_sessions() as session:
        job = session.get(JobRecord, started["job_id"])
        assert (job.title, job.company) == ("Applied AI Engineer", "Example Inc")
        assert job.description == OUTSIDE_JD and job.description_source == "manual"
        run = session.get(AgentRun, started["run_id"])
        assert run.kind == "tailoring_external" and run.user_id == user_id
        assert session.scalar(select(Application.status).where(Application.job_id == job.id)) is not None

    listed = _call(client, access, "list_applications")["applications"]
    assert [(app["title"], app["company"]) for app in listed] == [("Applied AI Engineer", "Example Inc")]

def test_indeed_short_link_can_be_saved_by_mcp_without_text_or_tailoring(
    client, connector, register, db_sessions, monkeypatch, agent_sessions
):
    from app.services import career_tools
    from app.services.profile import career_profile
    from app.services.resumes.normalized_storage import save_resume_source
    from sqlalchemy import select

    headers, user_id = register("indeed-save-short@example.com")
    with db_sessions() as session:
        save_resume_source(session, user_id, "Jane Doe - Python engineer building LLM systems. " * 20)
        session.commit()
    access = _connect(client, headers)["access_token"]
    def forbidden_client(**kwargs):
        raise AssertionError("saving a short link must never contact Indeed")
    monkeypatch.setattr(career_tools.httpx, "Client", forbidden_client)
    short = "https://to.indeed.com/aah9zj7h8pv4"
    args = {"url": short, "title": "Applied AI Engineer", "company": "Example Inc"}
    first = _call(client, access, "save_external_job", **args)
    second = _call(client, access, "save_external_job", **args)
    assert first["saved"] and second["job_id"] == first["job_id"]
    with db_sessions() as session:
        job = session.get(JobRecord, first["job_id"])
        assert job.posting.url == short and job.description == ""
        assert session.scalar(select(Application.status).where(Application.job_id == job.id)) == "interested"
        assert session.scalars(select(AgentRun).where(AgentRun.kind == "tailoring")).all() == []
    for bad_url in ("https://to.indeed.com/", "https://[bad", "javascript:alert(1)"):
        _tool_error(client, access, "save_external_job", url=bad_url,
                    title="Engineer", company="Example Inc")
    _tool_error(client, access, "start_agent_tailoring", job_id=first["job_id"])
    enriched = _call(client, access, "save_external_job", **args, job_description=OUTSIDE_JD)
    assert enriched["job_id"] == first["job_id"]
    started = _call(client, access, "start_agent_tailoring", job_id=first["job_id"])
    assert started["job_id"] == first["job_id"]
    with db_sessions() as session:
        assert session.get(JobRecord, first["job_id"]).description == OUTSIDE_JD

def test_saved_external_job_keeps_posting_details_for_later_tailoring(
    client, connector, register, db_sessions, monkeypatch, agent_sessions
):
    from app.services import career_tools
    from app.services.resumes.normalized_storage import save_resume_source

    headers, user_id = register("outside-save-details@example.com")
    with db_sessions() as session:
        save_resume_source(session, user_id, "Jane Doe - Python engineer building LLM systems. " * 20)
        session.commit()
    access = _connect(client, headers)["access_token"]
    monkeypatch.setattr(career_tools.httpx, "Client", lambda **kw: (_ for _ in ()).throw(
        AssertionError("saving supplied text must not fetch the URL")
    ))
    args = {
        "url": OUTSIDE_URL, "title": "Applied AI Engineer", "company": "Example Inc",
        "job_description": OUTSIDE_JD, "location": "Toronto, ON",
        "salary_text": "CAD 120,000-150,000", "work_arrangement": "hybrid",
        "employment_type": "full_time",
    }
    tools = {tool["name"]: tool for tool in _rpc(client, access, "tools/list")["result"]["tools"]}
    assert set(args) <= set(tools["save_external_job"]["inputSchema"]["properties"])
    saved = _call(client, access, "save_external_job", **args)
    assert saved["saved"] and saved["has_tailorable_description"] is True
    assert _call(client, access, "save_external_job", url=OUTSIDE_URL,
                 title=args["title"], company=args["company"])["job_id"] == saved["job_id"]
    with db_sessions() as session:
        job = session.get(JobRecord, saved["job_id"])
        assert (job.description, job.description_source, job.location) == (OUTSIDE_JD, "manual", "Toronto, ON")
        assert (job.salary_text, job.posting.work_arrangement, job.posting.employment_type) == (
            "CAD 120,000-150,000", "hybrid", "full_time"
        )
        assert job.posting.is_remote is False
        assert session.query(AgentRun).filter_by(user_id=user_id).count() == 0
    started = _call(client, access, "start_agent_tailoring", job_id=saved["job_id"])
    assert started["run_id"] and started["status"] == "waiting_for_agent"
    with db_sessions() as session:
        run = session.get(AgentRun, started["run_id"])
        assert run.input["job_description"] == OUTSIDE_JD


def test_mcp_cancel_agent_tailoring_checks_owner_permission_and_terminal_state(
    client, connector, register, db_sessions, agent_sessions
):
    from app.services.resumes.normalized_storage import save_resume_source

    owner, user_id = register("cancel-owner@example.com")
    other, _ = register("cancel-other@example.com")
    with db_sessions() as session:
        save_resume_source(session, user_id, "Jane Doe - Python engineer building LLM systems. " * 20)
        session.commit()
    access = _connect(client, owner)["access_token"]
    other_access = _connect(client, other)["access_token"]
    saved = _call(client, access, "save_external_job", url=OUTSIDE_URL,
                  title="Applied AI Engineer", company="Example Inc", job_description=OUTSIDE_JD)
    started = _call(client, access, "start_agent_tailoring", job_id=saved["job_id"])
    run_id = started["run_id"]
    assert "not found" in _tool_error(client, other_access, "cancel_agent_tailoring_run", run_id=run_id).lower()
    connection = client.get("/api/connect/assistant/connections", headers=owner).json()["connections"][0]
    url = f"/api/connect/assistant/connections/{connection['id']}/permissions"
    assert client.put(url, headers=owner, json={"permissions": ["resumes:read"]}).status_code == 200
    assert "not allowed" in _tool_error(client, access, "cancel_agent_tailoring_run", run_id=run_id).lower()
    assert client.put(url, headers=owner, json={"permissions": ["resumes:read", "resumes:write"]}).status_code == 200
    cancelled = _call(client, access, "cancel_agent_tailoring_run", run_id=run_id)
    assert cancelled == {"run_id": run_id, "status": "cancelled", "cancel_requested": False,
                         "job_id": saved["job_id"]}
    assert _call(client, access, "cancel_agent_tailoring_run", run_id=run_id)["status"] == "cancelled"
    with db_sessions() as session:
        assert session.get(AgentRun, run_id).status == "cancelled"
        assert session.get(JobRecord, saved["job_id"]) is not None
        session.get(AgentRun, run_id).status = "completed"
        session.commit()
    assert _call(client, access, "cancel_agent_tailoring_run", run_id=run_id)["status"] == "completed"
    with db_sessions() as session:
        session.add(AgentRun(id="unrelated-job-search", user_id=user_id, kind="job_search",
                             status="running", input={}))
        session.commit()
    assert "only agent-executed" in _tool_error(
        client, access, "cancel_agent_tailoring_run", run_id="unrelated-job-search"
    ).lower()
    with db_sessions() as session:
        assert session.get(AgentRun, "unrelated-job-search").status == "running"


def test_indeed_mcp_short_link_can_start_tailoring_with_supplied_text(
    client, connector, register, db_sessions, monkeypatch, agent_sessions
):
    from app.services import career_tools
    from app.services.profile import career_profile
    from app.services.resumes.normalized_storage import save_resume_source

    headers, user_id = register("indeed-mcp-short@example.com")
    with db_sessions() as session:
        save_resume_source(session, user_id, "Jane Doe - Python engineer building LLM systems. " * 20)
        session.commit()
    access = _connect(client, headers)["access_token"]

    def forbidden_client(**kwargs):
        raise AssertionError("MCP text-backed link must not make an Indeed HEAD request")

    monkeypatch.setattr(career_tools.httpx, "Client", forbidden_client)
    short = "https://to.indeed.com/aah9zj7h8pv4"
    saved = _call(client, access, "save_external_job", url=short,
                  job_description=OUTSIDE_JD, title="Applied AI Engineer", company="Example Inc")
    started = _call(client, access, "start_agent_tailoring", job_id=saved["job_id"])
    assert started["run_id"] and started["job_id"]
    with db_sessions() as session:
        job = session.get(JobRecord, started["job_id"])
        assert job.posting.url == short
        assert job.description == OUTSIDE_JD

def _explode_on_model_calls(monkeypatch):
    from app.services import career_tools
    from app.services.profile import career_profile

    def _explode(*args, **kwargs):
        raise AssertionError(f"SwiftFit made a model call: {args[0] if args else kwargs}")

    monkeypatch.setattr(career_tools, "call_json", _explode)
    monkeypatch.setattr(career_profile, "call_json", _explode)
    monkeypatch.setattr(career_profile, "call_json", _explode)
    monkeypatch.setattr(tailoring, "call_json", _explode)
    monkeypatch.setattr(tailoring, "call_json", _explode)
    monkeypatch.setattr(career_profile, "call_json", _explode)

def _to_ideal_role_step(client, access) -> None:
    _call(client, access, "save_resume", resume_text=RESUME)


