"""The lite deployment: in-process worker, no idle database traffic, admin panel.

See LITE.md. What these pin down:

  * a committed write to agent_runs wakes the worker; a rollback or a write
    that changed nothing does not (otherwise an idle worker wakes itself);
  * the lite worker executes queued work WITHOUT polling;
  * an idle lite process issues no queries at all (the reaper sleeps);
  * LITE_MODE refuses any role but `all`;
  * lite startup never starts the corpus/vector warm loops;
  * the admin panel routes the frontend still uses answer, and crawl ones don't.
"""

from __future__ import annotations

import threading
import time
import uuid

import pytest
from sqlalchemy import update

import app.worker as worker
from app.core.config import get_settings
from app.models.tables import AgentRun, User
from app.services.runs import run_dispatch, wake

ALL_KINDS = list(run_dispatch.ALL_KINDS)


@pytest.fixture
def lite(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "lite_mode", True, raising=False)
    # Polling would be caught: the poll interval is longer than any test.
    monkeypatch.setattr(settings, "worker_poll_seconds", 600.0, raising=False)
    monkeypatch.setattr(settings, "lite_idle_wait_seconds", 600.0, raising=False)
    worker._stopping.clear()
    yield settings
    worker._stopping.set()
    wake.notify()
    worker._stopping.clear()


@pytest.fixture
def engine(db_sessions):
    bound = db_sessions.kw["bind"]
    wake.install(bound)
    return bound


@pytest.fixture
def queued(db_sessions, engine):
    import app.db as db_module

    original = db_module.SessionLocal
    worker_original = worker.SessionLocal
    db_module.SessionLocal = db_sessions
    worker.SessionLocal = db_sessions
    try:
        with db_sessions() as session:
            session.add(User(id=1, email="w@example.com", password_hash="x", email_verified=True))
            session.commit()

        def _make(kind: str = "interview_prep") -> str:
            run_id = uuid.uuid4().hex
            with db_sessions() as session:
                session.add(AgentRun(id=run_id, user_id=1, kind=kind, status="queued", input={}))
                session.commit()
            return run_id

        yield _make
    finally:
        db_module.SessionLocal = original
        worker.SessionLocal = worker_original


def test_a_committed_agent_runs_write_wakes_the_worker(queued):
    before = wake.generation()
    queued()
    assert wake.generation() != before


def test_a_rolled_back_or_empty_write_does_not_wake(db_sessions, queued):
    queued()
    before = wake.generation()

    with db_sessions() as session:
        session.add(AgentRun(id=uuid.uuid4().hex, user_id=1, kind="interview_prep", status="queued", input={}))
        session.flush()
        session.rollback()
    assert wake.generation() == before

    # An UPDATE that matches nothing is what an empty claim would look like;
    # waking on it would make an idle worker wake itself forever.
    with db_sessions() as session:
        session.execute(update(AgentRun).where(AgentRun.id == "nope").values(status="queued"))
        session.commit()
    assert wake.generation() == before


def test_the_lite_worker_runs_queued_work_without_polling(db_sessions, queued, lite, monkeypatch):
    done = threading.Event()

    def _ok(run):
        with db_sessions() as session:
            fresh = session.get(AgentRun, run.id)
            fresh.status = "completed"
            session.commit()
        done.set()

    monkeypatch.setitem(run_dispatch.HANDLERS, "interview_prep", _ok)
    slot = threading.Thread(target=worker._slot_loop, args=("lite-test", 0, ALL_KINDS), daemon=True)
    slot.start()
    time.sleep(0.2)  # let the slot find the queue empty and go to sleep

    run_id = queued()
    assert done.wait(5.0), "the enqueue did not wake the lite worker"
    with db_sessions() as session:
        assert session.get(AgentRun, run_id).status == "completed"

    worker._stopping.set()
    wake.notify()
    slot.join(5.0)
    assert not slot.is_alive()


def test_an_idle_lite_process_issues_no_queries(lite, monkeypatch):
    calls: list[int] = []

    def _counting_session():
        calls.append(1)
        raise AssertionError("the idle lite reaper opened a database session")

    monkeypatch.setattr(worker, "SessionLocal", _counting_session)
    reaper = threading.Thread(target=worker._reaper_loop, daemon=True)
    reaper.start()
    time.sleep(0.3)
    worker._stopping.set()
    wake.notify()
    reaper.join(5.0)
    assert not reaper.is_alive()
    assert calls == []


def test_lite_mode_needs_the_all_role(monkeypatch):
    from app.core.config import validate_runtime_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "lite_mode", True, raising=False)
    monkeypatch.setattr(settings, "app_role", "web", raising=False)
    with pytest.raises(RuntimeError, match="LITE_MODE needs APP_ROLE=all"):
        validate_runtime_settings()


def test_lite_startup_has_no_warm_loops(monkeypatch):
    import app.main as main

    # The corpus and vector warm loops are gone from the lite branch entirely:
    # a timer touching the database keeps a Neon compute awake.
    assert not hasattr(main, "_warm_corpus_caches")
    assert not hasattr(main, "_keep_vector_index_warm")

    started: list[str] = []
    monkeypatch.setattr(main, "start_scheduler", lambda: started.append("scheduler"))
    monkeypatch.setattr(main, "reap_stale_agent_runs", lambda: started.append("reap"))
    monkeypatch.setattr(worker, "start_inprocess", lambda: started.append("worker"))

    monkeypatch.setattr("app.auth.ensure_local_user", lambda db: started.append("local_user"))
    main.start_runtime()
    assert started == ["local_user", "scheduler", "reap", "worker"]


@pytest.fixture
def as_admin(monkeypatch):
    def _grant(email: str):
        monkeypatch.setattr(get_settings(), "admin_emails", email, raising=False)
        monkeypatch.setattr("app.auth.admin_emails", lambda: {email.lower()})

    return _grant


def test_the_admin_panel_answers_on_the_lite_backend(client, register, as_admin, db_sessions):
    as_admin("boss@example.com")
    admin_headers, admin_id = register("boss@example.com")
    user_headers, _ = register("someone@example.com")

    with db_sessions() as session:
        session.add(AgentRun(id="run-1", user_id=admin_id, kind="tailoring", status="completed",
                             input={}, result={"layout": {"source": "fit"}}))
        session.commit()

    settings = client.get("/api/admin/settings", headers=admin_headers)
    assert settings.status_code == 200
    body = settings.json()
    assert {"tasks", "providers", "routes", "provider_keys", "effective"} <= set(body)
    assert body["job_search"] == {}

    runs = client.get("/api/admin/tailor-runs", headers=admin_headers).json()["runs"]
    assert [run["id"] for run in runs] == ["run-1"]
    detail = client.get("/api/admin/tailor-runs/run-1", headers=admin_headers)
    assert detail.status_code == 200 and detail.json()["run"]["id"] == "run-1"

    assert client.get("/api/admin/leases", headers=admin_headers).status_code == 200

    # Ordinary accounts cannot reach it.
    assert client.get("/api/admin/settings", headers=user_headers).status_code in (403, 404)
    # The crawl surface was not ported.
    assert client.get("/api/admin/raw-crawlers", headers=admin_headers).status_code == 404


def test_the_admin_panel_ports_no_crawler_code():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app/api/admin_panel.py").read_text()
    for banned in ("raw_crawl", "corpus_ingest", "app.services.ingestion", "idle_stop", "seo_census"):
        assert banned not in source, banned


def test_lite_postgres_connections_close_when_idle(monkeypatch):
    """Neon will not suspend while any connection is open, idle or not."""

    import sqlalchemy

    import app.db as db_module

    captured: dict = {}
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda url, **kw: captured.update(kw))
    monkeypatch.setattr(db_module, "create_engine", lambda url, **kw: captured.update(kw))
    monkeypatch.setattr(db_module, "database_url", lambda: "postgresql+psycopg://u:p@db.example/x")
    settings = get_settings()

    monkeypatch.setattr(settings, "lite_mode", True, raising=False)
    db_module._build_engine()
    assert captured["connect_args"]["options"] == "-c idle_session_timeout=60000"

    captured.clear()
    monkeypatch.setattr(settings, "lite_mode", False, raising=False)
    db_module._build_engine()
    assert "options" not in captured["connect_args"], "the full stack keeps its pool as it was"
