"""The single owner of every ``AgentRun`` status transition.

Before this module, status was written from at least six places, each by
primary key, with no check on who currently owned the row: the pipeline's
``WorkflowRuntime.update_run``, interview prep's ``_set_run``, the match
builder's ``_finish_match_rebuild_run``, the cancel endpoint, and the reaper. The result was that a worker whose lease had
expired kept running and overwrote the new owner's result, ``completed`` could
overwrite ``cancelled``, and the reaper could requeue a run that was still
alive — which then executed twice.

Every transition here is a compare-and-set against ``lease_epoch``, the token
bumped on each claim. A writer that names the wrong epoch matches zero rows and
is dropped, so a zombie worker cannot touch a run it no longer owns.

The unclaimed path (``claimed_by IS NULL``, ``lease_epoch = 0``) is preserved
for callers that execute a run directly without going through ``work_queue.claim``
— the eval harness and tests. Those writers are the owner by construction, so
their transitions are allowed on the same status precondition.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.tables import AgentRun, ExternalTailoringStep

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _owner_predicate(claimed_by: str | None, epoch: int) -> bool:
    """Whether a writer that names ``claimed_by``/``epoch`` is the owner."""
    if epoch > 0:
        return (AgentRun.claimed_by == claimed_by) & (AgentRun.lease_epoch == epoch)
    return AgentRun.claimed_by.is_(None) & (AgentRun.lease_epoch == 0)


def _terminal_update(db: Session, run_id: str, claimed_by: str | None, epoch: int, *, status: str, error: str = "", result: dict | None = None) -> bool:
    """Fenced transition from ``running`` to a terminal status. Returns True iff matched."""

    values: dict = {
        "status": status,
        "claimed_by": None,
        "lease_until": None,
        "error": error,
    }
    if result is not None:
        values["result"] = result
    if status != "cancelled":
        # A cancel leaves `cancel_requested_at` alone (it is history); any other
        # terminal state clears it so the flag never leaks into a new attempt.
        values["cancel_requested_at"] = None
    stmt = (
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.status == "running", _owner_predicate(claimed_by, epoch))
        .values(**values)
    )
    rowcount = db.execute(stmt.execution_options(synchronize_session=False)).rowcount
    db.commit()
    if not rowcount:
        logger.warning(
            "run_state.fenced_out run_id=%s transition=%s epoch=%s claimed_by=%s",
            run_id, status, epoch, claimed_by,
        )
    return bool(rowcount)


def complete(db: Session, run_id: str, claimed_by: str | None, epoch: int, *, result: dict | None = None, error: str = "") -> bool:
    """Mark a run completed, only if the caller still owns it and it is running."""
    return _terminal_update(db, run_id, claimed_by, epoch, status="completed", error=error, result=result)


def fail(db: Session, run_id: str, claimed_by: str | None, epoch: int, *, error: str, result: dict | None = None) -> bool:
    """Mark a run failed, only if the caller still owns it and it is running."""
    return _terminal_update(db, run_id, claimed_by, epoch, status="failed", error=error, result=result)


def set_running(db: Session, run_id: str, claimed_by: str | None, epoch: int) -> bool:
    """Re-assert ``running`` for a handler that opens its own session.

    Only the current owner may touch the row; a zombie that lost the run gets
    zero rows and knows to stop writing anything else.
    """

    stmt = (
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.status == "running", _owner_predicate(claimed_by, epoch))
        .values(updated_at=_now())
    )
    rowcount = db.execute(stmt.execution_options(synchronize_session=False)).rowcount
    db.commit()
    return bool(rowcount)


def fail_past_deadline(db: Session, run_id: str) -> bool:
    """Fail a queued run whose absolute deadline has passed, atomically.

    Used by the web request path when a run is superseded: the caller must not
    leave the old queued row around for a worker to claim and then fail on
    `RunNotLinked` after all its model spend. The CAS on ``status='queued'``
    means a worker that just claimed the row (status now ``running``) wins the
    race and the run proceeds — which is correct, it is no longer merely waiting.
    """

    stmt = (
        update(AgentRun)
        .where(
            AgentRun.id == run_id,
            AgentRun.status == "queued",
            AgentRun.deadline_at.is_not(None),
            AgentRun.deadline_at < _now(),
        )
        .values(
            status="failed",
            claimed_by=None,
            lease_until=None,
            error="This run passed its deadline before a worker could finish it. Please try again.",
        )
        .execution_options(synchronize_session=False)
    )
    rowcount = db.execute(stmt).rowcount
    db.commit()
    return bool(rowcount)


def request_cancel(db: Session, run_id: str) -> str | None:
    """Set the cancel flag; a queued run is cancelled outright.

    Returns the new status. A run already terminal is untouched (a cancel after
    completion must not flip ``completed`` to ``cancelled``).
    """

    # Queued runs have no owner; cancel them directly.
    queued = db.execute(
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.status == "queued")
        .values(status="cancelled", claimed_by=None, lease_until=None, updated_at=_now())
        .execution_options(synchronize_session=False)
    ).rowcount
    if queued:
        db.commit()
        return "cancelled"

    # An external replay has no worker to acknowledge cooperative cancellation.
    # Fence its handoff first (including an in-flight graph replay), then change
    # the run in the SAME transaction. Whichever of this, submission, or final
    # publication locks the handoff first wins; no cancelled run can wait forever
    # for an answer that submit will reject.
    external = db.execute(
        update(ExternalTailoringStep).where(
            ExternalTailoringStep.run_id == run_id,
            ExternalTailoringStep.phase.in_(("waiting", "advancing")),
            ExternalTailoringStep.run_id.in_(select(AgentRun.id).where(
                AgentRun.id == run_id, AgentRun.kind == "tailoring_external",
                AgentRun.status == "running",
            )),
        ).values(phase="cancelled", lease_token="", lease_until=None)
        .execution_options(synchronize_session=False)
    ).rowcount
    if external:
        db.execute(
            update(AgentRun).where(AgentRun.id == run_id, AgentRun.status == "running")
            .values(status="cancelled", cancel_requested_at=_now(), updated_at=_now())
        )
        db.commit()
        return "cancelled"

    running = db.execute(
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.status == "running")
        .values(cancel_requested_at=_now(), updated_at=_now())
        .execution_options(synchronize_session=False)
    ).rowcount
    if running:
        db.commit()
        return "running"

    db.rollback()
    row = db.get(AgentRun, run_id)
    return row.status if row else None


def cancel_requested(run_id: str) -> bool:
    """Whether a cancel is waiting, without opening a long-lived session."""

    from app.db import SessionLocal

    with SessionLocal() as session:
        run = session.get(AgentRun, run_id)
        return bool(run and run.cancel_requested_at is not None)


def reclaim_expired(db: Session, limit: int = 100) -> tuple[int, int]:
    """Requeue runs whose lease passed, atomically, rechecking the lease.

    The old implementation read stale rows with a plain SELECT and wrote them
    back by primary key, so a heartbeat that landed between the read and the
    write still got requeued and the run executed twice. Each UPDATE here
    rechecks ``lease_until < now`` in its WHERE, so a live run can never match.

    A run whose lease keeps expiring has been killing its worker: once its
    attempts reach the ceiling it is failed rather than requeued, so a poison
    run cannot be reclaimed forever.
    """

    from app.core.config import get_settings

    now = _now()
    max_attempts = get_settings().worker_max_attempts

    failed_stmt = (
        update(AgentRun)
        .where(
            AgentRun.status == "running",
            AgentRun.lease_until.is_not(None),
            AgentRun.lease_until < now,
            AgentRun.attempts >= max_attempts,
        )
        .values(
            status="failed",
            claimed_by=None,
            lease_until=None,
            error="The worker running this stopped responding and it could not be recovered. Please try again.",
        )
        .execution_options(synchronize_session=False)
        .returning(AgentRun.id)
    )
    failed = db.execute(failed_stmt).scalars().all()

    requeued_stmt = (
        update(AgentRun)
        .where(
            AgentRun.status == "running",
            AgentRun.lease_until.is_not(None),
            AgentRun.lease_until < now,
            AgentRun.attempts < max_attempts,
        )
        .values(
            status="queued",
            claimed_by=None,
            lease_until=None,
            available_at=now,
        )
        .execution_options(synchronize_session=False)
        .returning(AgentRun.id)
    )
    requeued = db.execute(requeued_stmt).scalars().all()

    if failed or requeued:
        db.commit()
        logger.warning("run_state.reclaimed requeued=%s failed=%s", len(requeued), len(failed))
    else:
        db.rollback()
    return len(requeued), len(failed)
