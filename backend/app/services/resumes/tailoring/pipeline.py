
from __future__ import annotations

import json
import logging
import pathlib
import re
import uuid
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Any, TypedDict

from fastapi import HTTPException
from langgraph.graph import END, START, StateGraph
from sqlalchemy import func, select
from sqlalchemy import update as sa_update
from sqlalchemy.orm import Session

from app.core.mcp_registry import mcp_servers_from_config
from app.db import SessionLocal
from app.models.tables import FINAL_RESUME_ARTIFACT, AgentRun, User, UserSettings
from app.services.jobs.jd_sections import clean_for_llm
from app.services.resumes.tailoring.prompts import custom_prompt
from app.services.resumes.tailoring.prompts import selection
from app.services.resumes.tailoring.prompts.prompts import (DEFAULT_TAILORING_PROMPT, build_exact_fit_prompt, build_emphasis_prompt, build_fill_prompt, build_project_restore_prompt, build_job_intent_prompt, build_positioning_audit_prompt, build_positioning_plan_prompt, build_positioning_repair_prompt, build_selection_repair_prompt, build_simple_polish_prompt, build_single_stage_tailoring_prompt, fill_source_evidence, fill_headroom, plan_entry_allocation, plan_entry_priority, polish_length_contract)
from app.services.resumes.tailoring.stages.schema_guard import validate_final_resume
from app.services.resumes.tailoring.stages.coverage_report import build_report as build_coverage_report
from app.services.resumes.tailoring.json_output import format_for_agent
from app.services.resumes.tailoring.rendering import layout_policy
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.rendering.layout_fit import fit_layout, page_verdict
from app.services.resumes.tailoring.prompts.role_title import clean_role_title
from app.services.resumes.tailoring.rendering.rendering import (
    DEFAULT_FONT_SIZE_PT,
    DEFAULT_LINE_SPACING,
    DEFAULT_MARGIN_IN,
    available_sections,
    build_resume_latex,
    normalize_resume_for_latex,
)
from app.schemas import AgentRunCreate
from app.services.jobs import job_intent_cache
from app.services.resumes import resume_shape
from app.services.runs import (
    run_checkpoint,
    run_lanes,
)
from app.services.llm import STRICT_JSON, extract_json, generate_text, resolve_llm_options

logger = logging.getLogger(__name__)
from app.services.resumes.tailoring.stages.layout import (ExternalStagePending, FINAL_OUTPUT_INSTRUCTION, ONE_PAGE_FILL_TARGET, ResumeGraphState, RetryableTailoringStageError, TYPOGRAPHY_SPACING_STEP, TailoringCancelled, WorkflowRuntime, _FIT_MIN_PROJECT_BULLETS, _FIT_MIN_ROLE_BULLETS, _adjust_typography_to_floor, _fit_rank, _initial_json_token_budget, _is_cancelled, _may_cut, _measure, _named_list, _page_gate_failure, _project_plan_assignments, _rendered_fill, _role_match_score, _role_plan_assignments, _steps, _whole_entry_cut_candidates, fit_to_budget)

class ExternalStageFenced(BaseException):
    """An interrupted replay no longer owns its external stage lease."""

def build_prompt(instructions: str, *, schema: str | None = None, sections: dict[str, Any] | None = None) -> str:

    lines = [STRICT_JSON, instructions.strip()]
    if schema:
        lines.extend(["Schema:", schema])
    for heading, value in (sections or {}).items():
        content = value if isinstance(value, str) else json.dumps(value)
        lines.extend(["", f"{heading}:", content])
    return "\n".join(lines)

#: How much of the offending text to put in the log either side of the
#: failure. A column number alone told us nothing about WHAT the model gets
#: wrong; the raw response is not persisted anywhere on the failure path.

def resolve_tailoring_prompt(db: Session, user_id: int) -> str:
    """The user's own prompt ONLY when an admin granted Extended for them.

    Strict accounts always get the built-in rulebook, including accounts that
    saved a prompt before prompts became Extended-only: the text is kept, so
    re-enabling Extended restores it, but it is not executed in Strict.
    """

    if resume_shape.admin_tailoring_mode(db, user_id) != "extended":
        return DEFAULT_TAILORING_PROMPT
    settings_row = db.get(UserSettings, user_id)
    if settings_row and settings_row.tailoring_prompt:
        return settings_row.tailoring_prompt
    return DEFAULT_TAILORING_PROMPT

def resolve_risk_notes(db: Session, user_id: int) -> str:

    from app.services.career_tools import resume_risk_notes_text
    from app.services.resumes.normalized_storage import load_resume_risks
    from app.models.tables import CareerProfile

    profile = db.get(CareerProfile, user_id)
    return resume_risk_notes_text(load_resume_risks(profile)) if profile else ""

def create_agent_run(db: Session, user_id: int, payload: AgentRunCreate) -> AgentRun:

    from app.core.secrets import mask_config_secrets

    stored_input = payload.model_dump()
    if isinstance(stored_input.get("llm_config"), dict):
        stored_input["llm_config"] = mask_config_secrets(stored_input["llm_config"])
    run = AgentRun(
        id=uuid.uuid4().hex,
        kind="tailoring",
        user_id=user_id,
        status="queued",
        company=payload.company,
        role_title=payload.role_title,
        job_url=payload.job_url,
        input=stored_input,
        deadline_at=run_lanes.deadline_at_for("tailoring"),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    from app.services.runs.scheduler import wake_scheduler

    wake_scheduler()
    return run

def supervisor_node(state: ResumeGraphState) -> dict[str, Any]:

    runtime = state["runtime"]
    if _is_cancelled(runtime.run_id):
        raise TailoringCancelled(runtime.run_id)
    runtime.update_run(status="running")
    mcp_servers = mcp_servers_from_config(runtime.llm_config)
    runtime.event(
        "supervisor",
        "started",
        "LangGraph supervisor started the resume run",
        {"graph": "resume_tailoring_graph", "mcp_servers": sorted(mcp_servers.keys())},
    )
    return {"mcp_servers": mcp_servers}

def _declared_contract_types(agent: str) -> dict[str, str]:
    """The top-level JSON type each field of this pass's contract declares.

    The prompt's example JSON is already the source of truth for every pass:
    `json_output` converts it into JSON Schema rather than maintaining a second
    field list. These types are read back from that same conversion, so they
    cannot drift from the contract the prompt states. Reading it is pure and
    provider-independent — it inspects the contract, it does not change what is
    sent to any provider.
    """

    formatted = format_for_agent(agent) or {}
    properties = (formatted.get("schema") or {}).get("properties") or {}
    return {
        key: value["type"]
        for key, value in properties.items()
        if isinstance(value, dict) and isinstance(value.get("type"), str)
    }

#: JSON Schema type -> the Python type name reported to the operator. The two
#: vocabularies are kept together so a message always reads "expected X, got Y".
JOB_INTENT_REQUIRED = (
    "header_title", "role_family", "reader_classification", "primary_function",
    "primary_workflow", "decision_criteria", "ranked_themes",
)

_CONTRACT_TYPE_NAMES = {
    "string": "str",
    "array": "list",
    "object": "dict",
    "boolean": "bool",
    "integer": "int",
    "number": "float",
}

def _matches_declared_contract_type(value: Any, declared: str) -> bool:
    if declared == "string":
        return isinstance(value, str)
    if declared == "array":
        return isinstance(value, list)
    if declared == "object":
        return isinstance(value, dict)
    if declared == "boolean":
        return isinstance(value, bool)
    # bool is a subclass of int in Python, but JSON has no boolean integer: a
    # `true` where the contract declares a number is a wrong shape, not a 1.
    if declared == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if declared == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return True

def _contract_type_mismatches(
    agent: str, contract: dict[str, Any], required: tuple[str, ...]
) -> list[str]:
    """Required fields that are present but carry the wrong declared type.

    Only the top-level declared type is compared. The prompt contract states
    one type per field and no required field is legitimately polymorphic, so a
    value of the wrong type must fail here rather than reach a consumer that
    expects the declared shape. Nothing is coerced or repaired.
    """

    declared_types = _declared_contract_types(agent)
    mismatches: list[str] = []
    for key in required:
        declared = declared_types.get(key)
        if declared is None:
            continue
        value = contract[key]
        if _matches_declared_contract_type(value, declared):
            continue
        mismatches.append(
            f"{key} expected {_CONTRACT_TYPE_NAMES.get(declared, declared)}, got {type(value).__name__}"
        )
    return mismatches

def _required_contract_call(
    runtime: WorkflowRuntime,
    agent: str,
    stable_prefix: str,
    variable_suffix: str,
    *,
    required: tuple[str, ...],
) -> dict[str, Any]:

    try:
        contract = runtime.call_json_cached(agent, stable_prefix, variable_suffix, max_tokens=12000)
    except TailoringCancelled:
        raise
    except Exception as exc:
        logger.exception("pipeline.%s.failed run_id=%s", agent, runtime.run_id)
        runtime.event(
            agent, "retrying",
            f"{agent.replace('_', ' ').title()} could not complete; waiting to retry the tailoring run",
        )
        from app.services.errors import reset_after_seconds

        raise RetryableTailoringStageError(
            agent, "call_failed", reset_after=reset_after_seconds(exc)
        ) from exc
    def _forget_rejected_answer() -> None:
        # The answer was checkpointed when it parsed. A rejected one must not
        # survive into the requeue, or every retry replays it unchanged.
        discard = getattr(runtime, "discard_cached_pass", None)
        if callable(discard):
            discard(agent, stable_prefix, variable_suffix)

    missing = [key for key in required if not contract.get(key)]
    if missing:
        _forget_rejected_answer()
        runtime.event(
            agent, "retrying",
            f"{agent.replace('_', ' ').title()} returned an incomplete contract; waiting to retry",
            {"missing": missing},
        )
        raise RetryableTailoringStageError(agent, "incomplete_contract")
    # A key that is present and truthy can still carry the wrong shape. That is
    # the only shape defense on the non-OpenAI route, where no strict schema is
    # sent, so it is checked here at the seam for every provider.
    mismatched = _contract_type_mismatches(agent, contract, required)
    if mismatched:
        _forget_rejected_answer()
        runtime.event(
            agent, "retrying",
            f"{agent.replace('_', ' ').title()} returned a wrong-shaped contract; waiting to retry",
            {"type_mismatches": mismatched},
        )
        raise RetryableTailoringStageError(
            agent, "incomplete_contract: " + "; ".join(mismatched)
        )
    return contract

from app.services.resumes.tailoring.stages.planning import (CustomPromptContractError, _RESTORABLE_RELEVANCE, _restore_planned_project, _source_project_bullets, enforce_entry_limits, enforce_final_schema, enforce_plan_omissions, enforce_role_plan)

class WriterExecutionUnreachableError(RuntimeError):
    """The writer could not satisfy the execution manifest even after one surgical
    repair.

    Terminal because nothing a retry could change — the plan, manifest, and
    checkpointed writer result are fixed, so a full requeue replays the draft. But this
    is a DOMAIN failure, not an infrastructure/provider outage, so it is a
    distinct error carrying the violations — never an HTTP 502. A model's
    inability to materialise the selected composition is a fact worth observing,
    not a reason to dress the failure up as an unavailable backend.
    """

    stage = "writer_execution"
    reason = "execution_manifest_unsatisfied_after_repair"

    def __init__(self, violations: list[dict[str, Any]]) -> None:
        self.violations = violations
        super().__init__(f"{self.stage}: {self.reason} ({len(violations)} violation(s))")

    def as_payload(self) -> dict[str, Any]:
        return {"stage": self.stage, "reason": self.reason, "violations": self.violations}

def analyze_job_intent_node(state: ResumeGraphState) -> dict[str, Any]:
    """Freeze what the posting hires before candidate history can bias it."""

    runtime = state["runtime"]
    stable_prefix, variable_suffix = build_job_intent_prompt(
        state["job_description"],
        state.get("company", ""),
        state.get("role_title", ""),
    )
    # Candidate-blind work is the one tailoring pass that can be reused safely
    # across users. Bind the cache to the exact prompt, provider, and model; a
    # prompt edit or route change is therefore an automatic miss. Candidate-
    # dependent stages remain scoped to their run checkpoints.
    options_for_agent = getattr(runtime, "_options_for_agent", None)
    opts = options_for_agent("job_intent_analyzer") if callable(options_for_agent) else None
    cache_key = (
        job_intent_cache.key_for(
            opts["provider"],
            opts["model"],
            stable_prefix + variable_suffix + FINAL_OUTPUT_INSTRUCTION,
            base_url=opts.get("base_url") or "",
            reasoning=bool(opts.get("reasoning")),
        )
        if opts and not getattr(runtime, "external_executor", False) else ""
    )
    intent = job_intent_cache.load(cache_key) if cache_key else None
    if intent is not None and (
        any(not intent.get(key) for key in JOB_INTENT_REQUIRED)
        or _contract_type_mismatches("job_intent_analyzer", intent, JOB_INTENT_REQUIRED)
    ):
        intent = None
    if intent is None:
        intent = _required_contract_call(
            runtime,
            "job_intent_analyzer",
            stable_prefix,
            variable_suffix,
            required=JOB_INTENT_REQUIRED,
        )
        if cache_key:
            job_intent_cache.save(cache_key, intent)
    else:
        runtime.event(
            "job_intent_analyzer", "completed",
            "Reusing the candidate-blind analysis for this exact posting",
            {"shared_cache_hit": True},
        )
        logger.info("pipeline.job_intent_cache_hit run_id=%s", runtime.run_id)
    runtime.artifact("job_intent", intent)
    job_analysis = {
        "company": state.get("company", ""),
        "role_title": state.get("role_title", ""),
        "intent": intent,
    }
    return {"job_intent": intent, "job_analysis": job_analysis}

def plan_positioning_node(state: ResumeGraphState) -> dict[str, Any]:
    """Choose the honest bridge to the already-fixed job target."""

    runtime = state["runtime"]
    custom_rules = custom_prompt.normalize(runtime.tailoring_prompt) if custom_prompt.is_custom(runtime.tailoring_prompt) else ""
    stable_prefix, variable_suffix = build_positioning_plan_prompt(
        state["base_resume"],
        state["job_intent"],
        state.get("company", ""),
        state.get("role_title", ""),
        custom_rules,
        risk_notes=getattr(runtime, "risk_notes", ""),
        page_budget=resume_shape.max_pages(getattr(runtime, "shape", None) or resume_shape.default_shape()),
        # THE PLANNER IS WHERE THE ENTRY CAPS HAVE TO LAND FIRST. The writer
        # executes the plan rather than re-deciding it, so a ceiling the
        # planner never saw would reach the page only through the deterministic
        # net — correct, but chosen by the app instead of by the pass that read
        # the whole source against the posting. The run's own snapshot is what
        # is passed: a later account edit may not re-plan a queued run.
        shape=getattr(runtime, "shape", None) or resume_shape.default_shape(),
    )
    plan = _required_contract_call(
        runtime,
        "resume_positioning_planner",
        stable_prefix,
        variable_suffix,
        required=(
            "desired_reader_classification", "functional_identity", "identity_type", "lead_story",
            "evidence", "theme_evidence", "primary_function_support", "primary_function_bridge",
        ),
    )
    # THE EMPLOYMENT SELECTION, and it is not in `required` on purpose. A plan
    # without it leaves the writer to choose — and measured over 78 harness
    # runs the writer chose the source's role count 77 times — but a missing
    # key requeues the whole run, and this was shipped without a live round on
    # the production model to prove it never is. So it degrades to the old
    # behaviour and SAYS SO on the timeline; tighten to `required` once a
    # round on the server route shows the key always comes back.
    role_plan = plan.get("role_plan")
    if not isinstance(role_plan, list) or not any(isinstance(e, dict) and plan_entry_allocation(e) for e in role_plan):
        runtime.event(
            "resume_positioning_planner", "info",
            "Planner returned no role_plan — the writer selects employment roles under the rulebook alone",
        )
        plan = {**plan, "role_plan": []}
    plan, notes = reconcile_positioning_plan(plan)
    for note in notes:
        runtime.event("resume_positioning_planner", "info", note)
    # RESOLVE THE CROSS-SECTION SELECTION ONCE, HERE, so the writer, the lint
    # and the deterministic enforcement all read one authoritative list instead
    # of two per-section lists that were never compared. Stored ON the plan so
    # every downstream pass and the run record see the same answer; it is
    # derived, never re-decided, and a partial/absent ranking degrades to the
    # legacy per-section behaviour without inventing a rank.
    resolved = selection.resolve_selection(plan, getattr(runtime, "shape", None))
    plan = {**plan, "resolved_selection": resolved}
    runtime.artifact("resolved_selection", resolved)
    runtime.artifact("positioning_plan", plan)
    return {"positioning_plan": plan}

#: Where an identity phrase stops being a name and starts being a sentence.
#: Measured over 34 plans (2026-09-16/17): identities averaged 12.9 words, up
#: to 21, and every one past the head phrase was a capability list glued on
#: with one of these.
_IDENTITY_TAIL_RE = re.compile(
    r"\s+(?:who|that|which|with|supporting|building|delivering|bringing|combining|focused|"
    r"specializing|specialising|experienced|skilled|working|applying|using|across|for)\b.*$|\s*[,;:(].*$",
    re.I | re.S,
)
IDENTITY_MAX_WORDS = 8

def reconcile_positioning_plan(plan: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Make the plan a plan the page can follow.

    Two ways the planner's own output contradicted the writer's instructions,
    both found by reading 34 real plans:

    - `functional_identity` came back as a 13-word capability list. The writer
      must open the summary on it and the lint checks that it did, so the
      stacked-noun opening every summary lint then flags was MANDATORY. The
      identity is trimmed to its head noun phrase: everything from the first
      connector ("supporting", "who", "with", a comma) is a sentence, not a
      name.
    - `avoid` listed the very term the identity uses (identity "Junior
      software developer", avoid ["Software Developer"]) in 4 of 34 plans.
      The writer then gets "open on the identity" and "never print that
      term" at once, and ships with both findings. The identity is the
      planner's positive choice, so an `avoid` entry it contains is dropped.

    Both are recorded on the timeline; neither costs a model call.
    """

    notes: list[str] = []
    if not isinstance(plan, dict):
        return plan, notes
    identity = str(plan.get("functional_identity") or "").strip()
    trimmed = _IDENTITY_TAIL_RE.sub("", identity).strip()
    words = trimmed.split()
    if len(words) > IDENTITY_MAX_WORDS:
        trimmed = " ".join(words[:IDENTITY_MAX_WORDS])
    if trimmed and trimmed != identity:
        plan = {**plan, "functional_identity": trimmed}
        notes.append(f'Trimmed the positioning identity to its noun phrase: "{trimmed}" (was {len(identity.split())} words)')
    identity_norm = " ".join(re.findall(r"[a-z0-9]+", (trimmed or identity).lower()))
    avoid = plan.get("avoid")
    if identity_norm and isinstance(avoid, list):
        kept, dropped = [], []
        for term in avoid:
            term_norm = " ".join(re.findall(r"[a-z0-9]+", str(term or "").lower()))
            (dropped if term_norm and f" {term_norm} " in f" {identity_norm} " else kept).append(term)
        if dropped:
            plan = {**plan, "avoid": kept}
            notes.append(
                f"Dropped {dropped} from `avoid`: the plan's own identity uses the term, and the writer "
                f"cannot both open on it and never print it"
            )
    return plan, notes

from app.services.resumes.tailoring.fill import (FILL_MIN_BULLETS, FILL_UNCHANGED_PAGES, MAX_RENDER_CEILING_CUTS, _admit_fill, _apply_positioning_plan, _below_density_floor, _final_fill_candidate, _final_fill_progress, _freeze_certifications, _salvage_proof_bullets, _tighten_to_rendered_ceiling, _trim_fill_to_aim, canonical_section_titles, needs_fill, resume_has_content)

#: The skills headings a parser and a reader both recognise, in the casing the
#: page prints them. Anything else the model writes becomes "Skills".

_BULLET_ISSUE_CODES = {
    "source attribution mismatch": "source_owner_mismatch",
    "lost its source framing": "source_framing_lost",
    "bullet starts with a pasted label": "pasted_label",
    "mixed verb tenses": "tense_collision",
    "clauses are joined with a hyphen": "hyphenated_clause",
    "generic posting filler": "posting_filler",
    "repeated bullet": "duplicate_bullet",
    "result ": "duplicate_result",
}
_CRITICAL_BULLET_CODES = frozenset({
    "source_owner_mismatch", "source_framing_lost", "pasted_label",
    "tense_collision", "hyphenated_clause", "posting_filler",
})

def _bullet_issue_record(finding: str) -> dict[str, str]:
    """Stable code and owner for a legacy human-readable editorial finding."""
    code = next((code for marker, code in _BULLET_ISSUE_CODES.items()
                 if marker in finding), "other_bullet_issue")
    owner = finding.split(":", 1)[0] if finding.startswith(("role ", "project ")) else ""
    return {"code": code, "owner": owner, "message": finding}

from app.services.resumes.tailoring.stages.evidence import (FILL_MIN_ACCEPTED_DENSITY, FILL_WIDE_DENSITY_LOSS, _bullet_editorial_findings, _editorial_regression, _exchange_full_page_evidence, _fill_density_rejected, _final_fill_new_lines, _final_fill_new_skill_items, _final_fill_source_supported, _final_fill_summary_numbers_sourced, _is_generic_screening_term, _lifted_jd_phrase_salvage, _number_forms, _numbers_are_sourced, _phrase_present, _prune_lifted_jd_phrase_skills, measure_fill)

def _introduced_unsourced_numbers(
    before: dict[str, Any], after: dict[str, Any], base_resume: str,
) -> set[str]:
    """Only new, unsourced measurements; never re-litigate an existing draft."""
    from app.services.resumes.tailoring.stages.quality import all_bullets
    from app.services.resumes.tailoring.stages.editorial_safety import source_bullet_records

    # A free-form resume with no recoverable source bullets cannot support an
    # owner-aware negative conclusion. The ordinary source lint still reports
    # unsourced figures; this local admission guard must not discard a usable
    # rewrite on a placeholder or an unparseable source.
    if not source_bullet_records(base_resume):
        return set()

    def numbers(page: dict[str, Any]) -> set[str]:
        resume = page.get("resume") if isinstance(page.get("resume"), dict) else page
        summary = str(resume.get("summary") or "") if isinstance(resume, dict) else ""
        return set().union(*(_number_forms(text) for text in
                             [summary, *(bullet for _owner, bullet in all_bullets(page))]))

    return (numbers(after) - numbers(before)) - _number_forms(base_resume)

def _editorial_revision_accepted(
    before: dict[str, Any], after: dict[str, Any], base_resume: str,
) -> bool:
    """A local rewrite may improve prose, never trade away source evidence."""
    from app.services.resumes.tailoring.stages.editorial_safety import preserves_editorial_evidence, editorial_repair_improves

    return (isinstance(after, dict)
            and not validate_final_resume(after)
            and preserves_editorial_evidence(before, after)
            and not _introduced_unsourced_numbers(before, after, base_resume)
            and editorial_repair_improves(
                _bullet_editorial_findings(before, base_resume),
                _bullet_editorial_findings(after, base_resume),
            ))

def plan_and_write_resume_node(state: ResumeGraphState) -> dict[str, Any]:

    runtime = state["runtime"]
    job_description = state["job_description"]
    custom_rules = custom_prompt.normalize(runtime.tailoring_prompt) if custom_prompt.is_custom(runtime.tailoring_prompt) else ""
    plan = state.get("positioning_plan")
    # THE AUTHORITATIVE ENTRY SET, DERIVED ONCE. The planner decided WHAT belongs;
    # the manifest turns that into a machine-checkable contract, and the skeleton
    # hands the writer fixed slots to populate instead of re-deciding inclusion.
    resolved = selection.resolve_selection(plan, getattr(runtime, "shape", None))
    execution_manifest = selection.build_execution_manifest(resolved)
    skeleton = selection.build_entry_skeleton(resolved)
    stable_prefix, variable_suffix = build_single_stage_tailoring_prompt(
        state["base_resume"],
        job_description,
        state.get("company", ""),
        state.get("role_title", ""),
        custom_rules,
        risk_notes=getattr(runtime, "risk_notes", ""),
        shape=getattr(runtime, "shape", None),
        job_intent=state.get("job_intent"),
        positioning_plan=plan,
        execution_manifest=execution_manifest,
        skeleton=skeleton,
        agentic=bool(getattr(runtime, "external_executor", False)),
    )
    draft_resume = runtime.call_json_cached(
        "plan_and_write_tailored_resume", stable_prefix, variable_suffix, max_tokens=30000
    )
    # THE GATE, AND IT IS AFTER THE WRITER FOR A REASON. Everything downstream —
    # the polisher, the fill pass, the lints, the layout — reads the contract
    # shape and none of them check it. A custom tailoring prompt makes a
    # wrong-shaped draft an ordinary event rather than a model flake, so it is
    # caught here, once, while there is still a model in the loop to fix it.
    draft_resume = enforce_final_schema(runtime, draft_resume, custom=bool(custom_rules))
    draft_resume = _apply_positioning_plan(draft_resume, plan)
    # AGENTIC RUNS ONLY, AND BEFORE ANY REPAIR STAGE IS PUBLISHED: a rejection
    # re-issues the stage that was answered last, which must still be this one.
    # See `agentic_gate` for the measured failure (one generic draft submitted
    # to three different jobs).
    from app.services.resumes.tailoring.stages import agentic_gate
    agentic_gate.enforce(runtime, state, draft_resume, plan, stable_prefix, variable_suffix)

    # THE EXECUTION CONTRACT IS ENFORCED HERE, NOT HANDED TO THE POLISHER.
    # keep/trim/header are no longer advice: the writer must materialise them, and
    # omit must not appear. Validate immediately; a missing entry is repaired by a
    # bounded SURGICAL pass, then re-validated, then the run fails rather than
    # shipping an incomplete selection downstream.
    draft_resume = _enforce_execution_manifest(runtime, state, draft_resume, resolved, execution_manifest, plan)

    # The writer owns the claims it creates. Give it one local, source-aware
    # correction before passing the draft to the polisher; this is not a later
    # full-document editorial stage after selection or fitting.
    writer_findings = _bullet_editorial_findings(draft_resume, state["base_resume"])
    if writer_findings:
        correction = (
            "Correct the listed bullet and attribution defects in the COMPLETE resume JSON. "
            "Keep the same entries, bullet slots, numbers and source owners. Rewrite rather "
            "than delete evidence; preserve source qualifiers and do not copy JD facts. "
            "Return only the corrected JSON."
        )
        context = (
            "original_resume:\n" + state["base_resume"] +
            "\n\nfindings:\n" + json.dumps(writer_findings[:20], ensure_ascii=False) +
            "\n\nwriter_draft:\n" + json.dumps(draft_resume, ensure_ascii=False)
        )
        try:
            revised = runtime.call_json_cached(
                "plan_and_write_tailored_resume", correction, context, max_tokens=30000,
            )
        except TailoringCancelled:
            raise
        except Exception as exc:
            from app.services.errors import RETRYABLE_CLASSES, classify
            if classify(exc) in RETRYABLE_CLASSES:
                raise
            logger.warning("pipeline.writer_local_edit_failed run_id=%s", runtime.run_id, exc_info=True)
            revised = None
        accepted = _editorial_revision_accepted(draft_resume, revised, state["base_resume"])
        if accepted:
            revised = _apply_positioning_plan(revised, plan)
            present, content = _present_and_content_keys(revised, plan)
            accepted = not selection.validate_execution_manifest(resolved, present, content)
        runtime.artifact("writer_editorial_check", {
            "before": writer_findings, "accepted": bool(accepted),
        })
        if accepted:
            draft_resume = revised

    # NO DETERMINISTIC SKILLS ASSEMBLY. It was tried and removed, three times
    # over, and the evidence is in the runs: the writer's own draft was always the
    # better section, and the assembler either guessed a row from a keyword
    # ("ERP" filed under "Programming & Querying"), opened a duplicate heading
    # beside the writer's own ("Engineering Practices" beside "Data Engineering
    # Practices"), or had its additions discarded by the polisher anyway — on the
    # run of 2026-09-22 23:12 all ten of its promotions were named as still
    # missing AFTER polish. The grouping is judgment, the writer is the only pass
    # that has any, and the polisher is the only pass that can judge the finished
    # page. What code does here is enforce the facts: `_unsupported_skills` and
    # `_skills_shape_findings` still fail a page that claims what the source does
    # not state, and the promotion lint still names a proven tool the list omits.
    strategy = {
        "mode": "job_intent_then_positioning_then_write",
        "note": (
            "The job target was fixed without candidate context, mapped to source evidence, then used as "
            "an acceptance contract for writing, polishing, and role-perception review."
        ),
    }
    runtime.artifact("strategy", strategy)
    # The writer's output, before the polisher touches it — the measurement
    # baseline for WHERE a page's fill is lost (writer, polish, or fill pass),
    # read by the admin console.
    runtime.artifact("draft_resume", normalize_resume_for_latex(draft_resume))
    # THE INDEPENDENT DECISION, KEPT. `normalize_resume_for_latex` reads
    # `resume` and drops everything beside it, so retain the frozen plan's
    # lintable projection as its own artifact as well.
    if isinstance(draft_resume.get("positioning"), dict):
        runtime.artifact("positioning", draft_resume["positioning"])
    return {"draft_resume": draft_resume, "strategy": strategy}

def _enforce_execution_manifest(
    runtime: Any,
    state: ResumeGraphState,
    draft: dict[str, Any],
    resolved: dict[str, Any],
    manifest: dict[str, Any],
    plan: dict[str, Any] | None,
) -> dict[str, Any]:
    """Validate the writer's draft against the execution manifest; repair once.

    Returns the (possibly repaired) draft. Raises a terminal failure when the
    manifest is still violated after ONE surgical repair — the run must not ship
    an incomplete selection downstream. `keep`/`trim` must be present with
    substance, `header` must be present, `omit` must be absent.
    """

    present, content = _present_and_content_keys(draft, plan)
    violations = selection.validate_execution_manifest(resolved, present, content)
    runtime.artifact("writer_execution_violations", {"violations": violations, "repaired": False})

    if not violations:
        return draft

    runtime.event(
        "plan_and_write_tailored_resume", "running",
        f"Writer dropped {len(violations)} required entry/entries; repairing surgically before the polisher",
        {"violations": violations},
    )

    repaired = _surgical_selection_repair(runtime, state, draft, resolved, manifest, present)
    if repaired is not None:
        repaired = enforce_final_schema(runtime, repaired, custom=False)
        repaired = _apply_positioning_plan(repaired, plan)
        present2, content2 = _present_and_content_keys(repaired, plan)
        violations = selection.validate_execution_manifest(resolved, present2, content2)
        runtime.artifact("writer_execution_violations", {"violations": violations, "repaired": True})
        if not violations:
            runtime.event(
                "plan_and_write_tailored_resume", "completed",
                "Surgical repair restored the missing required entries",
            )
            return repaired

    # Fail rather than ship an incomplete selection downstream. This is a DOMAIN
    # failure — the selected composition could not be materialised even after
    # one surgical repair — so it carries the violations and raises a distinct
    # error, never an HTTP 502 (which would read as an infrastructure outage).
    error = WriterExecutionUnreachableError(violations)
    runtime.artifact("writer_execution_failure", error.as_payload())
    runtime.event(
        "plan_and_write_tailored_resume", "failed",
        f"Writer execution manifest unsatisfied after repair: {len(violations)} violation(s)",
        error.as_payload(),
    )
    raise error

def _surgical_selection_repair(
    runtime: Any,
    state: ResumeGraphState,
    draft: dict[str, Any],
    resolved: dict[str, Any],
    manifest: dict[str, Any],
    present_keys: set[str],
) -> dict[str, Any] | None:
    """One bounded, narrow repair of the missing required entries.

    Hands the model the existing draft, the exact missing entries, the
    lower-priority entries it may reduce only if necessary, and the source
    evidence for the missing entries. It is NOT asked to re-plan or re-write
    anything else. Returns the repaired resume, or None when no repair ran or the
    repair call failed.
    """

    missing = [e for e in manifest["required_entries"] if e["key"] not in present_keys]
    priorities = [e["priority"] for e in missing if e["priority"] is not None]
    if not missing or not priorities:
        return None
    min_priority = min(priorities)
    lower_printed = [
        e for e in manifest["required_entries"]
        if e["key"] in present_keys and e["priority"] is not None and e["priority"] > min_priority
    ]
    source_evidence: dict[str, Any] = {}
    for entry in missing:
        identity = entry.get("identity") or {}
        if entry["source_type"] == "project":
            name = identity.get("name") or entry["source_id"]
        else:
            name = " ".join(part for part in (identity.get("employer"), identity.get("title")) if part)
        source_evidence[entry.get("source_id") or entry["key"]] = _source_project_bullets(
            name, state.get("base_resume") or "",
        )
    stable_prefix, variable_suffix = build_selection_repair_prompt(
        state.get("base_resume") or "", draft, missing, lower_printed, source_evidence,
    )
    try:
        repaired = runtime.call_json_cached(
            "resume_writer_repair", stable_prefix, variable_suffix, max_tokens=30000,
        )
    except TailoringCancelled:
        raise
    except Exception as exc:
        # A RATE LIMIT HERE IS NOT "NO REPAIR RAN". Swallowing a transient 429
        # and returning None converts it into a terminal
        # `WriterExecutionUnreachableError`, which the graph marks failed after
        # all the writer's spend. A transient failure must requeue like any
        # other unavailable pass; only a genuine malformed-repair result is
        # None and lets the manifest report an honest domain failure.
        from app.services.errors import is_retryable

        if is_retryable(exc):
            raise RetryableTailoringStageError(
                "resume_writer_repair", "call_failed"
            ) from exc
        logger.exception("pipeline.writer_repair.failed run_id=%s", runtime.run_id)
        return None
    return repaired if resume_has_content(repaired) else None

#: What counts as a measurable outcome in a bullet.
#:
#: THIS USED TO MEAN "A PERCENTAGE OR A DOLLAR SIGN" — `\d+\s*(%|percent|[kKmM]|\$)`
#: and nothing else. Every other way work gets measured was invisible to it:
#: time saved, headcount led, volume handled, cycles cut, distance, frequency.
#: Measured on the one tailored resume in the corpus, 4 bullets carried real
#: numbers and the linter saw 2 — it missed "45 minutes of daily manual
#: compilation" and "a team of 5".
#:
#: That is not a cosmetic miss. `first_has_metric` drives the "lead with the
#: role's strongest proof" finding, so the polisher was told bullet 1 carried
#: no measurable outcome when it opened with one, and sent to reorder bullets
#: that were already right. A blind detector does not merely fail to help; it
#: spends the one editing pass on damage.
#:
#: Bare digits are deliberately NOT a metric: "3 drivers" measures something,
#: "Q3" and "Python 3" do not. A number qualifies when a unit, a scale word, or
#: a counted noun stands next to it — and when the digit is not glued to a
#: letter, which is what separates "12 markets" from "Q3 release" and "S3".
from app.services.resumes.tailoring.lint import (_LINT_METRIC_RE, _LINT_METRIC_UNITS, _certification_findings, _compact_page, _duplicate_claim, _length_findings, _role_plan_findings, _skills_depth_candidates, _skills_depth_finding, _source_certifications, _summary_bridges_to_posting, _unsourced_numbers, _unsupported_skills, lint_draft_resume)

#: Words ending in "s" that count nothing, so the general "number + plural
#: noun" rule below does not read them as the thing being counted.

#: One number as it is actually written on a resume: a range ("5-8"), an
#: at-least ("200+"), a decimal, or a thousands-separated figure.
#: A QUANTITY SPELLED AS A WORD IS STILL A QUANTITY, and the detector could not
#: see one. A shipped run's "Managed staffing coverage ... for a team of five"
#: scored as proof-free, so its role reported "0 of 3 bullets prove anything"
#: and the page's density was undercounted - while the same sentence with "5"
#: in it counts. The rulebook does tell the writer to use digits ("Numbers as
#: digits (7 people, $1.2M, 30%)"), and another rule tells it to keep the
#: candidate's own phrasing where it is good; the source says "a team of five",
#: so the two rules pull opposite ways and the MEASUREMENT should not be the
#: thing that breaks the tie.
#:
#: "one" is deliberately absent: it is a determiner far more often than a count
#: ("one of the largest"), and admitting it would call half the corpus
#: quantified. The counted-noun requirement below still applies either way.


#: Below this the fitter is buying a page with type size rather than editing.
#: 8pt is legible; a resume that only fits AT 8pt is one whose content should
#: have come down instead, and the reader can tell.

#: A semicolon, or a clause-final ", and <verb>" that starts a second
#: contribution ("..., and used Git/GitHub for..."). A plain list ("dispatch,
#: warehouse, and management") has a noun after "and" and is left alone.

from app.services.resumes.tailoring.stages.findings import (FIRST_DRAFT_TARGET_FILL, MIN_EVIDENCE_DENSITY, _LINT_BOLD_RE, _SKILL_LIFTED_PHRASE_RE, _cut_budget, _cut_budget_parts, _named_products_in, _promotion_finding, _screening_term_findings, _section_plan, _shipping_pins, _skills_shape_findings, _word_contains)

#: Words a summary and a job description share BY BEING ENGLISH ABOUT WORK, so
#: their overlap proves nothing about whether the opening was written for this
#: posting. Deliberately wider than the skill stoplist: this one is asked to
#: find SUBJECT MATTER, and "experience in a fast-paced team environment"
#: matching a JD on `experience`, `team` and `environment` is the exact false
#: pass it has to refuse.

#: Nominalisations: the abstract nouns a writer reaches for when compressing two
#: ideas into one clause. Deliberately NOT including "-ing", which catches the
#: ordinary gerunds this vocabulary is built from ("reporting", "forecasting")
#: and would fire on well-written openings.

#: "a, b, and c" — the SHAPE the rulebook bans in the summary, independently of
#: how good the words in it are ("No stacked capability lists, and that means
#: the SHAPE ... as much as the words"). Until now nothing measured it, and a
#: shipped summary spent BOTH its sentences on one: "recurring reporting,
#: dashboard development, and process automation" is three capabilities in a
#: row where a reader can picture no single piece of work.
#:
#: All-lowercase members only, which is how a named thing (Power BI, SAP, an
#: employer) excuses itself from this check for free — a series naming real
#: systems is a person listing what they used, not a writer padding.
#:
#: THE CONJUNCTION IS OPTIONAL. A writer told to stop writing "a, b, and c"
#: will write "a, b, c" — same three capabilities, same unpicturable sentence,
#: and a rule anchored on the word "and" would have congratulated it.
#: THE MEMBERS MAY CARRY CAPITALS; `_is_capability_item` decides, not the case.
#: This used to require every member lowercase, so that a series naming Power BI
#: or SAP excused itself for free - and a shipped summary spent both its
#: sentences on "AI assistants with LLM tool calling, API-backed internal tools,
#: and Microsoft Power Automate workflows" and "stakeholder requirements,
#: testing, rollout, and ERP data reconciliation" without either being looked
#: at. The exemption was meant for a series of NAMED THINGS, and it was reading
#: an acronym buried inside a capability phrase as one. A genuine tool series
#: still excuses itself downstream: "Power BI", "SAP" and "Excel" are not
#: capability words, so the two-of-three gate never closes on them.

#: Gerunds count as capability words HERE and nowhere else. The abstract-noun
#: pattern above deliberately excludes "-ing", because the ordinary vocabulary
#: of this work is built from it and flagging every gerund would fire on good
#: openings. Inside a three-item series the calculus inverts: "reporting,
#: forecasting and planning" is the stacked list, and refusing to see gerunds
#: would let the most common form of it through untouched.
#: `\w{5,}ing` needed EIGHT letters, because the five are counted before the
#: literal "ing" - so "testing", "routing", "coding", "hiring", "billing" and
#: "closing" were all invisible, and a shipped summary's "stakeholder
#: requirements, testing, rollout" scored 1 capability word instead of 2 and
#: walked through. Three letters plus "ing" is the honest floor; it only ever
#: runs on members of an already-detected three-item series, so "during" and
#: "nothing" have nowhere to fire.

#: "For account coordination work, brings ..." — the tailoring machinery left
#: visible on the page. The HOOK licenses a non-claiming construction so a
#: candidate can name a target function they do not hold the title for, and
#: THIS is the construction a writer reaches for to satisfy it: a preamble
#: announcing the kind of job the page was aimed at. It is technically
#: non-claiming and it reads as a form letter, because a reader only ever sees
#: one resume and does not need to be told which posting it was built for.

#: THE OPENING CONTRACT, and it is deliberately a POSITIVE test.
#:
#: Four separate rules had accreted here, one per escape somebody caught in a
#: shipped page: don't ship the current title by default, don't keep the source
#: summary's noun, don't announce the posting, don't let the work take the verb.
#: Each closed one route and the writer walked through the next, because a list
#: of banned shapes can never be finished - the pressure that produces them is
#: constant and the shapes are not. So this asks the question the four were all
#: circling: DOES THE OPENING NAME A PERSON, BY AN IDENTITY THE SOURCE STATES?
#: Everything that fails it fails for one of two readable reasons, and shapes
#: nobody has seen yet fail it too.

#: A person, morphologically. English marks the agent, and occupational nouns
#: carry those endings almost without exception - coordinator, analyst, teacher,
#: engineer, technician, accountant, machinist, electrician. "yst" is here
#: because "analyst" is the one common occupation that does not take "-ist".

#: Words carrying an agentive ending that are not people: function words, and
#: the abstraction vocabulary of this domain. Without these "For account
#: coordination work," passes on the "-or" in "For".

#: People whose job titles carry no agentive ending at all. Backfilled from 260
#: stored pages: "Operations executive" was 21 of the check's first 122 hits and
#: every one was a legitimate identity the morphology simply could not see, so
#: this list is where an occupation goes when English does not mark it. Adding
#: to it only ever makes the check MORE permissive, which is the safe direction.

#: A person-shaped head noun that names no job by itself. It is NOT a defect on
#: its own: "Supply chain and operations professional" and "Automation and AI
#: professional" are honest identities where the page proves those nouns, and a
#: rule that rejected them would push every career-change page back onto the
#: literal current title - the anchor this whole subsystem exists to break.
#: What is rejected is the EMPTY category: this head noun carrying no
#: functional modifier at all, or only modifiers that name no work.

#: Modifiers that do not rescue a category, because they name no function -
#: "Experienced professional", "Business professional", "Results-focused
#: professional", "Technology professional". Anything outside this list is
#: treated as a functional noun and the identity passes.
#:
#: WHY THE EVIDENCE TEST IS NOT HERE. The rulebook's real test is "challenge
#: each functional noun and ask whether the page proves it", and that cannot be
#: run by matching tokens: a synthesised identity names the CATEGORY its
#: evidence instantiates, so "Supply chain and operations professional" is
#: correct on a page whose bullets say transportation planning, ERP inventory
#: and routing, and the words "supply" and "chain" appear nowhere. Matching
#: literally would reject exactly the openings the rule was written to permit.
#: The evidence half is checked against the writer's own POSITIONING
#: declaration instead - see `_positioning_findings`.

#: Grammar between the modifiers and the head, which carries no meaning either
#: way: "Supply chain AND operations professional".
#: Grammar between the modifiers and the head, which carries no meaning either
#: way: "Supply chain AND operations professional". Determiners belong here
#: too - "This candidate brings six years of..." was passing because "This"
#: counted as a functional modifier of "candidate".

#: "Six years building..." - the work-and-span identity NAME THE REAL JOB
#: licenses for a history of differently titled jobs. It names no occupation on
#: purpose, so the agentive test cannot see it and it needs its own gate.

#: Nouns that name a SUBJECT AREA rather than a person. When one heads the
#: opening noun phrase and then takes a verb, the candidate is not in their own
#: summary: "Workflow automation work draws on...", "Operations experience
#: spans...". The verb requirement is what keeps this off the legitimate shape -
#: in "Operations Coordinator with experience in logistics", "experience" is
#: followed by "in", so the person is still the subject.

#: A span of tenure is a QUALIFIER, not the proof figure the ONE FIGURE rule
#: governs: "22 years of experience" says how long, never what changed. Counting
#: it inflated the measured violation rate from 5% to 9% on the same 260 pages.

#: The rulebook's own allocation scale, reused here so the finding can explain
#: itself in the vocabulary the writer was given: "a highly relevant role earns
#: UP TO 4-6 bullets... A supporting role earns 1-3."

#: Words too common to prove a skill is supported: they appear in every resume
#: and would make any item look sourced.

#: A number as it appears in prose, ignoring any digit that is part of a NAME
#: rather than a measurement — "COVID-19", "Section 508", "S3", "Q3". The
#: lookbehind rejects a digit glued to a letter; the hyphen clause rejects one
#: hanging off a word ("COVID-19"), which is the shape that produced the only
#: false alarm this check had in testing.

#: THE SHAPE CHECK HAS NO GROUP TARGET. A separate, evidence-gated depth check
#: now applies to a one-page resume whose summary the candidate turned off.
#:
#: `SKILLS_MIN_GROUPS` (five, then three) and `SKILLS_GROUP_LINES` are removed
#: as LINT targets on 2026-09-22. Both were counts, and a count is an
#: instruction to make the section bigger, handed to a pass that is told in the
#: same breath not to pad it. Measured over 9 stored rounds (259 pages), the
#: three-group floor fired on 217 of them - sections of one or two real rows,
#: which is not a defect - and the item a writer reaches for to fill the row is
#: the posting's own requirement sentence. "Scalable, Reliable Backend
#: Services" and "Evaluation Strategies" are that item: the user wrote in about
#: exactly them.
#:
#: The rulebook still SHOWS the shape a good section takes because a writer
#: with no picture produces one undifferentiated block. `_skills_shape_findings`
#: judges items and labels, never size. `_skills_depth_finding` only asks for
#: more when the source and posting both name enough omitted skills; an honest
#: sparse source does not fail a count.
#: `layout_fit.skills_group_lines` is still the measurement, for callers that
#: want the number.

#: ONLY THE CONTENTLESS ONES. This list used to hold "tools", "systems",
#: "platforms", "technologies" and "methods", and an ampersand rule sat beside
#: it flagging every "X & Y" label — both inferred from the measurement that
#: 84% of 269 real groups were compound and 33% used a container word.
#:
#: THE INFERENCE WAS WRONG, and the owner's stated ideal section shows it:
#: "Languages & Backend", "Databases & Data", "Testing & Reliability",
#: "Cloud & Systems", "Web & Development Tools" — five compound labels, two of
#: them built on words this list called empty, and it is the target. The
#: objection was never to the ampersand or to the word "Tools"; it was to
#: labels that name no subject at all ("Data & Other", "Tools & Methods"),
#: which is what is left here.

#: Proficiency hedges. An acronym gloss - "Warehouse Management Systems (WMS)" -
#: is NOT one of these and must survive: the ATS contract asks for exactly that
#: form, so a blanket "no parentheses" rule would fight it.

#: A BELT IS THE CREDENTIAL; THE METHOD IS NOT. "Lean Six Sigma" in a skills
#: list is the methodology and belongs there when the source shows it in use;
#: "Lean Six Sigma Black Belt" is the certificate and belongs in the section
#: that holds certificates. Matching the method against the certificate by
#: substring collapsed that distinction and flagged 5 legitimate items.

#: An item that is two or more words and carries no capital is a phrase lifted
#: out of the posting's prose ("quality assurance (QA)", "root cause
#: analysis", "machine learning"), not a skill name. SINGLE lowercase words
#: are left alone on purpose: `pytest`, `pandas`, `npm` and `scikit-learn` are
#: spelled that way by their own authors.

#: THE POSTING'S REQUIREMENT WEARING A SKILLS-ITEM COSTUME.
#:
#: The title-case rule above catches a phrase that arrived in the posting's
#: sentence case. It does not catch the same phrase once the writer has
#: capitalized it, which is the form that shipped: measured over 9 stored
#: rounds (259 pages, 2286 items), the items a reader would stop at are not
#: lowercase but titled — "Evaluation Strategies", "Benchmarking Processes",
#: "Scalable, Reliable Backend Services". Each is a sentence from the
#: employer's responsibilities section flattened into a noun phrase, and each
#: fails the one test a skills item has to pass: a named thing an interviewer
#: can say "tell me how you used that" about and get a specific answer.
#:
#: JUDGED ON THE OPERATIVE WORD, and only on the words outside a gloss, so a
#: plain item is untouched. "Query Optimization", "Integration Testing" and
#: "Root Cause Analysis" name techniques and stay. A trailing
#: strategy/practice/concept noun is what says the item is naming the
#: employer's need rather than the candidate's tool — and where the same
#: sentence also names a real product ("Third-Party Logistics (3PL)",
#: "Dash (Python Framework)") the gloss marks it as a product with its
#: expansion, which is the form the ATS contract asks for, so those are left
#: alone rather than guessed at.
#:
#: The measured rate matters, because this check spends the polisher's
#: attention: over 259 stored pages and 2286 shipped items from 9 rounds it
#: reports 16 items on 13 pages (5%), which is a defect a reader would stop at
#: rather than a style the writer cannot satisfy.

#: "Web Services" IS A NAMED THING. It is a class of software, an
#: interviewable subject, and one of the techniques the section's own target
#: shape lists — so the one item that would otherwise be read as an abstract
#: "services" phrase is allowed through by name. A PRODUCT GLOSS does the same
#: job for the rest.
#:
#: THE TWO ESTABLISHED COMPOUNDS ARE HERE BECAUSE THEY WERE THE FIXTURE'S.
#: "Service Levels" (as in an SLA) and "Proofs of concept" are both phrases a
#: practitioner says and an interviewer can test, and both were reported by a
#: rule aimed at "service delivery" and "AI/ML concepts". They are named
#: exceptions rather than a softening of the rule: a bare "Services" or
#: "Concepts" is still caught, and the failure the rule exists for —
#: "Evaluation Strategies", "Scalable, Reliable Backend Services" — is
#: untouched.

#: A soft-skill claim with the noun left in: "Strong Problem Solving",
#: "Excellent Communication". The adjective is the tell — it grades a quality
#: rather than naming a thing, and no source resume states "strong".

#: WORDS FOR THE DISCIPLINE, NOT FOR A THING IN IT.
#:
#: "Software Engineering", "testing", "debugging", "web services" and "machine
#: learning" are not skills a reader can test — they are the name of the field
#: every item around them sits in, and one of them ("Software Engineering") is
#: literally the posting's degree requirement. They are also what the reader
#: sees FIRST: the run of 2026-09-22 20:30 shipped four groups of six where one
#: group's visible tail was "Power BI, WhatsApp Business API, GitHub, Software
#: Engineering" under the label "AI & Data" — four items from three domains,
#: none of them demonstrating AI, in the most valuable row on the page.
#:
#: THE LIST IS DELIBERATELY SHORT, AND EVERY ENTRY IN IT HAS A DOCUMENTED
#: REASON. "Machine Learning" was removed from it after this check was written:
#: the owner's own target section opens with it, and a group titled "Machine
#: Learning" carrying "Machine Learning, Vector Search, LLM Integration" is the
#: stated ideal. Flagging it would have failed the positive control. Same for
#: "Data Analysis" and "Testing" as GROUP LABELS — the objection is to the item
#: that fills a slot with a field name while a proven tool goes unlisted, not to
#: the noun itself.
#:
#: "Software Engineering" is the case with a receipt: a real run printed it as a
#: skills item because the posting's minimum qualification says "a degree in
#: Computer Science, Software Engineering, ..." — a field of study, in the row a
#: recruiter reads first. That is the shape this catches.

#: A WORD TOO GENERIC TO POINT AT ANY ONE PRODUCT — used in two places that
#: turn out to be the same test. `_skills_depth_candidates` used to let ANY
#: `direct` term_map entry whose term appears in the JD open a scan of the
#: ENTIRE job description for named products — which works when the term
#: itself is specific ("Spark", "AWS", "CI/CD": those names narrow the scan
#: to a real match). It does not work for a bare, generic word: a real
#: production run (4648b28c) had `term_map` mark "APIs" `direct` (the
#: candidate's source genuinely uses APIs), and because the posting's own text
#: elsewhere happened to mention "WhatsApp Business API" — a legitimate named
#: product, unrelated to this candidate's actual API work — the JD-wide scan
#: nominated it. The candidate never worked with WhatsApp; "APIs" said nothing
#: about WHICH product, so it should never have licensed a scan for one.
#:
#: THE SAME SET ALSO GATES SALVAGE QUALITY in `_prune_lifted_jd_phrase_skills`.
#: A lifted JD phrase like "LLM APIs" strips to a bare "LLM" once the generic
#: tail is separated out; printing "LLM" as a Skills item is not a fix, it is
#: the identical defect one word shorter — a reader still cannot say what the
#: candidate did with it. "AI", "ML", "cloud" and "data" fail the same test
#: for the same reason. A word not in this set is trusted as specific enough,
#: in both call sites, because most screening terms and salvaged fragments
#: ARE specific enough on their own ("RAG" stays valid: it names one
#: technique, not a category).

#: THE NAMED THINGS THE PAGE PROVES AND THE SKILLS LIST FORGETS.
#:
#: The rulebook has always asked for this promotion — "A NAMED TOOL THE PAGE'S
#: OWN BULLETS PROVE BELONGS IN THIS SECTION ... Each is already evidenced, so
#: listing it costs no new claim" — and nothing checked it. Measured on run
#: dd81a786 (2026-09-22), a one-page backend application whose Skills section
#: came out sparse: 16 items across three rows filling 54% of the column, while
#: the page's own bullets named Parquet, AWS S3, OpenAI, Anthropic, Claude,
#: Gemini, OAuth, Power BI, systemd, Caddy and the WhatsApp Business API and the
#: skills list carried none of them.
#:
#: WHY AN ALLOWLIST, AND WHY THAT IS THE HONEST CHOICE. The obvious detector is
#: "a capitalised word mid-sentence", which is what `quality._NAMED_RE` does for
#: bullet evidence — and it is the wrong tool here, because this finding tells
#: the page to ADD an item. "January", "Bachelor" and "SwiftFit" all look the
#: same to that test, so a false positive is a fabricated skill rather than a
#: missed one. A product the list has not heard of goes unpromoted, which is the
#: safe failure; the list is meant to grow.

#: Names that are real tools AND ordinary English, so they are deliberately
#: ABSENT from the allowlist rather than filtered later. "a dashboard" and
#: "linear time" read like product names to any shape test; "go" is a verb and
#: "Go" opens a sentence; and the one-letter language "R" is unrecoverable from
#: prose. This finding ADDS an item when it fires, so a false positive is a
#: fabricated skill — a tool the allowlist does not carry goes unpromoted,
#: which is the cheap failure. Extend the allowlist rather than widening the
#: match.

#: HOW MANY THE FINDING WILL NAME AT ONCE. A page can be missing a dozen (the
#: run that prompted this was missing ten), and a name behind "(and N more)" is
#: a promotion the polisher cannot make — it has to know WHICH tool to add. So
#: this is set to cover a whole gap rather than to keep the sentence short; the
#: list is bounded by the allowlist and by the source-resume check, not here.

#: THE GENERAL VOCABULARY, AND WHERE IT COMES FROM.
#:
#: `_NAMED_PRODUCTS` below is a curated TECH list, and a curated list can only
#: ever speak the industries somebody thought to write down. Measured on the
#: eval corpus before this: it detected ZERO items in the senior-ops, healthcare,
#: finance, teaching and technician resumes, so promotion was structurally
#: incapable of helping any candidate outside software.
#:
#: `app/data/skill_gazetteer.json` is generated from O*NET 29.1 Technology
#: Skills (6,685 canonical names across 171 categories, with aliases) plus the
#: repo's own supplement. O*NET is the Department of Labor's cross-industry
#: skills taxonomy, so this is the general half: WMS, Six Sigma, IFRS, ETL and
#: CMMS come from here, not from a list I typed.
#:
#: ONE COMPILED ALTERNATION, LAZILY BUILT AND CACHED. Scanning 7,293 aliases one
#: `re.search` at a time measured 0.84s per call — too slow to sit in the lint.
#: A single compiled pattern is 0.31s to build once and ~20ms per scan, and its
#: alternatives are ordered longest-first so the specific name wins the match.


def _prune_unstated_product_skills(
    draft: dict[str, Any], base_resume: str, positioning_plan: dict[str, Any] | None,
) -> tuple[dict[str, Any], list[str]]:
    """Remove invented product names without second-guessing JD relevance.

    The writer and polisher have the source and JD and can recognize that a
    tool implements a broader requirement. A literal JD filter cannot. This
    last check only rejects a named product absent from both the original and
    the source-backed positioning plan; the model's relevance choice stands.
    """

    if not base_resume.strip():
        return draft, []
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    skills = resume.get("skills") if isinstance(resume, dict) else None
    if not isinstance(skills, dict) or not isinstance(skills.get("groups"), list):
        return draft, []
    plan_entries = [
        entry for entry in ((positioning_plan or {}).get("term_map") or [])
        if isinstance(entry, dict)
        and str(entry.get("support") or "").lower() in {"direct", "transferable"}
    ]
    groups: list[dict[str, Any]] = []
    removed: list[str] = []
    for group in skills["groups"]:
        if not isinstance(group, dict):
            continue
        kept: list[Any] = []
        for item in group.get("items") or []:
            name = str(item).strip()
            products = _named_products_in(name)
            in_source = all(_word_contains(product, base_resume) for product in products)
            in_plan = any(
                _word_contains(name, str(entry.get("print_as") or ""))
                or _word_contains(name, str(entry.get("term") or ""))
                for entry in plan_entries
            )
            if products and not in_source and not in_plan:
                removed.append(name)
            else:
                kept.append(item)
        if kept:
            groups.append({**group, "items": kept})
    if not removed:
        return draft, []
    updated_resume = {**resume, "skills": {**skills, "groups": groups}}
    if resume is draft:
        return updated_resume, removed
    return {**draft, "resume": updated_resume}, removed

#: The heads of a clause that announces a term instead of doing the work.
#: Deliberately narrow: a participle of exhibiting, or a bare "this <verb>ed",
#: with no number anywhere in the clause (a measured tail is a result, not a
#: keyword).

#: Words that vary between how a source writes an employer and how the page
#: prints it, and that never decide whether two names are the same company.

def _role_matches(entry: dict[str, Any], role: dict[str, Any]) -> bool:
    """Does this plan entry name this drafted role?

    Employer first, then the title — because an employer is not an identity. The
    employer comparison stays tolerant (the planner copies "Northgate Building
    Supplies (construction supplies distributor)" while the writer prints
    "Northgate Building Supplies"), but when BOTH sides state a title the title
    has to agree as well, or two roles at one employer would both answer to the
    first entry for that company.
    """

    return _role_match_score(entry, role) is not None

#: SECTION-BUDGET ALLOCATION (task-4, USER DECISION 2026-09-25). The two
#: helpers below build `depth_allocation.Entry` lists for the experience and
#: projects sections, keyed by document index, with each entry's plan priority
#: resolved through the SAME matchers `enforce_role_plan`/`_project_plan_findings`
#: already use (`_role_plan_assignments`/`_project_plan_assignments`) — never a
#: second, divergent matcher, so "which plan entry is this role" answers the
#: same way everywhere in the module. See `depth_allocation`'s module docstring
#: for the rule these feed.

#: The share of bullets that must carry proof before a page reads as an
#: achievement record. Two thirds is the rulebook's own bar, and the resume that
#: prompted all of this measured 22%.

#: The writer and polisher share this floor. Previously the rulebook asked for
#: a full page while the evidence lint explicitly repaired weak density by
#: deleting lines at every fill level. The later fill pass then restored those
#: lines under a much looser density guard. A sparse first draft was therefore
#: policy-compliant, not a model accident. Below this floor, a weak line must be
#: replaced or strengthened rather than simply removed.

#: Below this a single role is a duty list regardless of what the page averages.

#: Words that appear in half the certificates ever issued, so they say nothing
#: about what a certificate is FOR. Matching on them would make every credential
#: look relevant to every posting containing the word "professional".

#: The whole vocabulary a certifications HEADING is allowed to use. Deliberately
#: closed: "Certified Scrum Master" is an ENTRY that starts with the word
#: certified, and a looser test reads it as the heading and then treats the
#: entries below it as one line short.

#: Headings that END the certifications block in a plain-text resume.

#: A certificate name is short. A 30-word line under a Certifications heading is
#: prose that happens to sit there, and reading it as a credential is how a
#: parser invents ones nobody holds.

# ── The page budget is a CEILING, AND A CEILING NOTHING ENFORCES IS A SUGGESTION ──
#
# THE RUN THAT PROMPTED THIS. One-page budget, writer produced 14 bullets across
# three roles, the lint said "1.3 pages — cut the weakest supported evidence",
# the polisher cut some, `complete_run_node` measured the result and — finding it
# still over — wrote an event saying so and SHIPPED IT. The evidence density was
# 42%, so the page was mostly duty list as well. The user asked for one page and
# got 130% of one, with the document's own metadata recording the contradiction.
#
# Every pass upstream is allowed to be wrong about length: the writer allocates
# before it can see a typeset page, the lint's asks are requests, and the
# polisher is a minimal-diff editor. What was missing is the last resort — the
# step that runs when they have all had their turn and the document still does
# not fit. It is deterministic: no model call, no rewording, only selection.
#
# THE CUTS ARE ORDERED BY WHAT THE READER LOSES, WEAKEST FIRST, and the order is
# the whole design. Bullets a role holds above its aim go before any aimed-for
# line; interchangeable before unproven before proven; the tail of the page
# before the top; projects before roles, because employment history carries
# weight a personal project does not. The shortest bullet that actually saves a
# line is preferred at each step, so a cut buys the height it pays for.
#
# IT NEVER USES THE LAST RANKING AS A REASON TO MANGLE THE DOCUMENT. A role keeps
# at least two bullets, and the leading role keeps its first proof bullet; if
# nothing is left worth cutting, the document ships over budget rather than
# hollowed out — which is the one outcome worse than being long.

#: The fewest bullets a role may be left holding. One bullet is a summary of a
#: job, not a record of it, and a role cut below this is a role that should have
#: been dropped whole — which this pass never does.

#: A PROJECT IS SHOWN OR IT IS NOT. Two bullets is the floor and one is a
#: fragment — a heading plus a stack list with a verb in front of it, which the
#: rulebook forbids producing. This pass is where that rule has to bind, because
#: a cut made here is the one edit nothing downstream can undo: measured on run
#: bc5e84cc the writer shipped a two-bullet project beside a one-bullet one, and
#: a length cut can turn a two-bullet project into the same fragment. So a
#: project never lands on one bullet: the cut takes it out entirely.

def drop_fragment_projects(resume: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """A project holding fewer than two bullets is removed, with a reason.

    A PROJECT IS SHOWN AT FULL DEPTH OR NOT AT ALL. One bullet under a heading is
    a fragment — a stack list with a verb in front of it — and it reads as a
    section that ran out of room halfway through. Measured on run bc5e84cc
    (2026-09-22): the writer shipped a two-bullet project beside a one-bullet
    one, on a page with room to spare, so this is a document defect rather than
    a length problem and it is swept on every run rather than inside the fitter.

    Removing rather than asking is the deterministic half of the rulebook
    sentence, and the lint that names the fragment is the other half: the
    polisher gets the chance to give the project its second fact first, and
    whatever survives that is dropped here.
    """

    doc = resume.get("resume") if isinstance(resume.get("resume"), dict) else resume
    if not isinstance(doc, dict):
        return resume, []
    projects = doc.get("projects")
    items = projects.get("items") if isinstance(projects, dict) else None
    if not items:
        return resume, []

    kept: list[Any] = []
    cuts: list[str] = []
    for project in items:
        bullets = [
            b for b in ((project.get("bullets") or []) if isinstance(project, dict) else [])
            if str(b or "").strip()
        ]
        if len(bullets) < _FIT_MIN_PROJECT_BULLETS:
            name = (project.get("name") if isinstance(project, dict) else "") or "untitled"
            cuts.append(
                f'project "{name}" dropped: one bullet is a fragment, not a project'
            )
            continue
        kept.append(project)
    if not cuts:
        return resume, []

    working = deepcopy(resume)
    target = working.get("resume") if isinstance(working.get("resume"), dict) else working
    target["projects"]["items"] = kept
    return working, cuts

#: How the planner's own decision ranks a role when a cap forces a choice.
#: Lower is more protected. A role the plan did not name sits at `trim`: it is
#: not the first thing to go (the plan never priced it as expendable), and it is
#: not shielded ahead of a role the plan explicitly chose to keep.

#: The planner's ranking for projects, when it states one. `trim` means the
#: project stays with less depth, so it outranks `omit` and yields to `keep`.

# ── Pricing a WHOLE entry across sections ───────────────────────────────────
#
# THE FITTER USED TO CUT BY SECTION INSTEAD OF BY VALUE. On overflow the whole
# project list was spent before a role could be considered at all, so a project
# carrying evidence this posting uniquely needs went before an unrelated job the
# planner had already decided to omit. The planner is the only pass that read the
# whole source against the posting, and it states ONE cross-section `priority`
# for every role and every project (see `prompts.SELECTION_PRIORITY_CONTRACT`);
# BOTH SECTIONS ARE ON ONE SCALE, so a whole role and a whole project can be
# ranked against each other instead of a section preference deciding for them.

#: The planner's decisions as ONE comparable CUT ORDER, used when the plan states
#: no priority to compare. Lower is taken first: `omit` is the cheapest cut and
#: `keep` the most protected, and `omit` is the same value on both sides — a
#: decision to leave the entry off the page is the cheapest cut whichever section
#: it came from. A role's `header` sits just below `omit` because the page still
#: keeps its tenure line.

#: An entry the plan never named. It is not the first thing to go (the plan
#: never priced it as expendable) and it is not shielded ahead of one the plan
#: explicitly chose to keep — the same standing `_UNPLANNED_ROLE_RANK` gives it.

#: The planner states the comparable signals (see
#: `prompts.SELECTION_PRIORITY_CONTRACT`): `priority` on ONE integer scale
#: shared by both lists where 1 is the strongest hiring value, `unique_themes`
#: for the coverage only that entry supplies, and `loss` for the evidence a cut
#: costs. They are READ through the accessors `prompts` exports — `plan_entry_*`
#: — so the fitter and the writer share one definition of "ranked" instead of
#: this file re-deriving it from raw model output. An entry that states no
#: priority is not given one here: `plan_entry_priority` answers None and the
#: whole pool falls back to the plan's `decision` order.

#: Ranks for a skill group when a cap forces a choice. A group that carries a
#: term the planner mapped to this posting as a NAMED SKILL outranks one that
#: does not, because dropping it would delete a screened keyword the plan
#: deliberately placed in Skills rather than in a bullet.

def _printed_entry_keys(draft: dict[str, Any], plan: dict[str, Any] | None) -> set[str]:
    """The resolved entry keys actually printed on the draft, by plan match.

    Matches each drafted role/project to its plan entry with the same one-to-one
    matchers enforcement uses, then maps each match back to its `entry_key`.
    Unplanned entries (no match) are not counted: the inversion guard compares
    planned entries against each other, and an unplanned entry has no rank.
    """

    if not isinstance(plan, dict):
        return set()
    body = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    if not isinstance(body, dict):
        return set()
    keys: set[str] = set()
    roles = [r for r in (body.get("experience") or []) if isinstance(r, dict)]
    for entry in _role_plan_assignments(roles, plan):
        if entry is not None:
            key = selection.entry_key("role", entry)
            if key:
                keys.add(key)
    projects = _named_list(body, "projects", "items")
    for entry in _project_plan_assignments(projects, plan):
        if entry is not None:
            key = selection.entry_key("project", entry)
            if key:
                keys.add(key)
    return keys

def _present_and_content_keys(
    draft: dict[str, Any], plan: dict[str, Any] | None,
) -> tuple[set[str], set[str]]:
    """The resolved keys PRESENT on a draft, and the subset with substantive content.

    `present` is every role/project that appears at all (header or body);
    `content` is every present entry that carries at least one non-empty bullet.
    These are the two machine-checkable facts the execution-manifest validator
    needs: presence (`keep`/`trim`/`header`) vs substance (`keep`/`trim`).
    """

    present = _printed_entry_keys(draft, plan)
    content: set[str] = set()
    body = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    if isinstance(body, dict):
        roles = [r for r in (body.get("experience") or []) if isinstance(r, dict)]
        for entry, role in zip(_role_plan_assignments(roles, plan), roles):
            if entry is None:
                continue
            if any(str(b or "").strip() for b in (role.get("bullets") or [])):
                key = selection.entry_key("role", entry)
                if key:
                    content.add(key)
        projects = _named_list(body, "projects", "items")
        for entry, project in zip(_project_plan_assignments(projects, plan), projects):
            if entry is None:
                continue
            if any(str(b or "").strip() for b in (project.get("bullets") or [])):
                key = selection.entry_key("project", entry)
                if key:
                    content.add(key)
    return present, content


def enforce_resolved_selection(
    draft: dict[str, Any],
    plan: dict[str, Any] | None = None,
    shape: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Enforce ONE cross-section selection, not two per-section lists.

    `enforce_role_plan` and `enforce_plan_omissions` each execute the planner's
    decisions inside their own section, so a lower-relevance section can survive
    while a higher-relevance one is omitted merely because the two were never
    compared. This is the consolidated half: it resolves the plan's `allocation`,
    `priority` and `entry_ranking` into ONE `resolved_selection`
    (`selection.resolve_selection`), then applies it through the SAME tested
    matchers and at-least-one-role guard the per-section enforcers use.

    When the plan states no comparable global ranking, this is exactly the old
    behaviour: it delegates to `enforce_plan_omissions` + `enforce_role_plan`
    unchanged, so a legacy or partial plan is never re-interpreted.

    It only ever removes or strips, never restores, rewrites or re-orders.
    """

    resolved = selection.resolve_selection(plan, shape)
    if not resolved.get("ranked"):
        draft, project_cuts = enforce_plan_omissions(draft, plan)
        draft, role_cuts = enforce_role_plan(draft, plan)
        return draft, role_cuts, project_cuts

    selected = set(resolved.get("selected_entries") or [])
    header_only = set(resolved.get("header_only_entries") or [])
    excluded = {entry["key"] for entry in resolved.get("excluded_entries") or []}

    # Rewrite each plan entry's `decision` to the RESOLVED allocation, then let
    # the existing enforcers do the name matching and the at-least-one-role
    # guard. `keep`/`trim` are untouched (the enforcers only act on omit/header),
    # so a selected entry keeps whatever depth the plan itself priced.
    derived = deepcopy(plan) if isinstance(plan, dict) else {}
    for list_name, source_type in (("role_plan", "role"), ("project_plan", "project")):
        entries = derived.get(list_name)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            key = selection.entry_key(source_type, entry)
            if key is None:
                continue
            if key in excluded:
                entry["decision"] = "omit"
            elif key in header_only and source_type == "role":
                entry["decision"] = "header"
            elif key in selected:
                # Keep/trim: leave the plan's own allocation for the enforcers.
                continue

    draft, project_cuts = enforce_plan_omissions(draft, derived)
    draft, role_cuts = enforce_role_plan(draft, derived)
    return draft, role_cuts, project_cuts

#: How short a page has to be before the run spends an LLM call filling it.
#:
#: In BULLETS, because that is the unit the answer arrives in, and two because
#: one bullet's worth of page (~3.5%) is inside the estimator's own ~3% error —
#: firing on it would buy churn and a padding risk for a gap nobody can see.
#: Two bullets is ~7% of a page, comfortably outside the noise and plainly
#: visible as white space at the bottom of a printed resume.

#: How much evidence density a fill may cost before it is not worth the length.
#:
#: THE FILL PASS WAS DILUTING EVERY PAGE IT TOUCHED, and none of its three
#: guards could see it — they check that the result still fits, is not shorter,
#: and is renderable, all of which a page padded with duties satisfies. The node
#: even re-lints its own output and then only RECORDS the findings.
#:
#: Measured over 88 accepted fills across two model families, before and after
#: the prompt changes: 222 bullets added, **48 of them (22%) carrying evidence**
#: against 56% on the page overall. Mean density fell 10 to 12 points on every
#: accepted fill, and 57% of fills cost more than 5 points.
#:
#: Simulated over 160 runs, rejecting a fill that costs more than 5 points left
#: density at 0.596 instead of 0.558 and page fill at 0.970 instead of 0.993 —
#: that trade was computed while the fitter still inflated the layout to fill,
#: so a rejected fill cost two points of white space on an otherwise full page.
#:
#: THE ANCHOR CHANGES THE TRADE. At 10pt/0.5in there is no layout left to open:
#: a rejected fill on a sparse draft leaves a quarter to a third of the page
#: blank (measured on real shipped finals: 0.54-0.65 pages). The aim is now
#: MAXIMUM FILL AT THE ANCHOR, so the guard accepts a fill that costs up to 10
#: points of density — roughly the mean dilution the pass produces when it
#: works — and a WIDE BAND above it tolerates more when the page still mostly
#: proves something (see `_fill_density_rejected`). The worst cases stay
#: rejected: one real fill added 3 bullets, none proving, 40% -> 25%, past the
#: band and under the density floor. The rulebook's trade still stands inside
#: that band: "weak lines are not neutral, they dilute the strong ones by
#: making the reader hunt for them."
FILL_MAX_DENSITY_LOSS = 0.10

#: The WIDE BAND, above the hard cap. The anchor makes the fill pass the only
#: mechanism that can fill a short page, so a fill that is merely diluted —
#: not gutted — is accepted up to this loss, provided the resulting density
#: stays at or above `FILL_MIN_ACCEPTED_DENSITY`. A page where most lines are
#: duties is still rejected: it is a job description with a name on top, and
#: the rulebook's own trade says that is worse than a short page.

#: How much dilution a page ALREADY under the floor may take. Not zero: a fill
#: that barely moves density on a weak page is still buying page for nothing,
#: and the estimator's own noise lives around here.

#: A fill that moved the page by less than this ADDED NOTHING. Half a line at
#: the anchor layout, inside the estimator's own noise.
#:
#: IT WAS RECORDED AS ACCEPTED. The guards ask whether a fill overshot, came
#: back shorter, or diluted the page, and a fill that returns the draft
#: unchanged passes all three - so the run's record said "accepted: page went
#: from 76% to 76%" and the stage event said "Page now 76% full (was 76%)",
#: beside a pass that had been asked for 11 bullets and shipped none. Across
#: the stored harness rounds 21 of 137 "accepted" fills added zero bullets.
#: The prompt names an unchanged draft as the correct answer for an exhausted
#: source, and it is; but it is the source's verdict, not a fill, and the
#: record has to say which.

#: CERTIFICATE SELECTION IS SETTLED BEFORE THE FILL PASS RUNS, and this puts
#: it back when the filler edits it anyway.
#:
#: Measured over 90 runs: across every accepted fill, the filler ADDED 21
#: certificates and removed none. It is a one-way resurrection of exactly the
#: entries the two passes upstream had decided against - three DeepLearning.AI
#: machine-learning courses back onto an entry-level construction-software
#: coordinator, a forklift ticket back beside the 433A licence a posting
#: actually named, a hospital patient-flow certificate back onto a warehouse
#: role. Cert accuracy against graded labels went writer 69% -> polisher 85%
#: -> shipped 81%, and in the worst round 54% -> 81% -> 65%: the polisher does
#: the work and the filler undoes it.
#:
#: WHY IT HAPPENS is not a prompt failure to argue with. This pass is told the
#: page is short and asked to add height, and a certificate is the cheapest
#: line on the page - one row, no sentence to defend, already true. The prompt
#: has always said not to, which is a request; the polisher decided this with
#: the certification lint, the source and the posting in front of it, so its
#: answer is the one that ships.

#: THE AIM IS ENFORCED MECHANICALLY ON WHAT THE FILL PASS RETURNS.
#:
#: The pass is told, twice, that a role at its five takes no more bullets.
#: A real run with roles at 8/9/7 against an aim of 5 was told "the ceiling
#: leaves room for NONE" and added two to its first role anyway; the accept
#: gate checked that the page fit, that density held and that the page grew,
#: and never once counted a role. So it counts now: a container may come back
#: with at most max(what it arrived with, the aim) bullets. Anything past that
#: is a new line the pass was told not to write, and the duties go before the
#: proof. Bullets the DRAFT already carried are never touched here — cutting a
#: writer's 8 to 5 is the polisher's decision, made with the lint in view, not
#: this pass's side effect.

#: THE HALF OF A REJECTED FILL THAT WAS WORTH KEEPING.
#:
#: A fill is rejected whole: two LLM calls, every bullet they wrote thrown
#: away, and the page ships short. But the reason for the rejection is average
#: — the pass dilutes because most of what it adds proves nothing, measured at
#: 22% over 88 accepted fills — and average is not unanimous. In the run that
#: prompted this, both attempts were refused and the second had written a
#: bullet carrying real evidence.
#:
#: So the rejection becomes a FILTER rather than a verdict: take only the new
#: bullets that carry proof, leave every duty behind. Density cannot fall —
#: adding proof to both sides of proof/bullets raises it — and the page can
#: only grow, which is the pair of guarantees the whole-document accept could
#: never make. Nothing here writes text: every salvaged line is one the fill
#: pass already produced from the original resume, and any figure the original
#: does not state disqualifies the line, because this is the one path onto the
#: page that no lint pass gets to look at first.

def _record_fill(
    runtime: Any,
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    accepted: bool | None = None,
    reason: str = "",
    retried: Any = None,
) -> None:
    """What the fill pass did, INCLUDING whether it was kept.

    The artifact used to carry only the two measurements, so every reader had
    to infer the verdict from them — and the obvious inference is backwards.
    A rejected fill is rejected precisely BECAUSE it bought page, so
    `after.pages > before.pages` is true of the failures too: the admin panel
    printed "accepted: page went from 84% to 89%" beside a run whose own event
    log said the fill had been thrown away and a 84% page shipped, and the eval
    harness counted those runs as accepted fills. The pass knows the answer;
    it just never wrote it down.
    """

    record: dict[str, Any] = {"before": before, "after": after}
    if retried is not None:
        record["retried"] = retried
    if accepted is not None:
        record["accepted"] = accepted
        record["reason"] = reason
    runtime.artifact("fill_result", record)

def _record_post_fill_lint(
    runtime: Any, state: ResumeGraphState, shipped: dict[str, Any], shape: dict[str, Any] | None
) -> None:
    """The run's record of defects, taken from the page that actually ships.

    Everything upstream linted a document that no longer exists.

    WITH THE SOURCES, because without them this record is quietly partial:
    every check that compares the page against its posting or its original
    resume — the certificate selection, the summary's vocabulary floor, and the
    summary-coverage check — is SKIPPED when they are absent, so the artifact
    read "no findings" for a class of defect it never looked at. The filler can
    rewrite the summary, and this is the only lint that sees what it shipped.
    """

    remaining = lint_draft_resume(
        shipped,
        state.get("job_analysis"),
        shape=shape,
        base_resume=state["base_resume"],
        job_description=state["job_description"],
        positioning_plan=state.get("positioning_plan"),
    )
    if remaining:
        runtime.artifact("post_fill_lint", {"findings": remaining})

def resume_filler_node(state: ResumeGraphState) -> dict[str, Any]:

    runtime = state["runtime"]
    # THE POLISHED resume, not the writer's draft. See the note on the graph
    # edges: this pass used to sit before the polish and its work was undone by
    # it, measurably, on real runs.
    draft = state.get("final_resume") or state["draft_resume"]
    shape = getattr(runtime, "shape", None)
    shortfall = measure_fill(draft, shape)
    room = fill_headroom(draft, shape, state["base_resume"], state.get("positioning_plan"))
    shortfall = {**shortfall, "headroom": room["headroom"], "counts": room["counts"], "aim": room["cap"]}
    runtime.artifact("fill_shortfall", shortfall)
    runtime.event(
        "resume_filler", "running",
        f"Page is {shortfall['pages']:.0%} of its ceiling and roles carry "
        f"{'/'.join(str(c) for c in room['counts']) or 'none'} bullets against an aim of {room['cap']} — "
        f"restoring up to {min(shortfall['bullets'], room['headroom'])} bullets of evidence the draft left out",
    )
    from app.services.resumes.tailoring.stages.quality import measure as measure_quality

    starting_density = measure_quality(draft).evidence_density
    skills_candidates = (
        _skills_depth_candidates(
            draft, state["base_resume"], state["job_description"], state.get("positioning_plan"),
        )[:8]
        if _compact_page(shape) and _skills_depth_finding(
            draft, shape or resume_shape.default_shape(), state["base_resume"],
            state["job_description"], state.get("positioning_plan"),
        ) else []
    )
    evidence_candidates = fill_source_evidence(
        draft, state["base_resume"], shape, state["job_description"], state.get("positioning_plan"),
    )
    stable_prefix, variable_suffix = build_fill_prompt(
        state["base_resume"],
        state["job_description"],
        draft,
        shortfall,
        risk_notes=getattr(runtime, "risk_notes", ""),
        shape=shape,
        density=starting_density,
        density_floor=FILL_MIN_ACCEPTED_DENSITY,
        job_intent=state.get("job_intent"),
        positioning_plan=state.get("positioning_plan"),
        skills_candidates=skills_candidates,
        agentic=bool(getattr(runtime, "external_executor", False)),
    )
    try:
        filled = runtime.call_json_cached("resume_filler", stable_prefix, variable_suffix, max_tokens=30000)
    except TailoringCancelled:
        raise
    except Exception as exc:
        logger.exception("pipeline.resume_filler.failed run_id=%s", runtime.run_id)
        runtime.event(
            "resume_filler", "retrying",
            "Fill pass could not complete; waiting to retry the tailoring run instead of shipping a sparse resume",
        )
        raise RetryableTailoringStageError("resume_filler", "call_failed") from exc
    if not resume_has_content(filled):
        runtime.event(
            "resume_filler", "retrying",
            "Fill pass returned no usable resume; waiting to retry instead of shipping the sparse draft",
        )
        raise RetryableTailoringStageError("resume_filler", "no_usable_resume")

    filled = _admit_fill(runtime, state, draft, filled, shape)
    after = measure_fill(filled, shape)
    _record_fill(runtime, shortfall, after)
    # Every usable document this pass produced, for `ship_polished` to pick the
    # proving bullets out of when the document as a whole is refused.
    candidates: list[dict[str, Any]] = [filled]

    def ship_polished(reason: str, verdict: str) -> dict[str, Any]:
        """Refuse the fill, then keep the part of it that was worth keeping.

        REJECTION USED TO BE THE END OF THE PASS, and a rejection is a short
        page: two calls spent, every line they wrote discarded, the draft
        shipped at whatever fill the polisher left it. The document is still
        refused whole — that guard is what keeps a page of duties off the
        resume — but a bullet carrying real evidence is not what it was refused
        for, and `_salvage_proof_bullets` can only raise density and only grow
        the page.
        """

        rescue = _salvage_proof_bullets(draft, candidates, shape, state["base_resume"])
        if rescue is None:
            _record_fill(runtime, shortfall, after, accepted=False, reason=reason)
            runtime.event("resume_filler", "completed", f"{verdict}; keeping the polished resume")
            return {"final_resume": draft}
        merged, merged_after, kept = rescue
        regression = _editorial_regression(draft, merged, state["base_resume"])
        if regression:
            runtime.artifact("fill_salvage_editorial_rejection", {"findings": regression})
            _record_fill(runtime, shortfall, after, accepted=False, reason="editorial_regression")
            return {"final_resume": draft}
        _record_fill(runtime, shortfall, merged_after, accepted=True, reason=f"salvaged_after_{reason}")
        _record_post_fill_lint(runtime, state, merged, shape)
        runtime.event(
            "resume_filler", "completed",
            f"{verdict}; kept the {kept} bullet(s) of it that carry evidence and dropped the rest — "
            f"page now {merged_after['pages']:.0%} full (was {shortfall['pages']:.0%})",
        )
        return {"final_resume": merged, "filled": True}

    retried = False
    if not after["fits"]:
        # OVERSHOT, into the worst length a resume has: spilling onto a second
        # page that is nearly empty. Asked for four bullets and given nine, the
        # fitter cannot tighten it back, and the draft that merely under-filled
        # is plainly the better document. Rejecting here also keeps the
        # polisher out of a contradiction — it must never hold BOTH "this
        # length is deliberate" and a length lint telling it to cut.
        #
        # BUT REJECTION IS NOT A RESULT, IT IS A SHORT PAGE. This branch is the
        # measured cause of the sparse resumes: a third of fill passes came
        # back at roughly DOUBLE the bullets asked for, every one of them was
        # thrown away here, and the under-filled draft shipped. The asymmetry
        # was the bug — the LESSER failure (padding without evidence) got a
        # retry and the WORSE one (the page ships short) got none. It gets one
        # now, told which ceiling it broke, and only ships short if it misses
        # twice. At most one retry runs in this pass either way.
        runtime.event(
            "resume_filler", "running",
            f"Fill pass overshot to about {after['pages']:.1f} pages; retrying once with the "
            f"{shortfall['bullets']}-bullet ceiling restated",
        )
        retry_prefix, retry_suffix = build_fill_prompt(
            state["base_resume"],
            state["job_description"],
            draft,
            shortfall,
            risk_notes=getattr(runtime, "risk_notes", ""),
            shape=shape,
            strict="overshoot",
            job_intent=state.get("job_intent"),
            positioning_plan=state.get("positioning_plan"),
            skills_candidates=skills_candidates,
            agentic=bool(getattr(runtime, "external_executor", False)),
        )
        try:
            reduced = runtime.call_json_cached("resume_filler", retry_prefix, retry_suffix, max_tokens=30000)
        except TailoringCancelled:
            raise
        except Exception as exc:
            logger.exception("pipeline.resume_filler.overshoot_retry_failed run_id=%s", runtime.run_id)
            runtime.event(
                "resume_filler", "retrying",
                "Fill correction could not complete; waiting to retry instead of shipping the sparse draft",
            )
            raise RetryableTailoringStageError("resume_filler", "overshoot_retry_failed") from exc
        if not resume_has_content(reduced):
            runtime.event(
                "resume_filler", "retrying",
                "Fill correction returned no usable resume; waiting to retry instead of shipping the sparse draft",
            )
            raise RetryableTailoringStageError("resume_filler", "overshoot_retry_unusable")
        reduced = _admit_fill(runtime, state, draft, reduced, shape)
        reduced_after = measure_fill(reduced, shape)
        candidates.append(reduced)
        _record_fill(runtime, shortfall, reduced_after, retried="overshoot")
        if not reduced_after["fits"]:
            after = reduced_after
            return ship_polished(
                "overshot_twice",
                f"Fill pass overshot twice (about {reduced_after['pages']:.1f} pages)",
            )
        filled, after, retried = reduced, reduced_after, True
    if (not retried and (skills_candidates or evidence_candidates)
            and after["pages"] - shortfall["pages"] < FILL_UNCHANGED_PAGES):
        runtime.event(
            "resume_filler", "running",
            "Fill returned unchanged despite unused source evidence or direct JD skills; retrying with those candidates",
        )
        retry_prefix, retry_suffix = build_fill_prompt(
            state["base_resume"], state["job_description"], draft, shortfall,
            risk_notes=getattr(runtime, "risk_notes", ""), shape=shape,
            strict="unchanged", density=starting_density,
            density_floor=FILL_MIN_ACCEPTED_DENSITY,
            job_intent=state.get("job_intent"), positioning_plan=state.get("positioning_plan"),
            skills_candidates=skills_candidates,
            agentic=bool(getattr(runtime, "external_executor", False)),
        )
        try:
            revised = runtime.call_json_cached("resume_filler", retry_prefix, retry_suffix, max_tokens=30000)
        except TailoringCancelled:
            raise
        except Exception as exc:
            logger.exception("pipeline.resume_filler.unchanged_retry_failed run_id=%s", runtime.run_id)
            raise RetryableTailoringStageError("resume_filler", "unchanged_retry_failed") from exc
        if not resume_has_content(revised):
            raise RetryableTailoringStageError("resume_filler", "unchanged_retry_unusable")
        revised = _admit_fill(runtime, state, draft, revised, shape)
        revised_after = measure_fill(revised, shape)
        candidates.append(revised)
        _record_fill(runtime, shortfall, revised_after, retried="unchanged")
        if not revised_after["fits"]:
            return ship_polished(
                "unchanged_retry_overshot",
                f"Fill correction overshot to about {revised_after['pages']:.1f} pages",
            )
        filled, after, retried = revised, revised_after, True
    # An unchanged or overshoot correction can still leave a compact page
    # short. It spent the first retry on repairing that response, not on the
    # remaining sourced evidence; keep the final growth attempt available.
    if (
        _compact_page(shape) and after["fits"]
        and after["pages"] < 0.97
        and after["pages"] - shortfall["pages"] >= FILL_UNCHANGED_PAGES
        and not _fill_density_rejected(
            starting_density, measure_quality(filled).evidence_density,
        )
        and fill_headroom(filled, shape, state["base_resume"], state.get("positioning_plan"))["headroom"] > 0
        and (fill_source_evidence(
                filled, state["base_resume"], shape, state["job_description"], state.get("positioning_plan"),
             )
             or fill_headroom(
                    filled, shape, state["base_resume"], state.get("positioning_plan"),
                )["project_opportunity"] > 0)
    ):
        runtime.event(
            "resume_filler", "running",
            f"Page grew to {after['pages']:.0%} but distinct source evidence remains; "
            "retrying once toward 97%",
        )
        retry_prefix, retry_suffix = build_fill_prompt(
            state["base_resume"], state["job_description"], filled, after,
            risk_notes=getattr(runtime, "risk_notes", ""), shape=shape,
            strict="underfilled", density=measure_quality(filled).evidence_density,
            density_floor=FILL_MIN_ACCEPTED_DENSITY,
            job_intent=state.get("job_intent"), positioning_plan=state.get("positioning_plan"),
            skills_candidates=skills_candidates,
            agentic=bool(getattr(runtime, "external_executor", False)),
        )
        try:
            expanded = runtime.call_json_cached("resume_filler", retry_prefix, retry_suffix, max_tokens=30000)
        except TailoringCancelled:
            raise
        except Exception as exc:
            logger.exception("pipeline.resume_filler.underfill_retry_failed run_id=%s", runtime.run_id)
            raise RetryableTailoringStageError("resume_filler", "underfill_retry_failed") from exc
        if not resume_has_content(expanded):
            raise RetryableTailoringStageError("resume_filler", "underfill_retry_unusable")
        expanded = _admit_fill(runtime, state, filled, expanded, shape)
        expanded_after = measure_fill(expanded, shape)
        candidates.append(expanded)
        if (
            expanded_after["fits"] and expanded_after["pages"] > after["pages"]
            and not _fill_density_rejected(
                starting_density, measure_quality(expanded).evidence_density,
            )
        ):
            filled, after = expanded, expanded_after
        _record_fill(runtime, shortfall, after, retried="underfilled")
        retried = True
    from app.services.resumes.tailoring.stages.quality import measure as measure_quality

    before_quality = measure_quality(draft)
    after_quality = measure_quality(filled)
    if before_quality.bullets and _fill_density_rejected(
        before_quality.evidence_density, after_quality.evidence_density
    ) and retried:
        # The overshoot retry already spent this pass's one retry, and asking
        # again would be a third call on the failing path. The rejection still
        # stands: a padded page is not an improvement on a short one.
        return ship_polished(
            "density_dropped_after_overshoot_retry",
            f"Fill pass dropped evidence from {before_quality.evidence_density:.0%} to "
            f"{after_quality.evidence_density:.0%} after the overshoot retry",
        )
    if before_quality.bullets and _fill_density_rejected(
        before_quality.evidence_density, after_quality.evidence_density
    ):
        # PADDED, not filled — and the anchor means there is no layout left to
        # help, so the pass gets ONE retry with an evidence requirement before
        # the page ships short. See `_fill_density_rejected` for the two tiers.
        runtime.event(
            "resume_filler", "running",
            f"Fill pass dropped evidence from {before_quality.evidence_density:.0%} to "
            f"{after_quality.evidence_density:.0%} ({after_quality.bullets - before_quality.bullets} "
            f"bullets added, {after_quality.proof - before_quality.proof} of them proving); "
            f"retrying once with an evidence requirement",
        )
        retry_prefix, retry_suffix = build_fill_prompt(
            state["base_resume"],
            state["job_description"],
            draft,
            shortfall,
            risk_notes=getattr(runtime, "risk_notes", ""),
            shape=shape,
            strict=True,
            job_intent=state.get("job_intent"),
            positioning_plan=state.get("positioning_plan"),
            skills_candidates=skills_candidates,
            agentic=bool(getattr(runtime, "external_executor", False)),
        )
        try:
            filled = runtime.call_json_cached("resume_filler", retry_prefix, retry_suffix, max_tokens=30000)
        except TailoringCancelled:
            raise
        except Exception as exc:
            logger.exception("pipeline.resume_filler.retry_failed run_id=%s", runtime.run_id)
            runtime.event(
                "resume_filler", "retrying",
                "Evidence correction could not complete; waiting to retry instead of shipping the sparse draft",
            )
            raise RetryableTailoringStageError("resume_filler", "evidence_retry_failed") from exc
        if not resume_has_content(filled):
            runtime.event(
                "resume_filler", "retrying",
                "Evidence correction returned no usable resume; waiting to retry instead of shipping the sparse draft",
            )
            raise RetryableTailoringStageError("resume_filler", "evidence_retry_unusable")
        filled = _admit_fill(runtime, state, draft, filled, shape)
        after = measure_fill(filled, shape)
        candidates.append(filled)
        _record_fill(runtime, shortfall, after, retried=True)
        if not after["fits"]:
            return ship_polished(
                "evidence_retry_overshot",
                f"Retry overshot to about {after['pages']:.1f} pages",
            )
        after_quality = measure_quality(filled)
        if before_quality.bullets and _fill_density_rejected(
            before_quality.evidence_density, after_quality.evidence_density
        ):
            return ship_polished(
                "density_dropped_twice",
                f"Fill pass still dropped evidence after the evidence-required retry "
                f"({before_quality.evidence_density:.0%} to {after_quality.evidence_density:.0%})",
            )
    if after["pages"] < shortfall["pages"]:
        # It came back SHORTER. Told to add and having nothing to add, a model
        # will sometimes tidy instead; that is a net loss on the one axis this
        # pass exists for, and the draft it was given is the better document.
        return ship_polished(
            "returned_shorter",
            f"Fill pass returned a shorter resume ({after['pages']:.0%} vs {shortfall['pages']:.0%})",
        )
    if after["pages"] - shortfall["pages"] < FILL_UNCHANGED_PAGES:
        # It came back THE SAME. Nothing to salvage and nothing to lint: the
        # polished draft ships, and the record says the source was exhausted
        # rather than that a fill was kept. See `FILL_UNCHANGED_PAGES`.
        reason = "unchanged_after_source_retry" if (skills_candidates or evidence_candidates) else "unchanged"
        _record_fill(runtime, shortfall, after, accepted=False, reason=reason, retried=retried or None)
        runtime.event(
            "resume_filler", "completed",
            (f"Fill pass added nothing after reviewing unused source evidence and JD skills; "
             f"page ships at {shortfall['pages']:.0%}." if (skills_candidates or evidence_candidates) else
             f"Fill pass added nothing; page ships at {shortfall['pages']:.0%}. "
             f"Review the source before concluding it has no more relevant evidence."),
        )
        return {"final_resume": draft}
    regression = _editorial_regression(draft, filled, state["base_resume"])
    new_numbers = _introduced_unsourced_numbers(draft, filled, state["base_resume"])
    if regression or new_numbers:
        runtime.artifact("fill_editorial_rejection", {"findings": regression, "unsourced_numbers": sorted(new_numbers)})
        return ship_polished("editorial_regression", "Fill introduced a bullet defect")
    _record_fill(runtime, shortfall, after, accepted=True, reason="accepted", retried=retried or None)
    _record_post_fill_lint(runtime, state, filled, shape)
    runtime.event(
        "resume_filler", "completed",
        f"Page now {after['pages']:.0%} full (was {shortfall['pages']:.0%})",
    )
    return {"final_resume": filled, "filled": True}

#: Most-important first. The polisher is a minimal-diff editor; handed 12-18
#: findings it resolved 35% of them (244 -> 159 over 18 runs) and the ones it
#: skipped were not the least important. The order is what an interview would
#: punish first: a claim the source does not make, then the page's identity,
#: then what the page carries, then how it reads.
_FINDING_RANK: tuple[tuple[int, str], ...] = (
    (0, "appear nowhere in the original resume"),
    (0, "the original resume does not state"),
    (0, "are not in the original resume"),
    (0, "unsupported screening term"),
    (0, "repeated bullet"),
    (0, "result "),
    (0, "bullet mentions another entry"),
    (0, "source attribution mismatch"),
    (0, "lost its source framing"),
    (1, "mixed verb tenses"),
    (1, "clauses are joined with a hyphen"),
    (1, "bullet starts with a pasted label"),
    (1, "generic posting filler"),
    (1, "listed under `avoid`"),
    (1, "opens on none of it"),
    (1, "opens with a different identity"),
    (1, "shares almost no subject-matter vocabulary"),
    (1, "the positioning plan decided"),
    (2, "weld two contributions"),
    (2, "Cut the"),
    # "N bullets where 5 is the aim" ranked 5 (unranked) and fell below the
    # cap: the one finding that said "cut to 5" was never handed to the pass.
    (2, "is the aim"),
    (2, "projects carry"),
    (2, "supported screening term"),
    (2, "Restore it, worded exactly"),
    # THE SAME BUG AS THE "is the aim" LINE ABOVE, MEASURED THE SAME WAY.
    # Both skills findings matched no needle and ranked 5, and the real
    # draft_lint volumes are a median of 8 findings against a cap of 8: on
    # 152 of 260 stored runs (58%) the skills finding was ranked off the end
    # of the list and never handed to the polisher at all. A second run of
    # the Cisco posting shipped "Backend and Web Services", "Databases and
    # Cloud" and "REST API design and integration" with the check firing
    # correctly on every one of them and nobody downstream reading it.
    #
    # The item leaks rank with fabrication-adjacent defects because that is
    # what they are to a reader - a degree printed as a skill, a certificate
    # said twice - while the organization finding is a rename and sits with
    # the other craft findings.
    #
    # "skills item(s):" carries the capability-phrase leak too (see
    # `_ABSTRACT_CAPABILITY_NOUN_RE`). It is the same needle for the same
    # reason: the leak reads as machine output, and the polisher is the last
    # pass that can take the item off the page.
    (2, "skills item(s):"),
    (2, "SKILLS DEPTH:"),
    (2, "SKILLS GROUPING:"),
    (2, "placed in SKILLS print only inside a bullet"),
    # THE THIRD TIME IN THIS TUPLE, AND I ADDED THE LAST TWO. A finding that
    # matches no needle ranks 5 and is cut by POLISH_FINDINGS_LIMIT on the
    # 58% of runs that produce eight or more - so the stapled-term check
    # shipped, fired correctly on a real Cisco run, and never reached the
    # pass that could act on it. `test_every_finding_is_ranked` now fails the
    # build rather than waiting for the next resume to show it.
    (2, "end by NAMING a screening term"),
    (3, "ORGANIZED FOR THE SCREEN AND NOT FOR THE READER"),
    (3, "the posting asks repeatedly for"),
    (3, "stacked capability list"),
    (3, "stacks the abstract nouns"),
    (3, "sets as a single typeset line"),
    (3, "it has become a"),
    (4, "bullets prove anything"),
    (4, "EVIDENCE DENSITY"),
    (4, "the first bullet carries no measurable outcome"),
)
POLISH_FINDINGS_LIMIT = 8

def prioritize_findings(findings: list[str], limit: int = POLISH_FINDINGS_LIMIT) -> list[str]:
    """The findings the polisher is actually handed: deduplicated, ranked, capped."""

    def rank(text: str) -> int:
        for level, needle in _FINDING_RANK:
            if needle in text:
                return level
        return 5

    seen: set[str] = set()
    unique = [f for f in findings if not (f in seen or seen.add(f))]
    ordered = sorted(enumerate(unique), key=lambda pair: (rank(pair[1]), pair[0]))
    return [text for _index, text in ordered[:limit]]

def resume_polisher_node(state: ResumeGraphState) -> dict[str, Any]:

    runtime = state["runtime"]
    draft = state["draft_resume"]
    risk_notes = getattr(runtime, "risk_notes", "")
    shape = getattr(runtime, "shape", None)
    findings = lint_draft_resume(
        draft,
        state.get("job_analysis"),
        risk_notes=risk_notes,
        shape=shape,
        base_resume=state["base_resume"],
        job_description=state["job_description"],
        positioning_plan=state.get("positioning_plan"),
    )
    if findings:
        runtime.artifact("draft_lint", {"findings": findings})
    findings = prioritize_findings(findings)
    # THE LENGTH THE POLISH MUST RETURN, measured on what it is being handed.
    # The findings are already capped by `_cut_budget`; this states the target
    # they are capped against, so the pass is not left to infer a page budget
    # from a list of instructions that all say "cut".
    try:
        arriving = measure_fill(draft, shape)
        page_bullets, excess = _cut_budget_parts(draft, shape)
        contract = polish_length_contract(
            arriving["pages"],
            resume_shape.max_pages(shape or resume_shape.default_shape()),
            None if page_bullets is None else page_bullets + excess,
            aim_excess=excess,
            aim=resume_shape.target(shape or resume_shape.default_shape(), "experience", "role_bullets"),
            compact_page=_compact_page(shape),
        )
    except Exception:  # never let a measurement stop the pass that edits the page
        logger.warning("pipeline.polish_length_contract_failed run_id=%s", runtime.run_id, exc_info=True)
        contract = ""
    stable_prefix, variable_suffix = build_simple_polish_prompt(
        state["base_resume"],
        state["job_description"],
        draft,
        lint_findings=findings,
        risk_notes=risk_notes,
        shape=shape,
        job_intent=state.get("job_intent"),
        positioning_plan=state.get("positioning_plan"),
        length_contract=contract,
    )
    try:
        polished = runtime.call_json_cached("resume_polisher", stable_prefix, variable_suffix, max_tokens=30000)
    except TailoringCancelled:
        raise
    except Exception as exc:
        logger.exception("pipeline.resume_polisher.failed run_id=%s", runtime.run_id)
        runtime.event(
            "resume_polisher", "retrying",
            "Polish pass could not complete; waiting to retry the tailoring run instead of shipping an unpolished resume",
        )
        raise RetryableTailoringStageError("resume_polisher", "call_failed") from exc
    if not resume_has_content(polished):
        runtime.event(
            "resume_polisher", "retrying",
            "Polish pass returned no usable resume; waiting to retry instead of shipping the writer's draft",
        )
        raise RetryableTailoringStageError("resume_polisher", "no_usable_resume")
    polished = _apply_positioning_plan(polished, state.get("positioning_plan"))
    remaining = lint_draft_resume(
        polished,
        state.get("job_analysis"),
        shape=shape,
        base_resume=state["base_resume"],
        job_description=state["job_description"],
        positioning_plan=state.get("positioning_plan"),
    )
    if remaining:
        runtime.artifact("post_polish_lint", {"findings": remaining})
    # The polisher is the prose owner. Retry its own edit once if it left
    # broken bullets behind; do not defer copy-editing to a post-fit stage.
    polish_findings = _bullet_editorial_findings(polished, state["base_resume"])
    if polish_findings:
        correction = (
            "Revise your polished resume JSON to fix these bullet defects. Keep "
            "every role, project, bullet slot, source metric and its original owner. "
            "Rewrite malformed prose rather than dropping evidence or borrowing "
            "claims from the job description. Return the complete resume JSON only."
        )
        context = (
            "original_resume:\n" + state["base_resume"] +
            "\n\nfindings:\n" + json.dumps(polish_findings[:20], ensure_ascii=False) +
            "\n\npolished_resume:\n" + json.dumps(polished, ensure_ascii=False)
        )
        try:
            candidate = runtime.call_json_cached("resume_polisher", correction, context, max_tokens=30000)
        except TailoringCancelled:
            raise
        except Exception as exc:
            from app.services.errors import RETRYABLE_CLASSES, classify
            if classify(exc) in RETRYABLE_CLASSES:
                raise
            logger.warning("pipeline.polisher_local_edit_failed run_id=%s", runtime.run_id, exc_info=True)
            candidate = None
        accepted = _editorial_revision_accepted(polished, candidate, state["base_resume"])
        runtime.artifact("polisher_editorial_check", {
            "before": polish_findings, "accepted": bool(accepted),
        })
        if accepted:
            polished = _apply_positioning_plan(candidate, state.get("positioning_plan"))
    remaining_critical = [record for finding in _bullet_editorial_findings(polished, state["base_resume"])
                          if (record := _bullet_issue_record(finding))["code"] in _CRITICAL_BULLET_CODES]
    warnings = []
    if remaining_critical:
        runtime.artifact("polisher_unresolved_bullets", {"findings": remaining_critical})
        warnings.append(f"Editorial review needs attention: {len(remaining_critical)} bullet issue(s) remained after polishing.")
    # PERSIST THE POLISHED PAGE, so a later replay can separate a polish mutation
    # from a completion mutation. Without it, "the writer was clean but the final
    # page broke" cannot be attributed past the writer. Stored like `draft_resume`
    # (the normalized resume body), the same shape the replay harness reads.
    runtime.artifact("post_polish_resume", normalize_resume_for_latex(polished))
    return {"final_resume": polished, "editorial_warnings": warnings}

def _positioning_audit_passed(audit: dict[str, Any] | None) -> bool:

    return (
        isinstance(audit, dict)
        and audit.get("pass") is True
        and audit.get("primary_function_visible") is True
        and audit.get("dominant_signal_matches_primary_function") is True
    )

def _run_positioning_audit(
    state: ResumeGraphState,
    visible_resume: dict[str, Any],
) -> dict[str, Any]:

    runtime = state["runtime"]
    stable_prefix, variable_suffix = build_positioning_audit_prompt(
        normalize_resume_for_latex(visible_resume),
        state.get("job_intent") or {},
        state.get("positioning_plan") or {},
        shape=getattr(runtime, "shape", None),
    )
    audit = _required_contract_call(
        runtime,
        "resume_positioning_auditor",
        stable_prefix,
        variable_suffix,
        required=("expected_reader_classification", "perceived_reader_classification"),
    )
    if (
        not isinstance(audit.get("pass"), bool)
        or not isinstance(audit.get("primary_function_visible"), bool)
        or not isinstance(audit.get("dominant_signal_matches_primary_function"), bool)
        or not isinstance(audit.get("findings", []), list)
    ):
        runtime.event(
            "resume_positioning_auditor", "retrying",
            "Role-perception audit returned an incomplete verdict; waiting to retry",
        )
        raise RetryableTailoringStageError("resume_positioning_auditor", "incomplete_verdict")
    return audit

def positioning_gate_node(state: ResumeGraphState) -> dict[str, Any]:
    """Improve visible role fit, then deliver the best truthful page with its audit."""

    runtime = state["runtime"]
    draft = state.get("final_resume") or state["draft_resume"]
    # Completion restores reverse chronology. Audit that same visible role order:
    # otherwise a repair can "pass" by promoting an older role that completion
    # immediately moves back below the recent one.
    from app.services.resumes.tailoring.stages.editorial_safety import normalize_experience_order

    draft, _ = normalize_experience_order(draft)
    plan = state.get("positioning_plan") or {}
    audit = _run_positioning_audit(state, draft)
    runtime.artifact("positioning_audit", audit)
    if _positioning_audit_passed(audit):
        runtime.event(
            "resume_positioning_auditor", "completed",
            f"Visible resume signals {audit.get('perceived_reader_classification')}",
        )
        return {"final_resume": draft, "positioning_audit": audit}

    # With no source evidence for the primary function, a repair cannot
    # truthfully add it. Ship the usable draft with the honest failed audit
    # rather than spend a model call or discard the candidate's resume.
    if str(plan.get("primary_function_support") or "").strip().lower() == "unsupported":
        runtime.event(
            "resume_positioning_auditor", "warning",
            "The source does not support the posting's primary function; delivering the best truthful resume",
            {"audit": audit},
        )
        return {"final_resume": draft, "positioning_audit": audit}

    repaired, repaired_audit = _attempt_positioning_repair(
        state, draft, audit, plan, retry=False,
        repair_artifact="positioning_repair",
        audit_artifact="positioning_audit_after_repair",
    )

    first_repair, first_repair_audit = repaired, repaired_audit

    # A FAILED REPAIR GETS ONE MORE PASS. The first repair is the pass that can
    # come back having made no edit at all, and the retry is the same bargain
    # the fill router strikes: the lesser failure had one and the worse one had
    # none.
    #
    # THE TRIGGER IS THE FAILURE, NOT A PAGE COMPARISON, and run b9463cd0
    # (2026-09-22) is why. Its repair returned the same empty summary it was
    # told to fill, and its re-audit moved the PHRASE it used for the candidate
    # pool ("Backend integration and AI-enabled software engineering" ->
    # "Software engineer focused on AI/LLM platforms, logistics") while leaving
    # the finding that mattered standing. A trigger keyed on "the page or the
    # classification changed" would have skipped exactly the run this exists
    # for. So the second pass is bought on the failure and told which findings
    # survived its own last output; it is bounded at one, and the plan claimed
    # support to reach this line at all.
    if not _positioning_audit_passed(repaired_audit):
        runtime.event(
            "resume_positioning_repair", "retrying",
            "The repair did not pass the gate; retrying it once against the findings it left standing",
        )
        repaired, repaired_audit = _attempt_positioning_repair(
            state, repaired, repaired_audit, plan, retry=True,
            repair_artifact="positioning_repair_retry",
            audit_artifact="positioning_audit_after_repair_retry",
        )

    if not _positioning_audit_passed(repaired_audit):
        # A qualitative audit is feedback, not permission to discard a usable,
        # truthful document. Prefer the candidate with the strongest concrete
        # audit signals; on a tie keep the latest targeted edit. Preserve the
        # failed verdict in the result so nobody mistakes this for a gate pass.
        candidates = (
            ("polished", draft, audit),
            ("repair", first_repair, first_repair_audit),
            ("repair_retry", repaired, repaired_audit),
        )
        _, (stage, repaired, repaired_audit) = max(
            enumerate(candidates),
            key=lambda indexed: (
                sum(indexed[1][2].get(key) is True for key in (
                    "primary_function_visible", "dominant_signal_matches_primary_function",
                )),
                indexed[0],
            ),
        )
        runtime.artifact("positioning_best_effort", {"selected": stage, "audit": repaired_audit})
        runtime.event(
            "resume_positioning_repair", "warning",
            "Positioning audit still found a mismatch; delivering the best truthful resume instead of failing the run",
            {"selected": stage, "findings": [_finding_sentence(item) for item in (repaired_audit.get("findings") or [])]},
        )
    remaining = lint_draft_resume(
        repaired,
        state.get("job_analysis"),
        risk_notes=getattr(runtime, "risk_notes", ""),
        shape=getattr(runtime, "shape", None),
        base_resume=state["base_resume"],
        job_description=state["job_description"],
        positioning_plan=plan,
    )
    if remaining:
        runtime.artifact("post_positioning_repair_lint", {"findings": remaining})
    if _positioning_audit_passed(repaired_audit):
        runtime.event(
            "resume_positioning_repair", "completed",
            f"Repositioned resume now signals {repaired_audit.get('perceived_reader_classification')}",
        )
    return {"final_resume": repaired, "positioning_audit": repaired_audit}

def _attempt_positioning_repair(
    state: ResumeGraphState,
    draft: dict[str, Any],
    audit: dict[str, Any],
    plan: dict[str, Any],
    *,
    retry: bool,
    repair_artifact: str,
    audit_artifact: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One repair pass, ending in an audit of the page it produced.

    Factored out because the gate can ask for this twice. The `retry` flag
    changes the prompt, which is what makes the second call a fresh model pass
    rather than the checkpointed first answer — see `_retry_block`.
    """

    runtime = state["runtime"]
    runtime.event(
        "resume_positioning_repair", "running",
        (
            "Repairing the page again against the finding the last repair left standing"
            if retry else
            "Visible resume signals the wrong candidate pool; repairing emphasis and section priority"
        ),
        {
            "expected": audit.get("expected_reader_classification"),
            "perceived": audit.get("perceived_reader_classification"),
            "findings": [_finding_sentence(item) for item in (audit.get("findings") or [])],
        },
    )
    stable_prefix, variable_suffix = build_positioning_repair_prompt(
        state["base_resume"],
        state["job_description"],
        draft,
        state.get("job_intent") or {},
        plan,
        audit,
        risk_notes=getattr(runtime, "risk_notes", ""),
        shape=getattr(runtime, "shape", None),
        retry=retry,
    )
    try:
        repaired = runtime.call_json_cached(
            "resume_positioning_repair", stable_prefix, variable_suffix, max_tokens=30000
        )
    except TailoringCancelled:
        raise
    except Exception as exc:
        logger.exception("pipeline.resume_positioning_repair.failed run_id=%s", runtime.run_id)
        runtime.event(
            "resume_positioning_repair", "retrying",
            "Positioning repair could not complete; waiting to retry the tailoring run",
        )
        raise RetryableTailoringStageError("resume_positioning_repair", "call_failed") from exc
    if not resume_has_content(repaired):
        runtime.event(
            "resume_positioning_repair", "retrying",
            "Positioning repair returned no usable resume; waiting to retry",
        )
        raise RetryableTailoringStageError("resume_positioning_repair", "no_usable_resume")

    repaired = _apply_positioning_plan(_freeze_certifications(repaired, draft), plan)
    regression = _editorial_regression(draft, repaired, state["base_resume"])
    new_numbers = _introduced_unsourced_numbers(draft, repaired, state["base_resume"])
    if regression or new_numbers:
        runtime.artifact(repair_artifact + "_rejected", {"editorial_findings": regression, "unsourced_numbers": sorted(new_numbers)})
        repaired = draft
    # Keep the audit and the recorded repair in the role order completion ships.
    # A model's suggestion to put an older role first is not a durable repair.
    from app.services.resumes.tailoring.stages.editorial_safety import normalize_experience_order

    repaired, _ = normalize_experience_order(repaired)
    runtime.artifact(repair_artifact, normalize_resume_for_latex(repaired))
    repaired_audit = _run_positioning_audit(state, repaired)
    runtime.artifact(audit_artifact, repaired_audit)
    return repaired, repaired_audit

#: The audit contract asks each finding for three things (the issue, the
#: visible signal, and the smallest truthful repair) and the schema declares
#: them as an object. Flatten them into readable warnings and timeline details
#: rather than presenting a raw Python dict to the user.
_FINDING_FIELDS = (
    ("issue", ""),
    ("visible_signal", "Visible signal"),
    ("smallest_truthful_repair", "Smallest truthful repair"),
)

def _finding_sentence(item: Any) -> str:
    """One audit finding as a sentence, whatever shape the model returned it in."""

    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        parts = []
        for key, label in _FINDING_FIELDS:
            value = str(item.get(key) or "").strip().rstrip(".")
            if value:
                parts.append(f"{label}: {value}" if label else value)
        if parts:
            return ". ".join(parts) + "."
        # An object under keys the contract does not name: use the first
        # readable value rather than handing the user a repr.
        for value in item.values():
            text = str(value or "").strip()
            if text:
                return text
        return ""
    return str(item).strip()

def _emphasis_bullet_lists(resume: dict[str, Any]) -> list[list[str]]:
    lists: list[list[str]] = []

    def collect(items: Any) -> None:
        for item in items or []:
            if isinstance(item, dict) and isinstance(item.get("bullets"), list):
                lists.append(item["bullets"])

    collect(resume.get("experience"))
    projects = resume.get("projects") or []
    collect(projects.get("items") if isinstance(projects, dict) else projects)
    for section_key in ("additional_sections", "extra_sections"):
        for section in resume.get(section_key) or []:
            if isinstance(section, dict):
                collect(section.get("items"))
    return lists

def _polish_bold_emphasis(
    runtime: Any,
    draft: dict[str, Any],
    job_description: str,
    positioning_plan: dict[str, Any] | None,
    shape: dict[str, Any] | None,
) -> tuple[dict[str, Any], bool]:
    """Let the polisher choose phrases, then accept markup-only edits.

    This happens after filling because the fill pass can add the best bullet on
    the page. The model returns exact spans rather than another whole resume;
    every accepted change is therefore reversible Markdown around existing
    words, and a bad response cannot rewrite or fabricate a career fact.
    """

    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    if not isinstance(resume, dict) or not hasattr(runtime, "call_json_cached"):
        return draft, False
    original_lists = _emphasis_bullet_lists(resume)
    bullets = [
        (items, index, value, _LINT_BOLD_RE.sub(r"\1", value))
        for items in original_lists
        for index, value in enumerate(items)
        if isinstance(value, str) and value.strip()
    ]
    if len(bullets) < 4:
        return draft, False
    existing = [_LINT_BOLD_RE.findall(value) for _, _, value, _ in bullets]
    anchored = sum(bool(spans) for spans in existing)
    if anchored >= max(2, round(len(bullets) * 0.35)) and any(
        not re.search(r"\d", span) for spans in existing for span in spans
    ):
        return draft, True

    role_count = len(resume.get("experience") or [])
    list_group = {id(items): group for group, items in enumerate(original_lists)}
    numbered = [
        {"index": number, "section": "Experience" if list_group[id(items)] < role_count else "Projects or other work",
         "text": plain}
        for number, (items, _index, _value, plain) in enumerate(bullets)
    ]
    stable_prefix, variable_suffix = build_emphasis_prompt(numbered, job_description, positioning_plan)
    try:
        response = runtime.call_json_cached("resume_polisher", stable_prefix, variable_suffix, max_tokens=5000)
    except TailoringCancelled:
        raise
    except Exception:
        logger.exception("pipeline.resume_emphasis.failed run_id=%s", runtime.run_id)
        runtime.event("resume_polisher", "info", "Focused emphasis edit failed; keeping the finished resume text")
        return draft, False

    requested = response.get("anchors") if isinstance(response, dict) else None
    if not isinstance(requested, list):
        return draft, False
    selected: list[tuple[int, str]] = []
    seen_indexes: set[int] = set()
    seen_spans: set[str] = set()
    limit = max(1, int(len(bullets) * 0.60))
    for item in requested:
        if not isinstance(item, dict):
            continue
        number, span = item.get("index"), item.get("span")
        if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number < len(bullets):
            continue
        if not isinstance(span, str):
            continue
        span = span.strip()
        plain = bullets[number][3]
        if (
            number in seen_indexes or not 2 <= len(span.split()) <= 6 or len(span) > 80
            or span == plain or span not in plain or span.lower() in seen_spans
        ):
            continue
        selected.append((number, span))
        seen_indexes.add(number)
        seen_spans.add(span.lower())
        if len(selected) >= limit:
            break
    if len(selected) < max(1, (len(bullets) + 3) // 4) or not any(
        not re.search(r"\d", span) for _, span in selected
    ):
        runtime.event("resume_polisher", "info", "Focused emphasis selection was incomplete; keeping existing anchors")
        return draft, False

    def marked(picks: list[tuple[int, str]]) -> dict[str, Any]:
        updated = deepcopy(draft)
        updated_resume = updated.get("resume") if isinstance(updated.get("resume"), dict) else updated
        copied_lists = _emphasis_bullet_lists(updated_resume)
        list_map = {id(original): copy for original, copy in zip(original_lists, copied_lists)}
        # The response defines the final set. Remove old markers only after the
        # selection has passed validation, then insert exact source substrings.
        for items, index, _value, plain in bullets:
            list_map[id(items)][index] = plain
        for number, span in picks:
            items, index, _value, plain = bullets[number]
            list_map[id(items)][index] = plain.replace(span, f"**{span}**", 1)
        return updated

    polished = marked(selected)
    if _compact_page(shape):
        while selected and not measure_fill(polished, shape)["fits"]:
            selected.pop()
            polished = marked(selected)
    if not selected:
        return draft, False
    runtime.artifact("emphasis_selection", {
        "anchors": len(selected),
        "qualitative": sum(not re.search(r"\d", span) for _, span in selected),
    })
    return polished, True

def _add_result_emphasis(draft: dict[str, Any]) -> dict[str, Any]:
    """Supply sparse visual anchors when a writer returned plain bullet text.

    Only wrap a measured value already present in the bullet. This pass does
    not try to infer an outcome from a qualitative claim, and leaves existing
    model-chosen anchors intact. Run it before page fitting so bold widths are
    included in the final layout calculation.
    """

    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    if not isinstance(resume, dict):
        return draft
    original_lists = _emphasis_bullet_lists(resume)
    bullets = [
        (items, index, value)
        for items in original_lists
        for index, value in enumerate(items)
        if isinstance(value, str) and value.strip()
    ]
    if not bullets:
        return draft

    target = max(1, len(bullets) // 2)
    anchored = sum(bool(_LINT_BOLD_RE.search(value)) for _, _, value in bullets)
    if anchored >= target:
        return draft
    candidates: list[tuple[int, list[str], int, str, int, int]] = []
    for order, (items, index, value) in enumerate(bullets):
        if _LINT_BOLD_RE.search(value) or "**" in value:
            continue
        matches = [
            match for match in _LINT_METRIC_RE.finditer(value)
            if len(match.group(0)) <= 80 and not match.group(0).lower().startswith("of ")
        ]
        if matches:
            # The last measured value in a bullet is often its result rather
            # than its opening scope. Keep a before/after unit together.
            match = matches[-1]
            start, end = match.span()
            if match.group(0).lower().startswith("from "):
                unit = re.match(r"\s+[A-Za-z][\w-]*", value[end:])
                if unit and re.fullmatch(_LINT_METRIC_UNITS, unit.group().strip(), re.I) and end + unit.end() - start <= 80:
                    end += unit.end()
            candidates.append((order, items, index, value, start, end))
    if not candidates:
        return draft

    updated = deepcopy(draft)
    updated_resume = updated.get("resume") if isinstance(updated.get("resume"), dict) else updated
    # Locate the corresponding list in the copy by order, avoiding mutation of
    # the draft kept in the graph state for diagnostics and retries.
    copied_lists = _emphasis_bullet_lists(updated_resume)
    list_map = {id(original): copy for original, copy in zip(original_lists, copied_lists)}
    for _, items, index, value, start, end in candidates[:target - anchored]:
        copy = list_map[id(items)]
        copy[index] = value[:start] + "**" + value[start:end] + "**" + value[end:]
    return updated

def _final_fill_applies(verdict: dict[str, Any]) -> bool:
    """The only verdict the gate's one final fill attempt is allowed on.

    UNDER-FILLED, RENDERED, INSIDE THE CEILING AND INSIDE THE MARGINS. An
    over-budget document, one that prints outside its margins, or one the
    renderer could not measure is not a length shortfall with material behind
    it: adding content can only make the first two worse, and the third is not
    a content problem at all. `page_verdict` marks the unmeasurable document
    with `under_filled: None`, so `is True` is the whole test for "the renderer
    said this page is short"; the remaining clauses refuse the documented
    counter-cases if a verdict ever carries them.
    """

    return (
        verdict.get("under_filled") is True
        and verdict.get("over_budget") is not True
        and verdict.get("within_bounds") is not False
        and verdict.get("measurement") in (None, "rendered")
        and verdict.get("measurement_supported") is not False
    )

#: THE FINAL-FILL RULE FOR A DOCUMENT (owner's rule, revised).
#:
#:     >= 0.95         ships as is (the density floor `page_verdict` enforces)
#:     <  0.95         EXPANDED, never refused: line spacing, font size and both
#:                     margins are raised — smallest change first — until the
#:                     page reaches `ONE_PAGE_FILL_TARGET` or no permitted
#:                     setting can reach it on one page, and the best fill
#:                     actually available is what ships
#:
#: THERE IS NO REFUSAL AND NO RERUN. A short page used to discard the attempt
#: and run the whole pipeline again, then fail the run outright under
#: `UNDERFILL_REJECT_FLOOR`. Both are gone: a finished, honest document is not
#: thrown away because its page has white space in it, and the layout is the
#: lever that closes white space without inventing a single fact. The run that
#: still cannot fill the page ships with the usual density warning instead.
#:
#: THE TARGET IS NOT THE PAGE CEILING. `ONE_PAGE_FILL_TARGET` sits deliberately
#: below 1.0 so a page that has been opened up cannot spill onto a second page
#: on the next measurement: every candidate the search accepts is required to
#: keep its rendered fill, and the search never spends a setting that measures
#: over budget. `ONE_PAGE_DENSITY_FLOOR` stays at 0.95 because it is the
#: acceptance rule; the target only decides how much of the remaining gap to
#: close.
ONE_PAGE_DENSITY_FLOOR = 0.95
#: The typography search's own resolution: a quarter point of type is the
#: layout slider's `font_size_pt` step, 0.05in is both margins' step, and the
#: spacing step is the smallest change the renderer's 2dp rounding keeps.
#: A HARD CEILING ON PAGE VERDICTS, so a pathological document cannot turn this
#: into an unbounded render loop. The full search is type sizes (up to 17) x
#: leadings (up to 5) at the measured margins, plus the margin pass (up to 8
#: margin settings x the leadings) when that fails, so the ceiling sits above
#: the whole space rather than inside it — at roughly a millisecond a render it
#: is a bound on pathological input, not a performance budget. A search that
#: does hit it still ships the fullest page it has already measured.


#: How the last `_adjust_typography_to_floor` call resolved, for the caller to
#: record on the run. Module-level rather than returned because the caller
#: wants the layout and verdict it already destructures; None when the last
#: call found nothing raisable.

#: How many bullets a rendered-ceiling tightening may remove. The fitter above
#: cuts against an ESTIMATE of the page; this pass cuts against the PDF the
#: reader actually receives, and it exists because those two disagreed.

#: How many role bullets one project restore may take to make room for itself.
#: A project is two or three bullets, so this is that plus one; past it the
#: trade stops being "a project earns its place" and becomes a rewrite.

#: `plan_entry_relevance` values an OMITTED project may carry and still be
#: restored onto a page that rendered short. `irrelevant` is excluded because
#: the plan has already said the entry contributes nothing to this target;
#: everything else is real experience the plan judged merely weaker, and the
#: rendered page is the measurement that says the space was there.

#: How many projects one page may take back from the plan's omissions.
#:
#: A page that renders at 62-70% of its one-page ceiling needs three or four
#: projects' worth of bullets, not one, so a single restore cannot close the
#: gap it was admitted for. Bounded rather than looped-to-fill: past three the
#: pass is rebuilding the plan, not repairing a space decision, and every
#: restore still has to fit the ceiling and hold the page's evidence density.
MAX_PROJECT_RESTORES_PER_PAGE = 3

#: One bullet in the CANDIDATE'S OWN resume text ("- ", "* ", "1."). The
#: prompts module keeps its own copy for the same purpose; this module reads the
#: source document directly here and does not reach across for a private name.

def _retryable_provider_error(exc: BaseException) -> str:
    """The provider error code on `exc`, when that code is worth a retry.

    `_raise_for_provider_error` stamps the provider's own code onto the
    `HTTPException` it raises; this reads it back. Only the codes named in
    `llm.RETRYABLE_PROVIDER_ERROR_CODES` qualify — a malformed request repeats
    identically and must keep failing at the first attempt.
    """

    from app.services import llm

    headers = getattr(exc, "headers", None)
    if not isinstance(headers, dict):
        return ""
    code = str(headers.get("x-provider-error-code") or "").strip()
    return code if code in llm.RETRYABLE_PROVIDER_ERROR_CODES else ""

#: A header title longer than this is a sentence, a requisition line or a pasted
#: posting paragraph, not a role. The analyst is asked for two to six words;
#: these are the outer bounds at which the posting's own cleaned title is the
#: safer answer than the model's.
_HEADER_TITLE_MAX_CHARS = 80
_HEADER_TITLE_MAX_WORDS = 8

def _header_title(state: ResumeGraphState) -> str:
    """The role the resume header prints.

    THE ANALYST'S OWN READING IS THE SOURCE. It has just read the whole posting
    and is told, in the job-intent contract, that this string is printed under
    the candidate's name above their contact details — which is a judgement no
    list of suffixes can make. The cleaned posting title is the FALLBACK, for a
    blank answer, a non-OpenAI route with no strict schema, or a reply that is
    longer than a title.

    THE ANSWER IS CLEANED TOO. The model is told to drop the board's padding,
    and one that echoes the posting's title verbatim must not put
    "(Toronto-based)" in the header because the instruction was missed.
    """

    proposed = str((state.get("job_intent") or {}).get("header_title") or "").strip()
    if (
        proposed
        and "\n" not in proposed
        and len(proposed) <= _HEADER_TITLE_MAX_CHARS
        and len(proposed.split()) <= _HEADER_TITLE_MAX_WORDS
    ):
        return clean_role_title(proposed)
    return clean_role_title(state.get("role_title") or "")

def _with_target_title(draft: dict[str, Any], title: str) -> dict[str, Any]:
    """Put the resolved header title in the resume object the renderers read.

    The posting's identity belongs to the document, not beside it: every
    renderer reaches the resume through this object, so a title placed next to
    it is dropped on the way to the PDF.
    """

    if isinstance(draft.get("resume"), dict):
        return {**draft, "resume": {**draft["resume"], "target_title": title}}
    return {**draft, "target_title": title}

def _assert_source_attribution(resume: dict[str, Any], base_resume: str, runtime: Any) -> None:
    """Block publication of a claim whose source belongs to another entry."""
    from app.services.resumes.tailoring.stages.editorial_safety import source_claim_findings

    owner_errors = [finding for finding in source_claim_findings(resume, base_resume)
                    if "source attribution mismatch" in finding]
    if owner_errors:
        runtime.artifact("source_attribution_block", {"findings": owner_errors})
        raise HTTPException(status_code=502, detail="Tailored resume could not preserve the source ownership of its claims.")

def _assert_no_copied_jd_prose(
    resume: dict[str, Any], base_resume: str, job_description: str, runtime: Any,
) -> None:
    """Do not publish a long, source-absent sentence fragment from the posting."""
    from app.services.resumes.tailoring.stages.editorial_safety import copied_jd_findings

    findings = copied_jd_findings(resume, base_resume, job_description)
    if findings:
        runtime.artifact("copied_jd_prose_block", {"findings": findings})
        raise HTTPException(status_code=502, detail="Tailored resume copied unsupported wording from the job description.")

def _exact_bullet_report(document: dict[str, Any], shape: dict[str, Any]) -> dict[str, Any]:
    counts = resume_shape.normalize(shape)["exact_bullets"]
    body = document.get("resume") if isinstance(document.get("resume"), dict) else document
    failures: list[dict[str, Any]] = []
    for key, exact in counts.items():
        if exact is None:
            continue
        section = body.get(key) or []
        items = section.get("items") if isinstance(section, dict) else section
        for index, item in enumerate(items or []):
            if isinstance(item, dict):
                actual = len(item.get("bullets") or [])
                if actual != exact:
                    failures.append({"ref": f"{key}[{index}]", "expected": exact, "actual": actual})
    return {"requested": counts, "satisfied": not failures, "unmet": failures}


def _exact_fit_candidate(
    runtime: Any, page: dict[str, Any], shape: dict[str, Any],
    source: str, sections: list[str], hidden: list[str], budget: int,
) -> dict[str, Any] | None:
    """Try one shorter rewrite; reject changed slots, claims, or worse fit."""
    from app.services.resumes.tailoring.stages.editorial_safety import preserves_editorial_evidence

    def slots(document: dict[str, Any]) -> dict[str, list[int]]:
        body = document.get("resume") if isinstance(document.get("resume"), dict) else document
        projects = body.get("projects") or {}
        items = projects.get("items") if isinstance(projects, dict) else projects
        return {"experience": [len(row.get("bullets") or []) for row in body.get("experience") or []],
                "projects": [len(row.get("bullets") or []) for row in items or []]}

    before = fit_layout(page, section_order=sections or None, hidden_sections=hidden or None,
                        max_pages=budget, relax=True, hold=_shipping_pins(shape))
    if before["fits"]:
        return None
    prefix, suffix = build_exact_fit_prompt(source, page, resume_shape.normalize(shape)["exact_bullets"])
    try:
        candidate = runtime.call_json_cached("resume_exact_fit", prefix, suffix, max_tokens=30000)
    except TailoringCancelled:
        raise
    except Exception:
        logger.warning("pipeline.exact_fit_failed run_id=%s", runtime.run_id, exc_info=True)
        runtime.artifact("exact_fit_rewrite", {"accepted": False, "reason": "model_call_failed"})
        return None
    valid = (isinstance(candidate, dict) and not validate_final_resume(candidate)
             and slots(page) == slots(candidate)
             and preserves_editorial_evidence(page, candidate)
             and not _introduced_unsourced_numbers(page, candidate, source))
    if not valid:
        runtime.artifact("exact_fit_rewrite", {"accepted": False, "reason": "count_or_evidence_changed"})
        return None
    # Apply ONLY the revised bullet text; keep all original metadata, summary,
    # skills, credentials, headings and headline lines byte-for-byte.
    revised_body = candidate.get("resume") if isinstance(candidate.get("resume"), dict) else candidate
    candidate = deepcopy(page)
    body = candidate.get("resume") if isinstance(candidate.get("resume"), dict) else candidate
    for index, role in enumerate(body.get("experience") or []):
        role["bullets"] = revised_body["experience"][index]["bullets"]
    old_projects = body.get("projects") or {}
    new_projects = revised_body.get("projects") or {}
    old_items = old_projects.get("items") if isinstance(old_projects, dict) else old_projects
    new_items = new_projects.get("items") if isinstance(new_projects, dict) else new_projects
    for index, project in enumerate(old_items or []):
        project["bullets"] = new_items[index]["bullets"]
    after = fit_layout(candidate, section_order=sections or None, hidden_sections=hidden or None,
                       max_pages=budget, relax=True, hold=_shipping_pins(shape))
    accepted = after["estimated_pages"] < before["estimated_pages"]
    runtime.artifact("exact_fit_rewrite", {
        "accepted": accepted, "before_pages": before["estimated_pages"],
        "after_pages": after["estimated_pages"],
    })
    return candidate if accepted else None


def complete_run_node(state: ResumeGraphState) -> dict[str, Any]:

    runtime = state["runtime"]
    final_resume = state.get("final_resume") or state["draft_resume"]
    # The role this document is for. Resolved ONCE, from the analyst's reading
    # of the posting, and re-applied to whatever draft actually ships below.
    shape = getattr(runtime, "shape", None) or resume_shape.default_shape()
    header_title = resume_shape.headline_for(shape, _header_title(state))
    final_resume = _with_target_title(final_resume, header_title)
    if not resume_has_content(final_resume):
        raise HTTPException(status_code=502, detail="Generation stage returned no usable resume JSON.")
    final_resume, unstated_products = _prune_unstated_product_skills(
        final_resume, state.get("base_resume") or "", state.get("positioning_plan"),
    )
    if unstated_products:
        runtime.artifact("skills_source_prune", {"removed": unstated_products})
        runtime.event("complete_run", "info", f"Removed {len(unstated_products)} product name(s) absent from the source resume")
    # THE SAME GUARANTEE FOR THE POSTING'S OWN WORDS. `_prune_unstated_product_skills`
    # catches an invented product; this catches the posting's capability phrase
    # printed as if it were one ("Prompts", "Test Suites", "Observability
    # Tooling", "Evaluation Harnesses", "RAG Architecture" all shipped on run
    # 4648b28c). The planner's term_map rules and the polisher's lint are the
    # first two lines of defense — this is the deterministic one that runs
    # regardless of whether either worked, before the page is measured.
    final_resume, lifted_skills = _prune_lifted_jd_phrase_skills(
        final_resume, state.get("base_resume") or "", state.get("job_description") or "",
    )
    if lifted_skills:
        runtime.artifact("skills_lifted_phrase_prune", {"changes": lifted_skills})
        salvaged = sum(1 for change in lifted_skills if change.get("to"))
        dropped = len(lifted_skills) - salvaged
        parts = []
        if dropped:
            parts.append(f"dropped {dropped} posting-phrase skill item(s)")
        if salvaged:
            parts.append(f"replaced {salvaged} with the source-stated name inside them")
        runtime.event("complete_run", "info", "Skills: " + "; ".join(parts))
    # ONE CROSS-SECTION SELECTION, ENFORCED ONCE. `project_plan: omit` and
    # `role_plan: omit` used to be executed in two separate passes, so a
    # lower-relevance section could survive while a higher-relevance one was
    # omitted merely because they were never compared. `enforce_resolved_selection`
    # resolves the plan's `allocation`/`priority`/`entry_ranking` into ONE
    # selection and applies it through the same tested matchers; with no
    # comparable global ranking it is byte-for-byte the old two-pass behaviour.
    # The cuts are still recorded under their original artifact names so the
    # run's cut log and its readers keep working.
    final_resume, role_cuts, omission_cuts = enforce_resolved_selection(
        final_resume, state.get("positioning_plan"), shape,
    )
    if role_cuts:
        runtime.artifact("role_plan", {"cuts": role_cuts})
        runtime.event("complete_run", "info", "; ".join(role_cuts))
    if omission_cuts:
        runtime.artifact("project_plan", {"cuts": omission_cuts})
        runtime.event("complete_run", "info", "; ".join(omission_cuts))
    # THE USER'S ENTRY CAPS ARE A GUARANTEE, NOT A HINT. Everything above is
    # instruction: the planner is handed the caps and the writer is told to
    # obey them, and a model that forgets either still gets corrected here,
    # before the page is measured, so the fit is priced against the document
    # that will actually print. It removes entries and does nothing else — no
    # invention, no refill to a quota. See `enforce_entry_limits`.
    final_resume, entry_cuts = enforce_entry_limits(
        final_resume, shape, state.get("positioning_plan"),
    )
    if entry_cuts:
        runtime.artifact("entry_limits", {"cuts": entry_cuts})
        runtime.event("complete_run", "info", "; ".join(entry_cuts))
    from app.services.resumes.tailoring.stages.editorial_safety import normalize_experience_order
    final_resume, reordered = normalize_experience_order(final_resume)
    if reordered:
        runtime.event("complete_run", "info", "Restored reverse-chronological work history using the roles' stated dates")
    # THE HEADLINES, ON THE ENTRIES THAT WILL SHIP AND BEFORE THE PAGE IS
    # FITTED. Selection and the user's caps have run, so no call is spent on an
    # entry that is about to be cut; the fitter below sees each headline as the
    # printed line it is. See `headlines`.
    from app.services.resumes.tailoring.prompts.headlines import restore_headlines, write_headlines

    final_resume, written_name, headline_report = write_headlines(
        runtime, final_resume, shape,
        role=_header_title(state),
        base_resume=state.get("base_resume") or "",
        job_description=state.get("job_description") or "",
        named_tools=[
            str(tool) for tool in ((state.get("job_intent") or {}).get("named_tools") or [])
            if isinstance(tool, str)
        ],
    )
    if written_name:
        header_title = written_name
        final_resume = _with_target_title(final_resume, header_title)
    # THE CHECKED HEADLINES, KEPT. The model passes below return entries in the
    # writer's schema, which has no headline field; each result is put back
    # through `restore_headlines` before it is measured. See there.
    checked_headlines = final_resume
    if headline_report.get("written") or headline_report.get("dropped") or written_name:
        runtime.artifact("headlines", headline_report)
        if headline_report.get("dropped"):
            runtime.event(
                "complete_run", "info",
                f"Dropped {len(headline_report['dropped'])} headline(s) the original resume does not support",
            )
    sections, hidden = _section_plan(final_resume, shape)

    # FIT THE PAGE BEFORE RENDERING IT. The run used to ship fixed
    # 10pt/0.55in/1.00 whatever it had written, so a resume that ran long
    # arrived as a ragged two-pager and a short one as a half-empty page — and
    # the only way out was the reader opening the Layout panel and guessing.
    # The rulebook had always promised this step ("margins, font size, and
    # spacing are adjusted by layout tools after writing"); this is that tool.
    # WHAT SHIPPED, MEASURED. Recorded on every run because a quality problem
    # nobody counts is a quality problem nobody fixes: this product shipped a
    # resume where 7 of 32 bullets carried evidence, and the style linter — the
    # only thing looking — returned one finding, which was wrong. The report is
    # cheap, deterministic, and now attached to every run, so "are the resumes
    # any good" stops being a matter of opinion.
    from app.services.resumes.tailoring.stages.quality import measure

    quality = measure(final_resume)
    runtime.artifact("quality", {
        "bullets": quality.bullets,
        "proof": quality.proof,
        "evidence_density": round(quality.evidence_density, 3),
        "filler": quality.filler,
        "interchangeable": quality.interchangeable,
    })
    if quality.bullets and quality.evidence_density < MIN_EVIDENCE_DENSITY:
        # NOT a failure, and deliberately not silent. The usual cause is the
        # source: a resume that never says what changed cannot be tailored into
        # one that does, and the honest response is to ask the candidate for the
        # missing results rather than to invent them or to pad the page.
        runtime.event(
            "complete_run", "info",
            f"Evidence density {quality.evidence_density:.0%} — {quality.summary()}. "
            f"The original resume may not state enough outcomes to do better.",
        )

    budget = resume_shape.max_pages(shape)
    # A PROJECT IS SHOWN OR IT IS NOT, AND THIS IS WHERE THAT IS DECIDED. The
    # writer can still ship a heading over a single bullet — run bc5e84cc did —
    # and the rulebook sentence needs a deterministic half or it is only advice.
    # It runs on every document, before the page is fitted, because a fragment
    # is a defect and not a length: that run's page had room to spare.
    if resume_shape.normalize(shape)["exact_bullets"]["projects"] == 1:
        project_cuts = []
    else:
        final_resume, project_cuts = drop_fragment_projects(final_resume)
    if project_cuts:
        runtime.event("complete_run", "info", "; ".join(project_cuts))
    final_resume, intelligently_bolded = _polish_bold_emphasis(
        runtime, final_resume, state.get("job_description") or "",
        state.get("positioning_plan"), shape,
    )
    if not intelligently_bolded:
        final_resume = _add_result_emphasis(final_resume)
    # THE PAGE BUDGET IS DECIDED, NOT DISCOVERED. Everything upstream allocates
    # before it can see a typeset page, so this is where a document that still
    # does not fit is made to fit — by selection, not by rewording, and with
    # every cut named to the reader. See `fit_to_budget` for why the honest
    # alternative (ship it over budget and log the contradiction) was rejected.
    exact_counts = resume_shape.normalize(shape)["exact_bullets"]
    has_exact_contract = any(value is not None for value in exact_counts.values())
    if has_exact_contract:
        rewritten = _exact_fit_candidate(
            runtime, final_resume, shape, state.get("base_resume") or "", sections, hidden, budget,
        )
        if rewritten is not None:
            final_resume = restore_headlines(rewritten, checked_headlines, shape)
        # No selection-based bullet cuts when the user chose an exact count.
        # A later wording-only pass may improve fit; overflow is reported, not hidden.
        length_cuts = []
    else:
        final_resume, length_cuts = fit_to_budget(
            final_resume,
        sections=sections,
        hidden=hidden,
        max_pages=budget,
        aim=resume_shape.target(shape, "experience", "role_bullets"),
        hold=_shipping_pins(shape),
        # THE PLAN PRICES THE OVERFLOW. Without it the fitter can only fall back
        # to section order, which is the defect: it would take a project the
        # planner kept for a qualification nothing else proves before a role the
        # planner had already priced as expendable.
        plan=state.get("positioning_plan"),
    )
    length_cuts = project_cuts + length_cuts
    if length_cuts:
        trimmed = measure(final_resume)
        runtime.artifact("length_cuts", {"cuts": length_cuts, "bullets": trimmed.bullets})
        runtime.event(
            "complete_run", "info",
            f"Trimmed to the {budget}-page budget — {len(length_cuts)} cut(s): "
            + "; ".join(length_cuts[:6])
            + ("…" if len(length_cuts) > 6 else ""),
        )
        # The density report below is about what actually ships, so it is taken
        # again: a cut that removed weak lines can only have raised it, and a
        # report quoting the pre-trim document would understate the page.
        quality = trimmed
        runtime.artifact("quality", {
            "bullets": quality.bullets,
            "proof": quality.proof,
            "evidence_density": round(quality.evidence_density, 3),
            "filler": quality.filler,
            "interchangeable": quality.interchangeable,
        })

    # NOTHING DERIVED IS STORED. What goes on the run is the reader's structure
    # and their saved typography; the four page numbers are resolved here for
    # this render and resolved again for the next one. See `layout_policy` for
    # why a stored number is a number that goes stale.
    prefs = {"section_order": sections, "hidden_sections": hidden, "pins": _shipping_pins(shape)}
    resolved = layout_policy.resolve(final_resume, prefs, max_pages=budget)
    fit = fit_layout(
        final_resume,
        section_order=sections or None,
        hidden_sections=hidden or None,
        max_pages=budget,
        relax=True,
        hold=prefs["pins"],
    )
    runtime.artifact("layout_fit", fit)
    if not fit["fits"]:
        # Do not hide it. The trim above ran out of cuts worth making and the
        # page still runs over, so the reader is getting more than they asked
        # for — say so rather than leaving them to find it in the preview.
        runtime.event(
            "complete_run", "info",
            f"Resume runs about {fit['estimated_pages']:.1f} pages: {fit['reason']}",
        )

    result_layout = layout_policy.stored_layout(prefs)

    # ── THE ACCEPTANCE GATE: MEASURE THE PAGE THAT WOULD SHIP ──
    #
    # THE RUN USED TO DECIDE IT HAD FINISHED AND THEN REASSURE ITSELF. The
    # verdict was computed *into* the result dict that was saved alongside
    # `status="completed"`, so a document the renderer measured at 24% of its
    # final page shipped as a success with its own metadata recording the
    # contradiction — and nothing downstream ever read the measurement. The
    # verdict is still taken here, on the finished document: every mutation
    # (source prune, fragment drop, emphasis, length cuts) has run, and the
    # layout is the user's saved one.
    #
    # IT WARNS, IT DOES NOT KILL THE RUN. A page that misses the density rule is
    # a defect and is reported as one — the measurement is recorded, the result
    # carries `density_satisfied: False` and the diagnosis in `warnings`, and a
    # `warning` event names the move that actually closes it. What it no longer
    # does is throw away the finished resume, the saved LaTeX and every call
    # that produced them. The one thing still spent here is a single bounded
    # fill attempt, and only on an under-filled page that still has source
    # material to place (`_final_fill_candidate`).
    warnings: list[str] = list(state.get("editorial_warnings") or [])
    positioning_audit = state.get("positioning_audit") or {}
    if any(positioning_audit.get(key) is False for key in (
        "pass", "primary_function_visible", "dominant_signal_matches_primary_function",
    )):
        findings = [_finding_sentence(item) for item in (positioning_audit.get("findings") or [])]
        warnings.append(
            "The positioning review did not fully match this posting; this is the best truthful resume available."
            + (f" {findings[0]}" if findings else "")
        )
    fill_attempted = False
    verdict = page_verdict(final_resume, resolved, max_pages=budget)
    if not has_exact_contract and not verdict.get("density_satisfied") and _final_fill_applies(verdict):
        from app.services.resumes.tailoring.stages.quality import measure as measure_quality

        # NOT "an attempt was allowed" — "a call to the model actually ran".
        # `_final_fill_candidate` has its own early return for no material
        # (mirrors its precondition exactly, see the function itself) and
        # never calls the model in that case; re-deriving the same check here
        # is what keeps `fill_attempted` from firing on every under-filled
        # verdict; it must mean the model was actually asked and still could
        # not close the gap, or `_page_gate_failure`'s defensive floor below
        # would override a correctly-exhausted verdict too (a real, caught
        # regression: `_scarce_document` — genuinely nothing left to add —
        # tripped it before this check was narrowed).
        pre_room = fill_headroom(
            final_resume, shape, state.get("base_resume") or "", state.get("positioning_plan"),
        )
        pre_evidence = fill_source_evidence(
            final_resume, state.get("base_resume") or "", shape,
            state.get("job_description") or "", state.get("positioning_plan"),
        )
        fill_attempted = bool(pre_evidence) or int(pre_room.get("project_opportunity") or 0) > 0
        pre_fill_measure = measure_fill(final_resume, shape)
        pre_fill_density = measure_quality(final_resume).evidence_density
        candidate = _final_fill_candidate(
            runtime, state, final_resume, shape, budget, resolved,
        )
        if candidate is not None:
            candidate = restore_headlines(candidate, checked_headlines, shape)
            # The fill can add an entry, so the plan and the resolved layout are
            # taken again for the document that would ship, and the gate
            # re-measures THAT document before it is accepted.
            candidate_sections, candidate_hidden = _section_plan(candidate, shape)
            candidate_prefs = {
                "section_order": candidate_sections,
                "hidden_sections": candidate_hidden,
                "pins": _shipping_pins(shape),
            }
            candidate_resolved = layout_policy.resolve(candidate, candidate_prefs, max_pages=budget)
            candidate_verdict = page_verdict(candidate, candidate_resolved, max_pages=budget)
            # A CANDIDATE THAT DOES NOT CLEAR THE FLOOR IS NOT AUTOMATICALLY
            # DISCARDED. `_final_fill_candidate` only returns a non-passing
            # document when it already verified honest, non-dilutive growth;
            # re-verifying it here (at the layout this exact document resolves
            # to, which can differ from the one it was built against) is what
            # keeps a fill that changed section visibility from shipping
            # unchecked. A candidate that regressed on re-measurement — the
            # only way `candidate_measure["fits"]` or the density comparison can
            # fail here — falls through to the unfilled page below, same as
            # before this repair existed.
            candidate_measure = measure_fill(candidate, shape)
            is_progress = (
                bool(candidate_measure.get("fits"))
                and _final_fill_progress(
                    pre_fill_measure, candidate_measure, pre_fill_density,
                    measure_quality(candidate).evidence_density,
                )
            )
            # RE-VERIFIED HERE TOO, NOT ONLY INSIDE `_final_fill_candidate`. That
            # function already checks every new number, entry name, and skill
            # item against `base_resume` before returning a candidate at all,
            # but this is the point where the candidate is actually accepted
            # into the document that ships — asserting the invariant again, on
            # the document as it exists after `_section_plan`/
            # `layout_policy.resolve`, is what keeps a future change to either
            # function from silently reopening the gap a fill call could
            # otherwise use to ship an invented number, project, or skill.
            is_source_supported = _final_fill_source_supported(
                final_resume, candidate, state.get("base_resume") or "",
            )
            if (candidate_verdict.get("density_satisfied") or is_progress) and is_source_supported:
                final_resume, sections, hidden = candidate, candidate_sections, candidate_hidden
                prefs, resolved, verdict = candidate_prefs, candidate_resolved, candidate_verdict
                result_layout = layout_policy.stored_layout(prefs)
                if not candidate_verdict.get("density_satisfied"):
                    runtime.event(
                        "resume_filler", "running",
                        "The final fill attempt did not reach the density floor after re-measurement, "
                        "but grew the page without diluting evidence, and every new number, entry, and "
                        "skill item it added checks out against the original resume; shipping it over "
                        "the shorter pre-fill page.",
                    )
            elif not is_source_supported:
                runtime.event(
                    "resume_filler", "warning",
                    "The final fill attempt introduced a number, entry name, or skill the source does "
                    "not support after re-measurement; shipping the document the page gate measured.",
                    {"reason": "unsourced_addition"},
                )
            else:
                runtime.event(
                    "resume_filler", "warning",
                    "The final fill attempt did not survive re-measurement; shipping the document the "
                    "page gate measured.",
                    {"reason": "still_short"},
                )
    # A PLAN-KEPT PROJECT IS NOT OPTIONAL MERELY BECAUSE THE PAGE FILLED UP.
    # `project_opportunity` restores an omitted project only while the page is
    # SHORT, and its own fill attempt has already run by this point — measured on
    # run 526ee2b3, three roles had taken every bullet and the plan's own
    # priority-2 project was silently absent; on run 41dc4c3b the page was short
    # instead, the fill attempt ran and still left the projects section empty.
    # Both states reach here, so this is offered in both: if the fill pass had
    # restored the project, `existing` already names it and this returns at once.
    # BOUNDED, NOT ONE SHOT. A page that rendered at 62-70% needs several
    # projects back, and each call restores one candidate; the loop stops the
    # moment the page is no longer under the floor, so a full page still takes
    # at most the single restore it always did.
    for _ in range(0 if has_exact_contract else MAX_PROJECT_RESTORES_PER_PAGE):
        restored, restore_cuts = _restore_planned_project(
            runtime, state, final_resume, shape, budget, sections, hidden, prefs, resolved, verdict,
        )
        if restored is None:
            break
        final_resume = restore_headlines(restored, checked_headlines, shape)
        sections, hidden = _section_plan(final_resume, shape)
        prefs = {"section_order": sections, "hidden_sections": hidden, "pins": _shipping_pins(shape)}
        resolved = layout_policy.resolve(final_resume, prefs, max_pages=budget)
        result_layout = layout_policy.stored_layout(prefs)
        verdict = page_verdict(final_resume, resolved, max_pages=budget)
        quality = measure(final_resume)
        runtime.artifact("layout_fit", fit_layout(
            final_resume, section_order=sections or None, hidden_sections=hidden or None,
            max_pages=budget, relax=True, hold=prefs["pins"],
        ))
        if verdict.get("density_satisfied"):
            break
    if has_exact_contract:
        ceiling_cuts = []
    else:
        final_resume, sections, hidden, prefs, resolved, result_layout, verdict, ceiling_cuts = (
            _tighten_to_rendered_ceiling(
                runtime, final_resume, shape, budget, sections, hidden, prefs, resolved, verdict,
                state.get("positioning_plan"),
            )
        )
    if ceiling_cuts:
        quality = measure(final_resume)
    exchanged = None if has_exact_contract else _exchange_full_page_evidence(
        runtime, state, final_resume, shape, verdict, budget,
    )
    if exchanged is not None:
        final_resume = restore_headlines(exchanged, checked_headlines, shape)
        sections, hidden = _section_plan(final_resume, shape)
        prefs = {"section_order": sections, "hidden_sections": hidden, "pins": _shipping_pins(shape)}
        resolved = layout_policy.resolve(final_resume, prefs, max_pages=budget)
        result_layout = layout_policy.stored_layout(prefs)
        verdict = page_verdict(final_resume, resolved, max_pages=budget)
        quality = measure(final_resume)
        runtime.artifact("quality", {
            "bullets": quality.bullets, "proof": quality.proof,
            "evidence_density": round(quality.evidence_density, 3),
            "filler": quality.filler, "interchangeable": quality.interchangeable,
        })
        runtime.artifact("layout_fit", fit_layout(
            final_resume, section_order=sections or None, hidden_sections=hidden or None,
            max_pages=budget, relax=True, hold=prefs["pins"],
        ))
    # ── THE FINAL FILL (see `ONE_PAGE_FILL_TARGET`) ──
    #
    # Every content lever has been spent by now, so what is left is the page
    # itself. A document that measured under the density floor is opened up —
    # looser leading, larger type, wider margins, smallest change first, all of
    # them capped at what the reader's own sliders permit — until it reaches the
    # fill target or nothing permitted can fill it any further. There is no
    # retry and no refusal here: a finished, honest document is not discarded
    # because its page has white space in it, and stretching the layout spends
    # no model call and invents no fact.
    final_fill = _rendered_fill(verdict, pages=budget) if not verdict.get("density_satisfied") else None
    if final_fill is not None and final_fill < ONE_PAGE_DENSITY_FLOOR:
        adjusted = _adjust_typography_to_floor(final_resume, resolved, budget=budget)
        if adjusted is not None:
            new_layout, new_verdict = adjusted
            before = {
                key: resolved.get(key)
                for key in ("font_size_pt", "line_spacing", "margin_vertical_in", "margin_horizontal_in")
            }
            after = {key: float(new_layout[key]) for key in before}
            pins = {**prefs["pins"], **after}
            prefs = {**prefs, "pins": pins}
            resolved = layout_policy.resolve(final_resume, prefs, max_pages=budget)
            result_layout = layout_policy.stored_layout(prefs)
            verdict = page_verdict(final_resume, resolved, max_pages=budget)
            if _rendered_fill(verdict, pages=budget) is None:
                # The re-measurement at the pinned layout is not a document we
                # may ship, so the search's own verdict — taken on the same
                # document at the same numbers — is what the run records.
                verdict = new_verdict  # pragma: no cover - same oracle, same numbers
            # Read through the module, not a name imported from it: the search
            # records the choice in `layout._last_adjustment`, and a `from ...
            # import` binding would still hold the value from import time.
            report = dict(layout._last_adjustment or {})
            report["before_fill"] = round(final_fill, 4)
            report["after_fill"] = _rendered_fill(verdict, pages=budget)
            report["before"] = before
            report["after"] = after
            runtime.artifact("typography_adjustment", report)
            runtime.event(
                "complete_run", "info",
                f"Page filled {final_fill:.0%}; opened the layout up to reach "
                f"{float(report['after_fill'] or 0):.0%} — "
                f"font {float(before['font_size_pt'] or DEFAULT_FONT_SIZE_PT):g}pt → {after['font_size_pt']:g}pt, "
                f"line spacing {float(before['line_spacing'] or DEFAULT_LINE_SPACING):.2f} → {after['line_spacing']:.2f}, "
                f"margins {float(before['margin_vertical_in'] or DEFAULT_MARGIN_IN):.2f}in → "
                f"{after['margin_vertical_in']:.2f}in.",
            )
        else:
            runtime.event(
                "complete_run", "info",
                f"Page filled {final_fill:.0%}; the layout is already at every limit the reader "
                "permits, so the measured settings stand.",
            )
    if not verdict.get("density_satisfied"):
        detail, _kind = _page_gate_failure(
            runtime, final_resume, shape, state, verdict, budget,
            pins=prefs["pins"], quality=quality, fill_attempted=fill_attempted,
        )
        warnings.append(detail)

    # Reattach the posting title after all accepted mutations. Each writer or
    # editing pass now owns its own editorial admission; completion does not
    # run a separate editorial model stage.
    final_resume = _with_target_title(final_resume, header_title)
    # And the entry headlines, by the same rule. The model passes were each
    # restored before they were measured, so this changes nothing unless a
    # deterministic step dropped one; if it did, the verdict is taken again so
    # the result describes the page that ships.
    guarded = restore_headlines(final_resume, checked_headlines, shape)
    if guarded != final_resume:
        final_resume = guarded
        verdict = page_verdict(final_resume, resolved, max_pages=budget)
    _assert_source_attribution(final_resume, state.get("base_resume") or "", runtime)
    _assert_no_copied_jd_prose(final_resume, state.get("base_resume") or "",
                               state.get("job_description") or "", runtime)
    exact_report = _exact_bullet_report(final_resume, shape)
    if has_exact_contract:
        runtime.artifact("exact_bullet_contract", exact_report)
        if not exact_report["satisfied"]:
            warnings.append(
                f"Exact bullet contract not met for {len(exact_report['unmet'])} entry/entries; "
                "the run did not invent or pad bullets to force a count."
            )
        shipped_fit = fit_layout(
            final_resume, section_order=sections or None, hidden_sections=hidden or None,
            max_pages=budget, relax=True, hold=prefs["pins"],
        )
        if not shipped_fit["fits"]:
            warnings.append(
                f"The requested bullet counts exceed the {budget}-page estimate; "
                "no contracted bullet was silently deleted to fit."
            )
    latex = build_resume_latex(final_resume, **layout_policy.render_args(resolved))
    runtime.save_resume_latex(latex)
    runtime.artifact(FINAL_RESUME_ARTIFACT, normalize_resume_for_latex(final_resume))
    account_email = ""
    if getattr(runtime, "user_id", None):
        with SessionLocal() as session:
            account_email = str(session.scalar(select(User.email).where(User.id == runtime.user_id)) or "")
    coverage_report = build_coverage_report(
        final_resume, state.get("job_intent") or {}, state.get("positioning_plan") or {},
        state.get("base_resume") or "", account_email=account_email,
    )
    runtime.artifact("coverage_report", coverage_report)
    result = {
        "kind": "tailoring",
        "run_id": runtime.run_id,
        "job_analysis": state["job_analysis"],
        "graph": {
            "framework": "langgraph",
            "name": "resume_tailoring_graph",
            "mcp_ready": True,
            "mcp_servers": sorted(state.get("mcp_servers", {}).keys()),
        },
        "positioning": {
            "job_intent": state.get("job_intent") or {},
            "plan": state.get("positioning_plan") or {},
            "audit": state.get("positioning_audit") or {},
        },
        "layout": result_layout,
        # Kept for result compatibility and diagnosis of historical runs.
        # Required model stages now requeue on failure, so a newly completed
        # tailoring run should never contain a degraded stage here.
        "degraded": list(runtime.degraded),
        # MEASURED AT THE RESOLVED LAYOUT, not at what was stored — the stored
        # half no longer carries numbers to measure against. This is the same
        # verdict the acceptance gate above passed; it is reported here so the
        # panel and the PDF download describe the page the reader is looking at.
        **verdict,
        "available_sections": sections,
        # THE RUN SHIPPED AND SAID SO. Every human-readable diagnosis produced by
        # the acceptance gate lands here so the review surface can show the
        # reader what the page measured and which lever closes the gap, without
        # reading the event log.
        "warnings": warnings,
        "coverage_report": coverage_report,
        "exact_bullet_contract": exact_report,
        "tailoring_mode": "strict",
    }
    # An external run's terminal transition revokes its replay lease. Publish
    # its event while the replay still owns that lease, then commit the result;
    # otherwise the post-terminal event raises ExternalStageFenced and prevents
    # the caller from recording its idempotent trial consumption.
    if getattr(runtime, "external_executor", False):
        runtime.event("orchestrator", "finalizing", "LangGraph resume checks passed")
    runtime.update_run(status="completed", result=result)
    if not getattr(runtime, "external_executor", False):
        runtime.event("orchestrator", "completed", "LangGraph resume run completed")
    return {"final_resume": final_resume}

def route_after_supervisor(state: ResumeGraphState) -> str:
    from app.services.resumes.tailoring.stages import extended

    return "extended_single_shot" if extended.applies(state["runtime"]) else "analyze_job_intent"


def extended_single_shot_node(state: ResumeGraphState) -> dict[str, Any]:
    from app.services.resumes.tailoring.stages import extended

    return extended.run(state)


def build_resume_graph():

    graph = StateGraph(ResumeGraphState)
    graph.add_node("supervisor", supervisor_node)
    graph.add_node("analyze_job_intent", analyze_job_intent_node)
    graph.add_node("plan_positioning", plan_positioning_node)
    graph.add_node("plan_and_write_tailored_resume", plan_and_write_resume_node)
    graph.add_node("resume_filler", resume_filler_node)
    graph.add_node("resume_polisher", resume_polisher_node)
    graph.add_node("positioning_gate", positioning_gate_node)
    graph.add_node("complete_run", complete_run_node)
    graph.add_node("extended_single_shot", extended_single_shot_node)

    graph.add_edge(START, "supervisor")
    # EXTENDED IS A DIFFERENT GRAPH, NOT A FLAG INSIDE THIS ONE. An account an
    # admin set to Extended, with a saved prompt, is written in one pass by that
    # prompt and fitted to length (see `stages.extended`). Everything else takes
    # the full guarded pipeline below, unchanged.
    graph.add_conditional_edges(
        "supervisor",
        route_after_supervisor,
        {"extended_single_shot": "extended_single_shot", "analyze_job_intent": "analyze_job_intent"},
    )
    graph.add_edge("extended_single_shot", END)
    graph.add_edge("analyze_job_intent", "plan_positioning")
    graph.add_edge("plan_positioning", "plan_and_write_tailored_resume")
    graph.add_edge("plan_and_write_tailored_resume", "resume_polisher")
    # LENGTH IS DECIDED LAST, AND THAT ORDER IS THE WHOLE POINT.
    #
    # The filler used to sit between the writer and the polisher, which put it
    # upstream of the only other pass that changes how long the document is —
    # and the polisher is subtractive by remit ("minimal diff", "delete or
    # soften"). Measured on two real runs:
    #
    #     run       writer          after filler    after polisher (shipped)
    #     49e16ce7  0.968 / 7 bul   skipped, full   0.856 / 5 bullets
    #     1e79eda9  0.874 / 7 bul   0.941 / 8 bul   0.874 / 6 bullets
    #
    # The second one is the case that settles it: the polisher deleted two
    # bullets from a draft whose prompt said, in capitals, that its length was
    # deliberate and not to be trimmed for space. A prompt asking a pass not to
    # do the thing it exists to do is a request, not a guarantee, and the run
    # shipped exactly the white space this whole mechanism was built to remove.
    #
    # So the measurement moved to where the document is actually finished. The
    # cost is real and worth naming: bullets restored here do not get a polish
    # pass. They are drawn from the original resume and written under the same
    # rulebook (`build_fill_prompt` carries CORE_TAILORING_RULES), and a final
    # lint records anything they bring in — but they are less worked than the
    # ones the writer produced. Shipping a fifth of a blank page is worse.
    graph.add_conditional_edges(
        "resume_polisher",
        needs_fill,
        {"resume_filler": "resume_filler", "complete_run": "positioning_gate"},
    )
    graph.add_edge("resume_filler", "positioning_gate")
    graph.add_edge("positioning_gate", "complete_run")
    graph.add_edge("complete_run", END)
    return graph.compile()

resume_tailoring_graph = build_resume_graph()

def run_agentic_resume_workflow(run_id: str, payload: AgentRunCreate) -> None:

    config = payload.llm_config or {}
    with SessionLocal() as session:
        run = session.get(AgentRun, run_id)
        if not run:
            logger.error("pipeline.run_missing run_id=%s", run_id)
            return
        if run.status == "cancelled":
            return
        # Legacy work orders and lightweight test doubles may predate `kind`.
        # Only an explicit external kind changes the normal provider route.
        # A consented, abandoned agent run keeps its original id/kind for
        # discovery and billing, but a fenced handoff gives the worker the
        # remaining execution. It must not publish another MCP prompt.
        external_executor = (
            getattr(run, "kind", "tailoring") == "tailoring_external"
            and not (run.input or {}).get("_backend_fallback_active")
        )
        user_id = run.user_id
        claimed_by = getattr(run, "claimed_by", None)
        lease_epoch = getattr(run, "lease_epoch", 0) or 0
        tailoring_prompt = (
            str((run.input or {}).get("_external_tailoring_prompt") or DEFAULT_TAILORING_PROMPT)
            if getattr(run, "kind", "tailoring") == "tailoring_external"
            else resolve_tailoring_prompt(session, user_id)
        )
        risk_notes = (
            str((run.input or {}).get("_external_risk_notes") or "")
            if getattr(run, "kind", "tailoring") == "tailoring_external"
            else resolve_risk_notes(session, user_id)
        )
        # THE WORK ORDER'S OWN SHAPE, NOT WHATEVER THE ACCOUNT SAYS NOW. The
        # queued row carries the choices the user made when they asked for this
        # document — sections, depth, page ceiling and the saved typography —
        # and a run can be retried hours after they changed a slider. Reading
        # the settings fresh here was rewriting the request mid-flight: the run
        # the user approved ("one page, no summary") could complete under
        # another one. Internal retries re-send the frozen snapshot, so this is
        # the same value every attempt already agreed on.
        supplied_shape = payload.resume_shape
        if isinstance(supplied_shape, dict) and supplied_shape:
            shape = resume_shape.normalize(supplied_shape)
        else:
            # LEGACY WORK ORDERS ONLY. A row queued before the snapshot field
            # existed (or by a caller that never resolved it) has nothing to
            # honour, and the account's saved shape is then the honest answer.
            shape = resume_shape.load(session, user_id)

    options = (
        {"provider": "external_mcp", "model": "assistant", "api_key": None,
         "base_url": None, "reasoning": False}
        if external_executor else resolve_llm_options(config, task="resume_tailoring")
    )
    runtime = WorkflowRuntime(
        run_id=run_id, user_id=user_id, llm_config=config,
        external_executor=external_executor,
        tailoring_prompt=tailoring_prompt, risk_notes=risk_notes, shape=shape,
        claimed_by=claimed_by, lease_epoch=lease_epoch,
        **options,
    )
    # SAY WHICH INPUT IS MISSING, HERE, RATHER THAN LETTING THE MODEL ANSWER
    # FOR IT. `payload.base_resume or ""` is how a run with no resume used to
    # reach the writer: the prompt asked for a tailoring of nothing, the model
    # returned valid JSON with no content in a few seconds, and the run failed
    # in `complete_run_node` with "Generation stage returned no usable resume
    # JSON" — an accurate sentence about the wrong stage, which is why the real
    # cause (a queue path that never resolved the resume) survived in
    # production. Every caller is supposed to have refused this at the door;
    # this is the assertion that the queue agrees.
    base_resume = (payload.base_resume or "").strip()
    job_description = (payload.job_description or "").strip()
    missing = [
        name for name, value in
        (("base resume", base_resume), ("job description", job_description))
        if not value
    ]
    if missing:
        detail = f"This run has no {' and no '.join(missing)}, so there is nothing to tailor."
        runtime.update_run(status="failed", error=detail)
        runtime.event("orchestrator", "failed", detail, {"framework": "langgraph"})
        raise HTTPException(status_code=400, detail=detail)

    # ONE PASS. There used to be a bounded retry here for a page that finished
    # too empty: the attempt was discarded and the whole pipeline — every model
    # pass, every call — was run again. Under-fill is no longer a reason to
    # re-run anything: the page is filled by opening the layout up inside the
    # limits the reader chose (see `_adjust_typography_to_floor`), which costs
    # no model call rather than a second full pipeline.
    state: ResumeGraphState = {
        "runtime": runtime,
        "base_resume": payload.base_resume or "",
        # Boilerplate removed ONCE, here, so every pass (intent, positioning,
        # writing, the phrase checks that compare the resume with "the
        # posting's own words") reads the role and not the EEO paragraph.
        "job_description": clean_for_llm(payload.job_description or ""),
        "company": payload.company or "",
        "role_title": payload.role_title or "",
    }
    _invoke_tailoring_graph(runtime, state)

def _invoke_tailoring_graph(runtime: WorkflowRuntime, state: ResumeGraphState) -> None:

    try:
        resume_tailoring_graph.invoke(state)
    except TailoringCancelled:
        # FENCED TERMINAL TRANSITION. The run was cancelled (queued-cancel flips
        # it directly; running-cancel set the flag and this is the owning worker
        # committing it), so mark it cancelled through the same compare-and-set
        # every other terminal transition uses — a late `completed` must not win.
        runtime.update_run(status="cancelled", error="Cancelled by user")
        runtime.event("orchestrator", "cancelled", "Cancelled by user", {"framework": "langgraph"})
    except RetryableTailoringStageError as exc:
        # LEAVE THE RUN RUNNING. The worker owns the queue state and changes it
        # back to queued with bounded backoff. Marking it failed here would
        # make `work_queue.release` see a terminal row and skip the retry.
        runtime.event(
            "orchestrator", "retrying",
            f"{exc.stage} was unavailable; the complete tailoring pipeline will retry",
            {"framework": "langgraph", "stage": exc.stage, "reason": exc.reason},
        )
        raise
    except WriterExecutionUnreachableError as exc:
        # A DOMAIN failure, not an outage: the selected composition could not be
        # materialised even after one surgical repair. The structured payload is
        # already on the `writer_execution_failure` artifact; mark the run failed
        # with an accurate, observable error rather than an HTTP 502.
        runtime.update_run(status="failed", error=str(exc))
        runtime.event("orchestrator", "failed", str(exc), {"framework": "langgraph", **exc.as_payload()})
        raise
    except Exception as exc:
        # A CLASSIFIER COIN-FLIP OR A RATE LIMIT IS NOT A VERDICT ABOUT THIS
        # RESUME. The provider can refuse a prompt its content classifier
        # dislikes and accept the identical prompt minutes later (run 6a4c3142
        # vs 22b91ed8), and a 429 is a schedule, not a rejection. Both requeue
        # through the machinery that already exists for flaky stages instead of
        # ending the run with no resume. Marking it failed here would make
        # `work_queue.release` see a terminal row and skip the retry.
        from app.services.errors import (
            PROVIDER_TRANSIENT,
            RATE_LIMITED,
            classify,
            reset_after_seconds,
        )

        error_class = classify(exc)
        if error_class in (RATE_LIMITED, PROVIDER_TRANSIENT, "provider_refused_retryable"):
            reason = error_class
            reset_after = reset_after_seconds(exc)
            runtime.event(
                "orchestrator", "retrying",
                f"The model provider refused this prompt ({error_class}); the complete "
                f"tailoring pipeline will retry",
                {"framework": "langgraph", "reason": reason, "reset_after": reset_after},
            )
            raise RetryableTailoringStageError(
                "provider", reason, reset_after=reset_after
            ) from exc
        runtime.update_run(status="failed", error=str(exc))
        runtime.event("orchestrator", "failed", str(exc), {"framework": "langgraph"})
        raise
