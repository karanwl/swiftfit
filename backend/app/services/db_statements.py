

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: Enough to see the shape of the workload without turning the response into a
#: dump nobody reads. The tail of this list is always long and always cheap.
DEFAULT_LIMIT = 40
MAX_LIMIT = 200

#: Generous — this reads a server-side hash table, not the corpus — but present,
#: because an operator endpoint on the user service must not be able to hold a
#: pooled connection open indefinitely.
STATEMENT_TIMEOUT_MS = 10_000

_TOP_SQL = """
SELECT calls,
       total_exec_time,
       mean_exec_time,
       rows,
       query
FROM pg_stat_statements
ORDER BY total_exec_time DESC
LIMIT :limit
"""


def top_statements(db: Session, *, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:

    if db.get_bind().dialect.name != "postgresql":
        return {
            "available": False,
            "reason": "pg_stat_statements needs PostgreSQL",
            "statements": [],
        }

    from app.db import bound_query_time

    bound_query_time(db, STATEMENT_TIMEOUT_MS)
    capped = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    try:
        rows = db.execute(text(_TOP_SQL), {"limit": capped}).all()
        # WITHOUT A WINDOW THESE NUMBERS MEAN NOTHING. "412 seconds" is a
        # different finding over an hour than over a fortnight, and the reset
        # time is the only thing that says which.
        window = db.execute(
            text("SELECT stats_reset, now() - stats_reset AS age FROM pg_stat_statements_info")
        ).first()
    except Exception as exc:
        logger.warning("db_statements.unavailable", exc_info=True)
        try:
            db.rollback()
        except Exception:
            logger.debug("db_statements.rollback_failed", exc_info=True)
        return {
            "available": False,
            "reason": f"{type(exc).__name__}: {exc}"[:200],
            "statements": [],
        }

    total_ms = sum(float(row.total_exec_time or 0.0) for row in rows)
    return {
        "available": True,
        "stats_reset": window.stats_reset.isoformat() if window and window.stats_reset else "",
        "window_seconds": round(window.age.total_seconds(), 1) if window and window.age else None,
        # The denominator for every share below, over the rows returned.
        "total_exec_seconds": round(total_ms / 1000.0, 1),
        "statements": [
            {
                "calls": int(row.calls or 0),
                "total_seconds": round(float(row.total_exec_time or 0.0) / 1000.0, 2),
                "mean_ms": round(float(row.mean_exec_time or 0.0), 3),
                "rows": int(row.rows or 0),
                "share": round(float(row.total_exec_time or 0.0) / total_ms, 4)
                if total_ms
                else 0.0,
                # Normalised and truncated: these are already parameterised by
                # the extension, so no literal from anyone's data appears here.
                "query": " ".join(str(row.query or "").split())[:600],
            }
            for row in rows
        ],
    }
