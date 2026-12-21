

from __future__ import annotations

import builtins

import pytest

from app.services.runs import capacity


def test_snapshot_survives_a_platform_without_resource(db_sessions, monkeypatch):

    real_import = builtins.__import__

    def _no_resource(name, *args, **kwargs):
        if name == "resource":
            raise ImportError("No module named 'resource'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_resource)

    with db_sessions() as db:
        snapshot = capacity.snapshot(db)

    process = snapshot["process"]
    # None, NOT 0.0 — a dashboard must not read "unmeasured" as "using nothing".
    assert process["max_rss_mb"] is None
    # The rest of the payload is unaffected; the guard must not swallow more
    # than the one number it is guarding.
    assert process["role"]
    assert process["pid"] > 0
    assert process["threads"] >= 1
    assert "db_pool" in snapshot


def test_snapshot_reports_memory_where_resource_exists(db_sessions):

    pytest.importorskip("resource")

    with db_sessions() as db:
        snapshot = capacity.snapshot(db)

    assert snapshot["process"]["max_rss_mb"] > 0
