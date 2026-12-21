

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

LOCAL_ROUTES = [
    ("GET", "/api/settings"),
    ("GET", "/api/workspace/profile"),
    ("GET", "/api/workspace/applications"),
    ("GET", "/api/agent/runs"),
]


@pytest.mark.parametrize("method,path", LOCAL_ROUTES)
def test_a_caller_without_a_token_is_the_local_account(client, method, path):
    response = client.request(method, path)
    assert response.status_code == 200, f"{method} {path} returned {response.status_code}"


def test_the_local_account_is_one_stable_row(client):
    first = client.get("/api/auth/me").json()
    second = client.get("/api/auth/me").json()
    assert first["email"] == "local@localhost"
    assert first["id"] == second["id"]
    assert first["is_admin"] is True


def test_a_request_for_another_host_name_is_refused(client):
    # DNS rebinding: a page on evil.example pointed its name at 127.0.0.1.
    response = client.get("/api/settings", headers={"Host": "evil.example"})
    assert response.status_code == 421


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8000", "[::1]:8000", "app.localhost"])
def test_local_host_names_are_served(client, host):
    assert client.get("/api/auth/me", headers={"Host": host}).status_code == 200


def test_a_cross_site_write_is_refused(client):
    response = client.put(
        "/api/settings", json={}, headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}
    )
    assert response.status_code == 403
    response = client.put("/api/settings", json={}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


def test_a_same_origin_write_is_allowed(client):
    response = client.put(
        "/api/settings", json={}, headers={"Origin": "http://localhost:3000", "Sec-Fetch-Site": "same-origin"}
    )
    assert response.status_code != 403


def test_a_cross_site_read_is_not_blocked_by_the_guard(client):
    # CORS keeps the response from the other page; the guard only stops writes.
    assert client.get("/api/auth/me", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200


def test_allow_remote_lifts_only_the_host_check(client, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "allow_remote", True)
    assert client.get("/api/auth/me", headers={"Host": "swiftfit.example"}).status_code == 200
    response = client.put("/api/settings", json={}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


@pytest.mark.parametrize("token", ["", "garbage", "a.b", "not.a.real.token"])
def test_malformed_tokens_are_401_not_500(client, token):
    response = client.get("/api/settings", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_expired_token_is_rejected(client, register):
    from app.auth import create_token
    from app.core.config import get_settings

    headers, _ = register("expiry@example.com")
    settings = get_settings()
    original = settings.auth_token_hours
    try:
        object.__setattr__(settings, "auth_token_hours", -1)

        class _U:
            id, email = 1, "expiry@example.com"

        stale = create_token(_U())
    finally:
        object.__setattr__(settings, "auth_token_hours", original)
    response = client.get("/api/settings", headers={"Authorization": f"Bearer {stale}"})
    assert response.status_code == 401
    assert "expired" in response.text.lower()


def test_a_tampered_payload_fails_signature_check(client, register):
    import base64
    import json

    headers, _ = register("tamper@example.com")
    token = headers["Authorization"].split(" ", 1)[1]
    body, signature = token.split(".", 1)
    padded = body + "=" * (-len(body) % 4)
    payload = json.loads(base64.urlsafe_b64decode(padded))
    payload["sub"] = str(int(payload["sub"]) + 1)
    forged_body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    response = client.get("/api/settings", headers={"Authorization": f"Bearer {forged_body}.{signature}"})
    assert response.status_code == 401





def test_settings_are_isolated_between_users(client, register):

    alice, _ = register("alice@example.com")
    bob, _ = register("bob@example.com")

    client.put(
        "/api/settings",
        headers=alice,
        json={"base_resume": "ALICE RESUME", "llm_config": {"provider": "anthropic"}, "tailoring_prompt": "alice"},
    )
    seen_by_bob = client.get("/api/settings", headers=bob)
    assert seen_by_bob.status_code == 200
    body = seen_by_bob.json()
    assert "ALICE RESUME" not in str(body)
    assert body["tailoring_prompt"] != "alice"


def test_another_users_run_is_not_readable(client, register):

    from app.models.tables import AgentRun

    alice, alice_id = register("owner@example.com")
    mallory, _ = register("mallory@example.com")

    from app.db import get_db
    from app.main import app

    session = next(app.dependency_overrides[get_db]())
    run = AgentRun(
        id="run-owned-by-alice",
        user_id=alice_id,
        status="completed",
        company="ACME",
        role_title="Analyst",
        job_url="",
        input={},
    )
    session.add(run)
    session.commit()

    assert client.get(f"/api/agent/runs/{run.id}", headers=alice).status_code == 200
    stolen = client.get(f"/api/agent/runs/{run.id}", headers=mallory)
    assert stolen.status_code in (403, 404), f"leaked another user's run: {stolen.status_code}"
    assert "ACME" not in stolen.text


def test_saved_api_key_is_never_returned_to_the_client(client, register):

    from app.core.secrets import MASK_SENTINEL

    headers, _ = register("keys@example.com")
    client.put(
        "/api/settings",
        headers=headers,
        json={
            "base_resume": "",
            "llm_config": {"provider": "anthropic", "apiKeys": {"anthropic": "sk-ant-super-secret"}},
            "tailoring_prompt": "",
        },
    )
    body = client.get("/api/settings", headers=headers).json()
    assert "sk-ant-super-secret" not in str(body)
    assert body["llm_config"]["apiKeys"]["anthropic"] == MASK_SENTINEL


def test_echoing_the_mask_back_preserves_the_stored_key(client, register):

    from app.core.secrets import decrypt_config_secrets
    from app.db import get_db
    from app.main import app
    from app.models.tables import UserSettings

    headers, user_id = register("roundtrip@example.com")
    client.put(
        "/api/settings",
        headers=headers,
        json={
            "base_resume": "",
            "llm_config": {"provider": "anthropic", "apiKeys": {"anthropic": "sk-ant-keep-me"}},
            "tailoring_prompt": "",
        },
    )
    echoed = client.get("/api/settings", headers=headers).json()["llm_config"]
    echoed["provider"] = "openai"
    client.put(
        "/api/settings",
        headers=headers,
        json={"base_resume": "", "llm_config": echoed, "tailoring_prompt": ""},
    )

    session = next(app.dependency_overrides[get_db]())
    row = session.get(UserSettings, user_id)
    assert decrypt_config_secrets(row.llm_config)["apiKeys"]["anthropic"] == "sk-ant-keep-me"
    assert row.llm_config["provider"] == "openai"
    assert "sk-ant-keep-me" not in str(row.llm_config)


def test_clearing_a_key_still_clears_it(client, register):

    from app.core.secrets import decrypt_config_secrets
    from app.db import get_db
    from app.main import app
    from app.models.tables import UserSettings

    headers, user_id = register("clearing@example.com")
    client.put(
        "/api/settings",
        headers=headers,
        json={
            "base_resume": "",
            "llm_config": {"apiKeys": {"anthropic": "sk-ant-remove-me"}},
            "tailoring_prompt": "",
        },
    )
    echoed = client.get("/api/settings", headers=headers).json()["llm_config"]
    echoed["apiKeys"]["anthropic"] = ""
    client.put(
        "/api/settings",
        headers=headers,
        json={"base_resume": "", "llm_config": echoed, "tailoring_prompt": ""},
    )

    session = next(app.dependency_overrides[get_db]())
    row = session.get(UserSettings, user_id)
    assert decrypt_config_secrets(row.llm_config)["apiKeys"]["anthropic"] == ""


def test_workspace_routes_replace_the_chat_prefix_without_reintroducing_turns():
    from app.main import app

    paths = set(app.openapi()["paths"])
    for suffix in ("profile", "applications", "resume", "onboarding", "jobs/from-link"):
        assert f"/api/workspace/{suffix}" in paths
        assert f"/api/chat/{suffix}" not in paths
    assert not any(path.startswith("/api/chat/") for path in paths)
    assert not {"/api/workspace/turn", "/api/workspace/state", "/api/workspace/clear"} & paths
    # Lite has no job discovery: no ranked list and no public corpus pages.
    assert not any(path.startswith(("/api/workspace/matches", "/api/public/")) for path in paths)
