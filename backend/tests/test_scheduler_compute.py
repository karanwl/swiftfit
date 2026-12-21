from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.tables import SchedulerLease
from app.services.runs import (
    schedule_timing,
    scheduler,
)


def test_scheduler_start_invalidates_a_dead_workers_future_sleep(monkeypatch):
    events = []

    class Thread:
        def __init__(self, *, target, **kwargs):
            self.target = target

        def is_alive(self):
            return False

        def start(self):
            events.append("started")

    monkeypatch.setattr(scheduler, "_scheduler_thread", None)
    monkeypatch.setattr(scheduler, "wake_scheduler", lambda: events.append("woke"))
    monkeypatch.setattr(scheduler.threading, "Thread", Thread)

    scheduler.start_scheduler()

    assert events == ["woke", "started"]


def test_scheduler_tick_lease_allows_one_worker_until_expiry(monkeypatch):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SchedulerLease.__table__.create(engine)
    sessions = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    monkeypatch.setattr(scheduler, "SessionLocal", sessions)
    monkeypatch.setattr(schedule_timing, "SessionLocal", sessions)

    claimed, _ = scheduler._claim_scheduler_tick()
    assert claimed is True


def test_scheduler_defer_preserves_a_concurrent_wake(monkeypatch):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SchedulerLease.__table__.create(engine)
    sessions = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    monkeypatch.setattr(scheduler, "SessionLocal", sessions)
    monkeypatch.setattr(schedule_timing, "SessionLocal", sessions)

    claimed, _ = scheduler._claim_scheduler_tick()
    assert claimed is True

    scheduler.wake_scheduler()
    scheduler._defer_scheduler_tick(datetime.now(timezone.utc) + timedelta(hours=6))

    claimed, _ = scheduler._claim_scheduler_tick()
    assert claimed is True
    scheduler._scheduler_wakeup.clear()
    claimed, retry_at = scheduler._claim_scheduler_tick()
    assert claimed is False
    assert retry_at > datetime.now(timezone.utc)

    with sessions() as db:
        db.execute(
            update(SchedulerLease).values(
                lease_until=datetime.now(timezone.utc) - timedelta(seconds=1)
            )
        )
        db.commit()

    claimed, _ = scheduler._claim_scheduler_tick()
    assert claimed is True
