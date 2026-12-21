"""The update notice: compare against GitHub's latest release, never fail loudly."""

from __future__ import annotations

import pytest

from app.services import updates


@pytest.fixture
def github(monkeypatch):
    """Stub GitHub. Each test sets `state["release"]` or `state["error"]`."""

    state: dict = {"calls": 0, "release": {"version": "9.9.9", "url": "https://example.test/r", "published_at": None}}

    def fake_fetch(current):
        state["calls"] += 1
        if state.get("error"):
            raise state["error"]
        return state["release"]

    monkeypatch.delenv("SWIFTFIT_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(updates, "_fetch_latest", fake_fetch)
    updates.reset_cache()
    yield state
    updates.reset_cache()


def test_parse_version_accepts_releases_only():
    assert updates.parse_version("v1.2.3") == (1, 2, 3)
    assert updates.parse_version("1.10.0") > updates.parse_version("1.9.9")
    for value in ("dev", "0.0.0-dev", "1.2", "1.2.3-rc1", ""):
        assert updates.parse_version(value) is None


def test_newer_release_is_offered(github):
    result = updates.status("1.1.0", enabled=True)
    assert result["update_available"] is True
    assert result["latest"] == "9.9.9" and result["url"] == "https://example.test/r"


def test_same_or_older_release_is_not_offered(github):
    github["release"]["version"] = "1.1.0"
    assert updates.status("1.1.0", enabled=True)["update_available"] is False
    updates.reset_cache()
    github["release"]["version"] = "1.0.9"
    assert updates.status("1.1.0", enabled=True)["update_available"] is False


def test_result_is_cached_and_failures_are_quiet(github):
    updates.status("1.1.0", enabled=True)
    updates.status("1.1.0", enabled=True)
    assert github["calls"] == 1
    updates.reset_cache()
    github["error"] = OSError("offline")
    result = updates.status("1.1.0", enabled=True)
    assert result["update_available"] is False and result["latest"] is None
    updates.status("1.1.0", enabled=True)
    assert github["calls"] == 2  # a failure is cached too, so offline does not mean a request per page


def test_disabled_and_dev_builds_never_contact_github(github, monkeypatch):
    assert updates.status("1.1.0", enabled=False)["enabled"] is False
    assert updates.status("dev", enabled=True)["update_available"] is False
    monkeypatch.setenv("SWIFTFIT_UPDATE_CHECK", "0")
    locked = updates.status("1.1.0", enabled=True)
    assert locked["enabled"] is False and locked["locked_off"] is True
    assert github["calls"] == 0


def test_settings_toggle_round_trips(client, register, github, monkeypatch):
    monkeypatch.setattr("app.api.app_info.app_version", lambda: "1.1.0")
    headers, _ = register("updates@example.com")
    first = client.get("/api/app/version", headers=headers).json()
    assert first["enabled"] is True and first["update_available"] is True
    off = client.put("/api/app/update-check", headers=headers, json={"enabled": False}).json()
    assert off["enabled"] is False and off["update_available"] is False
    calls = github["calls"]
    again = client.get("/api/app/version", headers=headers).json()
    assert again["enabled"] is False and github["calls"] == calls
