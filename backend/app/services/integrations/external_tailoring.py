"""Versioned MCP handoffs for the existing resume-tailoring graph.

No model is invoked here while the assistant owns the run. Each request
replays the graph from its snapshotted work order; accepted model passes are
strict, durable checkpoints. A pending call unwinds the graph and releases the
HTTP request. Only an explicitly consented abandoned stage can transfer to a
separately leased model worker.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import exists, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.models.tables import AgentRun, AgentRunCheckpoint, Application, ExternalTailoringStep
from app.services.integrations import external_transport
from app.services.runs.run_checkpoint import MAX_CHECKPOINT_BYTES

KIND = "tailoring_external"
MAX_SOURCE_BYTES = 160_000
MAX_PROMPT_BYTES = 400_000
MAX_ANSWER_BYTES = MAX_CHECKPOINT_BYTES
MAX_STAGE_VERSIONS = 80
LEASE = timedelta(minutes=5)
# A WAITING STAGE HAS A RENEWABLE IDLE WINDOW, NOT A FIXED ANSWER DEADLINE.
#
# The fixed five-minute deadline (aa52cee) made a careful answer the risky one:
# an expired stage fails the whole run, so a connected assistant optimised for
# getting under the bar. Measured on run 860e97c4 and its two siblings, every
# stage came back in 10-60 seconds and every draft carried 3 bullets per role
# and 1 per project, against 5-7 per role from the same assistant before the
# deadline existed. The idle window still reaps a disconnected session quickly;
# any sign of life on the current stage (a read or an explicit heartbeat)
# renews it, up to STAGE_MAX_DURATION from when the stage was issued, so a
# looping assistant cannot hold a run open indefinitely.
STAGE_IDLE_TIMEOUT = timedelta(minutes=10)
STAGE_MAX_DURATION = timedelta(minutes=45)
STAGE_RENEW_MIN_GAIN = timedelta(minutes=1)
# A graph replay has its own renewable lease; only a waiting model stage has
# the idle answer window above.
DRIVE_TOKEN: contextvars.ContextVar[str] = contextvars.ContextVar("external_tailoring_drive_token", default="")

STAGE_MAP = [
    {"stage": "job_intent", "required": True},
    {"stage": "positioning_plan", "required": True},
    {"stage": "resume_writer", "required": True},
    {"stage": "resume_polisher", "required": True},
    {"stage": "resume_headliner", "required": False, "when": "headlines are on for the name, jobs, or projects"},
    {"stage": "resume_filler", "required": False, "when": "the measured draft needs source-backed detail"},
    {"stage": "repair_passes", "required": False, "when": "a graph validator requests a correction"},
    {"stage": "final_checks_and_rendering", "required": True, "executed_by": "SwiftFit"},
]

#: An Extended account with a saved prompt runs a different, single-pass graph.
EXTENDED_STAGE_MAP = [
    {"stage": "resume_writer", "required": True, "note": "the account's own tailoring prompt"},
    {"stage": "length_revision", "required": False,
     "when": "the page still overflows after typography; the stage states the exact overflow"},
    {"stage": "repair_passes", "required": False, "when": "the response is not valid resume JSON"},
    {"stage": "measuring_and_rendering", "required": True, "executed_by": "SwiftFit"},
]


def _stage_map_for(run: AgentRun) -> list[dict[str, Any]]:
    shape = (run.input or {}).get("resume_shape") or {}
    from app.services.resumes.tailoring.prompts import custom_prompt

    extended = shape.get("tailoring_mode") == "extended" and custom_prompt.is_custom(
        str((run.input or {}).get("_external_tailoring_prompt") or "")
    )
    return EXTENDED_STAGE_MAP if extended else STAGE_MAP


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(answer: dict[str, Any]) -> str:
    encoded = json.dumps(answer, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _encoded_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _hard_deadline(step: ExternalTailoringStep) -> datetime | None:
    """The latest instant any renewal may push this waiting stage to."""
    if step.stage_issued_at is None:
        return None
    return _aware(step.stage_issued_at) + STAGE_MAX_DURATION


def _renew_stage(db: Session, run_id: str, step: ExternalTailoringStep) -> bool:
    """Push a live waiting stage's idle deadline out, capped by its hard deadline.

    A compare-and-set on the version and a still-unexpired deadline: it never
    revives an overdue stage, never touches an advancing replay, and never
    renews a stage that has since been replaced by the next one. Commits.
    """
    if step.phase != "waiting" or step.stage_deadline_at is None:
        return False
    now = _now()
    renewed = now + STAGE_IDLE_TIMEOUT
    hard = _hard_deadline(step)
    if hard is not None:
        renewed = min(renewed, hard)
    # A renewal that buys under a minute is not worth a write (and keeps a read
    # straight after issue from churning `expires_at`).
    if renewed - _aware(step.stage_deadline_at) < STAGE_RENEW_MIN_GAIN:
        return False
    matched = db.execute(update(ExternalTailoringStep).where(
        ExternalTailoringStep.run_id == run_id,
        ExternalTailoringStep.phase == "waiting",
        ExternalTailoringStep.version == step.version,
        ExternalTailoringStep.stage_deadline_at > now,
    ).values(stage_deadline_at=renewed).execution_options(synchronize_session=False)).rowcount
    if not matched:
        db.rollback()
        return False
    db.commit()
    db.expire_all()
    return True


def heartbeat(db: Session, run_id: str, user_id: int, version: int) -> dict[str, Any]:
    """Keep the current stage alive while the assistant is still working on it."""
    run, step = _owned(db, run_id, user_id)
    if run.status != "running" or step.phase != "waiting":
        raise HTTPException(status_code=409, detail="This tailoring run has no stage waiting for an answer")
    if step.version != version:
        raise HTTPException(status_code=409, detail="This stage is no longer current; read the next stage")
    _renew_stage(db, run_id, step)
    run, step = _owned(db, run_id, user_id)
    hard = _hard_deadline(step)
    return {
        "run_id": run.id, "status": "waiting_for_agent", "version": step.version,
        "expires_at": _aware(step.stage_deadline_at).isoformat() if step.stage_deadline_at else None,
        "hard_expires_at": hard.isoformat() if hard else None,
    }


def _owned(db: Session, run_id: str, user_id: int) -> tuple[AgentRun, ExternalTailoringStep]:
    run = db.get(AgentRun, run_id)
    if not run or run.user_id != user_id or run.kind != KIND:
        raise HTTPException(status_code=404, detail="External tailoring run not found")
    step = db.get(ExternalTailoringStep, run_id)
    if step is None:
        raise HTTPException(status_code=409, detail="The run's handoff is missing")
    if run.status == "running" and step.phase == "waiting" and step.stage_deadline_at and _aware(step.stage_deadline_at) <= _now():
        handoff_or_expire_stage(db, run_id)
        db.expire_all()
        run, step = db.get(AgentRun, run_id), db.get(ExternalTailoringStep, run_id)
    return run, step


def _lease_valid(step: ExternalTailoringStep, token: str) -> bool:
    return step.phase == "advancing" and bool(token) and step.lease_token == token


def assert_drive_owner(run_id: str) -> None:
    """Fence replay after a newer request took over an expired drive."""
    token = DRIVE_TOKEN.get()
    if not token:
        return
    with SessionLocal() as db:
        step = db.get(ExternalTailoringStep, run_id)
        if not step or not _lease_valid(step, token):
            from app.services.resumes.tailoring.pipeline import ExternalStageFenced
            raise ExternalStageFenced(run_id)
        step.lease_until = _now() + LEASE
        db.commit()


def terminal_transition(
    run_id: str, *, status: str, error: str = "", result: dict[str, Any] | None = None,
) -> None:
    """Fenced terminal CAS: cancellation and a newer replay beat stale output."""
    from app.services.resumes.tailoring.pipeline import ExternalStageFenced

    token = DRIVE_TOKEN.get()
    with SessionLocal() as db:
        step = db.get(ExternalTailoringStep, run_id)
        if not step or not _lease_valid(step, token):
            raise ExternalStageFenced(run_id)
        # Lock the handoff row before the run CAS. A lease takeover and this
        # terminal publication cannot both commit under the same old token.
        fenced = db.execute(update(ExternalTailoringStep).where(
            ExternalTailoringStep.run_id == run_id,
            ExternalTailoringStep.phase == "advancing",
            ExternalTailoringStep.lease_token == token,
        ).values(phase=status, lease_token="", lease_until=None))
        if not fenced.rowcount:
            db.rollback()
            raise ExternalStageFenced(run_id)
        values: dict[str, Any] = {"status": status, "error": error}
        if result is not None:
            values["result"] = result
        condition = [AgentRun.id == run_id, AgentRun.kind == KIND, AgentRun.status == "running"]
        if status == "completed":
            condition.append(AgentRun.cancel_requested_at.is_(None))
        matched = db.execute(update(AgentRun).where(*condition).values(**values))
        if not matched.rowcount:
            db.rollback()
            raise ExternalStageFenced(run_id)
        db.commit()


def checkpoint(run_id: str, key: str) -> dict[str, Any] | None:
    """Strict lookup: a DB error must never fall through to provider inference."""
    with SessionLocal() as db:
        row = db.scalar(select(AgentRunCheckpoint).where(
            AgentRunCheckpoint.run_id == run_id, AgentRunCheckpoint.step_key == key
        ))
        if row is None:
            return None
        output = (row.data or {}).get("output")
        if not isinstance(output, dict):
            raise RuntimeError("Invalid accepted external stage checkpoint")
        return output


def publish(run_id: str, key: str, agent: str, request: dict[str, Any]) -> None:
    """Commit exactly the graph's next model request before unwinding it."""
    if _encoded_size(request) > MAX_PROMPT_BYTES:
        raise ValueError("The tailoring stage prompt exceeds the external-agent size limit")
    token = DRIVE_TOKEN.get()
    with SessionLocal() as db:
        step = db.get(ExternalTailoringStep, run_id)
        run = db.get(AgentRun, run_id)
        if not step or not run or run.status != "running" or run.cancel_requested_at is not None:
            from app.services.resumes.tailoring.pipeline import ExternalStageFenced
            raise ExternalStageFenced(run_id)
        if not _lease_valid(step, token):
            from app.services.resumes.tailoring.pipeline import ExternalStageFenced
            raise ExternalStageFenced(run_id)
        if step.version >= MAX_STAGE_VERSIONS:
            raise ValueError("Too many external tailoring model passes; start a new run")
        transport = external_transport.record_prompt(
            step.transport or {}, str(request.get("prompt") or ""),
            external_transport.known_blocks(run.input), step.version + 1, agent,
        )
        # The step may have been reclaimed between the read and this write.
        # Fence the update by the current owner rather than flushing a stale
        # ORM instance over a newer lease or another published stage.
        matched = db.execute(update(ExternalTailoringStep).where(
            ExternalTailoringStep.run_id == run_id,
            ExternalTailoringStep.phase == "advancing",
            ExternalTailoringStep.lease_token == token,
            ExternalTailoringStep.version == step.version,
            ExternalTailoringStep.run_id.in_(select(AgentRun.id).where(
                AgentRun.id == run_id, AgentRun.status == "running",
                AgentRun.cancel_requested_at.is_(None),
            )),
        ).values(
            version=step.version + 1, step_key=key, agent=agent,
            request=request, phase="waiting", lease_token="", lease_until=None,
            feedback="", transport=transport,
            stage_deadline_at=_now() + STAGE_IDLE_TIMEOUT, stage_issued_at=_now(),
        ).execution_options(synchronize_session=False)).rowcount
        if not matched:
            db.rollback()
            from app.services.resumes.tailoring.pipeline import ExternalStageFenced
            raise ExternalStageFenced(run_id)
        # A successful new stage resets the bounded replay-crash count. Long
        # but productive conversations must not inherit old crash attempts.
        db.execute(update(AgentRun).where(
            AgentRun.id == run_id, AgentRun.kind == KIND, AgentRun.status == "running",
        ).values(attempts=0))
        db.commit()
        # The scheduler may otherwise sleep for hours between job ticks.
        from app.services.runs.schedule_timing import wake_scheduler
        wake_scheduler(db)


def _rendered_request(run: AgentRun, step: ExternalTailoringStep, *, full: bool) -> dict[str, Any]:
    """The stage request as sent: unchanged earlier text becomes a reference."""
    request = dict(step.request or {})
    if not full and request.get("prompt"):
        request["prompt"] = external_transport.render(
            str(request["prompt"]), external_transport.known_blocks(run.input),
            step.transport or {}, step.version,
        )
    return request


def _view(run: AgentRun, step: ExternalTailoringStep, *, include_map: bool = True, full: bool = False) -> dict[str, Any]:
    status = "waiting_for_agent" if step.phase == "waiting" and run.status == "running" else run.status
    result: dict[str, Any] = {"run_id": run.id, "status": status}
    if include_map:
        # Once per conversation: on start and on a resumption read.
        result["stage_map"] = _stage_map_for(run)
        result["message"] = (
            "Answer the current_stage, submit it, and repeat until completed. "
            "Conditional stages are chosen by SwiftFit's graph. Take the time a complete, careful answer "
            "needs: the idle window in expires_at renews whenever you read the stage or call "
            "extend_agent_tailoring_stage, up to hard_expires_at. If interrupted, resume with this run_id "
            "before expires_at. "
            + ("If this stage is abandoned, SwiftFit's model worker may take over using normal usage/billing."
               if (run.input or {}).get("_allow_backend_fallback") else
               "Without another answer, the run fails rather than using SwiftFit's model API.")
        )
    if status == "waiting_for_agent":
        current: dict[str, Any] = {
            "version": step.version,
            "agent": step.agent,
            "request": _rendered_request(run, step, full=full),
        }
        if step.feedback:
            current["feedback"] = step.feedback
        if step.stage_deadline_at:
            current["expires_at"] = _aware(step.stage_deadline_at).isoformat()
        hard = _hard_deadline(step)
        if hard:
            current["hard_expires_at"] = hard.isoformat()
        result["current_stage"] = current
    elif step.phase == "advancing" and run.status == "running":
        result["status"] = "advancing"
        result["message"] = "SwiftFit is validating the accepted response. Read this run again shortly."
    elif step.phase == "transferred" and run.status in {"queued", "running"}:
        result["message"] = "The assistant stopped answering; SwiftFit's model worker is continuing this run. Check get_tailored_resume for its status."
    elif run.status in {"failed", "cancelled"}:
        result["message"] = run.error or "This run did not complete."
    return result


def read(db: Session, run_id: str, user_id: int, *, include_map: bool = True) -> dict[str, Any]:
    run, step = _owned(db, run_id, user_id)
    # Reading the current stage is a sign of life: renew its idle window.
    if run.status == "running" and _renew_stage(db, run_id, step):
        run, step = _owned(db, run_id, user_id)
    return _view(run, step, include_map=include_map)


def create(
    db: Session, user_id: int, payload: Any, *, application: Any = None,
    allow_backend_fallback: bool = False,
) -> str:
    """Create an agent-driven run; provider takeover requires explicit opt-in."""
    if _encoded_size({"base_resume": payload.base_resume, "job_description": payload.job_description}) > MAX_SOURCE_BYTES:
        raise HTTPException(status_code=413, detail="The resume and job description exceed the agent-driven input limit")
    if len((payload.base_resume or "").strip()) < 80 or len((payload.job_description or "").strip()) < 80:
        raise HTTPException(status_code=400, detail="A base resume and full job description are required")
    from app.core.secrets import mask_config_secrets
    from app.services.resumes import resume_shape

    payload.resume_shape = resume_shape.authorized_for_user(db, user_id, payload.resume_shape)
    run_id = uuid.uuid4().hex
    stored = payload.model_dump()
    from app.services.resumes.tailoring.pipeline import resolve_risk_notes, resolve_tailoring_prompt
    stored["_external_tailoring_prompt"] = resolve_tailoring_prompt(db, user_id)
    stored["_external_risk_notes"] = resolve_risk_notes(db, user_id)
    stored["_allow_backend_fallback"] = bool(allow_backend_fallback)
    stored["llm_config"] = mask_config_secrets(stored.get("llm_config") or {})
    token = uuid.uuid4().hex
    run = AgentRun(
        id=run_id, user_id=user_id, kind=KIND, status="running",
        company=payload.company, role_title=payload.role_title, job_url=payload.job_url,
        input=stored, deadline_at=None,
    )
    db.add(run)
    db.add(ExternalTailoringStep(
        run_id=run_id, phase="advancing", lease_token=token, lease_until=_now() + LEASE,
    ))
    if application is not None:
        application.tailored_run_id = run_id
    db.commit()
    drive(run_id, token)
    return run_id


def drive(run_id: str, token: str) -> None:
    """Replay accepted passes and stop at the next model call, or finish."""
    from app.services.resumes.tailoring.pipeline import (
        ExternalStageFenced, ExternalStagePending, RetryableTailoringStageError,
        run_agentic_resume_workflow,
    )
    from app.schemas import AgentRunCreate
    from app.services.resumes.tailoring.prompts.prompts import FROZEN_TAILORING_DATE

    marker = DRIVE_TOKEN.set(token)
    date_marker = None
    try:
        with SessionLocal() as db:
            run = db.get(AgentRun, run_id)
            if not run or run.kind != KIND or run.status != "running":
                return
            payload = AgentRunCreate.model_validate(run.input)
            date_marker = FROZEN_TAILORING_DATE.set(run.created_at or _now())
        try:
            run_agentic_resume_workflow(run_id, payload)
        except ExternalStagePending:
            return
        except ExternalStageFenced:
            return
        except RetryableTailoringStageError as exc:
            # A graph gate rejected the most recently accepted answer. Keep
            # its actual request and return feedback instead of consuming a
            # worker retry or silently falling back to a paid model call.
            with SessionLocal() as db:
                step = db.get(ExternalTailoringStep, run_id)
                run = db.get(AgentRun, run_id)
                if not step or not _lease_valid(step, token) or not run or run.status != "running":
                    return
                db.query(AgentRunCheckpoint).filter_by(run_id=run_id, step_key=step.step_key).delete()
                if step.version >= MAX_STAGE_VERSIONS:
                    run.status = "failed"
                    run.error = "Too many rejected tailoring stages. Start a new run with corrected source material."
                    step.phase = "failed"
                    step.lease_token = ""
                    step.lease_until = None
                    db.commit()
                    return
                step.version += 1
                step.phase = "waiting"
                step.stage_deadline_at = _now() + STAGE_IDLE_TIMEOUT
                step.stage_issued_at = _now()
                step.feedback = (
                    getattr(exc, "feedback", None)
                    or f"The {exc.stage} response was rejected ({exc.reason}). Correct it and submit this stage again."
                )
                step.lease_token = ""
                step.lease_until = None
                db.commit()
                from app.services.runs.schedule_timing import wake_scheduler
                wake_scheduler(db)
            return
        with SessionLocal() as db:
            run = db.get(AgentRun, run_id)
            step = db.get(ExternalTailoringStep, run_id)
            if step and _lease_valid(step, token):
                step.phase = run.status if run and run.status in {"completed", "cancelled"} else "failed"
                step.lease_token = ""
                step.lease_until = None
                db.commit()
            completed_here = bool(run and run.status == "completed" and step and step.phase == "completed")
        if completed_here:
            from app.services.career_tools import _promote_interested_application_after_tailor
            _promote_interested_application_after_tailor(run_id)
    except (ExternalStagePending, ExternalStageFenced):
        return
    except Exception as exc:
        with SessionLocal() as db:
            run = db.get(AgentRun, run_id)
            step = db.get(ExternalTailoringStep, run_id)
            if step and _lease_valid(step, token):
                if run and run.status == "running":
                    run.status = "failed"
                    run.error = f"External tailoring could not complete: {type(exc).__name__}"
                step.phase = "failed"
                step.lease_token = ""
                step.lease_until = None
                db.commit()
        # The run now has an honest terminal failure. Returning it to the MCP
        # host is more useful than turning a graph-domain failure into HTTP 500.
        return
    finally:
        if date_marker is not None:
            FROZEN_TAILORING_DATE.reset(date_marker)
        DRIVE_TOKEN.reset(marker)


def submit(db: Session, run_id: str, user_id: int, version: int, answer: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(answer, dict) or not answer or _encoded_size(answer) > MAX_ANSWER_BYTES:
        raise HTTPException(status_code=422, detail="Submit one non-empty JSON object within the stage size limit")
    answer_hash = _hash(answer)
    run, step = _owned(db, run_id, user_id)
    if step.prior_version == version and step.prior_answer_hash == answer_hash:
        return _view(run, step, include_map=False)
    if run.status != "running" or run.cancel_requested_at is not None:
        raise HTTPException(status_code=409, detail="This tailoring run is not accepting answers")
    if step.phase != "waiting" or step.version != version:
        raise HTTPException(status_code=409, detail="This stage is no longer current; read the next stage")
    token = uuid.uuid4().hex
    # The version and waiting phase are compare-and-set predicates. Only their
    # winner persists the accepted answer. No best-effort checkpoint write is
    # allowed on this path; a failed transaction leaves the old step pending.
    matched = db.execute(update(ExternalTailoringStep).where(
        ExternalTailoringStep.run_id == run_id,
        ExternalTailoringStep.phase == "waiting",
        ExternalTailoringStep.version == version,
        ExternalTailoringStep.stage_deadline_at > _now(),
    ).values(
        phase="advancing", lease_token=token, lease_until=_now() + LEASE,
        stage_deadline_at=None, stage_issued_at=None,
        prior_version=version, prior_answer_hash=answer_hash, answer_hash=answer_hash,
        # The assistant wrote this answer, so it is already in its conversation;
        # a later prompt embedding it unchanged can reference it.
        transport=external_transport.record_answer(step.transport or {}, answer, version, step.agent),
    ).execution_options(synchronize_session=False)).rowcount
    if not matched:
        db.rollback()
        raise HTTPException(status_code=409, detail="Another answer advanced this stage")
    db.add(AgentRunCheckpoint(
        run_id=run_id, step_key=step.step_key, agent=step.agent, data={"output": answer},
    ))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="This stage has already been answered") from exc
    drive(run_id, token)
    db.expire_all()
    return read(db, run_id, user_id, include_map=False)


def reconcile_completed(db: Session) -> int:
    """Finish idempotent side effects after a crash following terminal commit.

    The graph's final transition and the trial/application services use separate
    transactions. A process killed in that gap still produced a real resume;
    revisit only completed external runs missing their unique consumption row.
    """
    runs = db.scalars(select(AgentRun.id).where(
        AgentRun.kind == KIND, AgentRun.status == "completed",
        exists(select(Application.id).where(
            Application.tailored_run_id == AgentRun.id, Application.status == "interested",
        )),
    ).limit(100)).all()
    if not runs:
        db.rollback()
        return 0
    db.rollback()
    from app.services.career_tools import _promote_interested_application_after_tailor
    for run_id in runs:
        _promote_interested_application_after_tailor(run_id)
    return len(runs)


def handoff_or_expire_stage(db: Session, run_id: str, *, now: datetime | None = None) -> bool:
    """Fence an abandoned agent stage and queue its opted-in backend fallback.

    The handoff row and run change in one transaction. Submit/heartbeat cannot
    revive or answer a transferred stage, and cancellation can still win the
    queued run before a worker claims it. Existing agent-only runs still fail.
    """
    now = now or _now()
    run = db.get(AgentRun, run_id)
    if not run or run.kind != KIND or not (run.input or {}).get("_allow_backend_fallback"):
        return expire_stage(db, run_id, now=now)
    from app.services.runs import run_lanes

    fenced = db.execute(update(ExternalTailoringStep).where(
        ExternalTailoringStep.run_id == run_id,
        ExternalTailoringStep.phase == "waiting",
        ExternalTailoringStep.stage_deadline_at.is_not(None),
        ExternalTailoringStep.stage_deadline_at <= now,
        ExternalTailoringStep.run_id.in_(select(AgentRun.id).where(
            AgentRun.id == run_id, AgentRun.kind == KIND, AgentRun.status == "running",
            AgentRun.cancel_requested_at.is_(None),
        )),
    ).values(phase="transferred", stage_deadline_at=None, lease_token="", lease_until=None))
    if not fenced.rowcount:
        db.rollback()
        return False
    moved = db.execute(update(AgentRun).where(
        AgentRun.id == run_id, AgentRun.kind == KIND, AgentRun.status == "running",
        AgentRun.cancel_requested_at.is_(None),
    ).values(status="queued", available_at=now,
             deadline_at=run_lanes.deadline_at_for("tailoring", now),
             input={**(run.input or {}), "_backend_fallback_active": True}))
    if not moved.rowcount:
        db.rollback()
        return False
    db.commit()
    from app.services.runs.schedule_timing import wake_scheduler
    wake_scheduler(db)
    return True


STAGE_TIMEOUT_MESSAGE = (
    "The assistant stopped working on this tailoring stage before answering it "
    "(no answer, read, or heartbeat within its window). Start a new tailoring run."
)


def expire_stage(db: Session, run_id: str, *, now: datetime | None = None) -> bool:
    """Atomically fail one overdue waiting stage, never an advancing replay."""
    now = now or _now()
    fenced = db.execute(update(ExternalTailoringStep).where(
        ExternalTailoringStep.run_id == run_id,
        ExternalTailoringStep.phase == "waiting",
        ExternalTailoringStep.stage_deadline_at.is_not(None),
        ExternalTailoringStep.stage_deadline_at <= now,
        ExternalTailoringStep.run_id.in_(select(AgentRun.id).where(
            AgentRun.id == run_id, AgentRun.kind == KIND, AgentRun.status == "running",
        )),
    ).values(phase="failed", stage_deadline_at=None, lease_token="", lease_until=None))
    if not fenced.rowcount:
        return False
    matched = db.execute(update(AgentRun).where(
        AgentRun.id == run_id, AgentRun.kind == KIND, AgentRun.status == "running",
    ).values(status="failed", error=STAGE_TIMEOUT_MESSAGE))
    if not matched.rowcount:
        db.rollback()
        return False
    db.commit()
    return True


def recover_abandoned_replays(db: Session, *, now: datetime | None = None) -> int:
    """Replay accepted answers after an HTTP process dies before publishing.

    The previous driver is fenced by rotating its token. A repeatedly crashing
    graph has a bounded lifetime rather than remaining `running` forever.
    """
    now = now or _now()
    rows = db.execute(select(
        ExternalTailoringStep.run_id, ExternalTailoringStep.lease_token, AgentRun.attempts,
    ).join(AgentRun, AgentRun.id == ExternalTailoringStep.run_id).where(
        AgentRun.kind == KIND, AgentRun.status == "running",
        ExternalTailoringStep.phase == "advancing",
        ExternalTailoringStep.lease_until <= now,
    ).limit(20)).all()
    recovered = 0
    for run_id, old_token, attempts in rows:
        if attempts >= 5:
            fenced = db.execute(update(ExternalTailoringStep).where(
                ExternalTailoringStep.run_id == run_id,
                ExternalTailoringStep.phase == "advancing",
                ExternalTailoringStep.lease_token == old_token,
                ExternalTailoringStep.lease_until <= now,
            ).values(phase="failed", lease_token="", lease_until=None))
            if fenced.rowcount:
                failed = db.execute(update(AgentRun).where(
                    AgentRun.id == run_id, AgentRun.kind == KIND, AgentRun.status == "running",
                    AgentRun.cancel_requested_at.is_(None),
                ).values(status="failed", error="Tailoring replay could not recover after repeated interruptions."))
                if failed.rowcount:
                    db.commit()
                    recovered += 1
                else:
                    db.rollback()
            else:
                db.rollback()
            continue
        token = uuid.uuid4().hex
        matched = db.execute(update(ExternalTailoringStep).where(
            ExternalTailoringStep.run_id == run_id,
            ExternalTailoringStep.phase == "advancing",
            ExternalTailoringStep.lease_token == old_token,
            ExternalTailoringStep.lease_until <= now,
        ).values(lease_token=token, lease_until=now + LEASE))
        if matched.rowcount:
            bumped = db.execute(update(AgentRun).where(
                AgentRun.id == run_id, AgentRun.kind == KIND, AgentRun.status == "running",
                AgentRun.cancel_requested_at.is_(None),
            ).values(attempts=AgentRun.attempts + 1))
            if not bumped.rowcount:
                db.rollback()
                continue
        db.commit()
        if matched.rowcount:
            drive(run_id, token)
            recovered += 1
    if not rows:
        db.rollback()
    return recovered


def expire_abandoned(db: Session) -> int:
    """Reap overdue handoffs even when the agent never makes another request."""
    now = _now()
    run_ids = db.scalars(select(ExternalTailoringStep.run_id).join(AgentRun).where(
        AgentRun.status == "running", AgentRun.kind == KIND,
        ExternalTailoringStep.phase == "waiting",
        ExternalTailoringStep.stage_deadline_at <= now,
    ).limit(100)).all()
    expired = sum(handoff_or_expire_stage(db, run_id, now=now) for run_id in run_ids)
    if not run_ids:
        db.rollback()
    return expired


def _full_resumption_view(db: Session, run_id: str, user_id: int) -> dict[str, Any]:
    """The current stage in full, forgetting what earlier stages delivered.

    A resumption read is how an assistant recovers in a NEW conversation, or one
    whose host summarised earlier tool results away. Nothing earlier can be
    assumed present, so the prompt goes out whole and the record restarts from
    exactly what this response delivers. The reset is a compare-and-set on the
    version, so it never rewrites the record of a stage that has since advanced.
    """
    for _ in range(3):
        run, step = _owned(db, run_id, user_id)
        if run.status != "running" or step.phase != "waiting":
            return _view(run, step, full=True)
        # A recovering assistant is still working: renew the idle window
        # before handing it the prompt (bounded by the stage's hard deadline).
        if _renew_stage(db, run_id, step):
            run, step = _owned(db, run_id, user_id)
            if run.status != "running" or step.phase != "waiting":
                return _view(run, step, full=True)
        fresh = external_transport.record_prompt(
            {}, str((step.request or {}).get("prompt") or ""),
            external_transport.known_blocks(run.input), step.version, step.agent,
        )
        matched = db.execute(update(ExternalTailoringStep).where(
            ExternalTailoringStep.run_id == run_id,
            ExternalTailoringStep.phase == "waiting",
            ExternalTailoringStep.version == step.version,
        ).values(transport=fresh).execution_options(synchronize_session=False)).rowcount
        if matched:
            # Snapshot while the row is locked. After commit SQLAlchemy expires
            # instances and another assistant may publish a different stage;
            # returning that stage without resetting its ledger would be wrong.
            view = _view(run, step, full=True)
            db.commit()
            # If the stage advanced after commit, its version will be fenced at
            # submit and the next read will send the new prompt in full.
            return view
        db.rollback()
        db.expire_all()
    raise HTTPException(status_code=409, detail="The tailoring stage changed during recovery; read it again")


def resume(db: Session, run_id: str, user_id: int) -> dict[str, Any]:
    """Recover a crashed graph replay after its lease, never steal a live one."""
    run, step = _owned(db, run_id, user_id)
    if run.status != "running" or step.phase != "advancing":
        return _full_resumption_view(db, run_id, user_id)
    until = step.lease_until
    if until and (until.replace(tzinfo=timezone.utc) if until.tzinfo is None else until) > _now():
        return _view(run, step)
    token = uuid.uuid4().hex
    matched = db.execute(update(ExternalTailoringStep).where(
        ExternalTailoringStep.run_id == run_id,
        ExternalTailoringStep.phase == "advancing",
        ExternalTailoringStep.lease_token == step.lease_token,
        ExternalTailoringStep.lease_until <= _now(),
    ).values(lease_token=token, lease_until=_now() + LEASE).execution_options(synchronize_session=False)).rowcount
    db.commit()
    if matched:
        drive(run_id, token)
    db.expire_all()
    return _full_resumption_view(db, run_id, user_id)
