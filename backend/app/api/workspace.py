from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

import logging
import threading

from app.services.career_tools import (
    VISIBLE_JOBS_LIMIT,
    JobLinkUnreadable,
    merged_llm_config,
    select_job,
    serialize_job,
    serialize_profile,
    start_tailoring_for_job,
    start_tailoring_for_jobs,
    start_tailoring_for_link,
)
from app.services.applications.tailoring import (
    get_recent_applications,
    get_visible_jobs,
    save_external_job_link,
)
from app.services.resumes.normalized_storage import (
    current_resume_document,
    load_base_resume,
    restore_resume_snapshot,
    save_base_resume,
    snapshot_resume,
)
from app.services.jobs import shared_posting
from app.services.resumes.resume_extract import MAX_RESUME_FILE_BYTES, extract_resume_text
from app.services.resumes.resume_risks import save_resume_risk_note
from app.auth import get_current_user, require_verified_user
from app.db import get_db
from app.services.runs import work_queue
from app.services.applications.status import application_stats
from app.services.runs.schedule_timing import wake_scheduler
from app.services.metering.usage import usage_summary
from app.models.tables import AgentRun, CareerProfile, JobRecord, User, UserSettings
from app.schemas import (BaseResumeApplyPayload, BaseResumeChangesPayload, BaseResumePayload, ResumeEvidenceAnswersPayload, JobBatchTailorPayload, JobDescriptionPayload, JobLinkPayload, SaveJobLinkPayload, SharedPostingPayload, JobSelectPayload, OnboardingResumePayload, SetupChangesPayload, SetupApplyPayload, ResumeRiskNotePayload, ResumeShapePayload)
from app.services.onboarding import (
    onboarding,
    onboarding_review,
)
from app.services.resumes import resume_shape

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/workspace", tags=["workspace"])


def workspace_state(db: Session, user: User) -> dict:

    profile = db.get(CareerProfile, user.id)
    applications = get_recent_applications(db, user.id)
    return {
        "profile": serialize_profile(profile),
        "jobs": [serialize_job(job) for job in get_visible_jobs(db, user.id, limit=VISIBLE_JOBS_LIMIT)],
        "applications": applications,
        "application_stats": application_stats(applications),
    }


def applications_state(db: Session, user: User | int) -> dict:

    applications = get_recent_applications(
        db, user if isinstance(user, int) else user.id
    )
    return {
        "applications": applications,
        "application_stats": application_stats(applications),
    }


@router.get("/profile")
def get_profile(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:

    return {"profile": serialize_profile(db.get(CareerProfile, user.id))}


@router.get("/applications")
def get_applications(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:

    return applications_state(db, user)


@router.post("/resume-file")
async def extract_resume_file(
    file: UploadFile = File(...), user: User = Depends(get_current_user)
) -> dict:

    content = await file.read(MAX_RESUME_FILE_BYTES + 1)
    try:
        text = extract_resume_text(file.filename or "", content)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Couldn't read that file: {exc}.") from exc
    return {"text": text, "filename": file.filename or "resume"}


@router.get("/usage")
def get_usage(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:

    return usage_summary(db, user.id)


@router.get("/onboarding")
def get_onboarding_status(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:

    return onboarding.onboarding_status(db, user)


def _setup_review_state(db: Session, user: User) -> dict:
    profile = db.get(CareerProfile, user.id)
    base = load_base_resume(db, user.id)
    resume = base.get("resume") or {}
    resume_version = onboarding_review.digest(resume)
    shape = resume_shape.load(db, user.id)
    return {
        "has_resume": bool(profile and profile.resume_parsed_at),
        "resume_parsed_at": profile.resume_parsed_at.isoformat() if profile and profile.resume_parsed_at else None,
        "resume_digest": resume_version,
        "resume_version": resume_version[:12] if resume else None,
        "resume_experience_count": len(resume.get("experience") or []),
        "resume_education_count": len(resume.get("education") or []),
        "resume_length": ("auto" if shape["mode"] == "auto" else
                          "two_pages" if shape["max_pages"] == 2 else "one_page") if resume_shape.is_chosen(shape) else None,
    }


def _setup_review_changes(payload: SetupChangesPayload) -> dict:
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    if not changes:
        raise HTTPException(status_code=422, detail="Choose at least one setup preference to update.")
    if "resume_text" in changes:
        from app.services.resumes.resume_import import MIN_IMPORT_CHARS
        if len(changes["resume_text"].strip()) < MIN_IMPORT_CHARS:
            raise HTTPException(status_code=422, detail="Supply the person's full resume, not a summary.")
    return changes


@router.get("/onboarding/review")
def review_setup(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:
    """Show existing choices before a person decides what to redo."""
    return {"setup": onboarding.onboarding_status(db, user),
            "current": _setup_review_state(db, user)}


@router.post("/onboarding/review/preview")
def preview_setup_changes(
    payload: SetupChangesPayload,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> dict:
    changes = _setup_review_changes(payload)
    current = _setup_review_state(db, user)
    proposed = {key: value for key, value in changes.items() if key != "resume_text"}
    if "resume_text" in changes:
        proposed["resume"] = {"replacement_characters": len(changes["resume_text"].strip())}
    return {
        "current": {key: value for key, value in current.items() if key != "resume_digest"},
        "proposed": proposed,
        "unchanged": [key for key in ("resume", "resume_length")
                      if ("resume_text" if key == "resume" else key) not in changes],
        "warnings": [],
        "preview_token": onboarding_review.sign_preview(user.id, changes, current),
        "expires_in_seconds": onboarding_review.PREVIEW_SECONDS,
        "message": "Show this comparison to the person. Apply only after they confirm the replacements.",
    }


@router.post("/onboarding/review/apply")
def apply_setup_changes(
    payload: SetupApplyPayload,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> dict:
    if not payload.confirmed:
        raise HTTPException(status_code=400, detail="The person must confirm the preview before any setup changes are saved.")
    changes = _setup_review_changes(payload.changes)
    if "resume_text" in changes and not user.email_verified:
        raise HTTPException(status_code=403, detail="Confirm your email address before replacing your resume.")
    before = _setup_review_state(db, user)
    onboarding_review.verify_preview(payload.preview_token, user.id, changes, before)
    if "resume_text" in changes:
        from app.services.resumes.resume_import import parse_resume_document
        parsed = parse_resume_document(changes["resume_text"].strip(), merged_llm_config(db, user.id, {}))
        if not parsed.get("experience") and not parsed.get("education"):
            raise HTTPException(status_code=422, detail="Couldn't find any roles or education in that resume.")
    else:
        parsed = None
    profile = db.get(CareerProfile, user.id)
    if profile is None:
        profile = CareerProfile(user_id=user.id)
        db.add(profile)
    try:
        if parsed is not None:
            snapshot_resume(db, user.id, "uploaded a new resume")
            save_base_resume(db, user.id, parsed, None, create=True)
            profile.resume_parsed_at = datetime.now(timezone.utc)
        if "resume_length" in changes:
            shape = resume_shape.load(db, user.id)
            length = changes["resume_length"]
            shape["mode"] = "auto" if length == "auto" else "custom"
            shape["max_pages"] = 2 if length == "two_pages" else 1
            row = db.get(UserSettings, user.id)
            if row is None:
                row = UserSettings(user_id=user.id, llm_config={}, tailoring_prompt="")
                db.add(row)
            row.resume_shape = resume_shape.normalize(shape)
        db.commit()
    except Exception:
        db.rollback()
        raise
    status = onboarding.onboarding_status(db, user)
    current = _setup_review_state(db, user)
    return {
        "saved": list(changes), "setup": status,
        "current": {key: value for key, value in current.items() if key != "resume_digest"},
        "message": "Existing saved jobs, applications and tailored documents were not cleared.",
    }


@router.get("/resume")
def get_base_resume(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:

    return load_base_resume(db, user.id)


@router.put("/resume")
def put_base_resume(
    payload: BaseResumePayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    try:
        result = save_base_resume(db, user.id, payload.resume, payload.layout)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    logger.info(
        "base_resume.saved user_id=%s sections=%s hidden=%s",
        user.id,
        len(result["layout"]["section_order"]) or "-",
        ",".join(result["layout"]["hidden_sections"]) or "-",
    )
    return result


@router.post("/resume/import")
def import_base_resume(
    user: User = Depends(require_verified_user),
    db: Session = Depends(get_db),
) -> dict:

    from app.services.llm import require_ai_ready
    from app.services.resumes.resume_import import import_document

    require_ai_ready(merged_llm_config(db, user.id), "resume_parsing")
    try:
        return import_document(db, user, merged_llm_config(db, user.id))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/resume/evidence/questions")
def resume_evidence_questions(
    user: User = Depends(require_verified_user),
    db: Session = Depends(get_db),
) -> dict:
    """The evidence interview's questions: the weakest bullets on the base
    resume, each with one question asking for the fact that would make it
    proof. User-initiated, like `/resume/import`, so it is not on the
    one-call onboarding path — see `services.resume_evidence`."""

    from app.services.resumes.resume_evidence import build_questions

    state = load_base_resume(db, user.id)
    if not state["resume"]:
        raise HTTPException(status_code=409, detail="There is no resume to strengthen yet.")
    if state["needs_import"]:
        # THE DOCUMENT HAS TO EXIST BEFORE IT IS EDITED. Straight after the
        # onboarding parse, `structured` is NULL and the editor's view is the
        # matching rows widened — no summary, no contact line — while the real
        # ones sit unread in `source_text`. Saving an answer against THAT view
        # would re-render `source_text` from it and silently delete the summary
        # the person uploaded. `import_document` is the recovery the editor
        # offers behind a click; here the click is "strengthen my resume", and
        # it runs first so the refs the questions carry address the document
        # the answers will be written into.
        from app.services.resumes.resume_import import import_document

        try:
            state = import_document(db, user, merged_llm_config(db, user.id))
        except Exception:
            logger.exception("resume_evidence.import_failed user_id=%s", user.id)
            raise HTTPException(
                status_code=503,
                detail="Couldn't read your resume as a document just now. Try again in a moment.",
            )
    layout = state["layout"]
    config = merged_llm_config(db, user.id)
    from app.db import release_connection

    release_connection(db)  # before the model call that builds the questions
    return build_questions(
        state["resume"],
        section_order=layout.get("section_order") or None,
        hidden_sections=layout.get("hidden_sections") or None,
        config=config,
    )


@router.post("/resume/evidence/answers")
def resume_evidence_answers(
    payload: ResumeEvidenceAnswersPayload,
    user: User = Depends(require_verified_user),
    db: Session = Depends(get_db),
) -> dict:

    from app.services.resumes.resume_evidence import apply_answers

    try:
        result = apply_answers(
            db, user.id,
            [answer.model_dump() for answer in payload.answers],
            config=merged_llm_config(db, user.id),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return result


@router.post("/resume/claim")
def claim_tool_resume(
    payload: BaseResumePayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    if load_base_resume(db, user.id)["resume"] is not None:
        raise HTTPException(
            status_code=409,
            detail="You already have a resume saved. Open it in Settings to edit it.",
        )
    result = save_base_resume(db, user.id, payload.resume, payload.layout, create=True)

    # THE ONBOARDING STEP IS NOW DONE, and saying so is not bookkeeping — it is
    # what stops the wizard asking for a resume the person has already given us
    # twice. `has_resume` reads `resume_parsed_at` and nothing else.
    #
    # AND NO SECOND PARSE RUNS. The obvious-looking next move — feed the
    # rendered text through `/onboarding/resume` so the account also gets
    # suggested titles — would DESTROY this document: `store_parsed_resume`
    # sets `structured = None` on the way through, deliberately, because a
    # freshly uploaded resume must not leave the previous one's editor state
    # behind. Here the structured document IS the thing being claimed, so the
    # cost of that convenience would be the user's own edits. The titles step
    # simply starts empty instead, which it already handles.
    #
    # The rows matching scores on are NOT lost by skipping it: `_persist_document`
    # projects them out of the document itself, with no provider call.
    profile = db.get(CareerProfile, user.id)
    if not profile:
        profile = CareerProfile(user_id=user.id)
        db.add(profile)
    profile.resume_parsed_at = datetime.now(timezone.utc)

    db.commit()
    logger.info("base_resume.claimed_from_tool user_id=%s", user.id)
    # The recomputed status rides back, as every onboarding mutation's does, so
    # the progress rail marks the step done in the same paint as the answer.
    # Computed once and handed to the trial check, which needs the same answer.
    status = onboarding.onboarding_status(db, user)
    return {**result, "onboarding": status}


@router.post("/resume/upload")
def upload_base_resume(
    payload: OnboardingResumePayload,
    user: User = Depends(require_verified_user),
    db: Session = Depends(get_db),
) -> dict:

    from app.services.resumes.resume_import import MIN_IMPORT_CHARS, parse_resume_document

    text = (payload.resume_text or "").strip()
    if len(text) < MIN_IMPORT_CHARS:
        raise HTTPException(
            status_code=422,
            detail="That doesn't look like a full resume yet. Upload the file, or paste the whole thing.",
        )
    resume = parse_resume_document(text, merged_llm_config(db, user.id, {}))
    # A parse with no roles AND no education has failed whatever it returned,
    # and here there is nothing better to fall back to — the account's existing
    # resume is the thing being replaced, so installing an empty document over
    # it is the one outcome worse than refusing.
    if not resume.get("experience") and not resume.get("education"):
        raise HTTPException(
            status_code=422,
            detail="Couldn't find any roles or education in that. Try pasting the text instead.",
        )
    # SNAPSHOT UNCONDITIONALLY, which `save_base_resume` alone will not do. Its
    # own snapshot fires on `_removes_content` — fewer roles, fewer skills — and
    # that is the right rule for an EDIT, where typing must not spend the one
    # slot. A replace is not an edit: it destroys the previous document whether
    # the new resume is longer or shorter, so the case this exists for is
    # someone uploading the wrong file, and the wrong file is quite often the
    # bigger one.
    snapshot_resume(db, user.id, "uploaded a new resume")
    result = save_base_resume(db, user.id, resume, None, create=True)

    # `has_resume` reads `resume_parsed_at` and nothing else, so without this
    # the wizard keeps asking for a resume the person has just supplied.
    profile = db.get(CareerProfile, user.id)
    if not profile:
        profile = CareerProfile(user_id=user.id)
        db.add(profile)
    profile.resume_parsed_at = datetime.now(timezone.utc)
    db.commit()
    logger.info("base_resume.uploaded user_id=%s chars=%s", user.id, len(text))
    status = onboarding.onboarding_status(db, user)
    return {**result, "onboarding": status}


@router.post("/resume/structured")
def save_structured_base_resume(
    payload: BaseResumePayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """A base resume the caller has already read into SwiftFit's document shape.

    THE NO-KEY DOOR. `/resume/upload` and `/onboarding/resume` ask a model to
    read pasted text, which needs an AI provider. An agent connected over MCP or
    the HTTP tool API is itself a model, so it reads the resume and sends the
    structure here; SwiftFit only validates and stores it. Replaces any
    existing resume, behind the same one-step undo as an upload.
    """

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    resume = normalize_resume_for_latex(payload.resume or {})
    if not str(resume.get("name") or "").strip():
        raise HTTPException(status_code=422, detail="The resume needs the person's name.")
    if not resume.get("experience") and not resume.get("education"):
        raise HTTPException(
            status_code=422,
            detail="The resume needs at least one role under experience or one entry under education.",
        )
    if current_resume_document(db, user.id) is not None:
        snapshot_resume(db, user.id, "uploaded a new resume")
    result = save_base_resume(db, user.id, resume, payload.layout or None, create=True)
    profile = db.get(CareerProfile, user.id)
    if not profile:
        profile = CareerProfile(user_id=user.id)
        db.add(profile)
    profile.resume_parsed_at = datetime.now(timezone.utc)
    db.commit()
    logger.info(
        "base_resume.structured_saved user_id=%s roles=%s",
        user.id, len(resume.get("experience") or []),
    )
    return {**result, "onboarding": onboarding.onboarding_status(db, user)}


@router.post("/resume/undo")
def undo_base_resume(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:

    restored = restore_resume_snapshot(db, user.id)
    if not restored:
        raise HTTPException(status_code=409, detail="There is nothing to undo.")
    db.commit()
    return load_base_resume(db, user.id)


#: The MAC purpose for base-resume previews; see `onboarding_review.sign_preview`.
_BASE_RESUME_PURPOSE = "base-resume-changes"


def _editable_base_resume(db: Session, user: User, *, import_if_needed: bool) -> dict:
    """The base resume as the editor holds it, imported to a document first if needed.

    Straight after an upload, `structured` is NULL and the editor's view is the
    parsed rows widened — no summary, no contact. Reviewing or editing THAT
    view would save it over `source_text` and silently delete the summary, the
    reason `/resume/evidence/questions` imports first. Same rule here.
    """

    state = load_base_resume(db, user.id)
    if not state["resume"]:
        raise HTTPException(status_code=409, detail="There is no base resume yet. Save the person's resume first.")
    if state["needs_import"]:
        if not import_if_needed:
            raise HTTPException(status_code=409, detail="Review the base resume first; it has not been read into the editor yet.")
        from app.services.resumes.resume_import import import_document

        try:
            state = import_document(db, user, merged_llm_config(db, user.id))
        except Exception:
            logger.exception("base_resume_readiness.import_failed user_id=%s", user.id)
            raise HTTPException(status_code=503, detail="Couldn't read the resume as a document just now. Try again in a moment.")
    return state


@router.post("/resume/readiness")
def base_resume_readiness_review(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:
    """The base resume, checked against the readiness rules. No content changes."""

    from app.services.resumes import base_resume_readiness

    state = _editable_base_resume(db, user, import_if_needed=True)
    report = base_resume_readiness.review(
        state["resume"], account_email=user.email or "",
        hidden_sections=state["layout"].get("hidden_sections"),
    )
    return {
        **report,
        "resume": state["resume"],
        "hidden_sections": state["layout"].get("hidden_sections") or [],
        "account_email": user.email or "",
        "rules": base_resume_readiness.RULES,
        "can_undo": state.get("can_undo", False),
    }


@router.post("/resume/changes/preview")
def preview_base_resume_changes(
    payload: BaseResumeChangesPayload,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> dict:
    """Validate proposed edits and show them beside the original. Saves nothing."""

    from app.services.resumes import base_resume_readiness

    state = _editable_base_resume(db, user, import_if_needed=False)
    raw = [change.model_dump() for change in payload.changes]
    shown = base_resume_readiness.normalize_changes(state["resume"], raw)
    # What the resume would look like if the person approved everything, so
    # they can see which findings these changes close.
    everything, _, _ = base_resume_readiness.apply_decisions(
        state["resume"], shown, [{"id": c["id"], "decision": "approve"} for c in shown]
    )
    after = base_resume_readiness.review(
        everything, account_email=user.email or "", hidden_sections=state["layout"].get("hidden_sections"),
    )
    return {
        "changes": shown,
        "if_all_approved": {"ready_to_tailor": after["ready_to_tailor"], "counts": after["counts"]},
        "preview_token": onboarding_review.sign_preview(user.id, raw, state["resume"], purpose=_BASE_RESUME_PURPOSE),
        "expires_in_seconds": onboarding_review.PREVIEW_SECONDS,
        "message": (
            "Show every change to the person: whether it is new, reworded, removed or moved, the original "
            "beside the proposed text, and its source. Ask them to approve, edit or reject each one. "
            "Nothing is saved until apply_base_resume_changes."
        ),
    }


@router.post("/resume/changes/apply")
def apply_base_resume_changes(
    payload: BaseResumeApplyPayload,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> dict:
    """Save only the changes the person approved or edited."""

    from app.services.resumes import base_resume_readiness

    if not payload.confirmed:
        raise HTTPException(status_code=400, detail="The person must decide on each change before anything is saved.")
    state = _editable_base_resume(db, user, import_if_needed=False)
    raw = [change.model_dump() for change in payload.changes]
    onboarding_review.verify_preview(
        payload.preview_token, user.id, raw, state["resume"], purpose=_BASE_RESUME_PURPOSE,
        stale_detail="The resume or the proposed changes differ from the preview. Preview them again.",
    )
    shown = base_resume_readiness.normalize_changes(state["resume"], raw)
    updated, applied, rejected = base_resume_readiness.apply_decisions(
        state["resume"], shown, [decision.model_dump() for decision in payload.decisions]
    )
    if applied:
        # ALWAYS SNAPSHOT, so the app's one-step Undo reverses exactly this batch.
        # `save_base_resume` snapshots only when content shrinks, and most of
        # these edits add to it.
        snapshot_resume(db, user.id, "assistant edits approved")
        save_base_resume(db, user.id, updated, state["layout"])
        db.commit()
        logger.info("base_resume.assistant_changes user_id=%s applied=%s rejected=%s",
                    user.id, len(applied), len(rejected))
    saved = load_base_resume(db, user.id)
    report = base_resume_readiness.review(
        saved["resume"], account_email=user.email or "", hidden_sections=saved["layout"].get("hidden_sections"),
    )
    return {
        "saved": bool(applied),
        "applied": applied,
        "rejected": rejected,
        "ready_to_tailor": report["ready_to_tailor"],
        "counts": report["counts"],
        "can_undo": saved.get("can_undo", False),
    }


@router.get("/resume-shape")
def get_resume_shape(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:

    from app.services.resumes import resume_shape

    stored = resume_shape.load(db, user.id)
    return {
        "shape": stored,
        "chosen": resume_shape.is_chosen(stored),
        "options": resume_shape.vocabulary(),
    }


@router.put("/resume-shape")
def put_resume_shape(
    payload: ResumeShapePayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    from app.services.resumes import resume_shape

    row = db.get(UserSettings, user.id)
    if not row:
        row = UserSettings(user_id=user.id, llm_config={}, tailoring_prompt="")
        db.add(row)
    requested = payload.model_dump()
    previous = resume_shape.load(db, user.id)
    if ("tailoring_mode" in payload.model_fields_set
            and requested["tailoring_mode"] != previous["tailoring_mode"]):
        raise HTTPException(status_code=403, detail="Only an admin may change the tailoring mode.")
    for key in ("headline_mode", "custom_headline", "entry_headlines"):
        if key not in payload.model_fields_set:
            requested[key] = previous[key]
    # A regular user's partial save must never reset an admin-enabled account.
    requested["tailoring_mode"] = previous["tailoring_mode"]
    cleaned = resume_shape.normalize(requested)
    if cleaned["mode"] not in resume_shape.MODES:
        raise HTTPException(status_code=422, detail="mode must be 'auto' or 'custom'")
    if cleaned["headline_mode"] == "custom" and not cleaned["custom_headline"]:
        raise HTTPException(status_code=422, detail="Enter a custom headline or choose another headline option.")
    row.resume_shape = cleaned
    db.commit()
    logger.info(
        "resume_shape.saved user_id=%s mode=%s pages=%s hidden=%s",
        user.id, cleaned["mode"], cleaned["max_pages"],
        ",".join(resume_shape.hidden_section_keys(cleaned)) or "-",
    )
    return {
        "shape": cleaned,
        "chosen": True,
        "options": resume_shape.vocabulary(),
    }


class LatexTemplatePayload(BaseModel):
    template: str = Field(default="", max_length=70_000)


@router.get("/latex-template")
def get_latex_template(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    from app.models.tables import AdminSetting
    from app.services.resumes.tailoring.rendering import latex_template

    row = db.get(AdminSetting, latex_template.setting_key(user.id))
    template = str((row.value or {}).get("template") or "") if row else ""
    return {
        "template": template,
        "has_template": bool(template),
        "placeholder": latex_template.PLACEHOLDER,
        "example": latex_template.EXAMPLE_TEMPLATE,
        "max_bytes": latex_template.MAX_TEMPLATE_BYTES,
    }


@router.put("/latex-template")
def put_latex_template(
    payload: LatexTemplatePayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    from app.models.tables import AdminSetting
    from app.services.resumes.tailoring.rendering import latex_template

    problems = latex_template.validate(payload.template)
    if problems:
        raise HTTPException(status_code=422, detail=" ".join(problems))
    key = latex_template.setting_key(user.id)
    row = db.get(AdminSetting, key)
    if row is None:
        row = AdminSetting(key=key, value={}, updated_by=user.email)
        db.add(row)
    row.value = {"template": payload.template}
    row.updated_by = user.email
    db.commit()
    return get_latex_template(user=user, db=db)


@router.delete("/latex-template")
def delete_latex_template(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    from app.models.tables import AdminSetting
    from app.services.resumes.tailoring.rendering import latex_template

    row = db.get(AdminSetting, latex_template.setting_key(user.id))
    if row is not None:
        db.delete(row)
        db.commit()
    return get_latex_template(user=user, db=db)


@router.post("/resume-shape/preview")
def preview_resume_shape(
    payload: ResumeShapePayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    from app.services.resumes import resume_shape
    from app.services.resumes.resume_shape_preview import preview

    shape = resume_shape.normalize(payload.model_dump())
    shape["tailoring_mode"] = resume_shape.load(db, user.id)["tailoring_mode"]
    return preview(db, user.id, shape)


@router.post("/onboarding/resume")
def onboarding_parse_resume(
    payload: OnboardingResumePayload,
    user: User = Depends(require_verified_user),
    db: Session = Depends(get_db),
) -> dict:

    from app.services.career_tools import parse_resume
    from app.services.llm import require_ai_ready

    config = merged_llm_config(db, user.id, {})
    require_ai_ready(config, "resume_parsing")
    result = parse_resume(db, user, payload.resume_text, config)
    status = onboarding.onboarding_status(db, user)
    return {
        **result,
        "onboarding": status,
    }


@router.post("/profile/resume-risk")
def update_resume_risk(
    payload: ResumeRiskNotePayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    profile = db.get(CareerProfile, user.id)
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")
    matched = save_resume_risk_note(profile, payload.risk_key, payload.explanation, payload.dismiss)
    if not matched:
        raise HTTPException(status_code=404, detail="That resume risk no longer exists. Refresh your profile.")
    db.commit()
    return {
        "saved_risk": {
            "key": matched["key"],
            "note": matched.get("note", ""),
            "dismissed": bool(matched.get("dismissed")),
        },
        **workspace_state(db, user),
    }


@router.get("/jobs/{job_id}/description")
def get_job_description(job_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:

    job = db.get(JobRecord, job_id)
    if not job or job.user_id != user.id:
        raise HTTPException(status_code=404, detail="Job not found")
    return {
        "id": job.id,
        "title": job.title,
        "company": job.company,
        "url": job.url,
        "description": job.description or "",
    }


@router.post("/jobs/{job_id}/description")
def save_job_description(
    job_id: str,
    payload: JobDescriptionPayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    job = db.get(JobRecord, job_id)
    if not job or job.user_id != user.id:
        raise HTTPException(status_code=404, detail="Job not found")
    description = (payload.description or "").strip()
    if len(description) < 80:
        raise HTTPException(status_code=400, detail="Paste a fuller job description (at least 80 characters).")
    # The same trim the link form gets: a page copied whole out of a browser
    # is cut down to the posting, and the header fills a name the row lacks.
    from app.services.jobs.pasted_posting import parse_pasted_posting

    pasted = parse_pasted_posting(description, job.url or "")
    description = pasted.description
    for field in ("title", "company", "location"):
        value = getattr(pasted, field)
        if value and not (getattr(job, field, "") or "").strip():
            setattr(job, field, value)
    job.description = description
    job.description_source = "manual"
    db.commit()
    return {"job": serialize_job(job), **workspace_state(db, user)}


@router.get("/applications/export")
def export_applications_endpoint(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:

    from app.services.applications.export import export_applications

    return export_applications(db, user)


@router.get("/export.zip")
def export_data_zip(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> StreamingResponse:
    """The whole job search as one ZIP: an index, the job descriptions, the
    tailored resumes (PDF, DOCX, TXT) and the base resume each started from.

    `get_current_user`, NOT `get_current_user`: an expired trial is read-only,
    and a person's own data stays downloadable.
    """

    # COUNTED WHEN IT COMPLETES, not when it is tried: see the policy.
    from sqlalchemy.orm import Session as _Session

    from app.services.applications.data_export import StreamPipe, build_export_zip

    user_id, bind = user.id, db.get_bind()
    pipe = StreamPipe()

    def produce() -> None:
        # ITS OWN SESSION: the request's is closed once the handler returns, and
        # the build outlives it. Same bind, so tests and production both work.
        try:
            with _Session(bind=bind) as work:
                owner = work.get(User, user_id)
                build_export_zip(work, owner, out=pipe)
            pipe.finish()
        except BaseException as error:  # noqa: BLE001 - handed to the reader
            logger.exception("data_export.failed user_id=%s", user_id)
            pipe.fail(error)

    threading.Thread(target=produce, name="data-export", daemon=True).start()

    # A failure BEFORE the first bytes is still an honest 503; after them the
    # headers are gone and the stream is simply cut. Waits only as long as it
    # takes the first job's files, never the whole build.
    pipe.first.wait(timeout=30)
    if pipe.error is not None:
        raise HTTPException(status_code=503, detail="The export could not be built. Try again in a moment.")

    def chunks():
        try:
            yield from pipe.chunks()
        finally:
            pipe.cancel()  # a closed connection stops the build

    stamp = datetime.now(timezone.utc).date().isoformat()
    return StreamingResponse(
        chunks(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="swiftfit-export-{stamp}.zip"',
            # One person's data. See `get_run_pdf`.
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/applications/{application_id}/interview-prep")
def start_interview_prep_endpoint(
    application_id: str, user: User = Depends(require_verified_user), db: Session = Depends(get_db)
) -> dict:

    from app.services.applications.interview_prep import start_interview_prep

    return start_interview_prep(db, user, application_id, merged_llm_config(db, user.id, {}))


@router.post("/applications/{application_id}/interview-prep/progress")
def save_interview_prep_progress_endpoint(
    application_id: str, payload: dict, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:

    from app.services.applications.interview_prep import save_prep_progress

    return {"study_progress": save_prep_progress(db, user, application_id, payload or {})}


@router.get("/applications/{application_id}/interview-prep")
def get_interview_prep_endpoint(
    application_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:

    from app.services.applications.interview_prep import get_interview_prep

    prep = get_interview_prep(db, user, application_id)
    return {
        "pack": prep.pack if prep else None,
        "updated_at": prep.updated_at.isoformat() if prep and prep.updated_at else "",
    }


@router.post("/jobs/{job_id}/select")
def select_job_endpoint(
    job_id: str,
    payload: JobSelectPayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    # Read before the call, because `select_job` commits and a commit expires
    # every instance — `user.id` afterwards is a `SELECT users`, twice.
    user_id = user.id
    result = select_job(
        db,
        user,
        job_id,
        payload.status,
        payload.notes,
        manual_status_change=payload.manual_status_change,
        reason=payload.reason,
        submitted_on=payload.submitted_on,
    )
    # The furthest thing down the funnel that exists at all: an application that
    # moved. The status goes in `props` rather than the name so the vocabulary
    # stays closed while the set of stages remains free to change.
    db.commit()
    # The register, not the workspace: the applications page types this response
    # as `{applications?}` and invalidates the profile and the job list anyway.
    return {**result, **applications_state(db, user_id)}


@router.post("/jobs/resolve-shared")
def resolve_shared_job(
    payload: SharedPostingPayload,
    user: User = Depends(require_verified_user),
    db: Session = Depends(get_db),
) -> dict:

    # THE INDEED APP'S ONLY ROUTE IN THAT COSTS THE USER NOTHING. Its share
    # sheet sends a link no server may open plus a line of text naming the
    # role and the employer. If that employer is on a board we crawl we
    # already hold the posting — from the company's own ATS, which is better
    # text than the Indeed page it was syndicated to.
    #
    # A LOOKUP, NOT AN ACTION. It starts nothing and costs no LLM call, so it
    # is behind `require_verified_user` rather than the entitlement, and the
    # client tailors only what the user confirms — through `/matches/{id}/save`
    # and `/jobs/{id}/tailor`, the same two endpoints the matches list uses.
    # Nothing here may tailor on its own: a title-and-employer guess is how a
    # resume gets written against the wrong posting.
    hints = shared_posting.hints_from_share(
        title=payload.title, text=payload.text, url=payload.url
    )
    company = (payload.company or "").strip() or hints.company
    # THE LINK ITSELF, WHEN THE SHARE NAMED NOTHING. Sharing from the Indeed
    # app often sends a bare URL, and a URL states no role and no employer —
    # but a search engine has crawled that page and kept its title, which
    # states both. One request to a search API, none to Indeed, whose pages
    # refuse every automated client (see `shared_posting`). Only asked when
    # the share left us without an employer, because that is the field the
    # lookup turns on.
    searched = ""
    if not company:
        searched = shared_posting.title_for_link(payload.url)
        if searched:
            from_link = shared_posting.hints_from_share(title=searched, url=payload.url)
            company = from_link.company
            hints = shared_posting.ShareHints(
                title=hints.title or from_link.title, company=company
            )
    candidates = shared_posting.resolve_shared_posting(
        db, title=hints.title, company=company
    )
    return {
        # Echoed so the form can show what we read and let the user fix it —
        # the parse is a guess at someone else's copy, and a wrong employer
        # name is the difference between no candidates and the right one.
        "read": {"title": hints.title, "company": company},
        # Whether the role and employer came from the share or from resolving
        # the link. The client says "we looked this up" rather than implying
        # the user told us, and it is the only way to tell whether the search
        # is earning its key.
        "source": "link" if searched else "share",
        "candidates": [
            {
                "posting_id": candidate.posting_id,
                "title": candidate.title,
                "company": candidate.company,
                "location": candidate.location,
                "url": candidate.url,
                "score": candidate.score,
            }
            for candidate in candidates
        ],
    }


@router.post("/jobs/save-link")
def save_job_from_link(
    payload: SaveJobLinkPayload,
    user: User = Depends(require_verified_user),
    db: Session = Depends(get_db),
) -> dict:
    # Saving a link is not a tailoring attempt: do not charge the tailoring
    # rate limit or require an Indeed redirect to work on this path.
    job = save_external_job_link(
        db, user, payload.url, payload.title, payload.company,
        description=payload.description, location=payload.location,
        salary_text=payload.salary_text, work_arrangement=payload.work_arrangement,
        employment_type=payload.employment_type,
    )
    db.commit()
    return {"job": serialize_job(job), "saved": True}


@router.post("/jobs/from-link/save")
def add_job_from_link_without_tailoring(
    payload: JobLinkPayload,
    user: User = Depends(require_verified_user),
    db: Session = Depends(get_db),
) -> dict:
    """Read a job link and file it without entitlement or a tailoring run."""
    if not payload.url.strip().startswith("https://"):
        raise HTTPException(status_code=400, detail="Provide a specific HTTPS job link.")
    try:
        result = start_tailoring_for_link(
            db, user, payload.url, {}, description=payload.description,
            title=payload.title, company=payload.company,
            location=payload.location, executor="save",
        )
    except JobLinkUnreadable as exc:
        raise HTTPException(status_code=422, detail={
            "message": f"We couldn't read that page — {exc}.",
            "reason": str(exc), "site": exc.site, "can_paste": True,
        }) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to save that job: {exc}") from exc
    return {**result, **applications_state(db, user)}


@router.post("/jobs/from-link")
def add_job_from_link(
    payload: JobLinkPayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    try:
        result = start_tailoring_for_link(
            db, user, payload.url, merged_llm_config(db, user.id, {}),
            description=payload.description,
            title=payload.title,
            company=payload.company,
            location=payload.location,
        )
    except JobLinkUnreadable as exc:
        # 422, not 502. The request was well-formed and we went and looked; the
        # page simply has no job description on it that a machine can read —
        # a login wall, an application shell that paints its text in JavaScript,
        # or a posting that has already been taken down.
        raise HTTPException(
            status_code=422,
            detail={
                # SAY WHICH OF THOSE IT WAS. "We couldn't read that page" with no
                # reason reads as the product being broken; "the posting returned
                # HTTP 404" tells the user the link is dead and saves them from
                # pasting the description of a job that is gone.
                "message": f"We couldn't read that page — {exc}.",
                "reason": str(exc),
                # NAMED when the site refuses servers on principle. The client
                # then asks for the whole page (select all, copy, paste) rather
                # than "the description", because that is the one thing a
                # person on Indeed can produce in two keystrokes — and the
                # server picks the posting out of it.
                "site": exc.site,
                # THE FLAG, NOT THE STATUS, IS WHAT THE CLIENT KEYS ON. A 422 is
                # also what FastAPI answers for a malformed body, and that one
                # carries a list in `detail` and is not fixed by pasting.
                "can_paste": True,
            },
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to save that job: {exc}") from exc

    job = result.get("job") or {}
    if result.get("started", True):
        db.commit()
    return {**result, **applications_state(db, user)}


@router.post("/jobs/{job_id}/tailor")
def tailor_job_endpoint(
    job_id: str,
    body: JobSelectPayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    try:
        result, run_payload = start_tailoring_for_job(db, user, job_id, merged_llm_config(db, user.id, {}))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to start tailoring: {exc}") from exc
    if result.get("started", True):
        # The deepest point of the funnel the product can observe on its own,
        # and the last one before an outcome it never sees. Recorded only when
        # the run actually started, so a refused or deduplicated request does
        # not read afterwards as work that happened.
        db.commit()
    # As in `/select` above: the caller writes this straight into its
    # `["applications"]` cache so the row can flip to "Writing…" on this render.
    return {**result, **applications_state(db, user)}


@router.post("/jobs/tailor-batch")
def tailor_jobs_batch_endpoint(
    payload: JobBatchTailorPayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    started, failed, _pending = start_tailoring_for_jobs(
        db, user, payload.job_ids, merged_llm_config(db, user.id, {})
    )
    return {"started": started, "failed": failed, **applications_state(db, user)}
