"""Postgres-backed concurrency tests.

SQLite serializes writers, so the races these tests exercise — `FOR UPDATE
SKIP LOCKED`, READ COMMITTED stale reads, advisory locks, lease reclamation —
are invisible there. This file runs the same claims against a real Postgres,
which is where the architecture actually has to hold. It skips (not fails) when
no `TEST_DATABASE_URL` is set, so a developer without a local Postgres can still
run the rest of the suite; CI provides the URL and these run for real.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL not set — set it to a throwaway Postgres to run concurrency tests",
)


@pytest.fixture
def pg_db():
    from sqlalchemy import create_engine, event, text
    from sqlalchemy.orm import sessionmaker

    from app.models.tables import Base

    engine = create_engine(
        TEST_DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1),
        pool_size=10,
        max_overflow=30,
    )
    with engine.connect() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        conn.commit()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)

    @event.listens_for(engine, "connect")
    def _fk(dbapi_connection, _record):
        pass

    sessions = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    yield sessions
    Base.metadata.drop_all(engine)
    engine.dispose()


def _user(sessions, uid: int) -> None:
    from app.models.tables import User

    with sessions() as db:
        db.add(User(email=f"c{uid}@example.com", password_hash="", email_verified=True))
        db.commit()


def _enqueue(sessions, uid: int, n: int, kind: str = "tailoring") -> list[str]:
    from app.models.tables import AgentRun
    from app.services.runs import run_lanes

    ids: list[str] = []
    with sessions() as db:
        for _ in range(n):
            import uuid

            run = AgentRun(
                id=uuid.uuid4().hex,
                user_id=uid,
                status="queued",
                kind=kind,
                company="x",
                role_title="x",
                job_url="",
                input={},
                deadline_at=run_lanes.deadline_at_for(kind),
            )
            db.add(run)
            ids.append(run.id)
        db.commit()
    return ids


def test_per_user_lane_budget_is_never_exceeded(pg_db):
    """VAL-LIFE-001: concurrent claims never exceed the per-user lane ceiling."""
    from app.core.config import get_settings
    from app.models.tables import AgentRun
    from app.services.runs import (
        run_dispatch,
        run_state,
        work_queue,
    )
    from sqlalchemy import func, select

    _user(pg_db, 1)
    _enqueue(pg_db, 1, 20, kind="tailoring")

    get_settings().user_max_concurrent_generation = 3
    kinds = list(run_dispatch.ALL_KINDS)
    stop = threading.Event()
    errors: list[BaseException] = []
    peak: list[int] = [0]
    lock = threading.Lock()

    def _sample() -> None:
        while not stop.is_set():
            with pg_db() as db:
                running = db.scalar(
                    select(func.count()).where(
                        AgentRun.user_id == 1,
                        AgentRun.kind == "tailoring",
                        AgentRun.status == "running",
                    )
                ) or 0
            with lock:
                peak[0] = max(peak[0], running)
            time.sleep(0.005)

    def _worker(i: int) -> None:
        try:
            for _ in range(40):
                with pg_db() as db:
                    run = work_queue.claim(db, f"w{i}", kinds)
                    if run is None:
                        continue
                    # Complete it immediately so the budget has room again.
                    with pg_db() as db2:
                        run_state.complete(db2, run.id, f"w{i}", run.lease_epoch)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    sampler = threading.Thread(target=_sample, daemon=True)
    sampler.start()
    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stop.set()
    sampler.join()

    if errors:
        raise AssertionError(f"claim threads raised: {errors[0]!r}")
    assert peak[0] <= 3, f"peak running for one user's lane was {peak[0]}, over the ceiling of 3"


def test_a_zombie_worker_cannot_overwrite_the_new_owner(pg_db):
    """VAL-LIFE-002: a worker that lost its lease is fenced out of every write."""
    from app.models.tables import AgentRun
    from app.services.runs import (
        run_dispatch,
        run_state,
        work_queue,
    )

    _user(pg_db, 1)
    (run_id,) = _enqueue(pg_db, 1, 1)

    # worker-a claims (epoch 1).
    with pg_db() as db:
        run_a = work_queue.claim(db, "worker-a", list(run_dispatch.ALL_KINDS))
        assert run_a is not None
        epoch_a = run_a.lease_epoch
        assert epoch_a == 1

    # Its lease expires and worker-b reclaims (epoch 2).
    with pg_db() as db:
        db.execute(
            AgentRun.__table__.update()
            .where(AgentRun.id == run_id)
            .values(lease_until=datetime.now(timezone.utc) - timedelta(seconds=1))
        )
        db.commit()
        requeued, _ = work_queue.reclaim_expired(db)
        assert requeued == 1
    with pg_db() as db:
        run_b = work_queue.claim(db, "worker-b", list(run_dispatch.ALL_KINDS))
        assert run_b is not None and run_b.lease_epoch == 2

    # The zombie (worker-a, epoch 1) tries to complete the run: fenced out.
    with pg_db() as db:
        fenced = run_state.complete(db, run_id, "worker-a", epoch_a)
        assert fenced is False

    # The new owner still holds it, running.
    with pg_db() as db:
        row = db.get(AgentRun, run_id)
        assert row.status == "running"
        assert row.claimed_by == "worker-b"


def test_cancel_never_overwrites_a_completed_run(pg_db):
    """A late cancel must not flip a completed run back to cancelled."""
    from app.models.tables import AgentRun
    from app.services.runs import (
        run_dispatch,
        run_state,
        work_queue,
    )

    _user(pg_db, 1)
    (run_id,) = _enqueue(pg_db, 1, 1)
    with pg_db() as db:
        run = work_queue.claim(db, "worker-a", list(run_dispatch.ALL_KINDS))
        assert run is not None
        assert run_state.complete(db, run_id, "worker-a", run.lease_epoch) is True

    # Cancel after completion: request_cancel must return the terminal status
    # and leave the row untouched.
    with pg_db() as db:
        status = run_state.request_cancel(db, run_id)
        assert status == "completed"
        assert db.get(AgentRun, run_id).status == "completed"


def test_reclaim_never_requeues_a_live_run(pg_db):
    """The atomic reaper rechecks the lease, so a live run is never requeued."""
    from app.models.tables import AgentRun
    from app.services.runs import (
        run_dispatch,
        work_queue,
    )

    _user(pg_db, 1)
    (run_id,) = _enqueue(pg_db, 1, 1)
    with pg_db() as db:
        run = work_queue.claim(db, "worker-a", list(run_dispatch.ALL_KINDS))
        assert run is not None

    # The run is live (lease in the future); a concurrent reaper must not touch it.
    with pg_db() as db:
        requeued, failed = work_queue.reclaim_expired(db)
        assert (requeued, failed) == (0, 0)
        row = db.get(AgentRun, run_id)
        assert row.status == "running"
        assert row.claimed_by == "worker-a"


def test_token_bucket_respects_the_tpm_ceiling(pg_db):
    """VAL-GATE: the shared token bucket refuses a call that would exceed TPM."""
    from app.core.config import get_settings
    from app.services import provider_gate

    get_settings().llm_tokens_per_minute_by_provider = "openai=1000"
    try:
        with pg_db() as db:
            provider_gate._ensure_budget(db, "openai")

        # 1000 tokens, 100 per call: exactly 10 fit before the bucket empties.
        admitted = sum(
            1 for _ in range(20) if provider_gate.reserve_tokens("openai", 100, session_factory=pg_db)
        )
        assert admitted == 10, f"{admitted} calls admitted against a 1000-token budget"
    finally:
        get_settings().llm_tokens_per_minute_by_provider = ""


def test_request_bucket_respects_the_rpm_ceiling(pg_db):
    """The request bucket reserves one request per call and refuses past the RPM."""
    from app.core.config import get_settings
    from app.services import provider_gate

    get_settings().llm_requests_per_minute_by_provider = "openai=5"
    try:
        with pg_db() as db:
            provider_gate._ensure_budget(db, "openai")

        # 5 requests per minute, one per call: exactly 5 fit.
        admitted = sum(
            1 for _ in range(10) if provider_gate.reserve_tokens("openai", 1, session_factory=pg_db)
        )
        assert admitted == 5, f"{admitted} calls admitted against a 5-request budget"
    finally:
        get_settings().llm_requests_per_minute_by_provider = ""
