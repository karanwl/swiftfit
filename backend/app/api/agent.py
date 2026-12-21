from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.services.career_tools import (
    hydrate_agent_result,
    merged_llm_config,
    start_tailoring_for_manual_jd,
)
from app.services.resumes.normalized_storage import current_resume_text, load_base_resume, save_resume_source
from app.db import get_db
from app.models.tables import AgentArtifact, AgentEvent, AgentRun, Application, JobRecord, User
from app.services.resumes.tailoring.rendering import layout_policy
from app.services.resumes.tailoring.rendering.filenames import content_disposition
from app.services.resumes.download_names import role_part_for_run, role_parts_for_runs
from app.services.resumes.tailoring.rendering.docx_render import render_resume_docx, render_resume_text
from app.services.resumes.tailoring.rendering.layout_fit import capacity_for_layout
from app.services.resumes.tailoring.rendering.pdf_render import render_resume_pdf
from app.services.resumes.tailoring.revision import (
    _structured_draft,
    relayout_resume,
    replace_resume_text,
    revise_resume,
    save_latex_edits,
    save_resume_content,
)
from app.schemas import (
    AgentRunCreate,
    ResumeContentSaveRequest,
    ResumeLatexSaveRequest,
    ResumeLayoutRequest,
    ResumeRevisionRequest,
    ResumeTextReplaceRequest,
)
from app.services.resumes import resume_shape

router = APIRouter(prefix="/api/agent", tags=["agent"])


class AgentResumeImport(BaseModel):
    job_id: str = Field(min_length=1)
    resume: dict = Field(description="A compatible finished resume object, with name and at least one populated section.")
    #: Deprecated and ignored: saving no longer waits for the person's approval.
    #: Still accepted so agents written against the older contract keep working.
    confirmed: bool = False
    #: Save even when the last page is under the density floor. For a person
    #: whose resume and answers hold nothing more to add; never a padding licence.
    allow_sparse: bool = False


class ExternalJobStart(BaseModel):
    job_id: str = Field(min_length=1)
    # Only a caller that explicitly opts in may spend SwiftFit model API usage
    # after the connected assistant stops answering. Older hosts remain agent-only.
    allow_backend_fallback: bool = False


class ExternalStageAnswer(BaseModel):
    version: int = Field(ge=1)
    output: dict


class ExternalStageHeartbeat(BaseModel):
    version: int = Field(ge=1)


def serialize_run(run: AgentRun) -> dict:
    return {
        "id": run.id,
        "kind": run.kind,
        "status": run.status,
        "company": run.company,
        "role_title": run.role_title,
        "job_url": run.job_url,
        "input": run.input,
        "result": run.result,
        "error": run.error,
        "created_at": run.created_at.isoformat() if run.created_at else "",
        "updated_at": run.updated_at.isoformat() if run.updated_at else "",
    }


def serialize_run_summary(row) -> dict:

    data = {
        "id": row.id,
        "kind": getattr(row, "kind", ""),
        "status": row.status,
        "company": row.company,
        "role_title": row.role_title,
        "job_url": row.job_url,
        "error": row.error,
        "created_at": row.created_at.isoformat() if row.created_at else "",
        "updated_at": row.updated_at.isoformat() if row.updated_at else "",
    }
    result = getattr(row, "result", None)
    if result is not None:
        data["result"] = result
    if hasattr(row, "has_result"):
        data["has_result"] = bool(row.has_result)
    if hasattr(row, "corpus_ready"):
        data["corpus_ready"] = bool(row.corpus_ready)
    if hasattr(row, "first_result_ready"):
        # The match build's early publish. Surfaced beside `corpus_ready` so a
        # polling client can watch for it without asking for the whole result;
        # see the column list in get_run_status.
        data["first_result_ready"] = bool(row.first_result_ready)
    if hasattr(row, "job_id"):
        # THE SAVED JOB THIS RESUME WAS WRITTEN FOR, and the stage that job is
        # filed under. A run carries the company and the role title as free
        # text and nothing else — the only link back to the register is
        # `Application.tailored_run_id` — so the page showing a finished resume
        # had no way to name the job it is for, and marking it applied meant
        # going back to the register and finding the row again. Both come off
        # one indexed row; see the join in get_run_status.
        data["job_id"] = row.job_id or ""
        data["application_status"] = getattr(row, "application_status", "") or ""
    if hasattr(row, "publish_seq"):
        # HOW MANY TIMES THIS BUILD HAS STORED A LIST. `first_result_ready`
        # answers "is there anything yet", which a build answers once; this
        # answers "is there anything NEWER", which it answers about nine times.
        # A client that refetches whenever this moves follows the reranker's
        # improvements instead of seeing the first ordering and then the last.
        data["publish_seq"] = int(row.publish_seq or 0)
    return data


@router.get("/runs")
def list_runs(
    kind: str = "",
    status: str = "",
    limit: int = 30,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    filters = [AgentRun.user_id == user.id]
    if kind == "resume":
        # All resume-producing run kinds, for the Tailor workspace picker.
        filters.append(AgentRun.kind.in_(("tailoring", "tailoring_external", "resume_import")))
    elif kind:
        filters.append(AgentRun.kind == kind)
    if status == "active":
        filters.append(AgentRun.status.in_(("queued", "running")))
    elif status:
        filters.append(AgentRun.status == status)
    rows = db.execute(
        select(
            AgentRun.id,
            AgentRun.kind,
            AgentRun.status,
            AgentRun.company,
            AgentRun.role_title,
            AgentRun.job_url,
            AgentRun.error,
            AgentRun.created_at,
            AgentRun.updated_at,
        )
        .where(*filters)
        .order_by(desc(AgentRun.created_at))
        .limit(max(1, min(limit, 100)))
    ).all()
    # THE FILENAME'S ROLE PART, decided here because the browser builds the
    # name for two of its four downloads and cannot see the person's other
    # applications, which is what keeps two resumes for one company apart.
    roles = role_parts_for_runs(db, user.id, [str(row.id) for row in rows])
    return {"runs": [{**serialize_run_summary(row), "file_role": roles.get(str(row.id), "")} for row in rows]}


def _agent_writing_expectations(shape: dict, job_title: str) -> dict:
    """Translate saved Resume Shape controls into actionable output fields.

    The agent has the user's original chat request, which this API cannot see.
    These are defaults when that request is silent, not server-enforced content
    rules; only the renderer, schema and page budget remain hard gates.
    """
    mode = shape["headline_mode"]
    name_headline = {
        "field": "resume.target_title",
        "expected": mode != "none" and (mode != "custom" or bool(shape["custom_headline"])),
        "instruction": {
            "written": "Write a short, source-backed role-and-skills headline beneath the name.",
            "skills_only": (
                "Write only skills from resume.skills.groups[].items beneath the name, separated by ·. "
                "Do not include any job title or role label. The import rejects other text in resume.target_title; "
                "leave it empty if no skills can be listed."
            ),
            "job_title": "Use the target job title as the line beneath the name.",
            "custom": "Use the saved custom line beneath the name if nonempty; otherwise omit it.",
            "none": "No line beneath the name by default.",
        }[mode],
    }
    if mode in ("custom", "job_title"):
        name_headline["text"] = shape["custom_headline"] if mode == "custom" else job_title
    return {
        "priority": "Follow the user's original request; use these saved expectations when it is silent.",
        "sections": {
            "include_in_order": resume_shape.enabled_section_keys(shape),
            "omit_by_default": resume_shape.hidden_section_keys(shape),
            "instruction": (
                "Custom shape: use enabled sections in saved order; omit disabled sections unless requested."
                if shape["mode"] == "custom" else
                "Auto shape: choose relevant sections and their order from the request and job."
            ),
        },
        "name_headline": name_headline,
        "entry_subtitles": {
            "fields": {"experience": "resume.experience[].subtitle",
                       "projects": "resume.projects.items[].subtitle"},
            "expected": shape["entry_headlines"],
            "instruction": "For enabled entry types, write a concise, source-backed stack or scope line beneath each relevant entry title; leave empty when no truthful detail is available.",
        },
    }


@router.get("/resumes/agent-context/{job_id}")
def get_agent_resume_context(
    job_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """One owner-scoped, read-only snapshot for a user-authored agent resume.

    Do not route through the public posting summary: its JD is clipped, and
    an unsaved posting has not been authorized for this user's application.
    """
    job = db.get(JobRecord, job_id)
    if not job or job.user_id != user.id:
        raise HTTPException(status_code=404, detail="Job not found")
    shape = resume_shape.load(db, user.id)
    base = load_base_resume(db, user.id)
    # The structured resume may contain facts hidden from the rendered text.
    # Send it when available, otherwise send the raw uploaded text (which may
    # not have been imported yet). Never send both copies of the same resume.
    if base["resume"] and not base["needs_import"]:
        base_resume = {"structured": base["resume"]}
    else:
        base_resume = {"text": current_resume_text(db, user.id)}
    saved_typography = resume_shape.selected_layout(shape)
    page_limit = resume_shape.max_pages(shape)
    capacity = capacity_for_layout(saved_typography)
    return {
        "job": {"job_id": job.id, "posting_id": job.posting_id,
                "title": job.title, "company": job.company, "location": job.location,
                "url": job.url, "salary_text": job.salary_text,
                "description": job.description or ""},
        "base_resume": base_resume,
        "resume_preferences": {
            "chosen": resume_shape.is_chosen(shape),
            "mode": shape["mode"],
            "max_pages": page_limit,
            "saved_typography": saved_typography,
            "page_capacity": {
                **capacity,
                "body_lines_at_page_limit": capacity["lines_per_page"] * page_limit,
                "approximate_body_characters_at_page_limit": (
                    capacity["lines_per_page"] * capacity["characters_per_line"] * page_limit
                ),
                "note": (
                    "Estimate at saved typography, not a safe content limit: headings and "
                    "gaps use space; the rendered fit check decides acceptance."
                ),
            },
            "typography_bounds": resume_shape.layout_vocabulary(),
            "sections": shape["sections"],
            "section_order": resume_shape.enabled_section_keys(shape),
            "headline_mode": shape["headline_mode"],
            "custom_headline": shape["custom_headline"],
            "entry_headlines": shape["entry_headlines"],
            "writing_expectations": _agent_writing_expectations(shape, job.title),
            "rendering_note": (
                "The user's original request controls the agent's content, headline, sections and order. "
                "Saved section shape is a fallback only; Skills only headline mode is enforced on import. "
                "Imports hold chosen typography fixed, auto-fit when no shape was chosen, "
                "and reject over-limit drafts."
            ),
        },
    }


@router.post("/resumes/agent-import")
def import_agent_resume(
    payload: AgentResumeImport,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Store a user-agent-authored document without model work or tailoring stages.

    Saved automatically: no approval step. Only the page-limit fit gate and the
    format checks decide whether it is accepted.
    """
    from app.services.resumes.agent_import import save_agent_authored_resume

    run_id, created = save_agent_authored_resume(db, user, payload.job_id, payload.resume,
                                                 allow_sparse=payload.allow_sparse)
    return {"run_id": run_id, "job_id": payload.job_id, "saved": True,
            "created": created, "status": "completed"}


@router.post("/runs/external/start")
def start_external_run(
    payload: ExternalJobStart,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Opt-in MCP executor: no worker claim or backend model call."""
    from app.services.career_tools import start_agent_tailoring_for_job
    from app.services.integrations import external_tailoring
    from app.services.metering.pricing import ai_ready

    if payload.allow_backend_fallback and not ai_ready():
        raise HTTPException(
            status_code=409,
            detail="SwiftFit has no AI provider of its own to fall back to. Start again without allow_backend_fallback.",
        )
    result = start_agent_tailoring_for_job(
        db, user, payload.job_id, merged_llm_config(db, user.id, {}),
        allow_backend_fallback=payload.allow_backend_fallback,
    )
    db.expire_all()
    # A second OAuth assistant can start for the same job without knowing the
    # previous assistant's run ID. On reuse it must receive the whole current
    # prompt, not references into the previous assistant's conversation.
    view = (external_tailoring.read if result["started"] else external_tailoring.resume)(db, result["run_id"], user.id)
    return {**view, "job_id": payload.job_id}


@router.post("/runs/external/manual")
def start_external_manual_run(
    payload: AgentRunCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """An agent-executed run for a job link plus its original posting text.

    Saves the job exactly as the web app's link route does (corpus matching,
    paste parsing, stage promotion, the ranking signal) — only the run differs.
    """
    from app.services.career_tools import JobLinkUnreadable, start_tailoring_for_link
    from app.services.integrations import external_tailoring
    pass

    if payload.base_resume and payload.base_resume.strip() != current_resume_text(db, user.id).strip():
        # Never silently replace the person's saved resume from an assistant.
        raise HTTPException(status_code=400, detail="Save the base resume before agent-driven tailoring")
    try:
        result = start_tailoring_for_link(
            db, user, payload.job_url, merged_llm_config(db, user.id, {}),
            description=payload.job_description or "", title=payload.role_title, company=payload.company,
            executor="agent",
        )
    except JobLinkUnreadable as exc:
        raise HTTPException(status_code=422, detail=f"We couldn't read that page — {exc}. Supply the posting text.") from exc
    job = result.get("job") or {}
    if result.get("started", True):
        db.commit()
    db.expire_all()
    return {
        **(external_tailoring.read if result["started"] else external_tailoring.resume)(db, result["run_id"], user.id),
        "job_id": str(job.get("id") or ""),
        "known": bool(result.get("known")),
        "description_source": result.get("description_source"),
    }


@router.get("/runs/{run_id}/external")
def external_step(run_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    from app.services.integrations import external_tailoring
    return external_tailoring.resume(db, run_id, user.id)


@router.post("/runs/{run_id}/external/heartbeat")
def heartbeat_external_step(
    run_id: str,
    payload: ExternalStageHeartbeat,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Renew the current stage's idle window while the assistant keeps working."""
    from app.services.integrations import external_tailoring
    return external_tailoring.heartbeat(db, run_id, user.id, payload.version)


@router.post("/runs/{run_id}/external")
def submit_external_step(
    run_id: str,
    payload: ExternalStageAnswer,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    from app.services.integrations import external_tailoring
    return external_tailoring.submit(db, run_id, user.id, payload.version, payload.output)


@router.post("/runs")
def create_run(
    payload: AgentRunCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    if not payload.base_resume:
        payload.base_resume = current_resume_text(db, user.id)
    elif payload.base_resume.strip() != current_resume_text(db, user.id).strip():
        # THE PASTED RESUME IS THE RESUME. A run started with an explicit
        # base_resume that differs from the stored one means the user pasted
        # a newer resume here; making it the stored base means every later
        # run and surface sees the same text instead of silently reverting.
        save_resume_source(db, user.id, payload.base_resume)
    payload.llm_config = merged_llm_config(db, user.id, payload.llm_config)
    if not payload.base_resume or len(payload.base_resume.strip()) < 80:
        raise HTTPException(status_code=400, detail="Base resume is required")
    if not payload.job_description or len(payload.job_description.strip()) < 80:
        raise HTTPException(status_code=400, detail="Job description is required")
    result, _run_payload = start_tailoring_for_manual_jd(db, user, payload, payload.llm_config)
    return get_run(result["run_id"], user=user, db=db)


@router.post("/runs/start")
def start_run(
    payload: AgentRunCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    if not payload.base_resume:
        payload.base_resume = current_resume_text(db, user.id)
    elif payload.base_resume.strip() != current_resume_text(db, user.id).strip():
        # THE PASTED RESUME IS THE RESUME — same reasoning as /runs above.
        save_resume_source(db, user.id, payload.base_resume)
    payload.llm_config = merged_llm_config(db, user.id, payload.llm_config)
    if not payload.base_resume or len(payload.base_resume.strip()) < 80:
        raise HTTPException(status_code=400, detail="Base resume is required")
    if not payload.job_description or len(payload.job_description.strip()) < 80:
        raise HTTPException(status_code=400, detail="Job description is required")
    result, _run_payload = start_tailoring_for_manual_jd(db, user, payload, payload.llm_config)
    run = db.get(AgentRun, result["run_id"])
    return {**serialize_run_summary(run), "application": result["application"]}


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:

    run = db.get(AgentRun, run_id)
    if not run or run.user_id != user.id:
        raise HTTPException(status_code=404, detail="Run not found")

    # CANCEL IS A FENCED TRANSITION. A queued run is cancelled outright; a
    # running run gets the flag and its owning worker commits the terminal
    # status (a cancel must not race a `completed`). A run already terminal is
    # untouched, so a late cancel never flips `completed` back to `cancelled`.
    from app.services.runs import run_state

    if run.status in {"completed", "failed", "cancelled"}:
        return serialize_run_summary(run)
    run_state.request_cancel(db, run_id)
    db.expire_all()
    run = db.get(AgentRun, run_id)
    return serialize_run_summary(run)


@router.get("/runs/{run_id}/status")
def get_run_status(
    run_id: str,
    include_result: bool = True,
    after_sequence: int = 0,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:

    columns = [
        AgentRun.id,
        AgentRun.kind,
        AgentRun.status,
        AgentRun.company,
        AgentRun.role_title,
        AgentRun.job_url,
        AgentRun.error,
        AgentRun.result.isnot(None).label("has_result"),
        # THREE FIELDS PROJECTED OUT OF THE RESULT, rather than the result
        # itself. These are the only ones a POLL needs, and the poll runs every
        # few seconds per user with a build in flight: asking for the whole
        # `result` also ran `hydrate_agent_result` on every one of them, which
        # loads postings to serialise a payload the client discards until the
        # run is done. Reading two booleans and an int out of the JSON column
        # costs nothing and lets the client pass `include_result=false`
        # throughout.
        AgentRun.result["corpus_ready"].as_boolean().label("corpus_ready"),
        AgentRun.result["first_result_ready"].as_boolean().label("first_result_ready"),
        AgentRun.result["publish_seq"].as_integer().label("publish_seq"),
        AgentRun.created_at,
        AgentRun.updated_at,
    ]
    if include_result:
        columns.append(AgentRun.result)
    row = db.execute(
        select(
            *columns,
            Application.job_id.label("job_id"),
            Application.status.label("application_status"),
        )
        # LEFT, because the run is the thing being asked for. A run whose
        # application has since been deleted must still return its resume
        # rather than 404 — it only loses the controls that need a job id.
        .outerjoin(
            Application,
            (Application.tailored_run_id == AgentRun.id)
            & (Application.user_id == AgentRun.user_id),
        )
        .where(AgentRun.id == run_id, AgentRun.user_id == user.id)
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Run not found")
    event_query = (
        select(
            AgentEvent.sequence,
            AgentEvent.agent,
            AgentEvent.status,
            AgentEvent.message,
            AgentEvent.data,
            AgentEvent.created_at,
        )
        .where(AgentEvent.run_id == run_id)
        .order_by(AgentEvent.sequence)
    )
    if after_sequence > 0:
        event_query = event_query.where(AgentEvent.sequence > after_sequence)
    events = db.execute(event_query).all()
    data = serialize_run_summary(row)
    if data.get("result"):
        result = dict(data["result"])
        result.setdefault("run_id", row.id)
        result.setdefault("kind", row.kind)
        data["result"] = hydrate_agent_result(db, user.id, result)
    data["events"] = [
        {
            "sequence": event.sequence,
            "agent": event.agent,
            "status": event.status,
            "message": event.message,
            "data": event.data or {},
            "created_at": event.created_at.isoformat() if event.created_at else "",
        }
        for event in events
    ]
    data["events_after"] = max(
        [max(0, after_sequence), *(int(event.sequence) for event in events)]
    )
    # So a client that names the file itself (the assistant connector) names
    # it the way the download routes do.
    data["file_role"] = role_part_for_run(db, user.id, run_id)
    return data


def application_link(db: Session, user_id: int, run_id: str) -> dict[str, str]:
    """The saved job this run's resume was written for, and its stage.

    THE RUN DETAIL AND THE STATUS POLL HAVE TO AGREE ABOUT THIS. `get_run_status`
    gets these two off a LEFT JOIN in its own select; `get_run` had no
    equivalent, so the same run described by the two endpoints differed by two
    keys — and the client caches both under one key.

    That is not a cosmetic difference. Every mutation on this page (save the
    resume, save the layout, save the LaTeX, revise) answers with `get_run`,
    and the tailor page writes the response straight over its run-detail cache.
    So editing the document blanked `job_id`, and "Mark as applied" — the whole
    point of being on that page — disappeared until a refetch put it back.

    An empty pair is a real answer, not a miss: a run whose application was
    deleted keeps its resume and loses only the controls that need a job.
    """

    row = db.execute(
        select(Application.job_id, Application.status)
        .where(Application.tailored_run_id == run_id, Application.user_id == user_id)
    ).first()
    if row is None:
        return {"job_id": "", "application_status": ""}
    return {"job_id": row.job_id or "", "application_status": row.status or ""}


@router.get("/runs/{run_id}")
def get_run(
    run_id: str,
    include_artifacts: bool = True,
    include_event_data: bool = True,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    run = db.get(AgentRun, run_id)
    if not run or run.user_id != user.id:
        raise HTTPException(status_code=404, detail="Run not found")
    events = db.scalars(select(AgentEvent).where(AgentEvent.run_id == run.id).order_by(AgentEvent.sequence)).all()
    data = serialize_run(run)
    # Same keys the status poll carries; see `application_link` for what went
    # wrong while only one of the two endpoints had them. Every mutation on the
    # Tailor page answers with this, so a key missing here goes BLANK there.
    data.update(application_link(db, user.id, run.id))
    data["file_role"] = role_part_for_run(db, user.id, run.id)
    if data.get("result"):
        result = dict(data["result"])
        result.setdefault("run_id", run.id)
        result.setdefault("kind", run.kind)
        data["result"] = hydrate_agent_result(db, user.id, result)
    data["events"] = [
        {
            "sequence": event.sequence,
            "agent": event.agent,
            "status": event.status,
            "message": event.message,
            "data": event.data if include_event_data else {},
            "created_at": event.created_at.isoformat() if event.created_at else "",
        }
        for event in events
    ]
    if include_artifacts:
        artifacts = db.scalars(select(AgentArtifact).where(AgentArtifact.run_id == run.id).order_by(AgentArtifact.name)).all()
        data["artifacts"] = [
            {
                "name": artifact.name,
                "kind": artifact.kind,
                "data": artifact.data,
                "created_at": artifact.created_at.isoformat() if artifact.created_at else "",
            }
            for artifact in artifacts
        ]
    else:
        data["artifacts"] = []
    return data


@router.post("/runs/{run_id}/revise")
def revise_run(run_id: str, payload: ResumeRevisionRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:

    config = merged_llm_config(db, user.id, payload.llm_config)
    revise_resume(db, user, run_id, payload.feedback, config)
    return get_run(run_id, include_artifacts=False, include_event_data=False, user=user, db=db)


@router.post("/runs/{run_id}/layout")
def layout_run(run_id: str, payload: ResumeLayoutRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:

    relayout_resume(
        db,
        user,
        run_id,
        payload.section_order,
        payload.hidden_sections,
        payload.margin_vertical_in,
        payload.margin_horizontal_in,
        payload.font_size_pt,
        payload.line_spacing,
        payload.preserve_latex,
        payload.fit,
    )
    return get_run(run_id, include_artifacts=False, include_event_data=False, user=user, db=db)


def _renderable_run(
    run_id: str, user: User, db: Session, *, draft: dict | None = None
) -> tuple[dict, dict, str]:

    run = db.get(AgentRun, run_id)
    if not run or run.user_id != user.id:
        raise HTTPException(status_code=404, detail="Run not found")
    if not run.result:
        raise HTTPException(status_code=400, detail="This run has no tailored resume yet.")
    if bool((run.result or {}).get("manual_latex_saved")):
        raise HTTPException(
            status_code=409,
            detail=(
                "This resume has hand-edited LaTeX, which is compiled in the browser. "
                "Revert to the builder to get a server-rendered PDF."
            ),
        )

    # `draft` is for a caller that has already read it for many runs at once
    # (the data export); it saves one query per run, and nothing else changes.
    structured = draft if draft is not None else _structured_draft(db, run.id)
    if structured is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "This resume has no structured content to render from — it was tailored "
                "before the field editor existed. Re-tailor it to get a PDF."
            ),
        )

    # DERIVED HERE, for the same reason the shared failure modes above are
    # decided here: a download is the LAST place a stale layout can be caught,
    # and it is the one place the reader treats as final.
    #
    # FROM THE RUN'S OWN WORK ORDER, NOT THE ACCOUNT'S LATEST SETTINGS. This
    # used to read `resume_shape.load(db, run.user_id)`, so every download
    # inherited whatever the last door happened to write — a page budget
    # changed after this resume was written re-fit a document the reader had
    # already been given. `AgentRun.input["resume_shape"]` is the shape this
    # run was queued with; a run from before that snapshot existed falls back
    # to the published defaults and to the budget its own result recorded,
    # never to the account's current answer.
    budget = resume_shape.max_pages(resume_shape.for_run(run.input, run.result))
    resolved = layout_policy.for_document(structured, (run.result or {}).get("layout"), max_pages=budget)
    return structured, layout_policy.render_args(resolved), str(run.company or "")


def render_run_resume_text(db: Session, user: User, run_id: str, limit: int) -> tuple[str, bool]:
    """The tailored resume for one run as plain text, clipped to `limit`.

    The same text `/resume.txt` serves, callable in-process. The download
    endpoints and the outside-agent adapter both need the document itself rather
    than a URL to it, and both go through `_renderable_run` so all three agree
    about which runs are renderable and which are errors.

    Returns `(text, truncated)`. `truncated` is about the CLIP, not the
    document: a caller that promised its reader the whole resume can say
    honestly whether it has it.

    RAISES `HTTPException` for every unrenderable run — unfinished, hand-edited
    LaTeX, or predating the field editor — because that is what the shared helper
    decides, and a second opinion about it here is how these surfaces drifted
    apart before. A caller that needs a message rather than an exception catches
    it.
    """

    structured, layout, _company = _renderable_run(run_id, user, db)
    text = render_resume_text(
        structured,
        section_order=layout.get("section_order"),
        hidden_sections=layout.get("hidden_sections"),
    )
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def _document_name(structured: dict) -> str:
    # Legacy final_resume artifacts wrap the document in a `resume` key.
    body = structured.get("resume") if isinstance(structured.get("resume"), dict) else structured
    return str(body.get("name") or "")


def render_run_resume_pdf(
    db: Session, user: User, run_id: str
) -> tuple[bytes, str, str]:
    """The tailored resume as a PDF, plus the name and company to file it under.

    The bytes and the metadata come out together on purpose: the filename is
    built from the same document the bytes were rendered from, and a caller that
    fetched one separately could name the file for a resume it is not.

    RAISES `HTTPException` for every unrenderable run, via `_renderable_run` —
    unfinished, hand-edited LaTeX, or predating the field editor. See
    `render_run_resume_text` for why that decision is not repeated here.
    """

    structured, layout, company = _renderable_run(run_id, user, db)
    pdf = render_resume_pdf(
        structured, **layout, title=_document_name(structured) or "Resume"
    )
    return pdf, _document_name(structured), company


@router.get("/runs/{run_id}/resume-template.tex")
def get_run_template_latex(
    run_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> dict:
    """This run's resume inside the user's own LaTeX template, for browser compile.

    No server TeX exists, so this returns source; the browser compiles it and
    reports errors and page count. Without a saved template this is a 404 and
    the default renderer remains the only path; there is no silent fallback.
    """
    from app.models.tables import AdminSetting
    from app.services.resumes.tailoring.rendering import latex_template

    row = db.get(AdminSetting, latex_template.setting_key(user.id))
    template = str((row.value or {}).get("template") or "") if row else ""
    if not template:
        raise HTTPException(status_code=404, detail="No LaTeX template saved.")
    structured, layout, company = _renderable_run(run_id, user, db)
    try:
        latex = latex_template.render(template, structured, **layout)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    run = db.get(AgentRun, run_id)
    budget = resume_shape.max_pages(resume_shape.for_run(run.input, run.result))
    return {"latex": latex, "max_pages": budget, "name": _document_name(structured), "company": company}


def _pdf_response(pdf: bytes, full_name: str, company: str, disposition: str, role: str = "") -> Response:
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition(disposition, full_name, company, "pdf", role),
            # PRIVATE, and never shared. This is one person's resume; a proxy
            # or CDN holding it is a disclosure, not an optimisation. It matters
            # more on the agent API, where the caller is not a browser at all.
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/runs/{run_id}/resume.pdf")
def get_run_pdf(
    run_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:

    pdf, full_name, company = render_run_resume_pdf(db, user, run_id)
    # `inline` so the preview iframe renders it in place; the filename is what a
    # browser offers when the reader does choose to save. NAMED FOR THE
    # APPLICATION, because twenty of these land in one downloads folder and
    # "resume (7).pdf" identifies none of them. The role part is what keeps two
    # resumes for one company apart; see `download_names`.
    return _pdf_response(pdf, full_name, company, "inline", role_part_for_run(db, user.id, run_id))


@router.get("/runs/{run_id}/resume.docx")
def get_run_docx(
    run_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:

    structured, layout, company = _renderable_run(run_id, user, db)
    data = render_resume_docx(structured, **layout)
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": content_disposition(
                "attachment", _document_name(structured), company, "docx",
                role_part_for_run(db, user.id, run_id),
            ),
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/runs/{run_id}/resume.txt")
def get_run_text(
    run_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """The tailored resume as plain text, for pasting into an employer's form.

    THE LAST STEP OF AN APPLICATION IS OFTEN A TEXTAREA, not an upload, and
    until now the only way to fill one was to open the PDF and drag-select it —
    which picks up the page furniture, loses the bullets, and reorders the
    two-column header on some viewers. `render_resume_text` walks the same
    document plan the PDF and the .docx are set from, so what lands in the form
    is the same document, in the same order, with the sections the reader hid
    still hidden.

    It goes through `_renderable_run` rather than reading `run.result` itself
    so that ownership, an unfinished run, a hand-edited LaTeX run and the
    layout resolution are all decided in the one place the other two downloads
    decide them. A fourth opinion about which of those is an error is exactly
    how the download surfaces drifted apart before.
    """

    structured, layout, company = _renderable_run(run_id, user, db)
    # Margins, font size and line spacing are page geometry and mean nothing to
    # a text file; `render_resume_text` takes the two arguments that change
    # what the document SAYS rather than how it is set.
    text = render_resume_text(
        structured,
        section_order=layout.get("section_order"),
        hidden_sections=layout.get("hidden_sections"),
    )
    return Response(
        content=text.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={
            # `attachment` so the browser fallback saves a file rather than
            # replacing the app with a wall of text — the clipboard is the
            # primary path and this is what happens when it is refused.
            "Content-Disposition": content_disposition(
                "attachment", str(structured.get("name") or ""), company, "txt",
                role_part_for_run(db, user.id, run_id),
            ),
            # One person's resume. See `get_run_pdf`.
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/runs/{run_id}/latex")
def save_latex_run(run_id: str, payload: ResumeLatexSaveRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:

    save_latex_edits(db, user, run_id, payload.latex, autosave=payload.autosave)
    return get_run(run_id, include_artifacts=False, include_event_data=False, user=user, db=db)


@router.get("/runs/{run_id}/resume/fields")
def get_resume_run_fields(
    run_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> dict:
    run = db.get(AgentRun, run_id)
    if not run or run.user_id != user.id:
        raise HTTPException(status_code=404, detail="Run not found")
    if run.status != "completed":
        raise HTTPException(status_code=400, detail="This run has no finished tailored resume yet.")
    draft = _structured_draft(db, run_id)
    body = draft.get("resume") if isinstance(draft, dict) and isinstance(draft.get("resume"), dict) else draft
    if not isinstance(body, dict) or not isinstance(body.get("name"), str):
        raise HTTPException(status_code=400, detail="This resume has no structured content to edit. Re-tailor it first.")
    return {"resume": body}


@router.post("/runs/{run_id}/resume/replace-text")
def replace_resume_run_text(
    run_id: str, payload: ResumeTextReplaceRequest,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> dict:
    replace_resume_text(db, user, run_id, payload.old_text, payload.new_text)
    return get_run(run_id, include_artifacts=False, include_event_data=False, user=user, db=db)


@router.post("/runs/{run_id}/resume")
def save_resume_run(run_id: str, payload: ResumeContentSaveRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:

    save_resume_content(db, user, run_id, payload.resume)
    return get_run(run_id, include_artifacts=False, include_event_data=False, user=user, db=db)
