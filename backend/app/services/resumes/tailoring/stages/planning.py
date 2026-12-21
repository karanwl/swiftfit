from __future__ import annotations
import logging
import re
from copy import deepcopy
from typing import Any, TypedDict
from app.services.resumes.tailoring import depth_allocation
from app.services.resumes.tailoring.prompts.prompts import (build_fill_prompt, build_project_restore_prompt, build_schema_repair_prompt, build_simple_polish_prompt, build_single_stage_tailoring_prompt, fill_source_evidence, fill_headroom, plan_entry_allocation, plan_entry_omission_reason, plan_entry_priority, plan_entry_relevance, plan_entry_unique_themes)
from app.services.resumes.tailoring.stages.schema_guard import coerce_final_resume, validate_final_resume
from app.services.resumes.tailoring.rendering import layout_policy
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.rendering.layout_fit import fit_layout, page_verdict
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages.layout import (ONE_PAGE_FILL_TARGET, ResumeGraphState, RetryableTailoringStageError, TYPOGRAPHY_SPACING_STEP, TailoringCancelled, WorkflowRuntime, _FIT_MIN_ROLE_BULLETS, _adjust_typography_to_floor, _bullet_counts, _drop_bullet, _fit_rank, _is_cancelled, _may_cut, _measure, _named_list, _planned_decision, _project_label, _project_match_score, _project_plan_assignments, _role_key, _role_label, _role_match_score, _role_plan_assignments, _set_project_items, _steps, fit_to_budget)
from app.services.resumes.tailoring.stages.evidence import (_exchange_full_page_evidence, _fill_density_rejected, _final_fill_source_supported, _lifted_jd_phrase_salvage, _numbers_are_sourced, _prune_lifted_jd_phrase_skills, measure_fill)
from app.services.resumes.tailoring.stages.findings import (_SKILL_LIFTED_PHRASE_RE, _cut_budget, _section_plan, _shipping_pins, _word_contains)

logger = logging.getLogger(__name__)

class CustomPromptContractError(RuntimeError):
    """A user's own tailoring prompt produced output the app cannot render.

    Terminal on purpose. `RetryableTailoringStageError` is right for a model
    that flaked and will probably succeed on the next attempt; a prompt that
    describes the wrong output shape fails identically every time, and three
    paid retries end in the same message the first one could have given.
    """

def enforce_final_schema(
    runtime: WorkflowRuntime,
    draft: dict[str, Any],
    *,
    custom: bool,
) -> dict[str, Any]:
    """Return a draft that satisfies the final-resume contract, or raise.

    Three rungs, cheapest last-resort last: accept it, ask the model to
    restructure it, coerce it deterministically. The deterministic rung is what
    makes the guarantee real — it does not depend on a second model call
    succeeding — and `custom` only decides which failure the user is told about
    when even that leaves nothing renderable.
    """

    problems = validate_final_resume(draft)
    if not problems:
        return draft

    logger.warning(
        "pipeline.final_schema.violation run_id=%s custom_prompt=%s problems=%s",
        runtime.run_id, custom, problems,
    )
    runtime.event(
        "resume_schema_repair", "running",
        "The tailored resume came back in the wrong shape; restructuring it.",
        {"problems": problems},
    )

    repaired: dict[str, Any] = {}
    if isinstance(draft, dict):
        try:
            stable_prefix, variable_suffix = build_schema_repair_prompt(draft, problems)
            repaired = runtime.call_json_cached(
                "resume_schema_repair", stable_prefix, variable_suffix, max_tokens=30000
            )
        except TailoringCancelled:
            raise
        except Exception:
            logger.exception("pipeline.final_schema.repair_call_failed run_id=%s", runtime.run_id)

    remaining = validate_final_resume(repaired) if repaired else ["The restructuring pass returned nothing."]
    if not remaining:
        runtime.artifact("schema_repair", {"problems": problems, "resolved_by": "model"})
        return repaired

    # Coerce whichever of the two is closer to the contract. The repair pass can
    # come back WORSE than what it was given (a model handed a malformed draft
    # sometimes returns the violation list instead of the resume), and silently
    # preferring its output would throw away a draft that only needed retyping.
    best = repaired if repaired and len(remaining) < len(problems) else draft
    coerced = coerce_final_resume(best)
    fatal = validate_final_resume(coerced)
    if fatal:
        logger.error(
            "pipeline.final_schema.unrecoverable run_id=%s custom_prompt=%s problems=%s",
            runtime.run_id, custom, fatal,
        )
        runtime.event("resume_schema_repair", "failed", "The tailored resume could not be made renderable.", {"problems": fatal})
        if custom:
            raise CustomPromptContractError(
                "Your custom tailoring prompt produced a resume the app cannot render: "
                + " ".join(fatal[:3])
                + " Open Settings, fix the prompt or reset it to the default, and tailor again."
            )
        raise RetryableTailoringStageError("plan_and_write_tailored_resume", "schema_unrecoverable")

    runtime.artifact("schema_repair", {"problems": problems, "after_model_repair": remaining, "resolved_by": "coercion"})
    runtime.event("resume_schema_repair", "completed", "Restructured the tailored resume to the required shape.")
    return coerced

_ENTRY_DECISION_RANK: dict[str, int] = {"keep": 0, "trim": 1, "header": 2, "omit": 3}

_UNPLANNED_ROLE_RANK = 1

def _planned_role_rank(role: dict[str, Any], plan: dict[str, Any] | None) -> int:
    """The planner's keep/trim/header/omit decision for one drafted role.

    Read through the most SPECIFIC match (`_planned_role_entry`), so two roles at
    one employer do not both answer to the first entry for that company.
    """

    entry = _planned_role_entry(role, plan)
    decision = plan_entry_allocation(entry)
    if decision in _ENTRY_DECISION_RANK:
        return _ENTRY_DECISION_RANK[decision]
    return _UNPLANNED_ROLE_RANK

_PROJECT_DECISION_RANK: dict[str, int] = {"keep": 0, "trim": 1, "omit": 2}

_UNPLANNED_PROJECT_RANK = 1

def _planned_project_rank(project: Any, plan: dict[str, Any] | None) -> int:
    """The planner's keep/trim/omit decision for one drafted project.

    Read through the most SPECIFIC match, so a one-word entry that containment
    would let answer for several projects does not decide for all of them.
    """

    entry = _planned_project_entry(project, plan)
    decision = plan_entry_allocation(entry)
    return _PROJECT_DECISION_RANK.get(decision, _UNPLANNED_PROJECT_RANK)

def _planned_role_entry(role: Any, plan: dict[str, Any] | None) -> dict[str, Any] | None:
    """The most specific plan entry that names this drafted role, or None.

    BEST MATCH, NOT FIRST MATCH. Two plan entries can both name the same
    employer; the one whose title (and then dates) actually agrees is the entry
    that describes this role, and taking the first would hand the decision to a
    sibling role's entry. Ties keep the earlier plan entry, so the answer is
    deterministic. Callers that ACT on the result must use
    `_role_plan_assignments`, which additionally guarantees one role per entry.
    """

    entries = (plan or {}).get("role_plan") if isinstance(plan, dict) else None
    best: dict[str, Any] | None = None
    best_score: tuple[int, int, int] | None = None
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            score = _role_match_score(entry, role)
            if score is None:
                continue
            if best_score is None or score > best_score:
                best, best_score = entry, score
    return best

def _planned_project_entry(project: Any, plan: dict[str, Any] | None) -> dict[str, Any] | None:
    """The most specific plan entry that names this drafted project, or None.

    Best match for the same reason as `_planned_role_entry`; callers that ACT on
    the result must use `_project_plan_assignments`.
    """

    entries = (plan or {}).get("project_plan") if isinstance(plan, dict) else None
    best: dict[str, Any] | None = None
    best_score: tuple[int, int] | None = None
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            score = _project_match_score(entry, project)
            if score is None:
                continue
            if best_score is None or score > best_score:
                best, best_score = entry, score
    return best

_SKILL_TERM_FREE_RANK = 2

_SKILL_TERM_RANK = 0

def _planned_skill_group_rank(group: Any, plan: dict[str, Any] | None) -> int:
    """Is this group carrying a named skill the plan mapped to the posting?

    The writer ranks groups by relevance already, so document order is the
    fallback. This reads the plan's `term_map` — the only machine-readable
    statement of WHICH named skills this posting screens for and where the page
    was told to prove them — so a cap does not delete a group holding a direct
    or transferable `skills`/`both` term while keeping a group of unscreened
    vocabulary.
    """

    items: list[str] = []
    if isinstance(group, dict):
        title = str(group.get("title") or group.get("label") or "").strip()
        if title:
            items.append(title)
        items.extend(
            str(item) for item in (group.get("items") or []) if str(item or "").strip()
        )
    elif isinstance(group, str) and group.strip():
        items.append(group)
    if not items:
        return _SKILL_TERM_FREE_RANK

    entries = (plan or {}).get("term_map") if isinstance(plan, dict) else None
    if not isinstance(entries, list):
        return _SKILL_TERM_FREE_RANK
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("support") or "").lower() not in {"direct", "transferable"}:
            continue
        if str(entry.get("placement") or "").lower() not in {"skills", "both"}:
            continue
        for candidate in (entry.get("print_as"), entry.get("term")):
            candidate = str(candidate or "").strip()
            if candidate and any(
                _word_contains(candidate, item) or _word_contains(item, candidate)
                for item in items
            ):
                return _SKILL_TERM_RANK
    return _SKILL_TERM_FREE_RANK

def _set_skills_groups(body: dict[str, Any], groups: list[Any]) -> None:
    """Write trimmed groups back into whichever legal spelling the draft uses."""

    if isinstance(body.get("skills"), dict):
        body["skills"]["groups"] = groups
    else:
        body["skills"] = groups

def enforce_entry_limits(
    draft: dict[str, Any],
    shape: dict[str, Any] | None = None,
    plan: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Make the shipped document honour the user's explicit entry caps.

    THE PROMPT IS AN INSTRUCTION; THIS IS THE GUARANTEE. The planner and the
    writer are told the caps, and this pass is what makes a stated preference
    true even when a model forgets it — the same division of labour as
    `drop_fragment_projects` (rulebook sentence + deterministic half).

    What it will and will not do:

    - IT ONLY EVER REMOVES. No entry is invented, invented back, reworded, or
      moved, and no section is filled to a number. There is no floor to reach:
      a dynamic section stays dynamic, and a cap of 3 with two supported roles
      ships two.
    - IT RESPECTS THE PLANNER'S ORDER FOR ROLES. A role cap has to choose
      BETWEEN entries, so it reads the planner's own `keep > trim > header > omit`
      ranking and drops the cheapest decision first, breaking ties toward the tail
      (the rulebook ranks each role strongest-first, so the end of the list is the
      least earned space). A role the plan never named is never dropped ahead of
      one it chose to keep. The length fitter prices roles the same way when it
      has to; this pass exists because a cap binds even on a page with room.
    - PROJECTS AND SKILL GROUPS READ THE PLAN BEFORE THE TAIL. Projects follow
      the planner's own `project_plan` (`keep > trim > omit`) when it states
      one; a project it never named is kept ahead of one it priced as `omit`.
      Skill groups that carry a term the planner mapped to this posting as a
      named skill (`term_map`, direct or transferable, placement skills/both)
      are kept ahead of groups of unscreened vocabulary. Within a rank the
      writer's own document order decides, tail first, because the writer was
      told to rank strongest-first and inventing a finer ranking here would be
      the app deciding relevance the writer already decided.
    - IT NEVER DROPS BELOW ONE ROLE (the offered minimum is 1) and it leaves a
      zero-project cap as an EMPTY section: the section is hidden by
      `resume_shape.hidden_section_keys`, so the heading does not print over an
      empty list.

    Returns the (possibly copied) draft and a plain-language list of cuts for
    the run's events, matching `fit_to_budget`'s contract.
    """

    shape = shape or resume_shape.default_shape()
    body = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    if not isinstance(body, dict):
        return draft, []

    caps = {
        key: resume_shape.max_entries(shape, key)
        for key in ("skills", "experience", "projects")
    }
    if all(cap is None for cap in caps.values()):
        return draft, []

    working = deepcopy(draft)
    body = working.get("resume") if isinstance(working.get("resume"), dict) else working
    cuts: list[str] = []

    cap = caps["experience"]
    roles = body.get("experience")
    roles = list(roles) if isinstance(roles, list) else []
    if cap is not None and len(roles) > cap:
        # Lowest priority first; within one priority the tail goes first.
        drop = sorted(
            range(len(roles)),
            key=lambda index: (_planned_role_rank(roles[index], plan), index),
            reverse=True,
        )[: max(0, len(roles) - cap)]
        for index in sorted(drop):
            cuts.append(
                f"{_role_label(roles[index], index)}: role dropped to hold the requested "
                f"{cap}-role cap"
            )
        body["experience"] = [role for index, role in enumerate(roles) if index not in set(drop)]

    cap = caps["skills"]
    groups = _named_list(body, "skills", "groups")
    if cap is not None and len(groups) > cap:
        # A group the plan filled with a screened named skill is protected
        # ahead of one that only holds unscreened vocabulary; within a rank the
        # writer's own document order decides, tail first.
        drop = sorted(
            range(len(groups)),
            key=lambda index: (_planned_skill_group_rank(groups[index], plan), index),
            reverse=True,
        )[: len(groups) - cap]
        kept = [group for index, group in enumerate(groups) if index not in set(drop)]
        cuts.append(
            f"skills: {len(groups) - cap} group(s) dropped to hold the requested {cap}-group cap"
        )
        _set_skills_groups(body, kept)

    cap = caps["projects"]
    projects = _named_list(body, "projects", "items")
    if cap is not None and len(projects) > cap:
        if cap == 0:
            cuts.append("projects: the requested 0-project cap removes the section")
            kept: list[Any] = []
        else:
            # The planner's own project ranking first, the document's order as
            # the tie-break; the writer ranks strongest-first, so the tail is
            # the least earned space.
            drop = sorted(
                range(len(projects)),
                key=lambda index: (_planned_project_rank(projects[index], plan), index),
                reverse=True,
            )[: len(projects) - cap]
            for index in sorted(drop):
                cuts.append(
                    f"{_project_label(projects[index])}: dropped to hold the requested "
                    f"{cap}-project cap"
                )
            kept = [item for index, item in enumerate(projects) if index not in set(drop)]
        _set_project_items(body, kept)

    return working, cuts

def enforce_plan_omissions(
    draft: dict[str, Any],
    plan: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Remove whole projects the positioning plan omitted but the page carries.

    `_role_plan_findings` holds the planner's role decisions against the page,
    and the same hole existed on the project side: `project_plan: omit` was an
    instruction a later pass could resurrect — the fill pass and the polisher
    both add or restore material, and neither re-reads the plan's project list.
    A plan the page silently contradicts is not a plan, so the decision gets a
    deterministic half, exactly like `_role_plan_findings` has a lint half.

    IT RUNS WITH OR WITHOUT A USER CAP, because this is not a preference: it is
    the plan the rest of the run was told to follow. It only ever removes, and
    it only removes what the plan NAMED — an unplanned project, a `keep`, or a
    `trim` (which stays at reduced depth) is untouched. With no plan, or an
    empty one, it is a no-op.

    AN ENTRY IS CONSUMED AT MOST ONCE. Matching is token containment, so a short
    entry like "Data" is a subset of several project names; resolving each project
    independently and taking the first matching `omit` would let ONE decision
    delete projects the plan never named. `_project_plan_assignments` gives each
    entry a single, most-specific project and leaves the rest alone.
    """

    entries = (plan or {}).get("project_plan") if isinstance(plan, dict) else None
    if not isinstance(entries, list):
        return draft, []
    omitted = [
        entry for entry in entries
        if isinstance(entry, dict)
        and plan_entry_allocation(entry) == "omit"
        and _role_key(entry.get("name"))
    ]
    if not omitted:
        return draft, []

    body = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    if not isinstance(body, dict):
        return draft, []
    projects = _named_list(body, "projects", "items")
    if not projects:
        return draft, []

    assignments = _project_plan_assignments(projects, plan)
    kept: list[Any] = []
    cuts: list[str] = []
    for index, project in enumerate(projects):
        match = assignments[index]
        if match is None or plan_entry_allocation(match) != "omit":
            kept.append(project)
            continue
        reason = str(match.get("reason") or "").strip()
        cuts.append(
            f"{_project_label(project)}: the positioning plan omitted it"
            + (f" ({reason})" if reason else "")
            + " — removed whole"
        )
    if not cuts:
        return draft, []

    working = deepcopy(draft)
    body = working.get("resume") if isinstance(working.get("resume"), dict) else working
    _set_project_items(body, kept)
    return working, cuts

def enforce_role_plan(
    draft: dict[str, Any],
    plan: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Execute the plan's role decisions on the page, source-safely.

    THE DETERMINISTIC HALF OF `_role_plan_findings`, and it exists for the same
    reason `enforce_plan_omissions` does: the plan is model-facing instruction
    until something makes it binding. The fill pass and the polisher both add
    and restore material without re-reading `role_plan`, so a role the planner
    decided to omit gets written back onto the page, and a role it decided to
    show as a header gets its bullets returned. A plan the page silently
    contradicts is not a plan.

    What it does, and only this:

    - `omit` removes the WHOLE role, header included. Its dates, employer and
      achievements never move to another entry — an omitted role leaves no trace
      but the cut log.
    - `header` keeps the title, employer, dates and location and strips every
      bullet, which is exactly the depth the plan priced.
    - `keep` and `trim` are untouched. Restoring a role the draft lost is the
      writer's and the fill pass's job (see `_role_plan_findings`); this pass
      only ever removes, and it never invents, rewrites, re-orders or refills.

    AT LEAST ONE ROLE SURVIVES. Employment history is not a section the page may
    empty, so if the plan omitted every role the most protected one (lowest plan
    cost, then earliest in document order) is kept and the log says so. With no
    plan, or a malformed one, it is a no-op.

    EACH ENTRY IS CONSUMED ONCE. The plan is resolved through
    `_role_plan_assignments`, so an `omit` can only ever remove the single role
    its title (and then dates) identifies — never a sibling role at the same
    employer that the plan kept.
    """

    if not isinstance(plan, dict) or not isinstance(plan.get("role_plan"), list):
        return draft, []
    if not any(isinstance(entry, dict) for entry in plan["role_plan"]):
        return draft, []

    body = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    if not isinstance(body, dict):
        return draft, []
    roles = body.get("experience")
    if not isinstance(roles, list) or not any(isinstance(role, dict) for role in roles):
        return draft, []

    decisions: list[tuple[str | None, dict[str, Any] | None]] = [
        (_planned_decision(entry, "experience"), entry)
        for entry in _role_plan_assignments(roles, plan)
    ]

    cuts: list[str] = []
    removed = {
        index for index, (decision, _entry) in enumerate(decisions) if decision == "omit"
    }
    standing = sum(1 for role in roles if isinstance(role, dict))
    if removed and standing - len(removed) < 1:
        # WHICH ONE STAYS: the strongest the plan priced, and only when the plan
        # priced any of them — an unranked role is not preferred over a ranked
        # one on a number that was never stated.
        ranked = [index for index in removed if plan_entry_priority(decisions[index][1]) is not None]

        def _protection(index: int) -> tuple[float, float, int]:
            _decision, entry = decisions[index]
            priority = plan_entry_priority(entry)
            return (
                -(priority if priority is not None else 0),
                len(plan_entry_unique_themes(entry)),
                -index,
            )

        protected = max(ranked or sorted(removed), key=_protection)
        removed.discard(protected)
        cuts.append(
            f'{_role_label(roles[protected], protected)}: the positioning plan omitted every '
            f"role — kept as the only employment record on the page"
        )

    working = deepcopy(draft)
    body = working.get("resume") if isinstance(working.get("resume"), dict) else working
    kept: list[Any] = []
    for index, role in enumerate(body.get("experience") or []):
        decision, entry = decisions[index]
        if index in removed:
            reason = str((entry or {}).get("reason") or "").strip()
            why = f" ({reason})" if reason else ""
            cuts.append(
                f'{_role_label(role, index)}: the positioning plan omitted it{why} — '
                f"removed whole, header included"
            )
            continue
        if decision == "header" and isinstance(role, dict):
            bullets = [b for b in (role.get("bullets") or []) if str(b or "").strip()]
            if bullets:
                role["bullets"] = []
                cuts.append(
                    f'{_role_label(role, index)}: the positioning plan decided HEADER ONLY — '
                    f"{len(bullets)} bullet(s) removed, the title, employer and dates stay"
                )
        kept.append(role)
    if not cuts:
        return draft, []
    body["experience"] = kept
    return working, cuts

def _render_ceiling_cut_order(
    resume: dict[str, Any], plan: dict[str, Any] | None,
) -> list[str]:
    """Cuttable bullet refs, least worth keeping first, WEAKEST PLAN ENTRY FIRST.

    `_fit_rank` already orders by what a bullet proves; within one proof tier
    this re-orders by the positioning plan, because the plan is the run's own
    statement of which entry matters more and the ceiling cut must not take a
    line from the entry the whole page was built around while a weaker entry
    still carries a line of the same quality. An entry the plan never ranked
    sorts weakest, matching `depth_allocation.lowest_priority_first`.
    """

    ranked = _fit_rank(resume)
    if not isinstance(plan, dict):
        return [ref for *_, ref in ranked]

    def strength(section: str, index: int) -> int:
        if section == "experience":
            roles = resume.get("experience") or []
            row = roles[index] if index < len(roles) and isinstance(roles[index], dict) else {}
            priority = depth_allocation.match_priority_by_name(
                str(row.get("company") or ""), str(row.get("title") or ""),
                plan.get("role_plan") or [],
            )
        else:
            projects = resume.get("projects")
            items = projects.get("items") if isinstance(projects, dict) else []
            row = items[index] if index < len(items) and isinstance(items[index], dict) else {}
            priority = depth_allocation.match_priority_by_name(
                str(row.get("name") or row.get("title") or ""), "", plan.get("project_plan") or [],
            )
        # A larger number is a weaker entry; unranked is weaker than every ranked one.
        return priority if isinstance(priority, int) else 10**6

    ordered = []
    for tier, order, length, ref in ranked:
        section, index, _position = ref.split(":")
        ordered.append(((tier, -strength(section, int(index)), order, length), ref))
    ordered.sort(key=lambda pair: pair[0])
    return [ref for _key, ref in ordered]

MAX_PROJECT_RESTORE_CUTS = 4

_RESTORABLE_RELEVANCE = frozenset({"primary", "supporting", "secondary"})

def _restore_priority(entry: dict[str, Any]) -> int:
    """Sort key for restore candidates: the plan's own rank, unranked last."""

    priority = plan_entry_priority(entry)
    return priority if priority is not None else 10**6

_SOURCE_BULLET_LINE_RE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+(.+)$")

def _source_project_bullets(name: str, base_resume: str) -> list[str]:
    """The source's own bullets for a project this page does not carry."""

    if not name.strip() or not base_resume:
        return []
    lines = base_resume.splitlines()
    bullets: list[str] = []
    for offset, line in enumerate(lines):
        if name.lower() not in line.lower() or _SOURCE_BULLET_LINE_RE.match(line):
            continue
        for following in lines[offset + 1:]:
            match = _SOURCE_BULLET_LINE_RE.match(following)
            if match:
                bullets.append(match.group(1).strip())
            elif bullets:
                break
            elif following.strip():
                continue    # a technology line directly under the title
        break
    return [bullet for bullet in bullets if len(bullet.split()) >= 6]

def _role_bullets_weakest_first(
    doc: dict[str, Any], plan: dict[str, Any] | None, keep_above: int | None,
) -> list[str]:
    """Role and project bullet refs to give up, weakest entry first.

    Mirrors `_render_ceiling_cut_order`: what each bullet proves decides the
    tier, the positioning plan decides the entry. When `keep_above` is set, a
    bullet is offered only from an entry the plan ranks WORSE than that number —
    a project the plan decided to keep may take room from the entries the plan
    did not, never from a higher-priority one.
    """

    ordered = _render_ceiling_cut_order(doc, plan)
    if keep_above is None:
        return ordered
    out: list[str] = []
    for ref in ordered:
        section, index, _position = ref.split(":")
        entry = None
        if section == "experience":
            rows = doc.get("experience") or []
            if int(index) < len(rows) and isinstance(rows[int(index)], dict):
                entry = depth_allocation.match_priority_by_name(
                    str(rows[int(index)].get("company") or ""), str(rows[int(index)].get("title") or ""),
                    (plan or {}).get("role_plan") or [],
                ) if isinstance(plan, dict) else None
        else:
            projects = doc.get("projects")
            rows = projects.get("items") if isinstance(projects, dict) else []
            if int(index) < len(rows) and isinstance(rows[int(index)], dict):
                entry = depth_allocation.match_priority_by_name(
                    str(rows[int(index)].get("name") or ""), "",
                    (plan or {}).get("project_plan") or [],
                ) if isinstance(plan, dict) else None
        if entry is None or entry > keep_above:
            out.append(ref)
    return out

def _restore_planned_project(
    runtime: WorkflowRuntime,
    state: ResumeGraphState,
    resume: dict[str, Any],
    shape: dict[str, Any],
    budget: int,
    sections: list[str],
    hidden: list[str],
    prefs: dict[str, Any],
    resolved: dict[str, Any],
    verdict: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[str]]:
    """Put a project the plan left off the page back onto it.

    CANDIDATES ARE THE PLAN'S `keep` PROJECTS, PLUS — ON A PAGE THAT RENDERED
    UNDER ITS DENSITY FLOOR — the strongest project the plan OMITTED while
    rating it `primary`/`supporting`/`secondary`. The plan's allocation is a
    space decision made without ever seeing the space; the rendered verdict is
    that decision's measurement, and a page at 62-71% of its ceiling is the
    measurement saying the space was there. `irrelevant` entries and the
    `section_hidden`/`insufficient_evidence` omissions are never candidates: the
    first contributes nothing to this target by the plan's own judgement, and
    the other two mean the page structurally cannot or honestly should not carry
    the entry. On a page that already fits, nothing changes — only `keep`.

    THE DEFECT THIS CLOSES. `project_opportunity` already restores an omitted
    project, but only on an UNDER-FILLED page. Once the page is full the fill
    pass does not run at all, so a project the positioning plan explicitly
    ranked `keep` — on the supplied Protocase case, priority 2 for the Browser
    Automation agent, outranking two of the three roles — simply never reached
    the paper: measured on run 526ee2b3, three roles took every bullet and the
    projects section was absent, while the plan's own cross-section ranking said
    that project belonged above two of them.

    WHY THE MODEL WRITES AND THE CODE CUTS. Which lines are true is a judgment
    only the source can settle, so the model restates the project's own source
    bullets and nothing else. What must come off to make room is arithmetic
    against the plan's priorities and the per-entry floors, so this decides that
    itself rather than asking a model to trade different people's work.

    ACCEPTED ONLY IF THE RENDER FITS. The candidate is measured by the real
    page, every new number and entry name is checked against the original
    resume, and the entry floors hold. Anything else returns `None` and the
    caller keeps the document it had.
    """

    from app.services.resumes.tailoring.stages.quality import measure as measure_quality

    plan = state.get("positioning_plan")
    base = state.get("base_resume") or ""
    if not isinstance(plan, dict) or not base.strip():
        runtime.event(
            "resume_filler", "info",
            "Kept-project restore skipped: the run carries no positioning plan or no source resume",
            {"plan": type(plan).__name__, "source_chars": len(base)},
        )
        return None, []
    doc = resume.get("resume") if isinstance(resume.get("resume"), dict) else resume
    if not isinstance(doc, dict):
        return None, []
    if shape.get("mode") == "custom" and "projects" in resume_shape.hidden_section_keys(shape):
        runtime.event("resume_filler", "info", "Kept-project restore skipped: the saved shape has no projects section")
        return None, []
    cap = resume_shape.max_entries(shape, "projects")
    existing = [str(item.get("name") or "") for item in _named_list(doc, "projects", "items")
                if isinstance(item, dict)]
    if cap is not None and len(existing) >= cap:
        runtime.event("resume_filler", "info",
                      f"Kept-project restore skipped: the saved entry cap of {cap} project(s) is already used")
        return None, []

    # WHICH PROJECTS THIS PAGE MAY TAKE BACK, and the page's own measurement is
    # now part of the answer.
    #
    # A PLAN-KEPT PROJECT WAS ALWAYS A CANDIDATE. An OMITTED one was not, and
    # that asymmetry is what shipped 62-71% one-pagers on 2026-09-29: the
    # planner cut every source project as `redundant` (a label the inversion
    # guard cannot verify — see `selection._redundancy_is_verified`, which
    # refuses to confirm it with an empty `unique_themes`), the fill pass is
    # forbidden from restoring a plan-`omit` project, and this function only
    # looked for `keep`. The result was a two-role page with 27 bullets of
    # unused source evidence and no lever left to place them.
    #
    # So on a page that rendered under its density floor, an omitted project the
    # plan itself rated as evidence for this target (`primary`/`supporting`/
    # `secondary`) becomes a candidate too. The plan made a SPACE call without
    # ever seeing the space; the rendered verdict is that call's measurement.
    # `irrelevant` stays excluded, as do the two omission reasons that mean the
    # page structurally cannot or honestly should not carry the entry.
    under_filled = not verdict.get("density_satisfied")
    missing: list[tuple[int, dict, str]] = []
    for entry in plan.get("project_plan") or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip()
        if not name or any(name.casefold() == other.casefold() for other in existing):
            continue
        allocation = plan_entry_allocation(entry)
        if allocation == "keep":
            missing.append((_restore_priority(entry), entry, "kept"))
            continue
        if not under_filled or allocation != "omit":
            continue
        if plan_entry_relevance(entry) not in _RESTORABLE_RELEVANCE:
            continue
        if plan_entry_omission_reason(entry) in ("section_hidden", "insufficient_evidence"):
            continue
        missing.append((_restore_priority(entry), entry, "omitted_under_filled"))
    if not missing:
        kept = [
            str(entry.get("name") or "")
            for entry in (plan.get("project_plan") or [])
            if isinstance(entry, dict) and plan_entry_allocation(entry) == "keep"
        ]
        still_missing = [name for name in kept
                         if not any(name.casefold() == other.casefold() for other in existing)]
        if still_missing:
            # Kept, absent from the page, and yet not offered: report the
            # disagreement rather than returning in silence.
            runtime.event(
                "resume_filler", "warning",
                "A project the plan kept is missing from the page and could not be offered for restore",
                {"kept": kept, "missing": still_missing, "on_page": existing},
            )
        return None, []
    priority, entry, restore_reason = sorted(missing, key=lambda row: row[0])[0]
    name = str(entry.get("name") or "").strip()
    source_bullets = _source_project_bullets(name, base)
    if len(source_bullets) < 2:
        # SAID OUT LOUD, because a silent skip here is indistinguishable from a
        # planner that never asked for the project. Measured on run c2b47e13:
        # the plan kept a priority-2 project, the page shipped without it, and
        # nothing in the run's own record explained which check had declined.
        runtime.event(
            "resume_filler", "info",
            f'{("The plan kept" if restore_reason == "kept" else "The plan omitted")} "{name}" '
            f"but the original resume yielded only {len(source_bullets)} usable bullet(s) for it, "
            "so it cannot be restored honestly",
        )
        return None, []

    stable, variable = build_project_restore_prompt(
        entry, source_bullets, resume, state.get("job_description") or "",
        agentic=bool(getattr(runtime, "external_executor", False)),
    )
    runtime.event(
        "resume_filler", "running",
        (
            f'Restoring the project the plan kept: "{name}"'
            if restore_reason == "kept" else
            f'Restoring an omitted project onto an under-filled page: "{name}" '
            f"(plan relevance {plan_entry_relevance(entry)}, priority {priority})"
        ),
    )
    try:
        response = runtime.call_json_cached("project_restore", stable, variable, max_tokens=4000)
    except TailoringCancelled:
        raise
    except Exception:
        logger.warning("pipeline.project_restore.call_failed run_id=%s", runtime.run_id, exc_info=True)
        return None, []
    if not isinstance(response, dict):
        return None, []
    written = [str(b).strip() for b in (response.get("bullets") or []) if str(b or "").strip()]
    if len(written) < 2:
        runtime.event("resume_filler", "info",
                      f'The archived project "{name}" had no source-supported bullets to restore')
        return None, []
    written = written[:3]

    working = deepcopy(resume)
    target = working.get("resume") if isinstance(working.get("resume"), dict) else working
    projects = target.setdefault("projects", {})
    if not isinstance(projects, dict):
        return None, []
    projects.setdefault("items", []).append({"name": name, "bullets": written})

    cuts: list[str] = []
    before_measure = measure_fill(resume, shape)
    before_density = measure_quality(resume).evidence_density
    for _attempt in range(MAX_PROJECT_RESTORE_CUTS):
        candidate_sections, candidate_hidden = _section_plan(working, shape)
        candidate_prefs = {
            "section_order": candidate_sections, "hidden_sections": candidate_hidden,
            "pins": _shipping_pins(shape),
        }
        candidate_resolved = layout_policy.resolve(working, candidate_prefs, max_pages=budget)
        candidate_verdict = page_verdict(working, candidate_resolved, max_pages=budget)
        # THE PROJECT EARNS ITS PLACE BY NOT COSTING THE PAGE, not by single-
        # handedly clearing the density floor: on the under-filled run this pass
        # exists for (41dc4c3b, 93% of a one-page ceiling) the floor is 95%, so
        # demanding it here would refuse every honest trade on the very pages
        # that most need the project. What must hold is that the page still fits
        # the ceiling and that the swap did not dilute proof into filler.
        if (not candidate_verdict.get("over_budget")
                and not _fill_density_rejected(
                    before_density, measure_quality(working).evidence_density,
                )
                and _final_fill_source_supported(resume, working, base)
                and len(working.get("resume", working)["projects"]["items"][-1]["bullets"]) >= 2):
            runtime.artifact("project_restore", {
                "name": name, "bullets": written, "cuts": cuts,
                "from": str(entry.get("priority")),
                "pages_before": before_measure.get("pages"),
                "pages_after": measure_fill(working, shape).get("pages"),
            })
            runtime.event(
                "resume_filler", "completed",
                (
                    f'Restored the project the plan kept ("{name}")'
                    if restore_reason == "kept" else
                    f'Restored a project the plan omitted ("{name}")'
                )
                + f" by trading {len(cuts)} lower-priority bullet(s) for it",
            )
            return working, cuts
        counts = _bullet_counts(target)
        ranked = [ref for ref in _role_bullets_weakest_first(target, plan, priority) if _may_cut(ref, counts)]
        if not ranked:
            break
        ref = ranked[0]
        section, index, _position = ref.split(":")
        index = int(index)
        if section == "experience":
            rows = target.get("experience") or []
            where = (rows[index].get("company") or rows[index].get("title") or f"role {index + 1}")
        else:
            where = f'project "{name}"'
        _drop_bullet(target, ref)
        cuts.append(f"{where}: weakest bullet given up for the kept project")
    return None, []
