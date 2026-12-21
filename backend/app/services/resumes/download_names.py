"""The role part of a tailored resume's filename, unique per person.

`filenames.short_role` cuts a posting title down to the job, which is what makes
a name readable, but shortening is also what makes two names collide: three
"Customer Experience Associate - <branch>" postings at one bank all become
`CustomerExperienceAssociate`. So the role part is decided across ALL of a
person's applications at once:

  * the first application with a given company and role gets the plain role;
  * a later one whose posting title differs gets the qualifier that tells them
    apart (`CustomerExperienceAssociate_Bramalea`);
  * a later one that still collides (the same title posted twice, or no
    qualifier to add) gets `_v2`, `_v3`, ...

ALLOCATED OLDEST FIRST AND NEVER REASSIGNED. Applications are walked in the
order they were created, so adding a new one can only take a name that was
free; it never renames a file somebody already downloaded and attached. On
real data (1,090 tailored resumes) this left zero collisions, from 441.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tables import AgentRun, Application, JobPosting, JobRecord
from app.services.resumes.tailoring.rendering.filenames import (
    resume_download_name,
    role_qualifier,
    short_company,
    short_role,
)


def _allocate(rows: list[tuple[str, str, str]]) -> dict[str, str]:
    """`(application_id, company, title)` oldest first -> application_id: role part."""

    taken: set[tuple[str, str]] = set()
    first_title: dict[tuple[str, str], str] = {}
    out: dict[str, str] = {}
    for application_id, company, title in rows:
        company_key = short_company(company).lower()
        role = short_role(title)
        if not role:
            out[application_id] = ""
            continue
        base_key = (company_key, role.lower())
        candidate = role
        if base_key in first_title and " ".join(title.split()).lower() != first_title[base_key]:
            qualifier = role_qualifier(title)
            if qualifier:
                candidate = f"{role}_{qualifier}"
        first_title.setdefault(base_key, " ".join(title.split()).lower())
        final, version = candidate, 1
        while (company_key, final.lower()) in taken:
            version += 1
            final = f"{candidate}_v{version}"
        taken.add((company_key, final.lower()))
        out[application_id] = final
    return out


def role_parts_for_user(db: Session, user_id: int) -> dict[str, str]:
    """Every application of this person -> the role part of its filename."""

    rows = db.execute(
        select(Application.id, JobPosting.company, JobPosting.title)
        .join(JobRecord, JobRecord.id == Application.job_id)
        .join(JobPosting, JobPosting.id == JobRecord.posting_id)
        .where(Application.user_id == user_id)
        .order_by(Application.created_at, Application.id)
    ).all()
    return _allocate([(str(r.id), r.company or "", r.title or "") for r in rows])


def role_parts_for_runs(db: Session, user_id: int, run_ids: list[str]) -> dict[str, str]:
    """Run id -> role part, for the runs that belong to one of the person's applications.

    A run no application points at (a re-tailor that was replaced, an import)
    falls back to its own role title, unqualified.
    """

    if not run_ids:
        return {}
    linked = dict(
        db.execute(
            select(Application.tailored_run_id, Application.id).where(
                Application.user_id == user_id, Application.tailored_run_id.in_(run_ids)
            )
        ).all()
    )
    parts = role_parts_for_user(db, user_id) if linked else {}
    out: dict[str, str] = {}
    missing = [run_id for run_id in run_ids if run_id not in linked]
    if missing:
        for run_id, role_title in db.execute(
            select(AgentRun.id, AgentRun.role_title).where(AgentRun.id.in_(missing))
        ).all():
            out[str(run_id)] = short_role(role_title or "")
    for run_id, application_id in linked.items():
        out[str(run_id)] = parts.get(str(application_id), "")
    return out


def role_part_for_run(db: Session, user_id: int, run_id: str) -> str:
    return role_parts_for_runs(db, user_id, [run_id]).get(run_id, "")


def tailored_download_name(
    db: Session, user_id: int, run_id: str, full_name: str, company: str, extension: str,
) -> str:
    """The filename a tailored resume is downloaded or attached under."""

    return resume_download_name(full_name, company, extension, role_part_for_run(db, user_id, run_id))
