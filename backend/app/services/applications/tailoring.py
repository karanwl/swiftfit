from __future__ import annotations
import logging
import uuid
from urllib.parse import parse_qs, urlparse
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any
import httpx
from fastapi import HTTPException
from sqlalchemy import delete, desc, func, select
from sqlalchemy import update as sqla_update
from sqlalchemy.orm import Session, joinedload, load_only, object_session, undefer
from app.services.jobs import link_read
from app.services.jobs import pasted_posting
from app.services.jobs import ats_links
from app.services.resumes import resume_shape
from app.services.runs import work_queue
from app.services.jobs.ats_links import is_generic_job_url
from app.services.jobs.job_identity import canonical_job_url as _canonical_job_url
from app.db import SessionLocal
from app.models.tables import (FINAL_RESUME_ARTIFACT, AgentArtifact, AgentRun, Application, JobPosting, JobRecord, User, UserSettings)
from app.services.jobs.jd_extract import extract_jd_facts
from app.services.resumes.normalized_storage import current_resume_text, save_resume_source
from app.services.resumes.tailoring.rendering import layout_policy
from app.services.resumes.tailoring.rendering.layout_fit import page_verdict
from app.services.resumes.tailoring.pipeline import create_agent_run
from app.schemas import AgentRunCreate
from app.services.resumes.resume_storage import application_resume_latex
from app.services.llm_config import call_json, merged_llm_config, trace_debug

logger = logging.getLogger(__name__)


JOB_DESCRIPTION_PREVIEW_CHARS = 600

def _truncate_description(description: str, max_chars: int = JOB_DESCRIPTION_PREVIEW_CHARS) -> str:

    text = (description or "").strip()
    if len(text) <= max_chars:
        return text
    truncated = text[:max_chars]
    last_space = truncated.rfind(" ")
    if last_space > max_chars * 0.6:
        truncated = truncated[:last_space]
    return truncated.rstrip() + "…"

_JOB_SOURCE_LABELS = {
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "ashby": "Ashby",
    "smartrecruiters": "SmartRecruiters",
    "recruitee": "Recruitee",
    "workable": "Workable",
    "workday": "Workday",
    "bamboohr": "BambooHR",
    "personio": "Personio",
    "teamtailor": "Teamtailor",
    "pinpoint": "Pinpoint",
    "breezy": "Breezy HR",
    "custom": "Company careers page",
    "indeed": "Indeed",
    "linkedin": "LinkedIn",
    "zip_recruiter": "ZipRecruiter",
    "ziprecruiter": "ZipRecruiter",
    "google": "Google Jobs",
    "glassdoor": "Glassdoor",
}

def _friendly_job_source(value: Any) -> str:
    key = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not key:
        return ""
    if key in _JOB_SOURCE_LABELS:
        return _JOB_SOURCE_LABELS[key]
    return " ".join(part.capitalize() for part in key.split("_") if part)

def _job_source_info(job: JobRecord) -> dict[str, str]:

    stored_source = str(job.source or "").strip().lower()

    provider = str(getattr(job, "ats_provider", "") or "").strip().lower()
    if provider:
        return {"kind": "ats", "provider": provider, "label": _friendly_job_source(provider)}
    if stored_source == "ats" or stored_source.startswith("ats:"):
        provider = stored_source.split(":", 1)[1] if ":" in stored_source else ""
        return {
            "kind": "ats",
            "provider": provider,
            "label": _friendly_job_source(provider) or "Company careers site",
        }

    if stored_source.startswith("jobspy"):
        generic_sources = {"jobspy", "jobspy_api", "jobspy_api_error", "planning", "manual"}
        site = str(getattr(job, "source_site", "") or "").strip().lower()
        if site.replace("-", "_") in generic_sources:
            site = ""
        label = _friendly_job_source(site)
        return {
            "kind": "jobspy",
            "provider": site,
            "label": f"{label} via JobSpy" if label else "JobSpy",
        }

    if stored_source == "manual":
        return {"kind": "manual", "provider": "manual", "label": "Manually added"}

    label = _friendly_job_source(stored_source)
    return {"kind": "other", "provider": stored_source, "label": label} if label else {}

def _job_fit_state(job: JobRecord) -> str:

    verdict = _job_fit_verdict(job)
    if isinstance(verdict, dict) and isinstance(verdict.get("fit"), bool):
        return "fit" if verdict["fit"] else "not_fit"
    return "unchecked" if _has_full_job_description(job) else "unchecked_no_jd"

def serialize_job(job: JobRecord) -> dict[str, Any]:

    posting = getattr(job, "posting", None)
    bounded_description = (
        posting.description_preview
        if posting is not None and posting.description_preview is not None
        else job.description
    ) or ""
    stored_length = posting.description_length if posting is not None else None
    desc_len = int(stored_length) if stored_length is not None else len(bounded_description.strip())
    has_tailorable = desc_len >= 80
    description_source = _job_description_source(job)
    if has_tailorable:
        if description_source == "manual":
            jd_status = "pasted"
        elif description_source == "fetched":
            jd_status = "fetched"
        else:
            jd_status = "has_jd"
    else:
        jd_status = "fetch_failed" if _job_fetch_attempted(job) else "not_fetched"
    return {
        "id": job.id,
        # THE CORPUS POSTING BEHIND THIS JOB. NOT NULL on every JobRecord — a
        # pasted link mints a posting too (`adopt_corpus_match`), so the
        # applications register can always link a row at the in-app posting page
        # instead of straight out to the employer's ATS. A job id cannot address
        # that page: it is about the shared posting, not one user's copy of it.
        "posting_id": job.posting_id,
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "jd_facts": dict(_jd_facts_cached(job.title, bounded_description, job.location or "")),
        "url": "" if is_generic_job_url(job.url) else job.url,
        "description": _truncate_description(bounded_description),
        "description_truncated": desc_len > JOB_DESCRIPTION_PREVIEW_CHARS,
        "has_tailorable_description": has_tailorable,
        "jd_status": jd_status,
        "status": job.status,
        "source": job.source,
        "source_info": _job_source_info(job),
        "sort_order": job.sort_order,
        "semantic_match": _job_semantic_match(job),
        # The reranker's verdict, in the SAME shape a corpus match carries it
        # (see `_match_payload`), so one card component can render a job on the
        # register and the same job on the Applications page without knowing
        # which surface it is on. Absent for anything saved before `jobs.assay`
        # existed, and for jobs that never came through the ranking.
        "fit": _job_assay_fit(job),
        "assayed": _job_assayed(job),
        "fit_analysis": _job_fit_verdict(job),
        "fit_state": _job_fit_state(job),
        "auto_filtered": (
            {"reason": job.auto_filtered_reason}
            if getattr(job, "auto_filtered_reason", "")
            else {}
        ),
        "salary": getattr(job, "salary_text", ""),
        "posted_at": getattr(job, "posted_at_text", ""),
        # WHETHER IT IS STILL ON THE BOARD, in the same shape the public
        # posting page already receives it (`seo_listings.posting_detail`), so
        # one card can render a saved job and a public posting without knowing
        # which surface it is on.
        #
        # THE REGISTER IS THE ONLY PLACE THIS CAN BE SAID. The Jobs page never
        # shows a retired posting — `_hydrate_match_page` filters
        # `is_active.is_(True)` on the way out — so a job the user never saved
        # simply stops appearing. A SAVED one is theirs and stays on the
        # register forever, which made it the one surface where a filled role
        # sat indefinitely with nothing marking it.
        #
        # SAID, NOT ENFORCED, exactly as on the public page: delisting evidence
        # varies enormously by provider (greenhouse 60/60 correct,
        # smartrecruiters 0/60), so nothing is hidden, disabled or blocked from
        # tailoring on the strength of it. It is a note beside the row.
        # `getattr` WITH A DEFAULT, like `salary_text` and `posted_at_text`
        # above and for the same reason: these are proxied off the posting, and
        # a job with no posting behind it must serialize rather than raise.
        #
        # AND THE DEFAULT IS TRUE. "We have nothing to check" is not "expired" —
        # the same rule the age filter had to learn, where an unknown date
        # excluding a posting inverted the user's intent.
        "is_active": bool(getattr(job, "is_active", True)),
        "last_seen_at": (
            last_seen.isoformat() if (last_seen := getattr(job, "last_seen_at", None)) else ""
        ),
        "created_at": job.created_at.isoformat() if job.created_at else "",
    }

def hydrate_agent_result(db: Session, user_id: int, result: dict[str, Any]) -> dict[str, Any]:

    hydrated = dict(result or {})
    # Imported agent-authored resumes use the same structured artifact and
    # application LaTeX as graph-tailored runs; the editor needs both kinds.
    if hydrated.get("kind") in ("tailoring", "resume_import"):
        run_id = str(hydrated.get("run_id") or "")
        canonical_latex = application_resume_latex(db, run_id) if run_id else ""
        artifacts = db.scalars(
            select(AgentArtifact).where(
                AgentArtifact.run_id == run_id,
                AgentArtifact.name.in_(("resume_latex", "strategy", FINAL_RESUME_ARTIFACT)),
            )
        ).all() if run_id else []
        by_name = {artifact.name: artifact.data or {} for artifact in artifacts}
        hydrated["latex"] = canonical_latex or str(
            (by_name.get("resume_latex") or {}).get("text") or ""
        )
        if by_name.get("strategy"):
            hydrated["strategy"] = by_name["strategy"]
        if by_name.get(FINAL_RESUME_ARTIFACT):
            hydrated["resume"] = by_name[FINAL_RESUME_ARTIFACT]

        # THE LAYOUT IS RESOLVED AT THE BOUNDARY, not read out of storage.
        #
        # What the run holds is the reader's structure and their pins; the four
        # page numbers are derived from the document every time it is served,
        # so the panel and the canvas show what the renderer will actually
        # draw. This is also where a layout chosen by a RETIRED FITTER heals:
        # runs tailored before 2026-08-27 carry a 1.00in margin from the old
        # roomy half of the knob, and simply reading them back through
        # `preferences` drops it.
        #
        # The page verdict moves with it. It is derived from the same two
        # things — document and layout — so serving a stored verdict beside a
        # freshly resolved layout would put two answers to one question in one
        # payload.
        document = hydrated.get("resume") if isinstance(hydrated.get("resume"), dict) else None
        if hydrated.get("manual_latex_saved"):
            # Hand-edited LaTeX is the canonical document for these runs and
            # nothing here can measure it, so there is nothing to fit. Their
            # pins still describe the preamble the panel patches.
            document = None
        # THE RUN'S OWN BUDGET, for the same reason the download uses it: the
        # verdict served beside the PDF has to be the verdict FOR the PDF. Read
        # from the account instead — as this did — and a settings change after
        # the run completed made the detail endpoint promise a page count the
        # downloaded file did not have.
        run = db.get(AgentRun, run_id) if run_id else None
        budget = resume_shape.max_pages(
            resume_shape.for_run(run.input if run else None, hydrated)
        )
        hydrated["layout"] = layout_policy.for_document(
            document, hydrated.get("layout"), max_pages=budget
        )
        if document is not None:
            hydrated.update(page_verdict(document, hydrated["layout"], max_pages=budget))
        return hydrated
    if hydrated.get("jobs"):
        return hydrated
    job_ids = [str(value) for value in hydrated.get("job_ids") or [] if value]
    if job_ids:
        by_id = {
            job.id: job
            for job in db.scalars(
                select(JobRecord).where(JobRecord.user_id == user_id, JobRecord.id.in_(job_ids))
            ).all()
        }
        jobs = [by_id[job_id] for job_id in job_ids if job_id in by_id]
    else:
        jobs = []
    hydrated["jobs"] = [serialize_job(job) for job in jobs]

    skipped_ids = [
        str(value) for value in hydrated.get("fit_analysis_skipped_ids") or [] if value
    ]
    if skipped_ids:
        skipped_by_id = {
            job.id: job
            for job in db.scalars(
                select(JobRecord).where(
                    JobRecord.user_id == user_id,
                    JobRecord.id.in_(skipped_ids),
                )
            ).all()
        }
        hydrated["fit_analysis_skipped"] = [
            serialize_job(skipped_by_id[job_id])
            for job_id in skipped_ids
            if job_id in skipped_by_id
        ]
    else:
        hydrated["fit_analysis_skipped"] = []
    return hydrated

def serialize_application(
    app: Application, job: JobRecord | None = None, run_status: str | None = None,
    has_interview_prep: bool | None = None,
) -> dict[str, Any]:

    return {
        "id": app.id,
        "job_id": app.job_id,
        "status": app.status,
        "notes": app.notes,
        "tailored_run_id": app.tailored_run_id,
        "run_status": run_status,
        "has_interview_prep": bool(has_interview_prep),
        "data": {
            "reason": app.reason,
            "manual": app.manual,
            "manual_latex_saved": app.manual_latex_saved,
            "manual_latex_saved_at": app.manual_latex_saved_at.isoformat() if app.manual_latex_saved_at else "",
        },
        "job": serialize_job(job) if job else None,
        "created_at": app.created_at.isoformat() if app.created_at else "",
        "submitted_at": app.submitted_at.isoformat() if app.submitted_at else None,
        "submission_source": app.submission_source or None,
        # Last row mutation, NOT the submission date: notes and subsequent
        # stages change it. `submitted_at` above preserves the known date.
        "updated_at": app.updated_at.isoformat() if app.updated_at else "",
    }

REJECTED_JOB_STATUSES = {"rejected", "discarded", "skip"}


def _job_semantic_match(job: Any) -> float | None:
    value = getattr(job, "semantic_match", None)
    return float(value) if isinstance(value, (int, float)) else None

def _job_assay_fit(job: Any) -> dict[str, Any] | None:

    assay = getattr(job, "assay", None)
    if not isinstance(assay, dict):
        return None
    fit = assay.get("fit")
    return dict(fit) if isinstance(fit, dict) and fit else None

def _job_assayed(job: Any) -> bool:

    assay = getattr(job, "assay", None)
    return bool(assay.get("promoted")) if isinstance(assay, dict) else False

def _job_fit_verdict(job: Any) -> dict[str, Any]:
    if getattr(job, "fit", None) is not None:
        return {"fit": bool(job.fit), "reason": str(getattr(job, "fit_reason", "") or "")}
    return {}

def _job_fetch_attempted(job: Any) -> bool:
    return bool(getattr(job, "jd_fetch_attempted", False))

def _job_description_source(job: Any) -> str:
    return str(getattr(job, "description_source", "") or "")


APPLICATION_STATUSES = {
    "interested", "tailored", "applied", "responded", "interview", "offer",
    "rejected", "discarded", "skip", "submission_failed",
}


def select_job(
    db: Session,
    user: User,
    job_id: str,
    status: str = "interested",
    notes: str = "",
    manual_status_change: bool = False,
    reason: str = "",
    submitted_on: date | None = None,
) -> dict[str, Any]:

    # HELD AS PLAIN VALUES, because this function commits three times and a
    # commit EXPIRES every instance in the session. Every `user.id` after the
    # first commit was a fresh `SELECT users`, and every `job.id` a fresh
    # `SELECT jobs` — measured at four and three round trips on one stage
    # change, all of them re-reading a row to get a primary key that cannot
    # have changed.
    job = db.get(JobRecord, job_id)
    if not job or job.user_id != user.id:
        raise HTTPException(status_code=404, detail="Job not found")
    user_id = user.id
    job_key = job.id
    normalized_status = (status or "interested").strip().lower()
    if normalized_status not in APPLICATION_STATUSES:
        normalized_status = "interested"
    app = db.scalar(
        select(Application).where(
            Application.user_id == user_id, Application.job_id == job_key
        )
    )
    previous_status = (app.status or "") if app else ""
    if not app:
        app = Application(id=uuid.uuid4().hex, user_id=user_id, job_id=job_key)
        db.add(app)
    if app.tailored_run_id and normalized_status == "interested" and manual_status_change:
        app.tailored_run_id = None
        app.manual_latex_saved = False
        app.manual_latex_saved_at = None
    app.status = normalized_status
    from app.services.applications.status import record_submission

    record_submission(
        app, source="reported", submitted_on=submitted_on,
        record_now=normalized_status == "applied" and previous_status != "applied",
    )
    app.notes = notes if notes else app.notes
    if reason:
        app.reason = reason
    job.status = "selected" if normalized_status not in {"discarded", "skip", "rejected"} else normalized_status
    db.commit()
    run_status = db.scalar(select(AgentRun.status).where(AgentRun.id == app.tailored_run_id)) if app.tailored_run_id else None
    from app.services.applications.interview_prep import interview_prep_application_ids

    # The id-taking form, not `get_interview_prep(db, user, ...)`: that one reads
    # `user.id` off an instance the commit above has expired, which is a
    # `SELECT users` to ask a question this scope already knows the answer to.
    result: dict[str, Any] = {
        "application": serialize_application(
            app,
            job,
            run_status,
            has_interview_prep=bool(
                interview_prep_application_ids(db, user_id, [app.id])
            ),
        )
    }
    return result

def _turn_attached_resume() -> str:

    try:
        runtime = current_runtime()
    except RuntimeError:
        return ""
    return str((runtime.state or {}).get("resume_text") or "").strip()

def _job_tailoring_payload(db: Session, user: User, job_id: str, config: dict[str, Any]) -> tuple[JobRecord, AgentRunCreate]:

    # HELD AS PLAIN VALUES, because this function commits three times and a
    # commit EXPIRES every instance in the session. Every `user.id` after the
    # first commit was a fresh `SELECT users`, and every `job.id` a fresh
    # `SELECT jobs` — measured at four and three round trips on one stage
    # change, all of them re-reading a row to get a primary key that cannot
    # have changed.
    job = db.get(JobRecord, job_id)
    if not job or job.user_id != user.id:
        raise HTTPException(status_code=404, detail="Job not found")
    user_id = user.id
    job_key = job.id
    settings = db.get(UserSettings, user.id)
    base_resume = current_resume_text(db, user.id)
    # A RESUME PASTED INTO THIS CHAT TURN IS THE RESUME THE USER MEANS. The
    # stored base is what it is — often an older, shorter version — and a turn
    # where the user pastes a resume and asks to tailor the job they just
    # found should use what they pasted, not the stale copy. Persisting it
    # here means the next run and every other surface see the same text; the
    # separate `parse_resume` tool remains the way to rebuild the structured
    # document from it.
    attached = _turn_attached_resume()
    if attached and attached != base_resume.strip():
        save_resume_source(db, user.id, attached)
        base_resume = attached
    if not base_resume:
        raise HTTPException(status_code=400, detail="Upload or paste a base resume before tailoring.")
    job_description = job.description or ""
    if len(job_description.strip()) < 80:
        raise HTTPException(
            status_code=400,
            detail=(
                "This job does not have enough actual job description text to tailor safely. "
                "Open the posting and paste the full JD into the custom JD tailor instead."
            ),
        )
    payload = AgentRunCreate(
        company=job.company,
        role_title=job.title,
        job_url=job.url,
        job_description=job_description,
        base_resume=base_resume,
        llm_config=config,
        resume_shape=resume_shape.normalize(resume_shape.load(db, user.id)),
    )
    return job, payload

def _active_tailoring_run(db: Session, application: Application) -> AgentRun | None:

    if not application.tailored_run_id:
        return None
    run = db.get(AgentRun, application.tailored_run_id)
    if not run or run.status not in ("queued", "running"):
        return None
    if run.kind == "tailoring_external" and run.status == "running":
        from app.models.tables import ExternalTailoringStep
        from app.services.integrations.external_tailoring import handoff_or_expire_stage

        step = db.get(ExternalTailoringStep, run.id)
        if step and step.phase == "waiting" and step.stage_deadline_at:
            deadline = step.stage_deadline_at
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=timezone.utc)
            if deadline <= datetime.now(timezone.utc) and handoff_or_expire_stage(db, run.id):
                db.expire_all()
                run = db.get(AgentRun, application.tailored_run_id)
                if run.status not in ("queued", "running"):
                    return None
    # A run past its ABSOLUTE deadline is abandoned; a new one may start. The
    # queued row is failed atomically (CAS on status='queued') so a worker that
    # just claimed it wins the race and the run proceeds, rather than being
    # failed out from under it. This replaced a plain `run.status = "failed"`
    # on the web request path that could race a worker and overwrite `running`.
    if run.deadline_at is not None:
        deadline = run.deadline_at
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        if deadline < datetime.now(timezone.utc):
            from app.services.runs import run_state

            run_state.fail_past_deadline(db, run.id)
            return None
    return run

def _start_or_reuse_tailoring_run(
    db: Session, user: User, job: JobRecord, payload: AgentRunCreate, config: dict[str, Any],
) -> tuple[AgentRun, Application, bool]:

    app = _application_for_tailoring(db, user, job.id, config)
    # LOCK THE APPLICATION ROW. Two concurrent requests both see
    # `tailored_run_id` pointing at nothing and both create a run; the loser's
    # run then finishes all its model spend and fails at the end with
    # `RunNotLinked`. Taking the row lock first serialises the check-then-create
    # so only one run is ever linked.
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(Application.id).where(Application.id == app.id).with_for_update())
    active = _active_tailoring_run(db, app)
    if active is not None:
        if active.kind == "tailoring_external":
            raise HTTPException(status_code=409, detail="Agent-driven tailoring is in progress for this job. Resume or cancel it first.")
        return active, app, False
    from app.services.llm import require_ai_ready

    require_ai_ready(config)
    run = create_agent_run(db, user.id, payload)
    app.tailored_run_id = run.id
    db.commit()
    return run, app, True

def start_agent_tailoring_for_job(
    db: Session, user: User, job_id: str, config: dict[str, Any], *, manual: bool = False,
    allow_backend_fallback: bool = False,
) -> dict[str, Any]:
    """Link an agent-executed (MCP) tailoring run to a saved job.

    The agent-driven counterpart of `start_tailoring_for_job`: same work order,
    application linkage and one-live-run rule, but the run is never queued for
    SwiftFit's model worker — the connected assistant executes every stage.
    Returns the same `{run_id, started, application}` shape.
    """
    from app.services.integrations import external_tailoring

    job, work_order = _job_tailoring_payload(db, user, job_id, config)
    sources = (work_order.base_resume or "") + (work_order.job_description or "")
    if len(sources.encode("utf-8")) > external_tailoring.MAX_SOURCE_BYTES:
        raise HTTPException(status_code=413, detail="The resume and job description exceed the agent-driven input limit")
    app = _application_for_tailoring(db, user, job.id, config)
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(Application.id).where(Application.id == app.id).with_for_update())
    active = _active_tailoring_run(db, app)
    if active is not None:
        if active.kind != external_tailoring.KIND:
            raise HTTPException(status_code=409, detail="A tailoring run is already in progress for this job")
        if bool((active.input or {}).get("_allow_backend_fallback")) != allow_backend_fallback:
            raise HTTPException(
                status_code=409,
                detail="This run has a different backend-fallback consent choice. Resume it as-is, or cancel it before starting with a new choice.",
            )
        run_id, started = active.id, False
    else:
        if manual:
            app.manual = True
        run_id, started = external_tailoring.create(
            db, user.id, work_order, application=app,
            allow_backend_fallback=allow_backend_fallback,
        ), True
    db.refresh(app)
    run = db.get(AgentRun, run_id)
    return {
        "run_id": run_id,
        "started": started,
        "application": serialize_application(app, job, run.status if run else None),
    }

def _application_for_tailoring(db: Session, user: User, job_id: str, config: dict[str, Any]) -> Application:

    existing = db.scalar(select(Application).where(Application.user_id == user.id, Application.job_id == job_id))
    if existing:
        return existing
    app_data = select_job(db, user, job_id, status="tailored")
    return db.get(Application, app_data["application"]["id"])

def _promote_interested_application_after_tailor(run_id: str, config: dict[str, Any] | None = None) -> None:

    try:
        with SessionLocal() as session:
            run = session.get(AgentRun, run_id)
            if not run or run.status != "completed":
                return
            app = session.scalar(select(Application).where(Application.tailored_run_id == run_id))
            if not app or app.status != "interested" or not app.job_id:
                return
            user = session.get(User, run.user_id)
            if not user:
                return
            select_job(session, user, app.job_id, status="tailored")
    except Exception:
        logger.exception("career.tailor.promote_failed run_id=%s", run_id)

def start_tailoring_for_job(
    db: Session, user: User, job_id: str, config: dict[str, Any]
) -> tuple[dict[str, Any], AgentRunCreate]:

    job, payload = _job_tailoring_payload(db, user, job_id, config)
    run, app, started = _start_or_reuse_tailoring_run(db, user, job, payload, config)
    return {
        "run_id": run.id,
        "application": serialize_application(app, job, run.status),
        "started": started,
    }, payload

def upsert_manual_jd_job(
    db: Session, user: User, payload: AgentRunCreate, *, description_source: str = "manual"
) -> JobRecord:

    title = (payload.role_title or "").strip()
    company = (payload.company or "").strip()
    job_url = (payload.job_url or "").strip()
    url = job_url or f"agent://manual-jd/{uuid.uuid4().hex}"
    # NO BOARD LEAD IS RECORDED HERE. Pasting a JD with an ATS link used to
    # enqueue that link as a board candidate for the crawl to verify. Measured
    # on production: it produced ZERO rows, ever — against 5,277 from the
    # Common Crawl columnar index — so it was a tether from the user service
    # into the crawl pipeline that bought nothing.
    _canonical_url, url_hash = _canonical_job_url(url)

    posting = db.scalar(select(JobPosting).where(JobPosting.url_hash == url_hash))
    job = (
        db.scalar(
            select(JobRecord).where(JobRecord.user_id == user.id, JobRecord.posting_id == posting.id)
        )
        if posting
        else None
    )
    if not job:
        if posting is None:
            posting = JobPosting(
                id=uuid.uuid4().hex,
                identity_key=f"url:{url_hash}",
                source="manual",
                url=url,
                url_hash=url_hash,
            )
            db.add(posting)
        job = JobRecord(
            id=uuid.uuid4().hex,
            user_id=user.id,
            posting_id=posting.id,
            posting=posting,
        )
    db.add(job)
    # WHAT IS WRITTEN, AND WHAT IS LEFT ALONE.
    #
    # `job.title`, `job.company` and `job.source` are `_posting_property`
    # descriptors: they write through to the SHARED `JobPosting`. This function
    # matches an existing posting by url_hash, so reaching it with a URL the
    # corpus already holds used to stamp "Custom job description" / "Manual
    # posting" / source="manual" over a real crawled row — for every user, not
    # just this one. The placeholders now fill only a field that is genuinely
    # empty, and a stated value only replaces a blank or another manual value.
    #
    # The description is the exception and is written unconditionally: the
    # caller has the posting's own text in hand and the user is about to tailor
    # against it, which is the one field a person supplying a JD is authoritative
    # about.
    if job.source in ("", "unknown", "manual", None):
        job.source = "manual"
    job.url = url
    job.url_hash = url_hash
    if title or not (job.title or "").strip():
        job.title = title or "Custom job description"
    if company or not (job.company or "").strip():
        job.company = company or "Manual posting"
    job.description = payload.job_description
    # Which is always "manual" from inside this service — the crawl is the only
    # thing that writes "fetched", because it is the only thing that reads a
    # posting's own page. Both values are already understood by `serialize_job`,
    # which turns them into the card's `jd_status`; leaving the field unset made
    # a pasted JD indistinguishable from one that arrived with the posting.
    job.description_source = description_source or "manual"
    job.status = "selected"
    db.flush()
    return job

def authorized_tailoring_shape(db: Session, user_id: int, supplied: dict[str, Any] | None) -> dict[str, Any]:
    """Merge caller layout with the admin-owned, per-user tailoring mode."""
    return resume_shape.authorized_for_user(db, user_id, supplied)


def start_tailoring_for_manual_jd(
    db: Session,
    user: User,
    payload: AgentRunCreate,
    config: dict[str, Any],
    *,
    description_source: str = "manual",
) -> tuple[dict[str, Any], AgentRunCreate]:

    job = upsert_manual_jd_job(db, user, payload, description_source=description_source)

    # Freeze settings into the work order now. A saved posting may be queued and
    # retried after account settings change; that later edit must not rewrite
    # what this run was asked to produce. Internal retries supply this snapshot.
    payload.resume_shape = authorized_tailoring_shape(db, user.id, payload.resume_shape)

    # THE RESUME IS RESOLVED HERE BECAUSE THE RUN ROW IS THE WHOLE WORK ORDER.
    # `run_dispatch._run_tailoring` rebuilds the call from `AgentRun.input` and
    # deliberately re-reads nothing, so a `base_resume` missing at this moment
    # is missing for good — and `run_agentic_resume_workflow` turns it into `""`
    # with `payload.base_resume or ""` rather than refusing it. The pipeline then
    # tailors an empty resume, the model returns valid-but-contentless JSON in a
    # few seconds, and the run dies in `complete_run_node` blaming the
    # generation stage, which is the one place downstream of the real mistake.
    #
    # The API routes above (`/runs`, `/runs/start`) each did this themselves, so
    # the gap was only ever on the path that does not go through them:
    # `start_tailoring_for_link` builds its own `AgentRunCreate` and never set
    # the field. Doing it in the shared function instead means the next caller
    # cannot reintroduce it — this is the counterpart of
    # `_job_tailoring_payload`, which has always resolved and checked both
    # inputs for the corpus path.
    if not (payload.base_resume or "").strip():
        payload.base_resume = current_resume_text(db, user.id)
    if not (payload.base_resume or "").strip():
        # The same refusal, in the same words, as the corpus path. Queuing this
        # would spend a worker slot on a run that cannot succeed, and
        # `_run_tailoring` counts a tailored resume in a `finally` — so the
        # trial would be charged for a document the user never receives.
        raise HTTPException(
            status_code=400, detail="Upload or paste a base resume before tailoring."
        )

    payload.company = job.company
    payload.role_title = job.title
    payload.job_url = (payload.job_url or "").strip() or job.url
    run, app, started = _start_or_reuse_tailoring_run(db, user, job, payload, config)
    app.manual = True
    db.commit()
    db.refresh(app)
    db.refresh(job)
    return {
        "run_id": run.id,
        "application": serialize_application(app, job, run.status),
        "started": started,
    }, payload

class JobLinkUnreadable(Exception):

    #: The page WAS opened and there is nothing on it we can tailor against —
    #: or it could not be opened at all. Either way the only thing left that can
    #: produce the text is the person looking at the page, so the API turns this
    #: into the 422 that asks them for it.
    def __init__(self, message: str, *, site: str = "") -> None:
        super().__init__(message)
        #: Set when a site refuses servers outright (Indeed, Glassdoor…). The
        #: client asks for the whole page instead of "the description", and
        #: `pasted_posting` picks the posting out of it.
        self.site = site

def _posting_for_link(db: Session, url: str) -> JobPosting | None:

    # 1. THE URL, AS STORED. Exact, indexed, and right whenever the user pasted
    #    the same string the crawl recorded.
    for candidate in ats_links.lookup_urls(url):
        _canonical, url_hash = _canonical_job_url(candidate)
        posting = db.scalar(select(JobPosting).where(JobPosting.url_hash == url_hash))
        if posting is not None:
            return posting

    # 2. THE POSTING'S IDENTITY, WHICH THE LINK STATES. A person pastes what
    #    their browser had — after a redirect, with a tracking parameter, from
    #    the apply step, on whichever of two vendor hostnames they landed on —
    #    and none of those hash to the string above. The board token and job id
    #    in the path are the same two fields the crawl stored, so comparing
    #    those instead is comparing postings rather than strings. This is the
    #    difference between "we have never seen this job" and "we have had this
    #    job for a month", on the same link.
    link = ats_links.ats_link(url)
    if link is None:
        return None
    return db.scalar(
        select(JobPosting)
        .where(
            JobPosting.ats_provider == link.provider,
            JobPosting.source_site == link.source_site,
            JobPosting.provider_job_id == link.provider_job_id,
        )
        # `ix_job_postings_provider_identity` covers all three, and a board that
        # moved a posting between sites can leave two rows; prefer the live one.
        .order_by(JobPosting.is_active.desc(), JobPosting.description_chars.desc())
        .limit(1)
    )

def _read_the_page(url: str) -> tuple[str, dict[str, str]]:

    # THE CRAWL IS NO LONGER THE ONLY THING THAT READS A POSTING'S OWN PAGE, and
    # that is the whole point of this function. Before it existed, every link
    # outside the corpus came back "we don't have that posting yet" and the user
    # was asked to copy the description across by hand — on a page they had open
    # in the next tab, which we could have read ourselves in under a second.
    #
    # Bounded, because this runs on a request thread the user is watching:
    # `fetch_job_posting` spends one budget across the provider API and the page,
    # and refuses private addresses before every request it makes.
    try:
        found = link_read.fetch_job_posting(url)
    except link_read.SiteClosedToServers as exc:
        raise JobLinkUnreadable(str(exc), site=exc.site) from exc
    except link_read.JobPageUnreadable as exc:
        raise JobLinkUnreadable(str(exc)) from exc
    except Exception as exc:  # a fetcher bug must not become a 502 on this path
        logger.exception("link.fetch_failed url=%s", url)
        raise JobLinkUnreadable("that page could not be read") from exc
    if not found.tailorable:
        raise JobLinkUnreadable("that page states no job description we can read")
    return found.description, {
        "title": found.title.strip()[:300],
        "company": found.company.strip()[:240],
        "location": found.location.strip()[:240],
    }

def _stamp_link_identity(db: Session, job: JobRecord, url: str) -> None:

    # THE LINK'S OWN IDENTITY, WRITTEN ONTO THE ROW WE JUST MINTED. The posting
    # `upsert_manual_jd_job` creates is keyed `url:<hash of what the user
    # pasted>`, and the crawl keys the same job `provider:greenhouse:acme:4242`.
    # Left alone, those are two rows for one posting: the next person to paste
    # the same job from the other hostname makes a second, and the crawl — which
    # matches on url_hash OR identity_key and would match neither — makes a
    # third. Stamping the identity here is what lets the crawl find this row
    # later and improve it in place.
    link = ats_links.ats_link(url)
    if link is None or (job.ats_provider or "").strip():
        return
    job.ats_provider = link.provider
    job.source_site = link.source_site
    job.provider_job_id = link.provider_job_id
    identity_key = f"provider:{link.provider}:{link.source_site}:{link.provider_job_id}"[:320]
    # `identity_key` IS UNIQUE, so this is the one field that can fail. Two
    # people pasting the same new link at the same moment both reach here with
    # the same key, and the loser must still get their tailoring run — the
    # identity is an optimisation for a crawl that has not happened yet, not
    # something worth failing a request over.
    taken = db.scalar(
        select(JobPosting.id).where(
            JobPosting.identity_key == identity_key, JobPosting.id != job.posting_id
        )
    )
    if taken is None:
        job.posting.identity_key = identity_key

def start_tailoring_for_link(
    db: Session,
    user: User,
    url: str,
    config: dict[str, Any],
    *,
    description: str = "",
    title: str = "",
    company: str = "",
    location: str = "",
    executor: str = "api",
) -> dict[str, Any]:
    """Resolve a link and save its job; optionally start tailoring it.

    `api` queues SwiftFit's model worker, `agent` starts an agent-executed
    run, and `save` ends after filing the job. Corpus lookup, safe page fetch
    and paste parsing are shared; `save` never starts a run or charges a trial.
    """

    if executor not in {"api", "agent", "save"}:
        raise ValueError(f"unknown tailoring executor {executor!r}")
    url = (url or "").strip()
    description = (description or "").strip()
    if not url and len(description) >= MIN_TAILORABLE_DESCRIPTION_CHARS:
        # TEXT WITH NO LINK. On a phone the posting's words are often all that
        # can be got across: Indeed refuses servers, its share button sends
        # only a link, and a text selection shared from the page carries no
        # URL. Filing that under a synthetic address — the same one the
        # original manual-JD path mints — beats sending a person back to copy
        # a link they cannot use for anything except naming the row.
        url = f"agent://manual-jd/{uuid.uuid4().hex}"
    if not url.startswith(("http://", "https://", "agent://manual-jd/")):
        raise HTTPException(status_code=400, detail="That does not look like a job link. Paste the full https:// address.")
    if urlparse(url).hostname == "to.indeed.com" and len(description) < MIN_TAILORABLE_DESCRIPTION_CHARS:
        # Resolve a URL-only share when possible; otherwise we cannot obtain a
        # description. When the caller already supplied the full posting text,
        # the short link is usable as-is. Do not contact Indeed: HEAD redirects
        # are unreliable, waste request time, and can provoke upstream limits.
        try:
            with httpx.Client(timeout=3.0, follow_redirects=False) as client:
                redirect = client.head(url)
            destination = redirect.headers.get("location", "") if redirect.is_redirect else ""
            resolved, _ = _canonical_job_url(destination)
            host = (urlparse(resolved).hostname or "").lower()
            if not (host == "indeed.com" or host.endswith(".indeed.com")) or not parse_qs(urlparse(resolved).query).get("jk"):
                raise ValueError("No Indeed posting key in the redirect")
            url = resolved
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(
                status_code=422,
                detail="This Indeed short link could not be resolved. Provide the posting text or its full viewjob URL.",
            ) from exc
    canonical_url, url_hash = _canonical_job_url(url)
    url = canonical_url

    posting = _posting_for_link(db, url)
    known = posting is not None and len((posting.description or "").strip()) >= MIN_TAILORABLE_DESCRIPTION_CHARS

    # WHAT THE USER TYPED OUTRANKS WHAT WE READ, on every field. Somebody who
    # filled the boxes in is looking at the page; the extractor is guessing from
    # its markup.
    facts = {
        "title": (title or "").strip(),
        "company": (company or "").strip(),
        # SUPPLIED BY A READER, NOT TYPED. The form has no location box; what
        # arrives here was read off the job page in the user's own browser, so
        # it ranks exactly where the other two do — above what we parse out of
        # a paste, below nothing, and only ever into an empty field.
        "location": (location or "").strip(),
    }
    source = "manual"
    if description:
        # A paste is often the WHOLE PAGE — Indeed refuses servers, so the only
        # way its posting gets here is select-all in a browser — and a resume
        # tailored against "Skip to main content … Similar jobs" is worse than
        # none. The parser trims a recognised layout to the posting and reads
        # the header; an unrecognised paste comes back exactly as it went in.
        pasted = pasted_posting.parse_pasted_posting(description, url)
        description = pasted.description
        for field in ("title", "company", "location"):
            if not facts[field]:
                facts[field] = getattr(pasted, field)
    if not known and len(description) < MIN_TAILORABLE_DESCRIPTION_CHARS:
        # A too-short paste is still a paste: the user tried, and reading the
        # page is the thing that might rescue it. Their text is only kept if the
        # page gives us nothing, and by then it is already known to be too thin.
        from app.db import release_connection

        release_connection(db)  # before the outbound page fetch
        try:
            description, read = _read_the_page(url)
        except JobLinkUnreadable:
            # Filing a named link does not need a JD. Tailoring does, so only
            # the save-only action may continue when the site blocks readers.
            if executor != "save" or not (facts["title"] and facts["company"]):
                raise
            description, read = "", {}
        else:
            source = "fetched"
        for field, value in read.items():
            if value and not facts.get(field):
                facts[field] = value

    if posting is not None:
        job = adopt_posting(db, user, posting.id, allow_inactive=True)
        if not known:
            # The row exists but carries no usable text. Filling it is an
            # improvement to the shared posting.
            job.description = description
            job.description_source = source
            for field, value in facts.items():
                if value and not (getattr(job, field, "") or "").strip():
                    setattr(job, field, value)
        db.commit()
        if executor == "save":
            result = {"saved": True}
        elif executor == "agent":
            result = start_agent_tailoring_for_job(db, user, job.id, config)
        else:
            result, _payload = start_tailoring_for_job(db, user, job.id, config)
    elif executor == "save":
        if not facts["title"] or not facts["company"]:
            raise HTTPException(status_code=422, detail={
                "message": "We could not identify the role and employer. Enter them to save this link.",
                "reason": "the role title or hiring company was missing",
                "can_paste": True, "needs_facts": True,
            })
        # The MCP save-link path deliberately never fetches. Reuse its storage
        # rules AFTER this shared resolver has read the page for link-only UI
        # saves. A local import avoids a module cycle (search imports tailoring).
        pass

        job = save_external_job_link(
            db, user, canonical_url, facts["title"], facts["company"],
            description=description, location=facts["location"],
        )
        _stamp_link_identity(db, job, url)
        db.commit()
        result = {"saved": True}
    else:
        payload = AgentRunCreate(
            company=facts.get("company", ""),
            role_title=facts.get("title", ""),
            job_url=canonical_url,
            job_description=description,
            llm_config=config,
        )
        if executor == "agent":
            manual_job = upsert_manual_jd_job(db, user, payload, description_source=source)
            db.commit()
            result = start_agent_tailoring_for_job(db, user, manual_job.id, config, manual=True)
        else:
            result, _payload = start_tailoring_for_manual_jd(
                db, user, payload, config, description_source=source
            )
        job = db.scalar(
            select(JobRecord)
            .join(JobPosting, JobRecord.posting_id == JobPosting.id)
            .where(JobRecord.user_id == user.id, JobPosting.url_hash == url_hash)
        )
        if job is not None and facts.get("location") and not (job.location or "").strip():
            job.location = facts["location"]
        if job is not None:
            _stamp_link_identity(db, job, url)
            db.commit()

    if executor == "save":
        return {
            **result, "job": serialize_job(job), "posting_id": job.posting_id,
            "known": known, "description_source": "corpus" if known else source,
        }

    # BOTH BRANCHES LAND ON THE SAME STAGE, and without this they did not.
    # `upsert_manual_jd_job`'s application is created at "tailored" by
    # `_application_for_tailoring`; an adopted corpus posting's is created at
    # "interested" by `adopt_corpus_match`. Same button, same act, two different
    # divisions of the register depending on whether we happened to have crawled
    # the URL — which the user cannot see and would read as a bug.
    #
    # Only ever forward. Pasting the link of a job already sitting at "interview"
    # must not drag it back, which is the regression the whole
    # tailoring-vs-status decoupling exists to prevent.
    app = db.scalar(select(Application).where(Application.user_id == user.id, Application.job_id == job.id)) if job else None
    if app is not None and app.status == "interested":
        select_job(db, user, job.id, status="tailored")
        db.commit()
        db.refresh(app)
        result["application"] = serialize_application(app, job, result.get("application", {}).get("run_status"))

    return {
        **result,
        "job": serialize_job(job) if job else None,
        "posting_id": job.posting_id if job else None,
        # Whether this link was one we already held. The client says "Added from
        # your saved jobs" against "Added from what you pasted", which is the
        # difference between the entry carrying our facets and carrying theirs.
        "known": known,
        # How the description got here: "corpus" when we already held it,
        # "fetched" when we read the page, "pasted" when the user supplied it.
        # The client turns this into the one line confirming what it did.
        "description_source": "corpus" if known else source,
    }

MAX_BATCH_TAILOR_JOBS = 25

def start_tailoring_for_jobs(
    db: Session, user: User, job_ids: list[str], config: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, str]], list[tuple[str, AgentRunCreate]]]:

    started: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    pending: list[tuple[str, AgentRunCreate]] = []
    for job_id in job_ids[:MAX_BATCH_TAILOR_JOBS]:
        try:
            result, payload = start_tailoring_for_job(db, user, job_id, config)
        except Exception as exc:
            db.rollback()
            failed.append({"job_id": job_id, "error": str(exc)})
            continue
        started.append(result)
        if result.get("started", True):
            pending.append((result["run_id"], payload))
    trace_debug(
        "career.tailor_batch.started user_id=%s requested=%s started=%s failed=%s",
        user.id,
        len(job_ids),
        len(started),
        len(failed),
    )
    return started, failed, pending

@dataclass(frozen=True)
class CareerToolRuntime:

    db: Session
    user: User
    llm_config: dict[str, Any]
    state: dict[str, Any]

_runtime: ContextVar[CareerToolRuntime | None] = ContextVar("career_tool_runtime", default=None)

def current_runtime() -> CareerToolRuntime:

    runtime = _runtime.get()
    if runtime is None:
        raise RuntimeError("Career tool invoked without a CareerToolRuntime.")
    return runtime


# ── The saved-jobs register ──────────────────────────────────────────────────
#
# These lived in the matching modules on the full stack. Lite has no corpus
# search, so a user's jobs are exactly the ones they saved (by link, by pasted
# description, or through an assistant), and these are the reads and writes the
# Applications page and the link flow need.

#: Characters of a description read for list rows; the full text is fetched
#: per job.
JOB_DESCRIPTION_LIST_SCAN_CHARS = 2000
MIN_TAILORABLE_DESCRIPTION_CHARS = 80
APPLIED_PIPELINE_STATUSES = {"applied", "responded", "interview", "offer"}


def _job_list_load():

    return (
        joinedload(JobRecord.posting)
        .load_only(
            JobPosting.id,
            JobPosting.source,
            JobPosting.title,
            JobPosting.company,
            JobPosting.location,
            JobPosting.url,
            JobPosting.url_hash,
            JobPosting.description_source,
            JobPosting.ats_provider,
            JobPosting.provider_job_id,
            JobPosting.source_site,
            JobPosting.salary_text,
            JobPosting.posted_at_text,
            JobPosting.posted_at,
            JobPosting.created_at,
            # LOADED HERE OR PAID FOR PER ROW. `serialize_job` reports whether
            # the posting is still listed, and a column left out of this
            # `load_only` is deferred rather than absent: one extra SELECT per
            # saved job.
            JobPosting.is_active,
            JobPosting.last_seen_at,
        )
        .with_expression(
            JobPosting.description_preview,
            func.substr(JobPosting.description, 1, JOB_DESCRIPTION_LIST_SCAN_CHARS),
        )
        .with_expression(JobPosting.description_length, func.length(JobPosting.description))
    )


@lru_cache(maxsize=1024)
def _jd_facts_cached(title: str, description: str, location: str) -> dict[str, Any]:

    return extract_jd_facts(title, description or "", location or "")


def _has_full_job_description(job: JobRecord) -> bool:

    posting = getattr(job, "posting", None)
    if posting is not None:
        length = posting.description_length
        if length is not None:
            if int(length) < MIN_TAILORABLE_DESCRIPTION_CHARS:
                return False
            preview = posting.description_preview
            if preview is not None and len(preview.strip()) >= MIN_TAILORABLE_DESCRIPTION_CHARS:
                return True
    return len((job.description or "").strip()) >= MIN_TAILORABLE_DESCRIPTION_CHARS


def _dedupe_jobs_by_content(jobs: list[JobRecord]) -> list[JobRecord]:

    best_by_key: dict[tuple[str, str, str], JobRecord] = {}
    order: list[tuple[str, str, str]] = []
    for job in jobs:
        key = (job.title.strip().lower(), job.company.strip().lower(), job.location.strip().lower())
        current = best_by_key.get(key)
        if current is None:
            best_by_key[key] = job
            order.append(key)
        elif current.status in REJECTED_JOB_STATUSES and job.status not in REJECTED_JOB_STATUSES:
            best_by_key[key] = job
    return [best_by_key[key] for key in order]


def get_visible_jobs(db: Session, user_id: int, limit: int = 30) -> list[JobRecord]:
    """The user's saved jobs, newest first."""

    jobs = db.scalars(
        select(JobRecord)
        .options(_job_list_load())
        .where(JobRecord.user_id == user_id)
        .order_by(desc(JobRecord.created_at))
        .limit(limit)
    ).all()
    return _dedupe_jobs_by_content(list(jobs))


def get_recent_applications(db: Session, user_id: int, limit: int = 100) -> list[dict[str, Any]]:

    application_list_columns = load_only(
        Application.id,
        Application.user_id,
        Application.job_id,
        Application.status,
        Application.tailored_run_id,
        Application.notes,
        Application.reason,
        Application.manual,
        Application.manual_latex_saved,
        Application.manual_latex_saved_at,
        Application.submitted_at,
        Application.submission_source,
        Application.created_at,
        Application.updated_at,
    )
    applications_query = (
        select(Application)
        .options(application_list_columns)
        .where(Application.user_id == user_id, Application.status != "skip")
        .order_by(desc(Application.created_at))
        .limit(limit)
    )
    apps = list(db.scalars(applications_query).all())
    seen_ids = {app.id for app in apps}
    advanced = db.scalars(
        select(Application).options(application_list_columns).where(
            Application.user_id == user_id,
            Application.status.in_(sorted(APPLIED_PIPELINE_STATUSES)),
        )
    ).all()
    apps.extend(app for app in advanced if app.id not in seen_ids)
    apps.sort(key=lambda app: app.created_at.timestamp() if app.created_at else 0.0, reverse=True)
    job_ids = [app.job_id for app in apps if app.job_id]
    jobs: dict[str, JobRecord] = {}
    if job_ids:
        jobs = {
            job.id: job
            for job in db.scalars(
                select(JobRecord).options(_job_list_load()).where(JobRecord.id.in_(job_ids))
            ).all()
        }
    run_ids = {app.tailored_run_id for app in apps if app.tailored_run_id}
    run_statuses: dict[str, str] = {}
    if run_ids:
        run_statuses = dict(db.execute(select(AgentRun.id, AgentRun.status).where(AgentRun.id.in_(run_ids))).all())
    from app.services.applications.interview_prep import interview_prep_application_ids

    prep_ids = interview_prep_application_ids(db, user_id, [app.id for app in apps])
    return [
        serialize_application(
            app,
            jobs.get(app.job_id or ""),
            run_statuses.get(app.tailored_run_id or ""),
            has_interview_prep=app.id in prep_ids,
        )
        for app in apps
    ]


def adopt_posting(
    db: Session, user: User, posting_id: str, *, allow_inactive: bool = False
) -> JobRecord:
    """The user's job for a posting, creating it and its application if new."""

    posting = db.get(JobPosting, posting_id)
    if posting is None:
        raise HTTPException(status_code=404, detail="That job is no longer available.")
    if not posting.is_active and not allow_inactive:
        raise HTTPException(status_code=410, detail="That job posting has closed.")

    existing = db.scalar(
        select(JobRecord).where(JobRecord.user_id == user.id, JobRecord.posting_id == posting_id)
    )
    if existing:
        return existing

    # `source` IS NOT SET HERE ON PURPOSE. It is a `_posting_property`:
    # assigning it on the JobRecord writes THROUGH to the shared `JobPosting`
    # and would overwrite the posting's real provenance. A posting with none
    # gets one below.
    job = JobRecord(
        id=uuid.uuid4().hex,
        user_id=user.id,
        posting_id=posting.id,
        posting=posting,
        status="found",
    )
    if not (posting.source or "").strip():
        job.source = "corpus"
    db.add(job)
    db.flush()

    app = db.scalar(
        select(Application).where(Application.user_id == user.id, Application.job_id == job.id)
    )
    if not app:
        app = Application(id=uuid.uuid4().hex, user_id=user.id, job_id=job.id, status="interested")
        db.add(app)
        # FLUSHED, because sessions here run with autoflush off: an unflushed
        # row is invisible to the next `select(Application)` in this session,
        # which would insert a second one and die on `uq_applications_user_job`.
        db.flush()
    return job


def save_external_job_link(
    db: Session, user: User, url: str, title: str, company: str, *,
    description: str = "", location: str = "", salary_text: str = "",
    work_arrangement: str = "", employment_type: str = "",
) -> JobRecord:
    """Save supplied posting facts without fetching or starting a resume run.

    A posting someone else already saved is shared: adopting it must not
    rewrite its facts with unverified details supplied by one account.
    """
    url = (url or "").strip()
    try:
        parsed = urlparse(url)
        valid = (parsed.scheme == "https" and bool(parsed.hostname)
                 and not parsed.username and not parsed.password and not is_generic_job_url(url))
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(status_code=400, detail="Provide a specific HTTPS job link, not a careers homepage.")
    title, company = (title or "").strip(), (company or "").strip()
    if not title or not company:
        raise HTTPException(status_code=400, detail="Provide the job title and hiring company.")
    description, location, salary_text = (
        (description or "").strip(), (location or "").strip(), (salary_text or "").strip()
    )
    if len(description) > 200_000 or len(location) > 240 or len(salary_text) > 2_000:
        raise HTTPException(status_code=400, detail="Posting details are too long.")
    canonical, url_hash = _canonical_job_url(url)
    posting = _posting_for_link(db, canonical)
    if posting is None:
        posting = JobPosting(
            id=uuid.uuid4().hex, identity_key=f"url:{url_hash}", source="manual",
            url=canonical, url_hash=url_hash, title=title[:300], company=company[:240],
        )
        db.add(posting)
        db.flush()
    if posting.source == "manual":
        # Repeated saves enrich the same manually created job. Empty fields do
        # not erase previously supplied facts; other postings are untouched.
        if description:
            posting.description = description
            posting.description_source = "manual"
        if location:
            posting.location = location
        if salary_text:
            posting.salary_text = salary_text
        if work_arrangement:
            posting.work_arrangement = work_arrangement
            posting.is_remote = work_arrangement == "remote"
        if employment_type:
            posting.employment_type = employment_type
    return adopt_posting(db, user, posting.id, allow_inactive=True)
