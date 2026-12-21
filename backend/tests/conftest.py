

from __future__ import annotations

import os
import time

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")
# TestClient sends `Host: testserver`; the local guard must count it as local.
os.environ.setdefault("SWIFTFIT_ALLOWED_HOSTS", "testserver")
os.environ.setdefault("SWIFTFIT_SERVE_UI", "0")
# No test may reach GitHub. tests/test_updates.py lifts this and stubs the fetch.
os.environ.setdefault("SWIFTFIT_UPDATE_CHECK", "0")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402


@pytest.fixture
def db_sessions():

    import tempfile
    from pathlib import Path

    from app.models.tables import Base

    handle, db_path = tempfile.mkstemp(prefix="agentic-resume-test-", suffix=".sqlite")
    os.close(handle)
    engine = create_engine(
        f"sqlite+pysqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 5},
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    Base.metadata.create_all(engine)
    from app.services.metering.usage import reset_pending as reset_usage_buffer

    def _reset_process_caches() -> None:

        # Not a cache but the same hazard: buffered usage counters written
        # against a database that no longer exists.
        reset_usage_buffer()

    _reset_process_caches()
    yield sessionmaker(bind=engine, autocommit=False, autoflush=False)
    _reset_process_caches()
    engine.dispose()
    for suffix in ("", "-wal", "-shm"):
        # Windows AV/indexer can hold a just-closed handle open for a moment
        # after dispose() returns; a short retry clears it without turning a
        # passed test into a fixture-teardown error over cleanup, not
        # correctness. The OS temp dir sweeps up anything that still loses
        # the race.
        path = Path(db_path + suffix)
        for attempt in range(5):
            try:
                path.unlink(missing_ok=True)
                break
            except PermissionError:
                if attempt == 4:
                    break
                time.sleep(0.1)


@pytest.fixture
def client(db_sessions, monkeypatch):

    import app.main as main
    from app.db import get_db

    monkeypatch.setattr(main, "start_runtime", lambda: None)

    def override_get_db():
        db = db_sessions()
        try:
            yield db
        finally:
            db.close()

    main.app.dependency_overrides[get_db] = override_get_db
    with TestClient(main.app) as test_client:
        yield test_client
    main.app.dependency_overrides.clear()


@pytest.fixture
def register(client, db_sessions):


    def _register(email: str, password: str = "correct-horse-battery"):

        from app.auth import create_token
        from app.models.tables import User

        with db_sessions() as session:
            user = User(email=email.strip().lower(), password_hash="", email_verified=True)
            session.add(user)
            session.commit()
            session.refresh(user)
            return {"Authorization": f"Bearer {create_token(user)}"}, user.id

    return _register


@pytest.fixture
def grant_extended(db_sessions):
    """Give one account the admin grant that enables custom tailoring prompts."""

    def _grant(user_id: int, mode: str = "extended") -> None:
        from app.models.tables import AdminSetting
        from app.services.resumes import resume_shape

        with db_sessions() as session:
            key = resume_shape.tailoring_mode_setting_key(user_id)
            row = session.get(AdminSetting, key)
            if row is None:
                session.add(AdminSetting(key=key, value={"tailoring_mode": mode}, updated_by="test"))
            else:
                row.value = {"tailoring_mode": mode}
            session.commit()

    return _grant


@pytest.fixture(autouse=True)
def _ai_provider_configured(monkeypatch):
    """Most tests are about what happens AFTER a model is reachable, so the
    suite runs as if an AI provider were set up. `ai_not_ready` undoes it, and
    `tests/test_ai_settings.py` exercises the real check."""

    from app.services.metering import pricing

    monkeypatch.setattr(pricing, "ai_ready", lambda: True)


@pytest.fixture
def ai_not_ready(monkeypatch):
    from app.services.metering import pricing

    monkeypatch.setattr(pricing, "ai_ready", lambda: False)


@pytest.fixture
def real_ai_ready(monkeypatch):
    """The real `ai_ready`, for tests of the routing itself."""


    from app.services.metering import pricing

    monkeypatch.setattr(pricing, "ai_ready", _REAL_AI_READY)


@pytest.fixture(autouse=True)
def _isolate_usage_context():

    from app.services.metering.usage import reset_usage_owner

    reset_usage_owner()
    yield
    reset_usage_owner()


@pytest.fixture(autouse=True)
def _no_outbound_page_fetches(monkeypatch):


    # THE SUITE MUST NOT REACH THE INTERNET. `/api/workspace/jobs/from-link` now
    # opens the page a user pasted, so without this every test that posts a link
    # makes a real DNS lookup and a real request — slow, flaky, and silently
    # dependent on whoever owns the hostname in the fixture.
    #
    # The default is the REFUSAL, so a test that says nothing about fetching is
    # testing the paste path exactly as it reads. A test that wants the page to
    # be readable says so, with `readable_page`.
    from app.services.jobs import link_read

    def _refuse(url, **_kwargs):
        raise link_read.JobPageUnreadable("no fetch is configured for this test")

    monkeypatch.setattr(link_read, "fetch_job_posting", _refuse)
    yield


@pytest.fixture
def readable_page(monkeypatch):


    from app.services.jobs import link_read

    def _install(
        description: str,
        *,
        title: str = "",
        company: str = "",
        location: str = "",
        only_for: str = "",
    ) -> list[str]:

        seen: list[str] = []

        def _fetch(url, **_kwargs):
            seen.append(url)
            if only_for and only_for not in url:
                raise link_read.JobPageUnreadable("no fetch is configured for this URL")
            return link_read.FetchedPosting(
                description=description,
                title=title,
                company=company,
                location=location,
                via="test",
            )

        monkeypatch.setattr(link_read, "fetch_job_posting", _fetch)
        return seen

    return _install


def grown_past(resume: dict, pages: float) -> dict:
    """`resume` with its longest entry lengthened until it measures at least
    `pages` at the default layout.

    THE FIXTURE'S SIZE IS A PROPERTY OF THE FONT, and several tests need an
    input that genuinely overflows in order to test something else entirely —
    the escalation order, the dead zone, whether a pin holds. Those thresholds
    were hardcoded against Helvetica; switching the document to Times (narrower
    at the same size) shrank `tailored_resume_two_pages.json` from 1.48 pages
    to 1.25 and failed nine tests that are not about fonts at all.

    So the size is derived. Bullets are duplicated, which is fine for layout
    tests and would NOT be for a lint test — nothing here is measuring
    originality.
    """

    from copy import deepcopy

    from app.services.resumes.tailoring.rendering.layout_fit import estimate_pages

    out = deepcopy(resume)
    body = out.get("resume", out)
    entries = list(body.get("experience") or [])
    projects = body.get("projects") or {}
    entries += list((projects.get("items") if isinstance(projects, dict) else projects) or [])
    entries = [entry for entry in entries if entry.get("bullets")]
    assert entries, "nothing to grow"

    for _ in range(200):
        if estimate_pages(out) >= pages:
            return out
        for entry in entries:
            entry["bullets"] = entry["bullets"] + [entry["bullets"][0]]
            if estimate_pages(out) >= pages:
                return out
    raise AssertionError(f"could not grow the fixture past {pages} pages")


from app.services.metering.pricing import ai_ready as _REAL_AI_READY  # noqa: E402
