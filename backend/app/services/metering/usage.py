

from __future__ import annotations

import contextlib
import contextvars
import logging
import threading
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.db import SessionLocal
from app.models.tables import LlmUsageDaily

logger = logging.getLogger(__name__)

_current_user_id: contextvars.ContextVar[int | None] = contextvars.ContextVar("llm_usage_user_id", default=None)
_current_task: contextvars.ContextVar[str] = contextvars.ContextVar("llm_usage_task", default="")


@contextlib.contextmanager
def bind_user(user_id: int | None, task: str = ""):

    user_token = _current_user_id.set(user_id)
    task_token = _current_task.set(task or _current_task.get())
    try:
        yield
    finally:
        _current_user_id.reset(user_token)
        _current_task.reset(task_token)
        # The outermost binding is a unit of work, so its end is a place the
        # buffer should become durable. NOT the only one, and not the one to
        # rely on: nothing in this service currently uses this context manager
        # — every entry point calls `bind_usage_owner` instead — so the
        # guarantees live at the HTTP middleware and the worker's run boundary.
        # See `flush`.
        if _current_user_id.get() is None:
            flush()


def set_task(task: str) -> None:

    if task:
        _current_task.set(task)


def current_owner() -> tuple[int | None, str]:
    return _current_user_id.get(), _current_task.get()


def _tokens_from(usage: dict[str, Any]) -> tuple[int, int]:

    if not isinstance(usage, dict):
        return 0, 0

    def as_int(*keys: str) -> int:
        for key in keys:
            value = usage.get(key)
            if isinstance(value, (int, float)):
                return int(value)
        return 0

    return (
        as_int("input_tokens", "prompt_tokens"),
        as_int("output_tokens", "completion_tokens"),
    )


#: Counters not yet written, keyed by (user, day, task, provider, model).
#: Guarded by `_pending_lock` because the fan-out that spends the most tokens —
#: the reranker — records from a thread pool.
_pending: dict[tuple, list[int]] = {}
_pending_lock = threading.Lock()

#: Flush without waiting for the unit of work to end once the buffer reaches
#: this many distinct slices. A bound on memory and on how much a crash can
#: lose, not a tuning knob: a single build touches one or two slices, so this is
#: only ever reached by something pathological.
_PENDING_FLUSH_AT = 64


def record_call(provider: str, model: str, data: Any) -> None:

    user_id, task = current_owner()
    if not user_id:
        return
    usage = data.get("usage") if isinstance(data, dict) else None
    input_tokens, output_tokens = _tokens_from(usage or {})
    key = (
        user_id,
        datetime.now(timezone.utc).date(),
        (task or "other")[:48],
        (provider or "")[:24],
        (model or "")[:120],
    )
    with _pending_lock:
        slot = _pending.setdefault(key, [0, 0, 0])
        slot[0] += 1
        slot[1] += input_tokens
        slot[2] += output_tokens
        overflowing = len(_pending) >= _PENDING_FLUSH_AT
    if overflowing:
        flush()


def reset_pending() -> None:

    with _pending_lock:
        _pending.clear()


def flush() -> None:

    with _pending_lock:
        if not _pending:
            return
        batch = {key: list(value) for key, value in _pending.items()}
        _pending.clear()
    try:
        _upsert_many(batch)
    except Exception:
        logger.exception("usage.flush_failed slices=%s", len(batch))
        with _pending_lock:
            for key, value in batch.items():
                slot = _pending.setdefault(key, [0, 0, 0])
                slot[0] += value[0]
                slot[1] += value[1]
                slot[2] += value[2]


def _upsert_many(batch: dict[tuple, list[int]]) -> None:

    if not batch:
        return
    rows = [
        {
            "user_id": user_id,
            "day": day,
            "task": task,
            "provider": provider,
            "model": model,
            "calls": calls,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }
        for (user_id, day, task, provider, model), (
            calls,
            input_tokens,
            output_tokens,
        ) in batch.items()
    ]
    db = SessionLocal()
    try:
        dialect = db.get_bind().dialect.name
        insert_fn = sqlite_insert if dialect == "sqlite" else postgresql_insert
        statement = insert_fn(LlmUsageDaily).values(rows)
        db.execute(
            statement.on_conflict_do_update(
                index_elements=["user_id", "day", "task", "provider", "model"],
                set_={
                    "calls": LlmUsageDaily.calls + statement.excluded.calls,
                    "input_tokens": LlmUsageDaily.input_tokens
                    + statement.excluded.input_tokens,
                    "output_tokens": LlmUsageDaily.output_tokens
                    + statement.excluded.output_tokens,
                    "updated_at": func.now(),
                },
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


TASK_LABELS = {
    "chat": "Legacy assistant usage",
    "job_fit": "Job fit checks",
    "resume_parsing": "Resume parsing",
    "resume_tailoring": "Resume tailoring",
    "resume_revision": "Resume revisions",
    "career_suggestions": "Role & title suggestions",
    "interview_prep": "Interview preparation",
    "other": "Other",
}


def usage_summary(db, user_id: int, days: int = 30) -> dict[str, Any]:

    today = datetime.now(timezone.utc).date()
    rows = db.execute(
        select(
            LlmUsageDaily.day,
            LlmUsageDaily.task,
            func.sum(LlmUsageDaily.calls),
            func.sum(LlmUsageDaily.input_tokens),
            func.sum(LlmUsageDaily.output_tokens),
        )
        .where(LlmUsageDaily.user_id == user_id)
        .group_by(LlmUsageDaily.day, LlmUsageDaily.task)
    ).all()

    by_task: dict[str, dict[str, int]] = {}
    today_calls = today_tokens = 0
    total_calls = total_tokens = 0
    for day, task, calls, input_tokens, output_tokens in rows:
        calls = int(calls or 0)
        tokens = int(input_tokens or 0) + int(output_tokens or 0)
        slot = by_task.setdefault(task or "other", {"calls": 0, "tokens": 0})
        slot["calls"] += calls
        slot["tokens"] += tokens
        total_calls += calls
        total_tokens += tokens
        if day == today:
            today_calls += calls
            today_tokens += tokens

    breakdown = [
        {
            "task": task,
            "label": TASK_LABELS.get(task, task.replace("_", " ").title()),
            "calls": values["calls"],
            "tokens": values["tokens"],
        }
        for task, values in sorted(by_task.items(), key=lambda item: -item[1]["calls"])
    ]
    return {
        "today": {"calls": today_calls, "tokens": today_tokens},
        "window_days": days,
        "total": {"calls": total_calls, "tokens": total_tokens},
        "by_task": breakdown,
    }


def bind_usage_owner(user_id: int | None) -> None:

    _current_user_id.set(user_id)


def reset_usage_owner() -> None:

    flush()
    _current_user_id.set(None)
    _current_task.set("")
