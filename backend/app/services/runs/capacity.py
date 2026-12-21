

from __future__ import annotations

import logging
import os
import sys
import threading
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db import engine
from app.services.runs import (
    run_lanes,
    work_queue,
)
from app.services import provider_gate
from app.services.machine_role import app_role

logger = logging.getLogger(__name__)


def _pool() -> dict[str, Any]:

    settings = get_settings()
    try:
        pool = engine.pool
        checked_out = pool.checkedout()
        # SQLAlchemy's counter starts at -pool_size and only becomes meaningful
        # once the base pool is exhausted, so a healthy process reports -10.
        # Clamped, because an operator reading "overflow: -10" learns nothing
        # and an alert on "> 0" would never have fired.
        overflow = max(0, pool.overflow())
        capacity = settings.db_pool_size + settings.db_max_overflow
        return {
            "size": settings.db_pool_size,
            "max_overflow": settings.db_max_overflow,
            "checked_out": checked_out,
            "overflow": overflow,
            "capacity": capacity,
            "utilisation": round(checked_out / capacity, 3) if capacity else 0.0,
            "timeout_seconds": settings.db_pool_timeout_seconds,
        }
    except Exception:
        # Some pool implementations (SQLite's, in tests) do not carry these.
        logger.debug("capacity.pool_unavailable", exc_info=True)
        return {"available": False}


def _threadpool() -> dict[str, Any]:

    try:
        import anyio.to_thread

        limiter = anyio.to_thread.current_default_thread_limiter()
        total = limiter.total_tokens
        borrowed = limiter.borrowed_tokens
        return {
            "total": total,
            "borrowed": borrowed,
            "utilisation": round(borrowed / total, 3) if total else 0.0,
        }
    except Exception:
        # No running event loop (a worker process, or a bare script).
        return {"available": False}


def _max_rss_mb() -> float | None:

    try:
        import resource
    except ImportError:  # Windows
        return None

    usage = resource.getrusage(resource.RUSAGE_SELF)
    # ru_maxrss is kilobytes on Linux and bytes on macOS.
    divisor = 1024 if sys.platform.startswith("linux") else 1024 * 1024
    return round(usage.ru_maxrss / divisor, 1)


def _process() -> dict[str, Any]:

    return {
        "role": app_role(),
        "pid": os.getpid(),
        "machine": os.environ.get("FLY_MACHINE_ID", ""),
        "region": os.environ.get("FLY_REGION", ""),
        "threads": threading.active_count(),
        "max_rss_mb": _max_rss_mb(),
    }


def _by_lane(queue: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Queue depth per LANE, which is the number that says what is undersized.

    Depth by kind says what is waiting. Depth by lane says which worker unit is
    not keeping up, because a lane is exactly what a unit serves — so a
    generation lane 40 deep with an empty interactive lane is an instruction to
    enable another `agentic-worker-gen@`, not a mystery.
    """

    lanes: dict[str, dict[str, Any]] = {
        lane: {"lane": lane, "queued": 0, "running": 0, "oldest_queued_seconds": 0.0}
        for lane in run_lanes.ALL_LANES
    }
    for row in queue:
        entry = lanes.setdefault(
            run_lanes.lane_of(row["kind"]),
            {"lane": run_lanes.lane_of(row["kind"]), "queued": 0, "running": 0,
             "oldest_queued_seconds": 0.0},
        )
        if row["status"] == "queued":
            entry["queued"] += row["count"]
            entry["oldest_queued_seconds"] = max(
                entry["oldest_queued_seconds"], row["oldest_age_seconds"]
            )
        elif row["status"] == "running":
            entry["running"] += row["count"]
    for lane, entry in lanes.items():
        entry["per_user_ceiling"] = run_lanes.per_user_limit(lane)
    return list(lanes.values())


def snapshot(db: Session) -> dict[str, Any]:

    settings = get_settings()
    queue = work_queue.queue_snapshot(db)
    waiting = [row for row in queue if row["status"] == "queued"]
    lanes = (settings.worker_lanes or "").strip() or ",".join(run_lanes.ALL_LANES)
    return {
        "process": _process(),
        "db_pool": _pool(),
        "threadpool": _threadpool(),
        "queue": {
            "by_kind": queue,
            "by_lane": _by_lane(queue),
            "total_queued": sum(row["count"] for row in waiting),
            "oldest_queued_seconds": max((row["oldest_age_seconds"] for row in waiting), default=0.0),
            "ceiling_per_kind": settings.queue_max_depth,
        },
        # WHAT THE FLEET IS ACTUALLY ALLOWED TO DO TO A PROVIDER, which was
        # unmeasured while it was also unbounded — the two facts that together
        # made "resumes get worse when several run at once" look like a model
        # problem. `held` at `limit` for any length of time is the signal that
        # the budget, not the model, is what a user is waiting on.
        "provider_budgets": _provider_budgets(db),
        "limits": {
            "worker_concurrency": settings.worker_concurrency,
            "worker_lanes": lanes,
            "worker_lease_seconds": settings.worker_lease_seconds,
            "threadpool_tokens": settings.threadpool_tokens,
            "rate_limit_enabled": settings.rate_limit_enabled,
            "rate_limit_scale": settings.rate_limit_scale,
            "llm_gate_enabled": settings.llm_gate_enabled,
            "llm_max_concurrent_calls": settings.llm_max_concurrent_calls,
            "per_user_by_lane": {
                lane: run_lanes.per_user_limit(lane) for lane in run_lanes.ALL_LANES
            },
        },
    }


def _provider_budgets(db: Session) -> list[dict[str, Any]]:

    try:
        return provider_gate.snapshot(db)
    except Exception:
        # This panel must survive a table that has never been written to.
        logger.warning("capacity.provider_budgets_failed", exc_info=True)
        return []
