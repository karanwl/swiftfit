

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.db import SessionLocal
from app.services.runs.schedule_timing import SCHEDULER_LEASE_NAME, _scheduler_wakeup, wake_scheduler
from app.models.tables import AgentRun, ExternalTailoringStep, SchedulerLease

logger = logging.getLogger(__name__)


SCHEDULER_EXECUTION_LEASE_SECONDS = 300
SCHEDULER_MIN_SLEEP_SECONDS = 60
SCHEDULER_MAX_SLEEP_SECONDS = 6 * 60 * 60
RETENTION_INTERVAL_HOURS = 6
_last_retention_at: datetime | None = None
_scheduler_thread: threading.Thread | None = None
_scheduler_lock = threading.Lock()


def start_scheduler() -> None:

    global _scheduler_thread
    with _scheduler_lock:
        if _scheduler_thread and _scheduler_thread.is_alive():
            return
        wake_scheduler()
        _scheduler_thread = threading.Thread(target=_scheduler_loop, name="job-search-scheduler", daemon=True)
        _scheduler_thread.start()
        logger.info("scheduler.started max_sleep_seconds=%s", SCHEDULER_MAX_SLEEP_SECONDS)


def reap_stale_agent_runs() -> None:

    db = SessionLocal()
    try:
        from app.services.runs import work_queue

        work_queue.reclaim_expired(db)
        work_queue.reclaim_orphans(db)
        from app.services.integrations.external_tailoring import (
            expire_abandoned, reconcile_completed, recover_abandoned_replays,
        )
        recover_abandoned_replays(db)
        expire_abandoned(db)
        reconcile_completed(db)

        # A run is failed only when its ABSOLUTE deadline has passed, never when
        # it has merely waited in the queue. The old check failed every queued
        # run with `created_at` older than 12 minutes, which also killed runs
        # that `release()` had requeued for a retry — under backlog, work that
        # was simply waiting was declared dead. The deadline is set at enqueue
        # from the lane (45 min generation, 5 min interactive, 6 h background).
        now = datetime.now(timezone.utc)
        overdue = db.scalars(
            select(AgentRun).where(
                AgentRun.status == "queued",
                AgentRun.deadline_at.is_not(None),
                AgentRun.deadline_at < now,
            )
        ).all()
        for run in overdue:
            run.status = "failed"
            run.error = (
                "This run passed its deadline before a worker could finish it. "
                "Please try again."
            )
        if overdue:
            db.commit()
            logger.warning(
                "scheduler.reaped_overdue count=%s run_ids=%s",
                len(overdue), [run.id for run in overdue],
            )
    except Exception:
        logger.exception("scheduler.reap_stale_runs_failed")
    finally:
        try:
            db.close()
        except Exception:
            logger.warning("scheduler.reap_db_close_failed")


def _scheduler_loop() -> None:

    global _last_retention_at
    while True:
        claimed, retry_at = _claim_scheduler_tick()
        if not claimed:
            _sleep_until(retry_at)
            continue
        try:
            reap_stale_agent_runs()
        except Exception:
            logger.exception("scheduler.reap_tick_failed")
        now = datetime.now(timezone.utc)
        if _last_retention_at is None or now - _last_retention_at >= timedelta(hours=RETENTION_INTERVAL_HOURS):
            try:
                from app.services.data_retention import run_data_retention

                run_data_retention(now)
                _last_retention_at = now
            except Exception:
                logger.exception("scheduler.retention_tick_failed")
        next_wake = _next_scheduler_wake()
        _defer_scheduler_tick(next_wake)
        _sleep_until(next_wake)


def _sleep_until(deadline: datetime) -> None:
    delay = max(1.0, (_aware(deadline) - datetime.now(timezone.utc)).total_seconds())
    _scheduler_wakeup.wait(delay)
    _scheduler_wakeup.clear()


def _claim_scheduler_tick() -> tuple[bool, datetime]:

    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        lease_until = now + timedelta(seconds=SCHEDULER_EXECUTION_LEASE_SECONDS)
        dialect = db.get_bind().dialect.name
        insert_fn = sqlite_insert if dialect == "sqlite" else postgresql_insert
        insert_stmt = insert_fn(SchedulerLease).values(name=SCHEDULER_LEASE_NAME, lease_until=lease_until)
        claim_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[SchedulerLease.name],
            set_={"lease_until": lease_until, "updated_at": func.now()},
            where=SchedulerLease.lease_until <= now,
        ).returning(SchedulerLease.name)
        claimed_name = db.execute(claim_stmt).scalar_one_or_none()
        retry_at = lease_until
        if claimed_name is None:
            persisted = db.scalar(
                select(SchedulerLease.lease_until).where(SchedulerLease.name == SCHEDULER_LEASE_NAME)
            )
            if persisted:
                retry_at = _aware(persisted)
        db.commit()
        return claimed_name is not None, retry_at
    except Exception:
        db.rollback()
        logger.exception("scheduler.lease_claim_failed")
        return False, datetime.now(timezone.utc) + timedelta(seconds=SCHEDULER_EXECUTION_LEASE_SECONDS)
    finally:
        db.close()


def _next_scheduler_wake(now: datetime | None = None) -> datetime:

    now = now or datetime.now(timezone.utc)
    candidates = [now + timedelta(seconds=SCHEDULER_MAX_SLEEP_SECONDS)]
    db = SessionLocal()
    try:
        retention_at = db.scalar(
            select(SchedulerLease.lease_until).where(SchedulerLease.name == "data_retention")
        )
        candidates.append(_aware(retention_at) if retention_at else now)

        oldest_live_run = db.scalar(
            select(func.min(AgentRun.deadline_at)).where(
                AgentRun.status.in_(["queued", "running"]),
                AgentRun.deadline_at.is_not(None),
            )
        )
        if oldest_live_run:
            candidates.append(_aware(oldest_live_run))

        next_agent_stage = db.scalar(
            select(func.min(ExternalTailoringStep.stage_deadline_at))
            .join(AgentRun, AgentRun.id == ExternalTailoringStep.run_id)
            .where(AgentRun.kind == "tailoring_external", AgentRun.status == "running",
                   ExternalTailoringStep.phase == "waiting")
        )
        if next_agent_stage:
            candidates.append(_aware(next_agent_stage))
        next_replay_lease = db.scalar(
            select(func.min(ExternalTailoringStep.lease_until))
            .join(AgentRun, AgentRun.id == ExternalTailoringStep.run_id)
            .where(AgentRun.kind == "tailoring_external", AgentRun.status == "running",
                   ExternalTailoringStep.phase == "advancing")
        )
        if next_replay_lease:
            candidates.append(_aware(next_replay_lease))
    except Exception:
        logger.exception("scheduler.next_wake_failed")
        return now + timedelta(seconds=SCHEDULER_EXECUTION_LEASE_SECONDS)
    finally:
        db.close()

    earliest = min(candidates)
    floor = now + timedelta(seconds=SCHEDULER_MIN_SLEEP_SECONDS)
    return max(floor, earliest)


def _defer_scheduler_tick(next_wake: datetime) -> None:

    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        db.execute(
            update(SchedulerLease)
            .where(
                SchedulerLease.name == SCHEDULER_LEASE_NAME,
                SchedulerLease.lease_until > now,
            )
            .values(lease_until=next_wake, updated_at=func.now())
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("scheduler.defer_failed")
    finally:
        db.close()


def _aware(value: datetime) -> datetime:

    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


