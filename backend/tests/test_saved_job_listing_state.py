"""The register says when a saved job is no longer on the employer's board.

A posting the crawl stops finding simply vanishes from the Jobs page —
`_hydrate_match_page` filters `is_active.is_(True)` on the way out. A SAVED one
cannot vanish: it is the user's own record and stays on the register forever.
That made the register the one surface where a filled role sat indefinitely
with nothing marking it, and it could not have said otherwise: `is_active` and
`last_seen_at` were the only posting columns `_job_list_load` never loaded.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("DATABASE_URL", "sqlite://")

import pytest  # noqa: E402

from app.services.career_tools import get_recent_applications  # noqa: E402
from app.models.tables import Application, JobPosting, JobRecord  # noqa: E402


LAST_SEEN = datetime(2026, 8, 30, 14, 53, tzinfo=timezone.utc)


def _saved_job(session, user_id, *, app_id="a1", is_active=True, last_seen_at=LAST_SEEN):

    session.add(JobPosting(
        id=f"p-{app_id}", identity_key=f"url:{app_id}", title="Project Coordinator",
        company="CMiC", location="Toronto, ON", url=f"https://ex.com/{app_id}",
        source="workable", description="d" * 400,
        is_active=is_active, last_seen_at=last_seen_at,
    ))
    session.add(JobRecord(
        id=f"j-{app_id}", user_id=user_id, posting_id=f"p-{app_id}", status="found",
    ))
    session.commit()
    session.add(Application(id=app_id, user_id=user_id, job_id=f"j-{app_id}", status="saved"))
    session.commit()


def test_a_retired_posting_is_reported_with_the_date_it_was_last_seen(
    db_sessions, register
):

    _, user_id = register("retired@example.com")
    session = db_sessions()
    _saved_job(session, user_id, is_active=False)

    job = get_recent_applications(session, user_id)[0]["job"]

    assert job["is_active"] is False
    # THE DATE MATTERS AS MUCH AS THE FLAG. "No longer listed" with no date is
    # an assertion the reader cannot weigh; delisting evidence varies by
    # provider (greenhouse 60/60 correct, smartrecruiters 0/60), so what the
    # surface can honestly offer is when we last saw it, not a verdict.
    assert job["last_seen_at"].startswith("2026-08-30")
    session.close()


def test_a_live_posting_is_not_marked(db_sessions, register):

    _, user_id = register("live@example.com")
    session = db_sessions()
    _saved_job(session, user_id, is_active=True)

    assert get_recent_applications(session, user_id)[0]["job"]["is_active"] is True
    session.close()


def test_a_posting_no_sweep_has_confirmed_still_reports_its_state(db_sessions, register):

    # NULL `last_seen_at` IS NOT "EXPIRED". A posting acquired but never
    # re-confirmed has no date to show, and the flag still has to render — a
    # surface that required the date would show nothing at all for these.
    _, user_id = register("unseen@example.com")
    session = db_sessions()
    _saved_job(session, user_id, is_active=False, last_seen_at=None)

    job = get_recent_applications(session, user_id)[0]["job"]

    assert job["is_active"] is False
    assert job["last_seen_at"] == ""
    session.close()


def test_reading_the_register_does_not_cost_a_query_per_saved_job(db_sessions, register):

    # THE GUARD ON `_job_list_load`. A column left out of its `load_only` is
    # DEFERRED, not absent: `serialize_job` reading it then emits one extra
    # SELECT per row, and nothing else in the suite would notice — the values
    # above would all still be correct. That is the same shape as the embed
    # pass's N+1, which cost 1,539 statements where 7 were expected.
    from sqlalchemy import event

    _, user_id = register("counted@example.com")
    session = db_sessions()
    for i in range(12):
        _saved_job(session, user_id, app_id=f"a{i}",
                   is_active=bool(i % 2), last_seen_at=LAST_SEEN - timedelta(days=i))
    session.close()

    counted: list[int] = []
    probe = db_sessions()
    event.listen(probe.get_bind(), "before_cursor_execute", lambda *a, **k: counted.append(1))

    rows = get_recent_applications(probe, user_id)

    assert len(rows) == 12
    assert len(counted) <= 8, f"{len(counted)} queries for 12 saved jobs"
    probe.close()
