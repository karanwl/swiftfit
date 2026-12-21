

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tables import (
    AgentArtifact,
    AgentRun,
    Application,
    InterviewPrep,
    JobRecord,
    User,
)

EXPORT_VERSION = 1


def _iso(value: datetime | None) -> str:
    return value.isoformat() if value else ""


def _job_payload(job: JobRecord | None) -> dict[str, Any] | None:

    if job is None:
        return None
    return {
        "id": job.id,
        "posting_id": job.posting_id,
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "url": job.url,
        "source": job.source,
        "status": job.status,
        "description": job.description or "",
        "description_source": job.description_source,
        "salary": {
            "text": job.salary_text,
        },
        "posted_at": _iso(job.posted_at),
        "posted_at_text": job.posted_at_text,
        "match": {
            "semantic_match": job.semantic_match,
            "fit": job.fit,
            "fit_reason": job.fit_reason,
            "auto_filtered_reason": job.auto_filtered_reason,
        },
        "created_at": _iso(job.created_at),
    }


def export_applications(db: Session, user: User) -> dict[str, Any]:

    applications = db.scalars(
        select(Application)
        .where(Application.user_id == user.id, Application.status != "skip")
        .order_by(Application.created_at.desc())
    ).all()

    job_ids = {app.job_id for app in applications if app.job_id}
    jobs = (
        {
            job.id: job
            for job in db.scalars(
                select(JobRecord).where(
                    JobRecord.user_id == user.id, JobRecord.id.in_(job_ids)
                )
            ).all()
        }
        if job_ids
        else {}
    )

    run_ids = {app.tailored_run_id for app in applications if app.tailored_run_id}
    runs = (
        {
            run.id: run
            for run in db.scalars(
                select(AgentRun).where(AgentRun.user_id == user.id, AgentRun.id.in_(run_ids))
            ).all()
        }
        if run_ids
        else {}
    )
    legacy_latex = (
        {
            artifact.run_id: str((artifact.data or {}).get("text") or "")
            for artifact in db.scalars(
                select(AgentArtifact).where(
                    AgentArtifact.run_id.in_(run_ids), AgentArtifact.name == "resume_latex"
                )
            ).all()
        }
        if run_ids
        else {}
    )

    preps = {
        prep.application_id: prep
        for prep in db.scalars(
            select(InterviewPrep).where(InterviewPrep.user_id == user.id)
        ).all()
    }

    items: list[dict[str, Any]] = []
    for app in applications:
        latex = app.resume_latex or legacy_latex.get(app.tailored_run_id or "", "")
        run = runs.get(app.tailored_run_id or "")
        prep = preps.get(app.id)
        items.append({
            "id": app.id,
            "status": app.status,
            "notes": app.notes,
            "reason": app.reason,
            "manual": app.manual,
            "created_at": _iso(app.created_at),
            "updated_at": _iso(app.updated_at),
            "job": _job_payload(jobs.get(app.job_id or "")),
            "resume": {
                "latex": latex,
                "updated_at": _iso(app.resume_updated_at),
                "manually_edited": app.manual_latex_saved,
                "manually_edited_at": _iso(app.manual_latex_saved_at),
                "tailoring_run_id": app.tailored_run_id or "",
                "tailoring_run_status": run.status if run else "",
            },
            "interview_prep": {
                "pack": prep.pack,
                "updated_at": _iso(prep.updated_at),
            } if prep else None,
        })

    return {
        "export_version": EXPORT_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "account": {"email": user.email},
        "counts": {
            "applications": len(items),
            "with_resume": sum(1 for item in items if item["resume"]["latex"]),
            "with_description": sum(
                1 for item in items if (item["job"] or {}).get("description")
            ),
        },
        "applications": items,
    }
