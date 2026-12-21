"""Application stage summaries and explicit submission-date policy."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Any

from fastapi import HTTPException

from app.models.tables import Application

SUBMITTED_STAGES = {"applied", "responded", "interview", "offer"}


def application_stats(applications: list[dict[str, Any]]) -> dict[str, Any]:
    """Keep workspace and API application counts on one response contract."""
    by_status: dict[str, int] = {}
    tailored = 0
    for app in applications:
        status = str(app.get("status") or "interested")
        by_status[status] = by_status.get(status, 0) + 1
        if app.get("tailored_run_id") or status == "tailored":
            tailored += 1
    return {
        "total": len(applications),
        "by_status": by_status,
        "tailored": tailored,
    }


def record_submission(
    app: Application, *, source: str, submitted_on: date | None = None,
    record_now: bool = False,
) -> None:
    """Preserve the first known submission unless the person supplies a date.

    A manually selected "Applied" stage means the person reported applying
    now, not independent employer confirmation. Historical dates are accepted
    only when supplied explicitly; old rows are deliberately not backfilled.
    """

    if submitted_on is not None:
        if app.status not in SUBMITTED_STAGES:
            raise HTTPException(status_code=422, detail="Set a submitted date only for an applied or later application.")
        if submitted_on > datetime.now(timezone.utc).date():
            raise HTTPException(status_code=422, detail="A submission date cannot be in the future.")
        app.submitted_at = datetime.combine(submitted_on, time.min, tzinfo=timezone.utc)
        app.submission_source = "reported"
    elif record_now and app.submitted_at is None:
        app.submitted_at = datetime.now(timezone.utc)
        app.submission_source = source
