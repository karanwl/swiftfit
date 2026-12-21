"""The writer-stage acceptance gate for agent-executed (MCP) tailoring runs.

WHY THE FIRST DRAFT WAS SHORT, measured on 2026-10-17. Three agentic runs for
three different jobs (Justworks 860e97c4, Affirm cc226278, Fellow d856957a)
were started within three seconds of each other by the same connected
assistant. Their writer answers were WORD-FOR-WORD IDENTICAL: the same three
SwiftFit bullets and the same three Aesop bullets, on all three jobs, each
written in under a minute. The planner answers beside them carried placeholder
evidence ("Resume evidence in employment and project entries") and an empty
term map. The assistant wrote one generic draft and submitted it to every run.

Nothing checked for that. The execution manifest asks only whether each kept
entry is PRESENT with some substance, and the writer prompt states no number
anywhere (only "relative depth preference: standard" and "no minimum bullet
count is prescribed"), so three bullets per role passed every gate and every
later pass started from a page at 56%.

So on agentic runs only, the writer's answer must:
  - meet the source-bounded depth floors (`prompts.agentic_depth_floors`), and
  - not be another job's draft resubmitted (most of its bullets identical to a
    draft this account already submitted for a different job).
A failing answer is sent back once or twice with a specific correction, through
the same re-issue path every graph rejection uses. After that the answer is
accepted as it stands, so a stubborn assistant cannot loop the run to its
stage-version cap, and the later fill and gate passes still see it.

THE DECISION IS RECORDED, so it is stable across replays: the graph is replayed
from the top after every later answer, and a draft accepted once must not be
rejected by a replay that now sees a sibling's newer draft.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select

from app.models.tables import AgentArtifact, AgentRun, AgentRunCheckpoint
from app.services.resumes.tailoring.stages import layout as _layout

logger = logging.getLogger(__name__)

WRITER_AGENT = "plan_and_write_tailored_resume"
GATE_ARTIFACT = "agentic_writer_gate"
MAX_WRITER_GATE_REJECTIONS = 2
#: A draft whose bullets are at least this share identical to another job's
#: draft is that draft resubmitted, not a tailoring of this job.
DUPLICATE_SHARE = 0.6
DUPLICATE_MIN_BULLETS = 3
DUPLICATE_LOOKBACK = timedelta(days=7)
EXTERNAL_KIND = "tailoring_external"


def _key(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"\*\*(.+?)\*\*", r"\1", str(text or "")).lower()).strip()


def _resume(document: dict[str, Any]) -> dict[str, Any]:
    inner = document.get("resume") if isinstance(document, dict) else None
    return inner if isinstance(inner, dict) else (document or {})


def _projects(resume: dict[str, Any]) -> list[dict[str, Any]]:
    projects = resume.get("projects")
    items = projects.get("items") if isinstance(projects, dict) else projects
    found = [item for item in (items or []) if isinstance(item, dict)]
    for section in (resume.get("additional_sections") or []) + (resume.get("extra_sections") or []):
        if isinstance(section, dict) and str(section.get("heading") or "").strip().lower() == "projects":
            found += [
                {"name": item.get("title") or item.get("name"), "bullets": item.get("bullets")}
                for item in (section.get("items") or []) if isinstance(item, dict)
            ]
    return found


def draft_bullets(document: dict[str, Any]) -> list[str]:
    """Every role and project bullet on a draft, in either document shape."""

    resume = _resume(document)
    bullets: list[str] = []
    for role in resume.get("experience") or []:
        if isinstance(role, dict):
            bullets += [str(b) for b in (role.get("bullets") or []) if str(b or "").strip()]
    for project in _projects(resume):
        bullets += [str(b) for b in (project.get("bullets") or []) if str(b or "").strip()]
    return bullets


def short_entries(draft: dict[str, Any], floors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Floor entries the draft carries fewer bullets for than its floor."""

    resume = _resume(draft)
    roles = [r for r in (resume.get("experience") or []) if isinstance(r, dict)]
    projects = _projects(resume)
    short: list[dict[str, Any]] = []
    for floor in floors:
        name = _key(floor["name"])
        def names(row: dict[str, Any], field: str) -> bool:
            other = _key(row.get(field))
            return bool(name and other) and (name in other or other in name)
        rows = [r for r in roles if names(r, "company")] if floor["kind"] == "role" else [
            p for p in projects if names(p, "name")
        ]
        have = max((len([b for b in (row.get("bullets") or []) if str(b or "").strip()]) for row in rows), default=0)
        if have < floor["floor"]:
            short.append({**floor, "have": have})
    return short


def duplicate_share(mine: list[str], theirs: list[str]) -> float:
    mine_keys = [_key(b) for b in mine if _key(b)]
    if not mine_keys:
        return 0.0
    their_keys = {_key(b) for b in theirs if _key(b)}
    return sum(1 for key in mine_keys if key in their_keys) / len(mine_keys)


def _resubmitted_from(runtime: Any, draft: dict[str, Any], key: str) -> dict[str, Any] | None:
    """Another job's draft, already submitted by this account, that this one copies."""

    mine = draft_bullets(draft)
    if len(mine) < DUPLICATE_MIN_BULLETS:
        return None
    with _layout.SessionLocal() as session:
        run = session.get(AgentRun, runtime.run_id)
        if run is None:
            return None
        answered_at = session.scalar(select(AgentRunCheckpoint.created_at).where(
            AgentRunCheckpoint.run_id == runtime.run_id, AgentRunCheckpoint.step_key == key,
        ))
        # Only drafts that EXISTED when this answer was submitted: a sibling's
        # later draft must never turn an accepted answer into a rejected one.
        cutoff = answered_at or datetime.now(timezone.utc)
        rows = session.execute(
            select(AgentRun.id, AgentRun.company, AgentRun.role_title, AgentRun.job_url, AgentArtifact.data)
            .join(AgentArtifact, AgentArtifact.run_id == AgentRun.id)
            .where(
                AgentRun.user_id == run.user_id,
                AgentRun.id != run.id,
                AgentRun.kind == EXTERNAL_KIND,
                AgentRun.created_at >= cutoff - DUPLICATE_LOOKBACK,
                AgentArtifact.name == "draft_resume",
                AgentArtifact.created_at <= cutoff,
            )
        ).all()
        this_job = (_key(run.company), _key(run.role_title), (run.job_url or "").strip())
    for other_id, company, role_title, job_url, data in rows:
        if (_key(company), _key(role_title), (job_url or "").strip()) == this_job:
            continue   # the same job tailored again may legitimately converge
        share = duplicate_share(mine, draft_bullets(data or {}))
        if share >= DUPLICATE_SHARE:
            return {"run_id": other_id, "company": company or "", "role_title": role_title or "", "share": share}
    return None


def _feedback(short: list[dict[str, Any]], duplicate: dict[str, Any] | None) -> str:
    parts = ["The resume_writer answer was not accepted. Rewrite the COMPLETE resume for THIS job and submit this stage again."]
    if duplicate:
        parts.append(
            f"{duplicate['share']:.0%} of its bullets are identical to the draft you submitted for "
            f"{duplicate['role_title'] or 'another role'} at {duplicate['company'] or 'another company'}. "
            "Every run is a different job: read this stage's job description, fixed_job_intent and "
            "fixed_positioning_plan, and select and frame the source evidence for this posting."
        )
    if short:
        listed = "; ".join(
            f"{entry['name']} has {entry['have']}, needs at least {entry['floor']} "
            f"(the original resume states {entry['source_bullets']})"
            for entry in short
        )
        parts.append(
            f"Entries below this run's minimum depth: {listed}. Choose the strongest distinct source "
            "bullets for this job for each, rewritten faithfully; never invent, merge, split or repeat a claim."
        )
    return " ".join(parts)


def enforce(
    runtime: Any,
    state: dict[str, Any],
    draft: dict[str, Any],
    plan: dict[str, Any] | None,
    stable_prefix: str,
    variable_suffix: str,
) -> None:
    """Reject a thin or resubmitted writer answer on an agentic run, at most twice."""

    if not getattr(runtime, "external_executor", False):
        return
    from app.services.resumes.tailoring.prompts.prompts import agentic_depth_floors
    from app.services.resumes.tailoring.stages.layout import RetryableTailoringStageError

    key = runtime._cached_call_plan(WRITER_AGENT, stable_prefix, variable_suffix)["key"]
    with _layout.SessionLocal() as session:
        row = session.scalar(select(AgentArtifact.data).where(
            AgentArtifact.run_id == runtime.run_id, AgentArtifact.name == GATE_ARTIFACT,
        ))
    record: dict[str, Any] = dict(row or {})
    accepted = list(record.get("accepted") or [])
    if key in accepted:
        return
    floors = agentic_depth_floors(
        state.get("base_resume") or "", plan, getattr(runtime, "shape", None),
    )
    short = short_entries(draft, floors)
    try:
        duplicate = _resubmitted_from(runtime, draft, key)
    except Exception:   # a lookup problem must never fail the run
        logger.warning("pipeline.agentic_gate.duplicate_lookup_failed run_id=%s", runtime.run_id, exc_info=True)
        duplicate = None
    rejections = int(record.get("rejections") or 0)
    findings = {"short": short, "duplicate_of": duplicate}
    if (short or duplicate) and rejections < MAX_WRITER_GATE_REJECTIONS:
        record.update({"rejections": rejections + 1, "last_rejected": findings})
        runtime.artifact(GATE_ARTIFACT, record)
        reason = "draft_resubmitted_from_another_job" if duplicate else "draft_below_depth_floor"
        runtime.event(
            WRITER_AGENT, "warning",
            (
                f"Writer answer copies the draft submitted for {duplicate['company'] or 'another job'}; sending it back"
                if duplicate else
                f"Writer answer is below this run's minimum depth on {len(short)} entr(y/ies); sending it back"
            ),
            findings,
        )
        raise RetryableTailoringStageError(WRITER_AGENT, reason, feedback=_feedback(short, duplicate))
    record.update({
        "accepted": accepted + [key],
        "accepted_with_findings": bool(short or duplicate),
        "last_accepted": findings,
    })
    runtime.artifact(GATE_ARTIFACT, record)
    if short or duplicate:
        runtime.event(
            WRITER_AGENT, "warning",
            f"Writer answer still misses this run's checks after {rejections} correction(s); continuing with it",
            findings,
        )
