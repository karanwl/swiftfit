

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, delete, exists, inspect, or_, select, text
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import aliased

from app.core.config import get_settings
from app.db import SessionLocal
from app.models.tables import (FINAL_RESUME_ARTIFACT, AgentArtifact, AgentEvent, AgentRun, Application, JobRecord, SchedulerLease)

logger = logging.getLogger(__name__)

RETENTION_SWEEP_HOURS = 6

#: The minimum artifact set the cross-section selection replay harness consumed.
#: These survive on the longer replay clock, not the one-day trace clock, so a
#: bad run can be frozen into a regression fixture before it ages out.
#: Deliberately NOT `job_intent` or `resolved_selection` — the replay re-derives
#: both from `positioning_plan`, so preserving them would be speculative
#: storage, not a benchmark requirement.
REPLAY_ARTIFACT_NAMES = ("positioning_plan", "draft_resume", "post_polish_resume")


def _days(value: int, minimum: int = 1) -> int:
    return max(minimum, int(value))


def _transient_cutoff(now: datetime, days: int) -> datetime:

    ttl_hours = _days(days) * 24
    return now - timedelta(hours=max(1, ttl_hours - RETENTION_SWEEP_HOURS))


def run_data_retention(now: datetime | None = None) -> dict[str, int]:
    settings = get_settings()
    if not settings.data_retention_enabled:
        return {}
    now = now or datetime.now(timezone.utc)
    run_cutoff = _transient_cutoff(now, settings.agent_trace_retention_days)
    event_cutoff = _transient_cutoff(now, settings.agent_event_retention_days)
    artifact_cutoff = _transient_cutoff(now, settings.agent_artifact_retention_days)
    replay_cutoff = _transient_cutoff(now, settings.agent_replay_artifact_retention_days)
    automated_cutoff = _transient_cutoff(now, settings.automated_run_retention_days)
    job_cutoff = _transient_cutoff(now, settings.untracked_job_retention_days)
    counts: dict[str, int] = {}

    with SessionLocal() as db:
        insert_fn = sqlite_insert if db.get_bind().dialect.name == "sqlite" else postgresql_insert
        lease_until = now + timedelta(hours=RETENTION_SWEEP_HOURS)
        claimed = db.execute(
            insert_fn(SchedulerLease)
            .values(name="data_retention", lease_until=lease_until)
            .on_conflict_do_update(
                index_elements=[SchedulerLease.name],
                set_={"lease_until": lease_until, "updated_at": now},
                where=or_(
                    SchedulerLease.lease_until <= now,
                    SchedulerLease.lease_until > lease_until,
                ),
            )
            .returning(SchedulerLease.name)
        ).scalar_one_or_none()
        db.commit()
        if claimed is None:
            return {}
        durable_run_ids = select(Application.tailored_run_id).where(Application.tailored_run_id.isnot(None))
        automated_run_ids = select(AgentRun.id).where(AgentRun.kind == "jd_refetch")
        counts["agent_events"] = int(
            db.execute(
                delete(AgentEvent).where(
                    or_(
                        AgentEvent.created_at < event_cutoff,
                        (
                            AgentEvent.created_at < automated_cutoff
                        )
                        & AgentEvent.run_id.in_(automated_run_ids),
                    )
                )
            ).rowcount
            or 0
        )
        # `final_resume` IS NOT A TRACE, AND THE ONE-DAY CLOCK DOES NOT APPLY TO IT.
        #
        # This delete used to be unqualified, and it silently took the structured
        # document out from under every tailored resume older than a day. The run
        # row survived — `agent_runs` below deliberately keeps anything an
        # Application points at — so the tailoring still appeared in the register
        # and on /tailor, and only the download failed, with
        # `_renderable_run`'s "it was tailored before the field editor existed",
        # which by then was untrue of every run it fired on. Measured on
        # production 2026-09-03: 17 of one account's 20 completed tailoring runs
        # could produce neither a PDF nor a DOCX, and the three that could were
        # the three tailored that same day.
        #
        # NO CUTOFF AT ALL RATHER THAN A LONGER ONE. The artifact carries
        # `ondelete="CASCADE"` to its run, so exempting it here does not leak: it
        # lives exactly as long as the run does, and the run sweep below already
        # decides that question once — one day for an unlinked run, forever for
        # one an Application depends on. A second, longer clock here would be a
        # second answer to the same question, free to disagree with the first.
        counts["agent_artifacts"] = int(
            db.execute(
                delete(AgentArtifact).where(
                    or_(
                        # Ordinary trace artifacts: the one-day clock, and never
                        # the structured resume.
                        and_(
                            AgentArtifact.name.notin_(REPLAY_ARTIFACT_NAMES),
                            AgentArtifact.name != FINAL_RESUME_ARTIFACT,
                            AgentArtifact.updated_at < artifact_cutoff,
                        ),
                        # The replay set: a longer, configurable clock so a bad run
                        # can be frozen into a fixture before it ages out — but
                        # still a clock, not permanent storage.
                        and_(
                            AgentArtifact.name.in_(REPLAY_ARTIFACT_NAMES),
                            AgentArtifact.updated_at < replay_cutoff,
                        ),
                    )
                )
            ).rowcount
            or 0
        )
        counts["agent_runs"] = int(
            db.execute(
                delete(AgentRun).where(
                    AgentRun.status.in_(("completed", "failed", "cancelled")),
                    AgentRun.id.notin_(durable_run_ids),
                    or_(
                        AgentRun.updated_at < run_cutoff,
                        (
                            AgentRun.kind == "jd_refetch"
                        )
                        & (AgentRun.updated_at < automated_cutoff),
                    ),
                )
            ).rowcount
            or 0
        )
        tracked_job = exists(
            select(Application.id).where(Application.job_id == JobRecord.id)
        )
        counts["jobs"] = int(
            db.execute(
                delete(JobRecord).where(
                    JobRecord.updated_at < job_cutoff,
                    ~tracked_job,
                )
            ).rowcount
            or 0
        )
        db.commit()
    logger.info("retention.completed counts=%s", counts)
    return counts
