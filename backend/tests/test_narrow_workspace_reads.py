

from __future__ import annotations


def _unexpected(*_args, **_kwargs):
    raise AssertionError("broad workspace loader was called")


def test_profile_read_does_not_load_the_workspace(client, register, monkeypatch):
    import app.api.workspace as workspace

    headers, _ = register("profile-only@example.com")
    monkeypatch.setattr(workspace, "get_recent_applications", _unexpected)

    response = client.get("/api/workspace/profile", headers=headers)

    assert response.status_code == 200
    assert response.json() == {"profile": None}


def test_applications_read_does_not_load_profile_or_jobs(client, register, monkeypatch):
    import app.api.workspace as workspace

    headers, _ = register("applications-only@example.com")
    monkeypatch.setattr(workspace, "serialize_profile", _unexpected)

    response = client.get("/api/workspace/applications", headers=headers)

    assert response.status_code == 200
    assert response.json() == {
        "applications": [],
        "application_stats": {"total": 0, "by_status": {}, "tailored": 0},
    }


def test_api_responses_expose_immediate_app_and_database_timing(client, register):
    headers, _ = register("timing@example.com")

    response = client.get("/api/workspace/profile", headers=headers)

    assert response.headers["x-request-id"]
    timing = response.headers["server-timing"]
    assert "app;dur=" in timing
    assert "db;dur=" in timing
    assert "queries" in timing
    assert 'desc="0 queries"' not in timing
