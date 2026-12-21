

from __future__ import annotations

import logging
from typing import Any, Callable

from app.models.tables import AgentRun

logger = logging.getLogger(__name__)


class UnknownRunKind(Exception):
    pass


def _config_for(user_id: int) -> dict[str, Any]:

    from app.services.career_tools import merged_llm_config
    from app.db import SessionLocal

    with SessionLocal() as db:
        return merged_llm_config(db, user_id, {})


def _run_tailoring(run: AgentRun) -> None:

    from app.services.career_tools import _promote_interested_application_after_tailor
    from app.services.resumes.tailoring.pipeline import run_agentic_resume_workflow
    from app.schemas import AgentRunCreate

    payload = run.input or {}
    if run.kind == "tailoring_external" and not (payload.get("_allow_backend_fallback") and payload.get("_backend_fallback_active")):
        raise RuntimeError("Agent-only tailoring cannot run in a provider worker")
    config = _config_for(run.user_id)
    if run.kind == "tailoring_external":
        # Consent is for SwiftFit's own model API, not a personal provider key
        # whose credentials/settings may have changed since the assistant began.
        config = {"tier": config.get("tier")}
    create = AgentRunCreate(
        company=str(payload.get("company") or run.company or ""),
        role_title=str(payload.get("role_title") or run.role_title or ""),
        job_url=str(payload.get("job_url") or run.job_url or ""),
        job_description=str(payload.get("job_description") or ""),
        base_resume=payload.get("base_resume") or None,
        llm_config=config,
        resume_shape=payload.get("resume_shape") or {},
    )
    run_agentic_resume_workflow(run.id, create)
    _promote_interested_application_after_tailor(run.id, config)


def _run_interview_prep(run: AgentRun) -> None:
    from app.services.applications.interview_prep import run_interview_prep_in_background

    payload = run.input or {}
    run_interview_prep_in_background(
        run.id,
        run.user_id,
        str(payload.get("application_id") or ""),
        _config_for(run.user_id),
    )


HANDLERS: dict[str, Callable[[AgentRun], None]] = {
    "tailoring": _run_tailoring,
    # Only opted-in external runs become queued; agent-owned runs remain running
    # and cannot be claimed by a worker.
    "tailoring_external": _run_tailoring,
    "interview_prep": _run_interview_prep,
}

#: Every kind a worker will claim.
ALL_KINDS = tuple(HANDLERS)


def execute(run: AgentRun) -> None:

    handler = HANDLERS.get(run.kind)
    if handler is None:
        raise UnknownRunKind(run.kind)
    handler(run)
