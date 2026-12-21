

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import random
import socket
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.tables import LlmBudget, LlmBudgetCooldown, LlmProviderSlot

logger = logging.getLogger(__name__)

#: How long a permit survives without being released. Must exceed the longest
#: a single provider call can take (`llm.REQUEST_TIMEOUT`, 180s) by enough that
#: a slow-but-alive call never has its permit handed to somebody else — the
#: only cost of a generous value is that a killed process's permit takes this
#: long to come back, and permits are cheap.
SLOT_TTL_SECONDS = 300

#: Sleep between attempts to take a permit. Jittered for the same reason the
#: retry backoff is: the callers arrive together, so an unjittered poll keeps
#: them in lockstep and they contend on the same free slot every time.
_POLL_MIN = 0.05
_POLL_MAX = 0.4

#: Providers the gate ignores. A model served from this box (or the user's own)
#: has no account-wide rate limit to protect — the thing that would run out is
#: the GPU, and queueing in Postgres does not help with that.
UNGATED_PROVIDERS = frozenset({"ollama"})

_holder_lock = threading.Lock()
_holder_id: str | None = None


def holder_identity() -> str:
    """Stable per-process, unique per thread.

    A permit is held by a THREAD — a worker slot, a request handler — and two
    threads in one process must not be able to release each other's.
    """

    global _holder_id
    if _holder_id is None:
        with _holder_lock:
            if _holder_id is None:
                machine = os.environ.get("FLY_MACHINE_ID") or socket.gethostname()
                _holder_id = f"{machine[:20]}:{os.getpid()}"
    return f"{_holder_id}:{threading.get_ident() % 1000000}"[:64]


def budget_key(provider: str, api_key: str | None) -> str:
    """Which budget a call is charged against.

    A user who brought their own API key is paying their own rate limit, and
    queueing them behind the deployment's shared budget would make somebody
    else's load their problem. They get their own budget, keyed by a hash of
    the credential so the credential itself never reaches a column.
    """

    provider = (provider or "unknown").strip().lower()[:40]
    from app.services.llm import server_key_for

    if not api_key:
        return provider
    try:
        shared = server_key_for(provider)
    except Exception:
        shared = None
    if shared and api_key == shared:
        return provider
    digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]
    return f"{provider}:byo:{digest}"


def limit_for(budget: str) -> int:
    """Concurrent calls allowed against one budget.

    `LLM_MAX_CONCURRENT_CALLS_BY_PROVIDER` is `name=n,name=n` and overrides the
    default per provider, because the right number is a property of the account
    rather than of this app: a paid OpenRouter tier and a free one differ by an
    order of magnitude and neither is discoverable from here.
    """

    settings = get_settings()
    provider = budget.split(":", 1)[0]
    for part in (settings.llm_max_concurrent_calls_by_provider or "").split(","):
        name, _, value = part.partition("=")
        if name.strip().lower() == provider and value.strip().isdigit():
            return max(1, int(value.strip()))
    return max(1, settings.llm_max_concurrent_calls)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _seed(db: Session, budget: str, limit: int) -> None:
    """Create any missing permit rows for this budget, up to `limit`.

    Idempotent and racy on purpose: two processes seeding at once both insert,
    one loses on the unique constraint and rolls back to a state that is
    already correct. Raising the limit adds rows; LOWERING it leaves the extras
    in place and unclaimed, because `acquire` only ever looks below the limit.
    """

    existing = set(
        db.scalars(
            select(LlmProviderSlot.slot_index).where(LlmProviderSlot.budget_key == budget)
        ).all()
    )
    missing = [index for index in range(limit) if index not in existing]
    if not missing:
        return
    try:
        db.add_all(
            [LlmProviderSlot(budget_key=budget, slot_index=index) for index in missing]
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.debug("provider_gate.seed_raced budget=%s", budget, exc_info=True)


def _try_acquire(db: Session, budget: str, limit: int, holder: str) -> int | None:
    """One atomic attempt to take a free permit. Returns its row id."""

    now = _now()
    dialect = db.get_bind().dialect.name
    candidate = (
        select(LlmProviderSlot.id)
        .where(
            LlmProviderSlot.budget_key == budget,
            LlmProviderSlot.slot_index < limit,
            (LlmProviderSlot.holder.is_(None)) | (LlmProviderSlot.expires_at < now),
        )
        .order_by(LlmProviderSlot.slot_index)
        .limit(1)
    )
    if dialect == "postgresql":
        candidate = candidate.with_for_update(skip_locked=True)

    slot_id = db.execute(
        update(LlmProviderSlot)
        .where(LlmProviderSlot.id.in_(candidate.scalar_subquery()))
        .values(
            holder=holder,
            acquired_at=now,
            expires_at=now + timedelta(seconds=SLOT_TTL_SECONDS),
        )
        .returning(LlmProviderSlot.id)
    ).scalar_one_or_none()
    if slot_id is None:
        # Nothing was written, so nothing needs committing — the same reason
        # `work_queue.claim` rolls back an empty poll rather than committing it.
        db.rollback()
        return None
    db.commit()
    return int(slot_id)


def _release(db: Session, slot_id: int, holder: str) -> None:

    db.execute(
        update(LlmProviderSlot)
        .where(LlmProviderSlot.id == slot_id, LlmProviderSlot.holder == holder)
        .values(holder=None, acquired_at=None, expires_at=None)
    )
    db.commit()


def in_cooldown(db: Session, budget: str) -> bool:
    """Whether this budget is still in the cool-down a 429 stamped on it."""

    row = db.get(LlmBudgetCooldown, budget)
    if not row or not row.cooldown_until:
        return False
    # SQLite stores a timezone-naive instant where Postgres stores a
    # timezone-aware one; `_now()` is aware, so an unadjusted comparison raises
    # `TypeError: can't compare offset-naive and offset-aware datetimes` and the
    # caller's broad except treats the gate as unavailable. Normalize first.
    until = row.cooldown_until
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    return until > _now()


def tpm_for(budget: str) -> int:
    """The account's tokens-per-minute for this budget, or 0 when unstated.

    `LLM_TOKENS_PER_MINUTE_BY_PROVIDER` is `name=n,name=n`. 0 means "not stated",
    which makes the token bucket inert and leaves the concurrency gate as the
    only ceiling — correct until an operator records the account's real tier.
    """

    provider = (budget or "").split(":", 1)[0].strip().lower()
    settings = get_settings()
    for part in (settings.llm_tokens_per_minute_by_provider or "").split(","):
        name, _, value = part.partition("=")
        if name.strip().lower() == provider and value.strip().isdigit():
            return max(0, int(value.strip()))
    return 0


def rpm_for(budget: str) -> int:
    """The account's requests-per-minute for this budget, or 0 when unstated.

    `LLM_REQUESTS_PER_MINUTE_BY_PROVIDER` is `name=n,name=n`. 0 means "not
    stated", which leaves request admission inert — the token bucket and the
    concurrency gate remain the only ceilings.
    """

    provider = (budget or "").split(":", 1)[0].strip().lower()
    settings = get_settings()
    for part in (settings.llm_requests_per_minute_by_provider or "").split(","):
        name, _, value = part.partition("=")
        if name.strip().lower() == provider and value.strip().isdigit():
            return max(0, int(value.strip()))
    return 0


def _ensure_budget(db: Session, budget: str) -> None:
    """Create the budget row (with its tpm and rpm) if it does not exist."""

    tpm = tpm_for(budget)
    rpm = rpm_for(budget)
    if tpm <= 0 and rpm <= 0:
        return
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    dialect = db.get_bind().dialect.name
    insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
    stmt = insert_fn(LlmBudget).values(
        budget_key=budget, tpm=tpm, rpm=rpm, tokens=float(tpm) if tpm > 0 else 0.0,
    )
    stmt = stmt.on_conflict_do_nothing(index_elements=[LlmBudget.budget_key])
    db.execute(stmt)
    db.commit()


def _reserve_tokens_postgres(db: Session, budget: str, need: int) -> bool:
    """Atomically refill and reserve `need` tokens plus one request.

    One UPDATE rechecks the bucket state in its WHERE, so two callers cannot both
    reserve past a ceiling. The token window and the request window are both one
    minute; each is enforced only when the operator has stated that ceiling
    (`tpm = 0` or `rpm = 0` means "not enforced").
    """

    from sqlalchemy import text

    sql = text(
        """
        UPDATE llm_budgets SET
            tokens = CASE WHEN tpm > 0
                THEN LEAST(tpm, tokens + tpm * EXTRACT(EPOCH FROM (now() - refilled_at)) / 60.0) - :need
                ELSE 0 END,
            requests = CASE WHEN EXTRACT(EPOCH FROM (now() - refilled_at)) >= 60.0
                THEN 1 ELSE requests + 1 END,
            refilled_at = now()
        WHERE budget_key = :budget
          AND (tpm = 0
               OR LEAST(tpm, tokens + tpm * EXTRACT(EPOCH FROM (now() - refilled_at)) / 60.0) >= :need)
          AND (rpm = 0
               OR (CASE WHEN EXTRACT(EPOCH FROM (now() - refilled_at)) >= 60.0 THEN 0 ELSE requests END) < rpm)
        RETURNING budget_key
        """
    )
    rowcount = db.execute(sql, {"budget": budget, "need": need}).rowcount
    db.commit()
    return bool(rowcount)


def reserve_tokens(budget: str, need: int, session_factory=None) -> bool:
    """Reserve `need` tokens and one request for a call, or False when a bucket
    would overflow.

    The token reservation is charged at the call's `max_tokens` — a conservative
    upper bound. A no-op (True) on SQLite and when the operator has stated
    neither a TPM nor an RPM for the budget.

    `session_factory` is the global `SessionLocal` in production; a test passes
    its own to run the bucket against a throwaway Postgres.
    """

    if tpm_for(budget) <= 0 and rpm_for(budget) <= 0:
        return True
    from app.db import SessionLocal

    factory = session_factory or SessionLocal
    try:
        with factory() as db:
            _ensure_budget(db, budget)
            if db.get_bind().dialect.name != "postgresql":
                return True
            return _reserve_tokens_postgres(db, budget, need)
    except Exception:
        # The gate is fail-open by design; a reservation that cannot be made is
        # a degraded limiter, not a new way to fail a run.
        logger.warning("provider_gate.reserve_failed budget=%s", budget, exc_info=True)
        return True


def report_rate_limit(budget: str, reset_after_seconds: float | None) -> None:
    """Stamp a shared cool-down on a budget after any caller observes a 429.

    The provider said "wait until T"; every other caller on the same budget must
    stop issuing requests until then, or a synchronized herd re-creates the burst
    that caused the 429. Shared through the database so it holds across the fleet
    and across the Admin and eval harnesses on the same account. A stamp that
    fails (the database is the very thing that is overloaded) is logged and
    dropped — the call that saw the 429 still defers itself, which is the floor.
    """

    if not budget:
        return
    from app.db import SessionLocal

    wait = max(0.0, reset_after_seconds or 0.0)
    if wait <= 0:
        wait = 30.0
    until = _now() + timedelta(seconds=min(wait, 300.0))
    try:
        with SessionLocal() as db:
            row = db.get(LlmBudgetCooldown, budget)
            if row is None:
                db.add(LlmBudgetCooldown(budget_key=budget, cooldown_until=until))
            else:
                existing = row.cooldown_until
                if existing is None or until > existing.replace(tzinfo=existing.tzinfo or timezone.utc):
                    row.cooldown_until = until
            db.commit()
        logger.info("provider_gate.cooldown budget=%s until=%s", budget, until)
    except Exception:
        logger.warning("provider_gate.cooldown_failed budget=%s", budget, exc_info=True)


@contextlib.contextmanager
def permit(provider: str, api_key: str | None = None):
    """Hold a permit for one provider call, keyed by provider and credential."""

    with permit_for_budget(budget_key(provider, api_key)) as held:
        yield held


@contextlib.contextmanager
def permit_for_budget(budget: str, need_tokens: int = 0):
    """Hold a permit against an already-resolved budget, or proceed without one.

    THE PERMIT IS NOT A CONNECTION. Acquire, wait and release are each their
    own short session and each ends its transaction, so a call waiting for a
    permit holds nothing — which is the whole reason this is a row with an
    expiry rather than an advisory lock, which could not have that property.

    `need_tokens` is the call's estimated token cost (its `max_tokens`); when the
    operator has stated a TPM for the budget, the call must also reserve that
    much against the shared token bucket, so the fleet cannot exceed the
    account's token ceiling even with every concurrency slot full.

    FAIL-OPEN, DELIBERATELY, IN EVERY DIRECTION. If the wait runs out the call
    goes ahead anyway, and if the database cannot answer the call goes ahead
    anyway. This gate exists to stop a burst becoming a wall of 429s; a gate
    that raised instead would convert provider pressure into user-visible
    errors, which is the failure it was added to prevent. The waiting is the
    product — a call that starts 900 ms later and succeeds beats one that
    starts now and is rate-limited into a whole-run retry.

    Every degraded path logs, so "the gate is not gating" is visible rather
    than inferred from a latency graph.
    """

    settings = get_settings()
    provider = (budget or "").split(":", 1)[0].strip().lower()
    if not budget or not settings.llm_gate_enabled or provider in UNGATED_PROVIDERS:
        yield False
        return

    from app.db import SessionLocal

    limit = limit_for(budget)
    holder = holder_identity()
    deadline = time.monotonic() + max(0.0, settings.llm_gate_wait_seconds)
    slot_id: int | None = None
    waited = 0.0

    try:
        started = time.monotonic()
        with SessionLocal() as db:
            _seed(db, budget, limit)
        while True:
            # A SESSION PER ATTEMPT, NOT ONE AROUND THE LOOP. A session
            # scoped to the whole wait would in fact release its connection at
            # each attempt's commit or rollback, so this is not a leak being
            # fixed — it is the property being made LOCAL instead of depending
            # on every future edit inside the loop ending its transaction. The
            # hazard is real if one ever does not: on the worker tier that is a
            # connection out of eight, per waiting slot, held for up to
            # `llm_gate_wait_seconds` while doing nothing but sleeping, and the
            # gate would cause the contention it exists to relieve.
            # `test_waiting_for_a_permit_holds_no_database_connection` fails on
            # exactly that shape.
            #
            # The cool-down read gets its OWN session, separate from the acquire:
            # `_try_acquire` must be the first statement to touch the connection
            # in its session, so a waiting call holds nothing between attempts.
            with SessionLocal() as db:
                cooling = in_cooldown(db, budget)
            if cooling:
                slot_id = None
            else:
                with SessionLocal() as db:
                    slot_id = _try_acquire(db, budget, limit, holder)
                if slot_id is not None and need_tokens > 0 and not reserve_tokens(budget, need_tokens):
                    # The token bucket would overflow. Hand the concurrency slot
                    # back and keep waiting for the bucket to refill.
                    with SessionLocal() as db:
                        _release(db, slot_id, holder)
                    slot_id = None
            if slot_id is not None or time.monotonic() >= deadline:
                break
            time.sleep(random.uniform(_POLL_MIN, _POLL_MAX))
        waited = time.monotonic() - started
    except Exception:
        logger.warning("provider_gate.unavailable budget=%s — proceeding", budget, exc_info=True)
        yield False
        return

    if slot_id is None:
        logger.warning(
            "provider_gate.saturated budget=%s limit=%s waited=%.1fs — proceeding ungated",
            budget, limit, waited,
        )
        yield False
        return

    if waited > 1.0:
        logger.info("provider_gate.waited budget=%s limit=%s seconds=%.1f", budget, limit, waited)
    try:
        yield True
    finally:
        try:
            with SessionLocal() as db:
                _release(db, slot_id, holder)
        except Exception:
            # The permit expires on its own. Losing the release costs one
            # permit for SLOT_TTL_SECONDS, which is why the TTL exists.
            logger.warning("provider_gate.release_failed slot=%s", slot_id, exc_info=True)


def snapshot(db: Session) -> list[dict]:
    """Held permits per budget, for the ops panel."""

    now = _now()
    rows = db.scalars(select(LlmProviderSlot).order_by(LlmProviderSlot.budget_key)).all()
    budgets: dict[str, dict] = {}
    for row in rows:
        entry = budgets.setdefault(
            row.budget_key,
            {"budget": row.budget_key, "limit": limit_for(row.budget_key), "held": 0, "seeded": 0},
        )
        entry["seeded"] += 1
        if row.holder and row.expires_at and row.expires_at.replace(
            tzinfo=row.expires_at.tzinfo or timezone.utc
        ) > now:
            entry["held"] += 1
    return list(budgets.values())
