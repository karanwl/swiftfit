

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

from app.services import db_statements  # noqa: E402


def test_a_non_postgres_backend_reports_unavailable_rather_than_raising(db_sessions):

    session = db_sessions()
    try:
        result = db_statements.top_statements(session)
    finally:
        session.close()

    assert result["available"] is False
    assert "PostgreSQL" in result["reason"]
    assert result["statements"] == []


def test_a_missing_extension_is_a_reason_not_an_exception(db_sessions, monkeypatch):

    session = db_sessions()

    class _PGBind:
        dialect = type("D", (), {"name": "postgresql"})()

    monkeypatch.setattr(session, "get_bind", lambda: _PGBind())

    def _boom(*_args, **_kwargs):
        raise RuntimeError('relation "pg_stat_statements" does not exist')

    monkeypatch.setattr(session, "execute", _boom)
    monkeypatch.setattr(session, "rollback", lambda: None)
    monkeypatch.setattr(db_statements, "bound_query_time", lambda *a, **k: None, raising=False)

    result = db_statements.top_statements(session)
    session.close()

    assert result["available"] is False
    assert "pg_stat_statements" in result["reason"]
    assert result["statements"] == []


def test_the_limit_is_capped(db_sessions, monkeypatch):

    session = db_sessions()
    seen = {}

    class _PGBind:
        dialect = type("D", (), {"name": "postgresql"})()

    monkeypatch.setattr(session, "get_bind", lambda: _PGBind())

    def _execute(statement, params=None):
        if params and "limit" in params:
            seen["limit"] = params["limit"]
        raise RuntimeError("stop here — the bind is what is under test")

    monkeypatch.setattr(session, "execute", _execute)
    monkeypatch.setattr(session, "rollback", lambda: None)

    db_statements.top_statements(session, limit=10_000)
    session.close()

    assert seen["limit"] == db_statements.MAX_LIMIT
