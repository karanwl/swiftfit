from __future__ import annotations
import logging
from copy import deepcopy
from typing import Any, TypedDict
from app.services.resumes.tailoring import depth_allocation
from app.services.resumes.tailoring.prompts.prompts import (build_fill_prompt, build_project_restore_prompt, build_simple_polish_prompt, build_single_stage_tailoring_prompt, fill_source_evidence, fill_headroom, plan_entry_priority)
from app.services.resumes.tailoring.rendering import layout_policy
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.rendering.layout_fit import fit_layout, page_verdict
from app.services.resumes.tailoring.rendering.rendering import (DEFAULT_FONT_SIZE_PT, DEFAULT_MARGIN_IN, available_sections, build_resume_latex, normalize_resume_for_latex)
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages.layout import (ONE_PAGE_FILL_TARGET, ResumeGraphState, RetryableTailoringStageError, TYPOGRAPHY_SPACING_STEP, TailoringCancelled, WorkflowRuntime, _FIT_MIN_ROLE_BULLETS, _adjust_typography_to_floor, _bullet_counts, _drop_bullet, _fit_rank, _is_cancelled, _may_cut, _measure, _named_list, _role_depth_entries, _role_match_score, _role_plan_assignments, _steps, fit_to_budget)
from app.services.resumes.tailoring.stages.planning import (_RESTORABLE_RELEVANCE, _render_ceiling_cut_order, _restore_planned_project, _source_project_bullets, enforce_role_plan)
from app.services.resumes.tailoring.stages.evidence import (FILL_MIN_ACCEPTED_DENSITY, _bullet_key, _exchange_full_page_evidence, _fill_density_rejected, _final_fill_source_supported, _lifted_jd_phrase_salvage, _numbers_are_sourced, _project_depth_entries, _proof_containers, _prune_lifted_jd_phrase_skills, measure_fill)
from app.services.resumes.tailoring.lint import (_compact_page, _length_findings, _skills_depth_candidates, _skills_depth_finding, _unsupported_skills, lint_draft_resume)
from app.services.resumes.tailoring.stages.findings import (_SKILL_LIFTED_PHRASE_RE, _cut_budget, _section_plan, _shipping_pins, _word_contains)

logger = logging.getLogger(__name__)

_POSITIONING_OUTPUT_KEYS = (
    "literal_recent_title",
    "target_title",
    "functional_identity",
    "identity_type",
    "evidence",
    "avoid",
)

_SKILLS_TITLES = {
    "skills": "Skills",
    "technical skills": "Technical Skills",
    "core skills": "Core Skills",
    "key skills": "Key Skills",
    "core competencies": "Core Competencies",
    "skills and tools": "Skills and Tools",
}

def canonical_section_titles(draft: dict[str, Any]) -> dict[str, Any]:
    """Section names are furniture the model does not get to redesign.

    Measured over 164 shipped pages (2026-09-03..17): 39% carried a projects
    heading other than "Projects" - "Selected Projects" 49 times, "SELECTED
    PROJECTS" 7, "Selected Technical Projects" 3, "Selected Project" 4. A
    qualifier on a section name tells the reader nothing the section does
    not, reads as a template, and is one more string a screen has to
    recognise. Projects is "Projects"; skills is one of a short list of
    standard headings in standard casing, or "Skills".

    Applied where a MODEL output is adopted, never to the stored document a
    reader may have edited: the editor lets a person rename these, and that
    choice is theirs.
    """

    if not isinstance(draft, dict):
        return draft
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else None
    if resume is None:
        return draft
    resume = dict(resume)
    projects = resume.get("projects")
    if isinstance(projects, dict):
        projects = {k: v for k, v in projects.items() if k != "heading"}
        projects["section_title"] = "Projects"
        resume["projects"] = projects
    skills = resume.get("skills")
    if isinstance(skills, dict):
        raw = " ".join(str(skills.get("section_title") or "").lower().split())
        resume["skills"] = {**skills, "section_title": _SKILLS_TITLES.get(raw, "Skills")}
    return {**draft, "resume": resume}

def _apply_positioning_plan(draft: dict[str, Any], plan: dict[str, Any] | None) -> dict[str, Any]:
    """Make the independent plan, not the writer's self-report, lintable.

    Also the seam where a model's output becomes the page, so the section
    titles are canonicalised here too - see `canonical_section_titles`.
    """

    draft = canonical_section_titles(draft)
    if not isinstance(draft, dict) or not isinstance(plan, dict):
        return draft
    result = dict(draft)
    result["positioning"] = {key: plan.get(key, [] if key in {"evidence", "avoid"} else "")
                             for key in _POSITIONING_OUTPUT_KEYS}
    return result

FILL_MIN_BULLETS = 2

FILL_UNCHANGED_PAGES = 0.01

def _freeze_certifications(filled: dict[str, Any], decided: dict[str, Any]) -> dict[str, Any]:

    def section(doc: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(doc, dict):
            return None
        inner = doc.get("resume")
        return inner if isinstance(inner, dict) else doc

    target, source = section(filled), section(decided)
    if target is None or source is None:
        return filled
    if "certifications" not in source and "certifications" not in target:
        return filled
    target["certifications"] = source.get("certifications") or []
    return filled

def _aim_for(kind: str, shape: dict[str, Any] | None) -> int:
    """The bullet aim for a `_proof_containers` kind — "role" or "project"."""

    shape = shape or resume_shape.default_shape()
    if kind == "project":
        return resume_shape.target(shape, "projects", "project_bullets")
    return resume_shape.target(shape, "experience", "role_bullets")

def _trim_fill_to_aim(
    draft: dict[str, Any], filled: dict[str, Any], shape: dict[str, Any] | None,
    plan: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], int]:

    from app.services.resumes.tailoring.stages.quality import judge_bullet

    before = _proof_containers(draft)
    # SECTION-BUDGET AWARE (task-4, USER DECISION 2026-09-25). `_aim_for` was
    # the same flat number for every container in a section; the allowance
    # below is that container's `depth_allocation` share of the SECTION's
    # budget — its own aim, topped up by slack a lower-priority sibling in
    # the same section left unused, when `plan` ranks the section usably.
    # With no usable ranking the allowance is exactly the flat aim, so an
    # unranked or plan-less fill is trimmed identically to before this change.
    filled_resume = filled.get("resume") if isinstance(filled.get("resume"), dict) else (filled or {})
    role_aim = resume_shape.target(shape or resume_shape.default_shape(), "experience", "role_bullets")
    project_aim = resume_shape.target(shape or resume_shape.default_shape(), "projects", "project_bullets")
    role_allocation = depth_allocation.allocate_section(
        _role_depth_entries(filled_resume, plan) if isinstance(filled_resume, dict) else [], role_aim,
    )
    project_allocation = depth_allocation.allocate_section(
        _project_depth_entries(filled_resume, plan) if isinstance(filled_resume, dict) else [], project_aim,
    )
    # `_role_depth_entries`/`_project_depth_entries` key by DOCUMENT INDEX
    # within their own section, but `_proof_containers` keys by
    # (kind, name/title) so a fill that reorders sections still matches its
    # pre-fill counterpart. Re-derive each container's index inside its own
    # section, in the SAME iteration order those helpers use, to look its
    # allocation up correctly.
    role_index_by_key: dict[str, int] = {}
    if isinstance(filled_resume, dict):
        for index, role in enumerate(filled_resume.get("experience") or []):
            if isinstance(role, dict):
                role_index_by_key[f"{_bullet_key(role.get('company'))}|{_bullet_key(role.get('title'))}"] = index
    project_index_by_key: dict[str, int] = {}
    if isinstance(filled_resume, dict):
        for index, project in enumerate(_named_list(filled_resume, "projects", "items")):
            if isinstance(project, dict):
                project_index_by_key[_bullet_key(project.get("name"))] = index

    dropped = 0
    for key, container in _proof_containers(filled).items():
        arrived = before.get(key)
        kept_keys = {_bullet_key(b) for b in ((arrived or {}).get("bullets") or [])}
        kind, name_key = key
        if kind == "project":
            entry_index = project_index_by_key.get(name_key)
            section_allowance = (
                project_allocation.allowance(entry_index) if entry_index is not None else project_aim
            )
        else:
            entry_index = role_index_by_key.get(name_key)
            section_allowance = (
                role_allocation.allowance(entry_index) if entry_index is not None else role_aim
            )
        allowed = max(len(kept_keys), section_allowance)
        bullets: list[str] = []
        seen: set[str] = set()
        for bullet in container.get("bullets") or []:
            text = str(bullet or "").strip()
            if text and _bullet_key(text) not in seen:   # a repeated line is not a second line
                seen.add(_bullet_key(text))
                bullets.append(text)
        if len(bullets) <= allowed:
            if len(bullets) != len(container.get("bullets") or []):
                container["bullets"] = bullets   # the dedupe alone is a change
            continue
        # Newest and weakest first: a new duty, then a new proof bullet, taken
        # from the end so the pass's own ranking (strongest first) survives.
        new_indexes = [i for i, b in enumerate(bullets) if _bullet_key(b) not in kept_keys]
        proving = {i: judge_bullet(bullets[i]).is_proof for i in new_indexes}
        order = [i for i in reversed(new_indexes) if not proving[i]] + \
                [i for i in reversed(new_indexes) if proving[i]]
        remove: set[int] = set()
        for i in order:
            if len(bullets) - len(remove) <= allowed:
                break
            remove.add(i)
        dropped += len(remove)
        container["bullets"] = [b for i, b in enumerate(bullets) if i not in remove]
    return filled, dropped

def _salvage_proof_bullets(
    draft: dict[str, Any],
    candidates: list[dict[str, Any]],
    shape: dict[str, Any] | None,
    base_resume: str,
) -> tuple[dict[str, Any], dict[str, Any], int] | None:

    from app.services.resumes.tailoring.stages.quality import judge_bullet

    merged = deepcopy(draft)
    targets = _proof_containers(merged)
    added: list[tuple[dict[str, Any], str]] = []
    for candidate in candidates:
        for key, source in _proof_containers(candidate).items():
            target = targets.get(key)
            if target is None:
                continue
            seen = {_bullet_key(b) for b in (target.get("bullets") or [])}
            # A proof bullet is still a bullet past the aim. The same rule as
            # the whole-document path (`_trim_fill_to_aim`): a role at its
            # five takes nothing.
            room = _aim_for(key[0], shape) - len(seen)
            for bullet in source.get("bullets") or []:
                if room <= 0:
                    break
                text = str(bullet or "").strip()
                if not text or _bullet_key(text) in seen:
                    continue
                if not judge_bullet(text).is_proof or not _numbers_are_sourced(text, base_resume):
                    continue
                seen.add(_bullet_key(text))
                target.setdefault("bullets", []).append(text)
                added.append((target, text))
                room -= 1
    if not added:
        return None

    # The same ceiling the whole-document accept has to clear. Proof bullets are
    # bullets: enough of them still overshoot the page, and the last one added
    # is the cheapest to give back.
    after = measure_fill(merged, shape)
    while added and not after["fits"]:
        target, text = added.pop()
        target["bullets"] = [b for b in target["bullets"] if str(b) != text]
        after = measure_fill(merged, shape)
    if not added:
        return None
    return merged, after, len(added)

def _admit_fill(
    runtime: Any,
    state: ResumeGraphState,
    draft: dict[str, Any],
    raw: dict[str, Any],
    shape: dict[str, Any] | None,
) -> dict[str, Any]:
    """Everything a fill result has to pass through before it is measured.

    Certificates back to the polisher's decision, the positioning plan
    re-applied, and the per-role aim enforced — in that order, and the same
    for the first attempt and both retries, so no path admits what another
    refuses.

    THIS DOES NOT PRUNE UNSTATED SKILLS. `_prune_unstated_product_skills` runs
    once in `complete_run_node`, unconditionally, on whatever document ships —
    after this function's callers have already run — so it still catches an
    invented product name here too. Running it a second time, inside this
    function, was tried and reverted: `state["base_resume"]` is a caller-
    supplied string, and callers that pass placeholder or partial text (the
    mid-pipeline filler's own test fixtures, for one) had every real skill
    silently pruned as "unstated", which is a correctness regression this
    function must not risk just to move the check earlier. The final-fill gate
    fallback's OWN new-skill introduction is checked instead by
    `_final_fill_source_supported`, which REFUSES the whole candidate on an
    unsupported skill rather than silently trimming it — a stronger guarantee
    for the one path this was actually about, without widening the change to
    every fill call in the graph.
    """

    settled = _apply_positioning_plan(_freeze_certifications(raw, draft), state.get("positioning_plan"))
    # NO ITEM-COUNT CEILING ON SKILLS. A supported, JD-relevant skill the
    # source states is evidence, and cutting the twelfth or the thirty-seventh
    # of them to satisfy a number measured nothing about the page: it removed
    # truthful content the reader could have used and replaced it with white
    # space. Length is the fitter's problem and page density is the acceptance
    # gate's; the only thing allowed to take a skill off this list is the source
    # not stating it (`_prune_unstated_product_skills`, run once downstream in
    # `complete_run_node`) or the JD not asking for it (`lint`). See
    # `_shipping_pins` for the layout this page is measured at.
    settled, dropped = _trim_fill_to_aim(draft, settled, shape, state.get("positioning_plan"))
    if dropped:
        runtime.event(
            "resume_filler", "running",
            f"Fill pass wrote {dropped} bullet(s) past the per-role aim; removed before measuring",
        )
    return settled

def _below_density_floor(pages: float, budget: int) -> bool:
    """True when the measured fill is under what `page_verdict` will accept.

    One page must fill >= 95% of its usable height; a multi-page document must
    fill > 50% of its FINAL page, which in total-fill units is `budget - 0.5`.
    This is the same rule the acceptance gate applies, so a page that trips it is
    a page the gate rejects unless the fill pass closes the gap first.
    """

    if budget <= 1:
        return pages < 0.95
    return pages < budget - 0.5

def needs_fill(state: ResumeGraphState) -> str:
    """Route to the fill pass only when a role is short of its aim AND the page has room.

    THE PAGE ALONE USED TO DECIDE. A two-page account at 1.7 pages with roles
    at 8/9/7 was routed here, told the gap was ten bullets, and came back with
    two more on its first role — the page count was the target and the aim
    was a footnote. The page is a ceiling: with every role at or over its aim
    there is nothing this pass is allowed to add, and a call it cannot act on
    is a call that finds a way to.
    """

    runtime = state["runtime"]
    draft = state.get("final_resume") or state["draft_resume"]
    shape = getattr(runtime, "shape", None)
    try:
        shortfall = measure_fill(draft, shape)
    except Exception:  # a malformed draft is the schema's problem, not length's
        logger.warning("pipeline.fill_measure_failed run_id=%s", runtime.run_id, exc_info=True)
        return "complete_run"
    # SPACE IS THE SECOND TRIGGER, AND IT IS THE ONE THE GATE READS. The aims
    # below are a COUNT, and a page can satisfy every one of them and still
    # measure short — which is how a real 93% one-pager reached the gate and was
    # REJECTED for the 5% this pass had never been asked to close. A page under
    # the density floor, with source material left to spend, gets one bounded
    # fill attempt first. The graph runs this pass at most once, so it cannot
    # loop, and a fill the guards reject still leaves the gate's honest verdict.
    budget = resume_shape.max_pages(shape or resume_shape.default_shape())
    if _below_density_floor(float(shortfall.get("pages") or 0.0), budget):
        source = state.get("base_resume") or ""
        try:
            material = bool(fill_source_evidence(draft, source, shape)) or int(
                fill_headroom(draft, shape, source).get("project_opportunity") or 0
            ) > 0
        except Exception:
            material = False
        if material:
            runtime.event(
                "resume_filler", "info",
                f"Page measures {shortfall['pages']:.0%} of its {budget}-page budget at the "
                "saved layout — under the density this run accepts; attempting a source-backed fill",
            )
            return "resume_filler"

    if shortfall["bullets"] < FILL_MIN_BULLETS:
        # One remaining bullet can close a compact page's last few percent.
        # Spend that call only when the original has evidence or a distinct
        # source project to review.
        source = state.get("base_resume") or ""
        if not (
            _compact_page(shape) and shortfall["pages"] < 0.97
            and shortfall["bullets"] >= 1
            and (fill_source_evidence(draft, source, shape)
                 or fill_headroom(draft, shape, source)["project_opportunity"] > 0)
        ):
            return "complete_run"
    try:
        room = fill_headroom(draft, shape, state["base_resume"])
    except Exception:
        logger.warning("pipeline.fill_headroom_failed run_id=%s", runtime.run_id, exc_info=True)
        return "complete_run"
    if room["headroom"] <= 0:
        if _compact_page(shape) and _skills_depth_finding(
            draft,
            shape or resume_shape.default_shape(),
            state.get("base_resume") or "",
            state.get("job_description") or "",
            state.get("positioning_plan"),
        ):
            return "resume_filler"
        counts = "/".join(str(c) for c in room["counts"]) or "none"
        runtime.event(
            "resume_filler", "completed",
            f"Page is {shortfall['pages']:.0%} of its ceiling and every role is at or over its "
            f"{room['cap']}-bullet aim ({counts}) — nothing to restore; the page ships at the "
            f"length its evidence produces",
        )
        return "complete_run"
    return "resume_filler"

def resume_has_content(data: dict[str, Any]) -> bool:

    resume = normalize_resume_for_latex(data)
    contact = resume["contact"]
    # Contact is an OBJECT now; the object exists even when every field is
    # empty, so its truthiness is not the question. What prints is the parts.
    contact_has_content = bool(
        contact.get("email")
        or contact.get("phone")
        or contact.get("location")
        or contact.get("links")
    ) if isinstance(contact, dict) else bool(contact)
    return bool(
        resume["name"]
        or contact_has_content
        or resume["summary"]
        or any(group["items"] for group in resume["skills"])
        or resume["experience"]
        or resume["education"]
        or resume["certifications"]
        or any(section and section["items"] for section in resume["additional_sections"])
        or any(section["items"] for section in resume.get("extra_sections", []))
    )

def _final_fill_progress(
    before: dict[str, Any],
    after: dict[str, Any],
    before_density: float,
    after_density: float,
) -> bool:
    """Is `after` a strict, non-dilutive improvement over `before`?

    THE ALL-OR-NOTHING ACCEPT WAS THE BUG THIS EXISTS TO FIX. `accepts()` asks
    only "does this fully clear the density floor", so a fill that grew a
    two-page account from 1.3 to 1.9 pages of a 1.5 floor — real, source-backed
    evidence, added by the same guarded call the fully-accepted case uses — was
    thrown away exactly like a fill that added nothing at all, and the SHORTER
    1.3-page document shipped instead. The floor is still the target; it is not
    the bar for whether growth is worth keeping. A fill only has to clear two
    honest bars to ship over the pre-fill draft: it must not overflow the page
    (`fits`, checked by the caller before this is consulted) and it must not
    have bought that growth by diluting proof into duties
    (`_fill_density_rejected`, the same guard the mid-pipeline filler is held
    to). Anything short of `FILL_UNCHANGED_PAGES` of growth is noise, not
    progress, and ships the shorter document instead.
    """

    grew = float(after.get("pages") or 0.0) - float(before.get("pages") or 0.0)
    if grew < FILL_UNCHANGED_PAGES:
        return False
    return not _fill_density_rejected(before_density, after_density)

def _final_fill_candidate(
    runtime: WorkflowRuntime,
    state: ResumeGraphState,
    final_resume: dict[str, Any],
    shape: dict[str, Any] | None,
    budget: int,
    resolved: dict[str, Any],
) -> dict[str, Any] | None:
    """THE ONE CALL THE GATE IS STILL ALLOWED TO SPEND, and only on this shape.

    Every upstream pass has already run, so a short page here used to be the
    end of the run. That is a length problem with a mechanism that already
    exists: the filler can still restore material the writer and polisher left
    in the source. So an UNDER-FILLED document with source material left gets
    exactly one final fill attempt, through the same guards the fill node uses
    (`_admit_fill`, then `_salvage_proof_bullets`).

    IT IS KEPT WHEN IT PASSES THE GATE, AND ALSO WHEN IT IS HONEST PROGRESS
    TOWARD IT. The floor is binary (`density_satisfied`), but a fill that grows
    a page with real, non-dilutive evidence and still lands short of the floor
    is not the same outcome as a fill that added nothing — the old code
    treated them identically, discarding the growth and shipping the shorter
    pre-fill page, which is the measured cause of resumes staying sparse
    despite a first-fill attempt that actually worked. See
    `_final_fill_progress` for the two bars a partial fill still has to clear.
    The caller re-measures whatever this returns and reports the (now smaller)
    residual shortfall honestly; nothing here claims the floor is met when it
    is not.

    NEVER for a document that is over budget, outside its margins, or that the
    renderer could not measure: those are not length shortfalls, and a fill can
    only make them worse. Returns the document to ship, or None to ship the one
    the gate already measured. It never raises on a provider problem — the
    whole point of the fallback is to ship the resume, so a fill that cannot
    complete is a warning, not a second way to fail.
    """

    base_resume = state.get("base_resume") or ""
    try:
        room = fill_headroom(final_resume, shape, base_resume, state.get("positioning_plan"))
        remaining_evidence = fill_source_evidence(
            final_resume, base_resume, shape, state.get("job_description") or "", state.get("positioning_plan"),
        )
    except Exception:
        logger.warning(
            "pipeline.final_fill.headroom_failed run_id=%s", runtime.run_id, exc_info=True,
        )
        return None
    # "Still has source material" is the precondition, not "the page is short":
    # with nothing left to place there is no truthful line this call could add,
    # and a call it cannot act on is a call that finds a way to.
    if not remaining_evidence and int(room.get("project_opportunity") or 0) <= 0:
        return None

    try:
        from app.services.resumes.tailoring.stages.quality import measure as measure_quality

        before_measure = measure_fill(final_resume, shape)
        before_density = measure_quality(final_resume).evidence_density
        shortfall = {
            **before_measure,
            "headroom": room.get("headroom", 0),
            "counts": room.get("counts"),
            "aim": room.get("cap"),
        }
        stable_prefix, variable_suffix = build_fill_prompt(
            base_resume,
            state.get("job_description") or "",
            final_resume,
            shortfall,
            risk_notes=getattr(runtime, "risk_notes", ""),
            shape=shape,
            strict="underfilled",
            density=before_density,
            density_floor=FILL_MIN_ACCEPTED_DENSITY,
            job_intent=state.get("job_intent"),
            positioning_plan=state.get("positioning_plan"),
            agentic=bool(getattr(runtime, "external_executor", False)),
        )
    except Exception:
        logger.exception("pipeline.final_fill.prompt_failed run_id=%s", runtime.run_id)
        runtime.event(
            "resume_filler", "warning",
            "The final fill attempt could not be prepared; shipping the document the page gate measured.",
            {"reason": "prompt_failed"},
        )
        return None

    runtime.event(
        "resume_filler", "running",
        "The page is under its density floor and the source still holds material these passes left out; "
        "making one final fill attempt before shipping.",
    )
    try:
        filled = runtime.call_json_cached("resume_filler", stable_prefix, variable_suffix, max_tokens=30000)
    except TailoringCancelled:
        raise
    except Exception as exc:
        logger.warning(
            "pipeline.final_fill.call_failed run_id=%s error=%s", runtime.run_id, exc,
        )
        runtime.event(
            "resume_filler", "warning",
            "The final fill attempt could not complete; shipping the document the page gate measured.",
            {"reason": "call_failed"},
        )
        return None

    try:
        usable = isinstance(filled, dict) and resume_has_content(filled)
    except Exception:
        usable = False
    if not usable:
        runtime.event(
            "resume_filler", "warning",
            "The final fill attempt returned no usable resume; shipping the document the page gate measured.",
            {"reason": "no_usable_resume"},
        )
        return None

    def accepts(document: dict[str, Any]) -> bool:
        return bool(page_verdict(document, resolved, max_pages=budget).get("density_satisfied"))

    def progress(document: dict[str, Any]) -> bool:
        """Not a floor pass, but not nothing either — see `_final_fill_progress`."""

        measured = measure_fill(document, shape)
        if not measured.get("fits"):
            return False
        return _final_fill_progress(
            before_measure, measured, before_density, measure_quality(document).evidence_density,
        )

    def source_supported(document: dict[str, Any]) -> bool:
        """Every new number, entry name, and skill item this call added checks
        out against `base_resume` — see `_final_fill_source_supported` for
        exactly what is and is not verified. Checked on BOTH outcomes below (a
        full density-floor pass and a partial-progress keep): `_admit_fill`
        runs the same certificate/positioning/aim handling either way and does
        not itself check a number, a new entry's name, or a new skill item
        against `base_resume`, so an invented one was reachable through the
        fully-passing branch too, not only the partial one — this closes both,
        not just the one this repair added.
        """

        return _final_fill_source_supported(final_resume, document, base_resume)

    best_progress: dict[str, Any] | None = None
    # TRACKED SEPARATELY FROM "STILL SHORT". A reply that grew the page without
    # diluting density but introduced an unsourced number, entry, or skill is a
    # DIFFERENT failure from one that simply didn't grow enough — the first is
    # this pass inventing content, the second is the source running out. They
    # must not collapse into the same generic "still_short" reason, which is
    # exactly the silent case lead's review caught: `best_progress` staying
    # `None` here previously gave no signal at all for why.
    unsourced_progress = False
    try:
        admitted = _admit_fill(runtime, state, final_resume, filled, shape)
        if accepts(admitted):
            if source_supported(admitted):
                runtime.event(
                    "resume_filler", "completed",
                    "The final fill attempt closed the density gap; the enlarged page ships.",
                )
                return admitted
            runtime.event(
                "resume_filler", "warning",
                "The final fill attempt closed the density gap but introduced a number, entry name, "
                "or skill the source does not support; refusing it whole rather than shipping "
                "invented content.",
                {"reason": "unsourced_addition"},
            )
        elif progress(admitted):
            if source_supported(admitted):
                best_progress = admitted
            else:
                unsourced_progress = True
        # THE FILL IS REFUSED WHOLE, BUT NOT EVERY LINE OF IT IS PADDING. The
        # same salvage the fill node uses keeps whatever carries sourced proof
        # and drops the duties, so the last resort still cannot make the page
        # denser-looking by writing less evidence. `_salvage_proof_bullets`
        # already requires `_numbers_are_sourced` per bullet, but not a new
        # entry's NAME, so `source_supported` still runs on its result.
        rescue = _salvage_proof_bullets(final_resume, [admitted], shape, base_resume)
        if rescue is not None:
            merged, _merged_after, kept = rescue
            if accepts(merged) and source_supported(merged):
                runtime.event(
                    "resume_filler", "running",
                    f"The final fill was refused whole; kept the {kept} bullet(s) of it that carry "
                    "sourced evidence, which cleared the density gate.",
                )
                return merged
            # THE SALVAGE IS A SUBSET OF THE SAME NON-DILUTIVE BULLETS, so when
            # it grows the page further than the whole admitted fill did, it is
            # the better partial to keep — never worse, since every bullet it
            # kept is one `_salvage_proof_bullets` already required to be
            # sourced proof.
            elif progress(merged):
                if source_supported(merged):
                    best_progress = merged
                else:
                    unsourced_progress = True
    except TailoringCancelled:
        raise
    except Exception:
        # A fallback that can fail the run is worse than the short page it was
        # trying to fix. The document the gate measured is renderable; ship it.
        logger.exception("pipeline.final_fill.rejected run_id=%s", runtime.run_id)
        runtime.event(
            "resume_filler", "warning",
            "The final fill attempt could not be used; shipping the document the page gate measured.",
            {"reason": "unusable_fill"},
        )
        return None

    if best_progress is not None:
        # HONEST PROGRESS, NOT A PASS. The page still measures short of the
        # floor and the gate below reports that with the real, now-smaller,
        # gap — this only stops the growth itself from being thrown away.
        # `source_supported` above checked every new number, entry name and
        # skill item against `base_resume` — a narrower, mechanical claim than
        # "this fill is true", which is why the event below says exactly that
        # and not more.
        runtime.event(
            "resume_filler", "running",
            "The final fill attempt did not reach the density floor, but grew the page without "
            "diluting evidence, and every new number, entry, and skill item it added checks out "
            "against the original resume; keeping the larger page over the shorter one.",
        )
        return best_progress

    if unsourced_progress:
        runtime.event(
            "resume_filler", "warning",
            "The final fill attempt grew the page without diluting evidence, but introduced a "
            "number, entry name, or skill the source does not support; refusing it whole and "
            "shipping the document the page gate measured.",
            {"reason": "unsourced_addition"},
        )
        return None

    runtime.event(
        "resume_filler", "warning",
        "The final fill attempt did not reach the density floor; shipping the document the page gate measured.",
        {"reason": "still_short"},
    )
    return None

MAX_RENDER_CEILING_CUTS = 3

def _tighten_to_rendered_ceiling(
    runtime: WorkflowRuntime,
    resume: dict[str, Any],
    shape: dict[str, Any],
    budget: int,
    sections: list[str],
    hidden: list[str],
    prefs: dict[str, Any],
    resolved: dict[str, Any],
    verdict: dict[str, Any],
    plan: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str], list[str], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], list[str]]:
    """Hold the user's page ceiling against the RENDER, not the estimator.

    THE DEFECT THIS CLOSES, measured on production run bf068ac3 (2026-09-25, the
    supplied Protocase case): `fit_to_budget` measures with `fit_layout`, an
    estimate, and returned "no cuts needed" at 0.999 pages — while the
    acceptance gate rendered the same document and found it spilling onto a
    second page. The run shipped a resume labelled one page that was not one,
    and every pass had already declared itself finished, so nothing else could
    correct it. A fuller page makes that gap likelier, not rarer: the estimator
    is most wrong exactly where the page is fullest.

    THE CUT IS THE FITTER'S OWN, reused deliberately. `_fit_rank` already orders
    every bullet least-worth-keeping first (interchangeable, then unproven, then
    real evidence, roles before projects) and `_may_cut` already refuses to take
    an entry below its floor, so this pass inherits the tested judgement about
    what may go rather than inventing a second, weaker one. It cuts ONE bullet,
    re-renders, and stops the moment the real page fits — never a computed
    count, because a resume is measured in wrapped lines.

    A DOCUMENT THAT CANNOT FIT KEEPS ITS BULLETS. When the floors refuse further
    cuts, the honest outcome is the over-budget page and the warning the caller
    already writes; this returns whatever it reached.
    """

    if not verdict.get("over_budget"):
        return (
            resume, sections, hidden, prefs, resolved,
            layout_policy.stored_layout(prefs), verdict, [],
        )

    from app.services.resumes.tailoring.stages.quality import measure

    working = deepcopy(resume)
    cuts: list[str] = []
    current = verdict
    for _attempt in range(MAX_RENDER_CEILING_CUTS):
        doc = working.get("resume") if isinstance(working.get("resume"), dict) else working
        if not isinstance(doc, dict):
            break
        counts = _bullet_counts(doc)
        ranked = [ref for ref in _render_ceiling_cut_order(doc, plan) if _may_cut(ref, counts)]
        if not ranked:
            break
        ref = ranked[0]
        section, index, _position = ref.split(":")
        index = int(index)
        if section == "experience":
            role = doc["experience"][index]
            where = role.get("company") or role.get("title") or f"role {index + 1}"
        else:
            project = doc["projects"]["items"][index]
            name = project.get("name") if isinstance(project, dict) else ""
            where = f'project "{name or "untitled"}"'
        _drop_bullet(doc, ref)
        candidate_sections, candidate_hidden = _section_plan(working, shape)
        candidate_prefs = {
            "section_order": candidate_sections,
            "hidden_sections": candidate_hidden,
            "pins": _shipping_pins(shape),
        }
        candidate_resolved = layout_policy.resolve(working, candidate_prefs, max_pages=budget)
        current = page_verdict(working, candidate_resolved, max_pages=budget)
        cuts.append(
            f"{where}: weakest bullet cut to hold the {budget}-page ceiling the render measured"
        )
        sections, hidden, prefs, resolved = (
            candidate_sections, candidate_hidden, candidate_prefs, candidate_resolved,
        )
        if not current.get("over_budget"):
            break

    if not cuts:
        return (
            resume, sections, hidden, prefs, resolved,
            layout_policy.stored_layout(prefs), verdict, [],
        )

    runtime.artifact("render_ceiling_cuts", {"cuts": cuts})
    runtime.event(
        "complete_run", "info",
        f"Held the {budget}-page ceiling against the rendered page — {len(cuts)} cut(s): "
        + "; ".join(cuts),
    )
    quality = measure(working)
    runtime.artifact("quality", {
        "bullets": quality.bullets, "proof": quality.proof,
        "evidence_density": round(quality.evidence_density, 3),
        "filler": quality.filler, "interchangeable": quality.interchangeable,
    })
    runtime.artifact("layout_fit", fit_layout(
        working, section_order=sections or None, hidden_sections=hidden or None,
        max_pages=budget, relax=True, hold=prefs["pins"],
    ))
    return (
        working, sections, hidden, prefs, resolved,
        layout_policy.stored_layout(prefs), current, cuts,
    )
