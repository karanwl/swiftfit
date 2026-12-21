

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

from datetime import datetime, timezone  # noqa: E402

import pytest  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.services.runs import quiet_hours


@pytest.fixture(autouse=True)
def _fresh_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _at(hour: int, minute: int = 0) -> datetime:

    return datetime(2026, 8, 31, hour, minute, tzinfo=timezone.utc)


def _configure(monkeypatch, start: str, end: str, tz: str = "UTC") -> None:
    monkeypatch.setenv("QUIET_HOURS_START", start)
    monkeypatch.setenv("QUIET_HOURS_END", end)
    monkeypatch.setenv("QUIET_HOURS_TZ", tz)
    get_settings.cache_clear()


def test_a_plain_window_covers_only_its_own_hours(monkeypatch):
    _configure(monkeypatch, "01:00", "07:00")
    assert quiet_hours.is_quiet(_at(3)) is True
    assert quiet_hours.is_quiet(_at(1)) is True, "the start is inclusive"
    assert quiet_hours.is_quiet(_at(7)) is False, "the end is exclusive"
    assert quiet_hours.is_quiet(_at(12)) is False


def test_a_window_that_wraps_midnight_is_one_window(monkeypatch):

    _configure(monkeypatch, "22:00", "06:00")
    assert quiet_hours.is_quiet(_at(23)) is True
    assert quiet_hours.is_quiet(_at(2)) is True
    assert quiet_hours.is_quiet(_at(12)) is False
    assert quiet_hours.is_quiet(_at(21, 59)) is False


def test_the_window_is_read_in_its_configured_timezone(monkeypatch):

    _configure(monkeypatch, "01:00", "07:00", tz="America/Toronto")
    assert quiet_hours.is_quiet(_at(6)) is True, "02:00 in Toronto"
    assert quiet_hours.is_quiet(_at(3)) is False, "23:00 the previous evening"


def test_an_empty_window_disables_it(monkeypatch):
    _configure(monkeypatch, "03:00", "03:00")
    assert quiet_hours.window() is None
    assert quiet_hours.is_quiet(_at(3)) is False


def test_an_unparseable_setting_fails_towards_staying_awake(monkeypatch):

    _configure(monkeypatch, "not-a-time", "07:00")
    assert quiet_hours.is_quiet(_at(3)) is False


def test_an_unknown_timezone_keeps_the_window_rather_than_dropping_it(monkeypatch):

    _configure(monkeypatch, "01:00", "07:00", tz="Mars/Olympus_Mons")
    assert quiet_hours.is_quiet(_at(3)) is True


