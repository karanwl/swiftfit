

from __future__ import annotations

import logging
import os
import socket
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, literal, select, text, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.tables import AgentRun
from app.services.runs import (
    run_checkpoint,
    run_lanes,
)

logger = logging.getLogger(__name__)

#: Statuses a run can be in while the fleet still owes the user an answer.
LIVE_STATUSES = ("queued", "running")
TERMINAL_STATUSES = ("completed", "failed", "cancelled")

#: Priorities. Higher is claimed sooner. Named rather than numeric at the call
#: sites so the ORDER is reviewable in one place: a person staring at a spinner
#: outranks a speculative warm-up they will never know happened.
PRIORITY_INTERACTIVE = 100
PRIORITY_BACKGROUND = -100


def worker_identity() -> str:

    machine = os.environ.get("FLY_MACHINE_ID") or socket.gethostname()
    return f"{machine}:{os.getpid()}:{uuid.uuid4().hex[:6]}"[:64]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:

    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _lane_case(kind_column):
    """SQL for `run_lanes.lane_of`, so the claim can compare two rows' lanes.

    Built from the same mapping the Python side reads, so a new kind is
    classified once. The `else_` matches `lane_of`'s default for the same
    reason: an unclassified kind is background work by definition.
    """

    return case(
        *[
            (kind_column.in_(list(kinds)), literal(lane))
            for lane, kinds in run_lanes.LANE_KINDS.items()
        ],
        else_=literal(run_lanes.LANE_BACKGROUND),
    )


def _lane_limit_case(kind_column):
    """The per-user ceiling for a candidate row's lane, read at claim time.

    Read per call rather than hoisted to import: these are tuning numbers, and
    an operator who changes one should not need to restart the fleet to see it.
    """

    return case(
        *[
            (kind_column.in_(list(kinds)), literal(run_lanes.per_user_limit(lane)))
            for lane, kinds in run_lanes.LANE_KINDS.items()
        ],
        else_=literal(run_lanes.per_user_limit(run_lanes.LANE_BACKGROUND)),
    )


#: Advisory-lock slot ids for the per-user lane budget, so a lane can be locked
#: with `pg_advisory_xact_lock(user_id, LANE_ADVISORY_IDS[lane])`. Two int4 args
#: keep the key cheap and collision-free without hashing a possibly-large user id.
LANE_ADVISORY_IDS = {
    run_lanes.LANE_INTERACTIVE: 1,
    run_lanes.LANE_GENERATION: 2,
    run_lanes.LANE_BACKGROUND: 3,
}


def _claim_statement(kinds: list[str], now: datetime, user_id: int | None = None):
    """The atomic claim UPDATE, optionally restricted to one user's lane.

    Built once here so the SQLite path (single writer, no advisory locks) and
    the Postgres path (advisory lock per user+lane) run the SAME statement and
    cannot drift. The per-user budget is the correlated COUNT evaluated inside
    the same `FOR UPDATE SKIP LOCKED`; `user_id` narrows the candidate to the
    lane the caller has already locked.
    """

    busy = AgentRun.__table__.alias("busy")
    # THE PER-USER BUDGET, EXPRESSED AGAINST THE CANDIDATE'S OWN LANE.
    #
    # This used to be `NOT EXISTS (a running run for this user)` — one account,
    # one slot, fleet-wide, regardless of what the two runs were. That is a
    # mutex wearing the word "fairness", and it produced the two complaints it
    # was supposed to prevent: a `match_rebuild` (interactive, and claimed
    # first because it is enqueued at PRIORITY_INTERACTIVE) held the lock for
    # its whole duration, so the same user's tailoring could not start; and a
    # batch of tailoring runs for one user ran strictly one at a time.
    #
    # It is a COUNT against a per-lane ceiling now. Two properties follow, and
    # both are the point: lanes are independent, so reranking a user's matches
    # no longer blocks their resume; and inside a lane the ceiling is a
    # capacity number somebody chose, which can be raised.
    lane_of_busy = _lane_case(busy.c.kind)
    lane_of_candidate = _lane_case(AgentRun.kind)
    running_in_lane = (
        select(func.count())
        .select_from(busy)
        .where(
            busy.c.user_id == AgentRun.user_id,
            busy.c.status == "running",
            # External MCP handoffs are marked running for result/cancel
            # compatibility but have no worker claim and must not reserve a
            # background/generation execution slot while awaiting the host.
            busy.c.claimed_by.is_not(None),
            lane_of_busy == lane_of_candidate,
        )
        .scalar_subquery()
    )
    within_user_budget = running_in_lane < _lane_limit_case(AgentRun.kind)
    candidate = (
        select(AgentRun.id)
        .where(
            AgentRun.status == "queued",
            AgentRun.available_at <= now,
            AgentRun.kind.in_(kinds),
            within_user_budget,
            AgentRun.user_id == user_id if user_id is not None else True,
        )
        .order_by(AgentRun.priority.desc(), AgentRun.created_at)
        .limit(1)
    )
    return candidate


def _execute_claim(db: Session, candidate, worker_id: str, lease_until: datetime) -> AgentRun | None:
    """Run the claim UPDATE and commit; roll back and return None when it missed."""

    claimed_id = db.execute(
        update(AgentRun)
        .where(AgentRun.id.in_(candidate.scalar_subquery()))
        .values(
            status="running",
            claimed_by=worker_id,
            lease_until=lease_until,
            attempts=AgentRun.attempts + 1,
            lease_epoch=AgentRun.lease_epoch + 1,
            updated_at=func.now(),
        )
        .returning(AgentRun.id)
    ).scalar_one_or_none()

    if claimed_id is None:
        # NOTHING WAS WRITTEN, SO NOTHING IS COMMITTED. The UPDATE matched no
        # rows, so a rollback is the same end state and costs the database
        # nothing to record (and on Postgres releases the advisory lock).
        db.rollback()
        return None
    db.commit()
    run = db.get(AgentRun, claimed_id)
    logger.info(
        "queue.claimed run_id=%s kind=%s user_id=%s attempt=%s worker=%s",
        claimed_id, run.kind if run else "?", run.user_id if run else "?",
        run.attempts if run else "?", worker_id,
    )
    return run


def _claim_postgres(db: Session, worker_id: str, kinds: list[str], now: datetime, lease_until: datetime) -> AgentRun | None:
    """Claim under a per-(user, lane) advisory lock.

    The correlated COUNT inside the claim statement is correct under `FOR UPDATE
    SKIP LOCKED` ONLY for the one row being claimed; two workers can each read a
    count below the ceiling and both claim, exceeding the per-user budget. Taking
    `pg_advisory_xact_lock(user_id, lane)` before the claim serialises the two
    claims for that user's lane, so the COUNT cannot be stale for the lane being
    claimed. The lock is transaction-scoped, so the rollback in `_execute_claim`
    releases it on a miss and the loop re-peeks.
    """

    for _attempt in range(3):
        peek = db.execute(
            select(AgentRun.user_id, AgentRun.kind)
            .where(
                AgentRun.status == "queued",
                AgentRun.available_at <= now,
                AgentRun.kind.in_(kinds),
            )
            .order_by(AgentRun.priority.desc(), AgentRun.created_at)
            .limit(1)
        ).first()
        if peek is None:
            db.rollback()
            return None
        lane = run_lanes.lane_of(peek.kind)
        db.execute(
            text("SELECT pg_advisory_xact_lock(:u, :l)"),
            {"u": peek.user_id, "l": LANE_ADVISORY_IDS.get(lane, 3)},
        )
        candidate = _claim_statement(kinds, now, user_id=peek.user_id)
        if db.get_bind().dialect.name == "postgresql":
            candidate = candidate.with_for_update(skip_locked=True)
        run = _execute_claim(db, candidate, worker_id, lease_until)
        if run is not None:
            return run
        # The peeked candidate was over budget or already gone; the rollback
        # inside _execute_claim released the lock, so re-peek fresh.
    return None


def claim(db: Session, worker_id: str, kinds: list[str]) -> AgentRun | None:

    settings = get_settings()
    now = _now()
    lease_until = now + timedelta(seconds=settings.worker_lease_seconds)
    dialect = db.get_bind().dialect.name

    if dialect == "postgresql":
        return _claim_postgres(db, worker_id, kinds, now, lease_until)

    candidate = _claim_statement(kinds, now)
    return _execute_claim(db, candidate, worker_id, lease_until)


def heartbeat(db: Session, run_id: str, worker_id: str) -> bool:

    settings = get_settings()
    lease_until = _now() + timedelta(seconds=settings.worker_lease_seconds)
    updated = db.execute(
        update(AgentRun)
        .where(
            AgentRun.id == run_id,
            AgentRun.claimed_by == worker_id,
            AgentRun.status == "running",
        )
        .values(lease_until=lease_until, updated_at=func.now())
    ).rowcount
    db.commit()
    if updated:
        return True

    # Nothing matched. Distinguish "it finished" from "it was taken".
    db.expire_all()
    run = db.get(AgentRun, run_id)
    if run is not None and run.status in TERMINAL_STATUSES and run.claimed_by == worker_id:
        logger.debug("queue.heartbeat_after_finish run_id=%s status=%s", run_id, run.status)
        return True

    logger.warning(
        "queue.heartbeat_lost run_id=%s worker=%s status=%s claimed_by=%s",
        run_id, worker_id, getattr(run, "status", None), getattr(run, "claimed_by", None),
    )
    return False


def finish(db: Session, run_id: str, worker_id: str) -> None:

    db.execute(
        update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.claimed_by == worker_id)
        .values(claimed_by=None, lease_until=None)
    )
    db.commit()


def release(
    db: Session,
    run_id: str,
    worker_id: str,
    reason: str,
    *,
    error_class: str = "bug",
    defer_until: datetime | None = None,
) -> bool:

    settings = get_settings()
    run = db.get(AgentRun, run_id)
    if run is None or run.claimed_by != worker_id:
        return False
    if run.status in TERMINAL_STATUSES:
        # The pipeline decided the run itself — a terminal verdict such as
        # `PositioningUnreachableError`, or a cancel. Same as exhaustion below:
        # nothing is going to resume into these.
        run.claimed_by = None
        run.lease_until = None
        db.commit()
        run_checkpoint.clear(run_id)
        return False

    # A RATE LIMIT IS A SCHEDULE, NOT A FAILURE. Deferring to the provider's
    # stated reset instant is what actually clears a token-bucket limit; a 2-4s
    # backoff re-races into the same window and spends the whole attempt budget
    # on refusals the provider already told us the schedule for. These deferrals
    # never count toward `attempts` — they are bounded by their own counter so a
    # provider outage cannot defer a run forever.
    if error_class == "rate_limited":
        run.rate_limit_deferrals = (run.rate_limit_deferrals or 0) + 1
        run.last_error_class = error_class
        if run.rate_limit_deferrals >= settings.run_max_rate_limit_deferrals:
            run.status = "failed"
            run.error = (
                f"{reason} (deferred {run.rate_limit_deferrals} times for provider rate "
                "limits). Please try again."
            )
            run.claimed_by = None
            run.lease_until = None
            db.commit()
            run_checkpoint.clear(run_id)
            logger.error(
                "queue.rate_limit_exhausted run_id=%s deferrals=%s",
                run_id, run.rate_limit_deferrals,
            )
            return False
        run.status = "queued"
        run.claimed_by = None
        run.lease_until = None
        run.available_at = defer_until or (_now() + timedelta(seconds=30))
        db.commit()
        logger.warning(
            "queue.rate_limited_deferred run_id=%s deferrals=%s available_at=%s reason=%s",
            run_id, run.rate_limit_deferrals, run.available_at, reason,
        )
        return True

    run.last_error_class = error_class
    if run.attempts >= settings.worker_max_attempts:
        run.status = "failed"
        run.error = (
            f"{reason} (gave up after {run.attempts} attempts). Please try again."
        )
        run.claimed_by = None
        run.lease_until = None
        db.commit()
        # Given up on: there is nothing left to resume into.
        run_checkpoint.clear(run_id)
        logger.error("queue.exhausted run_id=%s attempts=%s reason=%s", run_id, run.attempts, reason)
        return False

    backoff = min(60, 2 ** max(0, run.attempts))
    run.status = "queued"
    run.claimed_by = None
    run.lease_until = None
    run.available_at = _now() + timedelta(seconds=backoff)
    db.commit()
    logger.warning(
        "queue.released run_id=%s attempt=%s retry_in=%ss reason=%s",
        run_id, run.attempts, backoff, reason,
    )
    return True


def reclaim_expired(db: Session, limit: int = 100) -> tuple[int, int]:

    # The atomic implementation lives in run_state: the previous read-then-write
    # here could requeue a run a heartbeat had just kept alive, because the
    # SELECT and the UPDATE were not one statement. run_state's UPDATE rechecks
    # `lease_until < now` in its WHERE, so a live run can never match.
    from app.services.runs import run_state

    return run_state.reclaim_expired(db, limit)


def reclaim_orphans(db: Session, limit: int = 200) -> int:

    now = _now()
    cutoff = now - timedelta(seconds=get_settings().worker_lease_seconds)
    orphans = db.scalars(
        select(AgentRun)
        .where(
            AgentRun.status == "running",
            # Unclaimed MCP handoffs have no worker lease; a claimed fallback
            # run must still be recoverable if its worker loses the lease.
            (AgentRun.kind != "tailoring_external") | AgentRun.claimed_by.is_not(None),
            AgentRun.lease_until.is_(None),
            AgentRun.updated_at < cutoff,
        )
        .limit(limit)
    ).all()
    for run in orphans:
        run.status = "queued"
        run.available_at = now
        run.claimed_by = None
    if orphans:
        db.commit()
        logger.warning("queue.reclaimed_orphans count=%s", len(orphans))
    return len(orphans)


def depth(db: Session, kind: str | None = None) -> int:

    query = select(func.count()).select_from(AgentRun).where(AgentRun.status == "queued")
    if kind:
        query = query.where(AgentRun.kind == kind)
    return int(db.scalar(query) or 0)


def queue_snapshot(db: Session) -> list[dict]:

    now = _now()
    rows = db.execute(
        select(
            AgentRun.kind,
            AgentRun.status,
            func.count().label("total"),
            func.min(AgentRun.created_at).label("oldest"),
        )
        .where(AgentRun.status.in_(LIVE_STATUSES))
        .group_by(AgentRun.kind, AgentRun.status)
    ).all()
    return [
        {
            "kind": row.kind,
            "status": row.status,
            "count": int(row.total or 0),
            "oldest_age_seconds": round((now - _aware(row.oldest)).total_seconds(), 1)
            if row.oldest
            else 0.0,
        }
        for row in rows
    ]


def accepting(db: Session, kind: str) -> bool:

    ceiling = get_settings().queue_max_depth
    if ceiling <= 0:
        return True
    return depth(db, kind) < ceiling
