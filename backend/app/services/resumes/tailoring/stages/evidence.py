from __future__ import annotations
import logging
import re
from typing import Any, TypedDict
from app.services.resumes.tailoring import depth_allocation
from app.services.resumes.tailoring.prompts.prompts import (build_exchange_prompt, build_fill_prompt, build_project_restore_prompt, build_simple_polish_prompt, build_single_stage_tailoring_prompt, fill_source_evidence, fill_headroom, plan_entry_priority)
from app.services.resumes.tailoring.rendering.layout_fit import fit_layout, page_verdict
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages.layout import (ONE_PAGE_FILL_TARGET, ResumeGraphState, RetryableTailoringStageError, TYPOGRAPHY_SPACING_STEP, TailoringCancelled, WorkflowRuntime, _FIT_MIN_ROLE_BULLETS, _adjust_typography_to_floor, _fit_rank, _is_cancelled, _may_cut, _measure, _named_list, _project_plan_assignments, _role_depth_entries, _role_match_score, _role_plan_assignments, _steps, fit_to_budget)
from app.services.resumes.tailoring.stages.findings import (_LINT_BOLD_RE, _SKILL_LIFTED_PHRASE_RE, _cut_budget, _is_generic_skill_item, _named_products_in, _section_plan, _shipping_pins, _word_contains)

logger = logging.getLogger(__name__)

def _bullet_editorial_findings(draft: dict[str, Any], base_resume: str) -> list[str]:
    """Bullet and claim findings only; Skills remain outside this admission policy."""
    from app.services.resumes.tailoring.stages.editorial_safety import editorial_findings, source_claim_findings

    return editorial_findings(draft) + source_claim_findings(draft, base_resume)

def _editorial_regression(
    before: dict[str, Any], after: dict[str, Any], base_resume: str,
) -> list[str]:
    """Reject newly introduced bullet defects at a model mutation's own boundary.

    A legitimate fill may add a bullet or a project, so do not require the same
    entry inventory here. Existing findings may remain, but newly introduced
    ones cannot be traded for layout or positioning gains.
    """
    from app.services.resumes.tailoring.stages.editorial_safety import source_bullet_records

    previous = set(_bullet_editorial_findings(before, base_resume))
    attributable = bool(source_bullet_records(base_resume))
    return [finding for finding in _bullet_editorial_findings(after, base_resume)
            if finding not in previous
            and "short bullet may lack an action verb" not in finding
            and (attributable or "result " not in finding)]

_LINT_SKILL_STOPWORDS = frozenset(
    "and or the of for with in to a an data management analysis business process "
    "system systems tool tools skill skills advanced basic intermediate expert "
    "general strong working knowledge experience".split()
)

_LINT_PAGE_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9.])(?<![A-Za-z]-)(\d[\d,]*(?:\.\d+)?)")

def _number_forms(text: str) -> set[str]:

    out: set[str] = set()
    for match in _LINT_PAGE_NUMBER_RE.finditer(str(text or "")):
        raw = match.group(1).replace(",", "")
        out.add(raw)
        if "." in raw:
            out.add(raw.rstrip("0").rstrip("."))
    return out

def _skill_words(text: str) -> set[str]:
    """Tokenize skill-relevant text the way `_unsupported_skills` and the new-
    skill fill guard both need to: lowercase, stopwords dropped."""

    return {
        w for w in re.findall(r"[a-z0-9+#.]{2,}", str(text or "").lower())
        if w not in _LINT_SKILL_STOPWORDS
    }

def _skill_word_supported(word: str, known: set[str]) -> bool:
    """Is `word` one of `known`, or ordinary morphology of one of them?

    PREFIX MATCH, NOT EXACT. Exact matching read ordinary morphology as
    invention: a resume saying "SQLite" was told its "SQL" skill appeared
    nowhere, and one saying "Industrial Mechanic Millwright" was told the same
    of "Mechanical Systems". A finding that calls a supported skill fabricated
    spends the polisher's attention and teaches it to distrust the check - and
    this check exists for "Jira" and "Linear" appearing on a resume that never
    mentions either, which prefix matching still catches.
    """

    if word in known:
        return True
    return any(
        (other.startswith(word) if len(word) <= len(other) else word.startswith(other))
        for other in known
        if min(len(word), len(other)) >= 3
    )

_GENERIC_SCREENING_TERMS = frozenset({
    "apis", "api", "tools", "tooling", "frameworks", "framework", "platforms",
    "platform", "systems", "system", "services", "service", "solutions",
    "solution", "technologies", "technology", "infrastructure", "software",
    "llm", "llms", "ai", "ml", "cloud", "data",
})

def _is_generic_screening_term(term: str) -> bool:
    """Whether a term_map `term` is too generic to name a specific product.

    Judged on the WHOLE term folded to lowercase, not a substring search, so
    a specific multi-word term that happens to contain a generic word
    ("LLM APIs", "Container Platforms") is left alone — only a bare generic
    word on its own, exactly as `screening_terms` would state it standing
    alone, is caught.
    """

    folded = " ".join(str(term or "").lower().split()).strip(" .,")
    return folded in _GENERIC_SCREENING_TERMS

def _plural_singular_forms(word: str) -> list[str]:
    """A word plus its likely singular AND plural, for a tolerant match.

    Deliberately simple and BIDIRECTIONAL — this only has to catch the
    ordinary case in either direction ("suites" <-> "suite", "harnesses" <->
    "harness", "apis" <-> "api") well enough to match a source resume that
    states the opposite number from the posting's phrase, whichever way the
    mismatch runs. It is not a stemmer, and it never needs to be: a false
    negative here just means an item is judged by its exact wording, the
    pre-existing and always-safe behavior.
    """

    forms = {word}
    lowered = word.lower()
    # Plural -> singular.
    if lowered.endswith("ies") and len(lowered) > 3:
        forms.add(word[:-3] + "y")
    elif lowered.endswith(("ses", "xes", "ches", "shes")) and len(lowered) > 4:
        forms.add(word[:-2])
    elif lowered.endswith("s") and not lowered.endswith("ss") and len(lowered) > 1:
        forms.add(word[:-1])
    # Singular -> plural.
    if lowered.endswith("y") and len(lowered) > 1 and lowered[-2] not in "aeiou":
        forms.add(word[:-1] + "ies")
    elif lowered.endswith(("s", "x", "ch", "sh")):
        forms.add(word + "es")
    elif not lowered.endswith("s"):
        forms.add(word + "s")
    return list(forms)

def _phrase_present(phrase: str, text: str) -> bool:
    """Whether `phrase` appears in `text`, tolerant of a trailing plural/singular
    mismatch on its LAST word only (the position an English plural marks) and
    of the internal whitespace a pasted or line-wrapped job description often
    carries (a hard line break where the phrase's own words happen to wrap,
    or doubled spaces from copy-paste).

    Word-boundary matched throughout, via `_word_contains` on the full
    phrase and, when that fails, on each plural/singular variant of the
    phrase's last word with the rest of the phrase held fixed. The haystack's
    internal whitespace is normalised to single spaces before either check,
    so a phrase that is contiguous in the posting's own sentence still
    matches when a paste wrapped a line in the middle of it.
    """

    phrase = " ".join(phrase.split())
    if not phrase:
        return False
    normalized_text = " ".join(text.split())
    if _word_contains(phrase, normalized_text):
        return True
    words = phrase.split()
    if not words:
        return False
    *head, last = words
    for variant in _plural_singular_forms(last):
        if variant == last:
            continue
        candidate = " ".join([*head, variant])
        if _word_contains(candidate, normalized_text):
            return True
    return False

def _lifted_jd_phrase_salvage(item: str, base_resume: str) -> str | None:
    """What a lifted JD-phrase skills item should become instead of vanishing.

    TWO SALVAGE PATHS, TRIED IN ORDER:
    1. A PARENTHETICAL GLOSS NAMING A SOURCE-STATED PRODUCT. "Containers
       (Docker)" is the posting's capability phrase wearing a product's name
       as its gloss; when that gloss names something the original resume
       actually states, the honest content of the item was the gloss all
       along; keep just it ("Containers (Docker)" -> "Docker").
    2. A SOURCE-STATED NAMED SKILL AS A SUB-PHRASE OF THE ITEM ITSELF. "RAG
       Architecture" is not a real product, but "RAG" — the acronym inside
       it — is exactly what the source states; keep the sub-phrase the
       source actually supports ("RAG Architecture" -> "RAG" when the
       source states RAG), not the posting's fuller phrase around it.
    Returns None when neither salvage applies, which means the item is
    dropped outright rather than guessed at.
    """

    gloss_match = re.search(r"\(([^)]+)\)", item)
    if gloss_match:
        gloss = gloss_match.group(1).strip()
        if gloss and _phrase_present(gloss, base_resume):
            return gloss
    for name in _named_products_in(item):
        if _phrase_present(name, base_resume):
            return name
    return None

def _prune_lifted_jd_phrase_skills(
    draft: dict[str, Any], base_resume: str, job_description: str,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Deterministically remove — or salvage — a skills item lifted from the JD.

    THE DEFECT THIS CLOSES. The planner's `term_map` and the writer's
    editorial judgment are both supposed to keep the posting's own capability
    phrases ("Prompts", "Test Suites", "Observability Tooling", "Evaluation
    Harnesses", "RAG Architecture") off the Skills list — see the planner
    rules in `prompts.py` and the `_skills_shape_findings` lint above. A real
    production run (4648b28c) shipped every one of them anyway: the lint is a
    suggestion the polisher can act on imperfectly (and used to suggest
    title-casing, which does not fix the defect), never a guarantee. This is
    the guarantee — a mechanical, case-insensitive, deterministic pass that
    runs once, after every model call, beside `_prune_unstated_product_skills`.

    THE TEST, EXACTLY: an item (its content OUTSIDE any parenthetical gloss)
    is dropped when it (1) appears as a phrase in the job description,
    (2) does NOT appear in the base resume (plural/singular tolerant on the
    phrase's last word), and (3) is not itself a named product or gazetteer
    term (`_named_products_in` finds nothing, or what it finds is not the
    whole item). Before dropping, `_lifted_jd_phrase_salvage` tries to keep a
    source-stated product from the item's own gloss or as a sub-phrase — but
    NEVER a bare generic category word ("LLM", "AI", "ML", "API", "cloud",
    "data" — see `_is_generic_skill_item`/`_is_generic_screening_term`): a
    salvage of "LLM APIs" to "LLM" is not an improvement, it is the same
    defect one word shorter, so that case is dropped outright instead. "RAG"
    stays a valid salvage — it is a named technique acronym, not a category.

    BOTH RESUME SHAPES `resume["skills"]` ACTUALLY SHIPS AS. A first version
    of this function only handled `{"groups": [...]}` and returned early on
    the OTHER shape the pipeline's own documents use just as often — a bare
    list of group dicts, `[{"title"/"label": ..., "items": [...]}, ...]` —
    which made the deterministic guarantee inert on the exact production
    artifact it exists to protect (found on run 4648b28c's actual
    draft_resume/final_resume). Both shapes are read via `_named_list`, the
    same reader `_skills_depth_candidates` and other neighbouring lints
    already trust for this, and the result is written back in the SAME shape
    it was received in — a dict stays a dict, a list stays a list — so
    nothing downstream that expects one specific shape is surprised.

    WHY THIS DOES NOT TOUCH A LEGITIMATE SOURCE-STATED ITEM. "Vector Search",
    "Embeddings", "Model Routing" and "Tool Calling" all fail condition (2)
    outright when the source resume states them — the whole point of the
    "does NOT appear in the source" test — so they are never inspected for
    salvage or removal; they pass through this function completely
    untouched, exactly as `_prune_unstated_product_skills` already trusts a
    source-backed item.
    """

    if not base_resume.strip() or not job_description.strip():
        return draft, []
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    if not isinstance(resume, dict):
        return draft, []
    skills = resume.get("skills")
    is_dict_shape = isinstance(skills, dict)
    raw_groups = _named_list(resume, "skills", "groups")
    if not raw_groups:
        return draft, []

    def without_gloss(item: str) -> str:
        return re.sub(r"\([^)]*\)", " ", item).strip()

    def is_bare_generic_category(name: str) -> bool:
        # A salvage must leave a NAMED thing behind, not swap one generic
        # word for a shorter one ("LLM APIs" -> "LLM" is the same defect).
        return _is_generic_skill_item(name) or _is_generic_screening_term(name)

    groups: list[Any] = []
    changes: list[dict[str, str]] = []
    changed = False
    for group in raw_groups:
        if not isinstance(group, dict):
            groups.append(group)
            continue
        kept: list[Any] = []
        for item in group.get("items") or []:
            name = str(item).strip()
            if not name:
                kept.append(item)
                continue
            if _is_generic_skill_item(name) or _is_generic_screening_term(name):
                changes.append({"from": name, "to": ""})
                changed = True
                continue
            body = without_gloss(name)
            # A NAMED PRODUCT OR GAZETTEER TERM IS NEVER TOUCHED, even when
            # the posting also uses the same words — "Docker" and "AWS" are
            # legitimately both the posting's vocabulary and a real product.
            products = _named_products_in(body)
            is_named_product = bool(products) and any(
                _word_contains(product, body) and _word_contains(body, product)
                for product in products
            )
            if is_named_product:
                kept.append(item)
                continue
            if not _phrase_present(body, job_description):
                kept.append(item)
                continue
            if _phrase_present(body, base_resume):
                kept.append(item)
                continue
            salvage = _lifted_jd_phrase_salvage(name, base_resume)
            if salvage and not is_bare_generic_category(salvage):
                kept.append(salvage)
                changes.append({"from": name, "to": salvage})
            else:
                changes.append({"from": name, "to": ""})
            changed = True
        if kept:
            groups.append({**group, "items": kept})
    if not changed:
        return draft, []

    updated_skills: Any = {**skills, "groups": groups} if is_dict_shape else groups
    updated_resume = {**resume, "skills": updated_skills}
    if resume is draft:
        return updated_resume, changes
    return {**draft, "resume": updated_resume}, changes

def _project_depth_entries(
    resume: dict[str, Any], plan: dict[str, Any] | None,
) -> list["depth_allocation.Entry"]:

    projects = _named_list(resume, "projects", "items")
    dict_projects = [p if isinstance(p, dict) else {} for p in projects]
    assignments = _project_plan_assignments(dict_projects, plan)
    return [
        depth_allocation.Entry(
            key=index,
            count=len([b for b in (project.get("bullets") or []) if str(b or "").strip()]),
            priority=plan_entry_priority(assignments[index]),
        )
        for index, project in enumerate(dict_projects)
    ]

FILL_WIDE_DENSITY_LOSS = 0.20

FILL_MIN_ACCEPTED_DENSITY = 0.35

FILL_WEAK_PAGE_DENSITY_LOSS = 0.03

def _fill_density_rejected(before_density: float, after_density: float) -> bool:
    """Reject a fill that bought page at too high a price in proof.

    THE FLOOR IS ABSOLUTE, AND IT USED NOT TO BE. `FILL_MIN_ACCEPTED_DENSITY`
    guarded only the WIDE band, so the strict branch - meant to be the safer of
    the two - was the more permissive one at the bottom of the range: a loss
    inside `FILL_MAX_DENSITY_LOSS` was accepted no matter where it landed.
    The inversion that produced is exact:

        33% -> 24%  (loss 9pp)   accepted
        34% -> 24%  (loss 10pp)  rejected

    So the weaker a draft already was, the easier it was to dilute further, and
    a real run shipped 4 of 17 bullets carrying proof - 76% of the page reading
    as duties. That is the outcome this module says in its own words it exists
    to prevent: "a page where most lines are duties is still rejected; it is a
    job description with a name on top, and the rulebook's own trade says that
    is worse than a short page."

    A fill that does NOT dilute is always accepted, including on a page already
    below the floor - it buys length and costs nothing.
    """

    loss = before_density - after_density
    if loss <= 0:
        return False
    if after_density >= FILL_MIN_ACCEPTED_DENSITY:
        return loss > FILL_WIDE_DENSITY_LOSS
    return loss > FILL_WEAK_PAGE_DENSITY_LOSS

def measure_fill(draft: dict[str, Any], shape: dict[str, Any] | None) -> dict[str, Any]:

    from app.services.resumes.tailoring.rendering.layout_fit import fill_shortfall, fit_layout

    shape = shape or resume_shape.default_shape()
    pages = resume_shape.max_pages(shape)
    sections, hidden = _section_plan(draft, shape)
    fit = fit_layout(
        draft, section_order=sections or None, hidden_sections=hidden or None,
        max_pages=pages, hold=_shipping_pins(shape),
    )
    if not fit["fits"]:  # too LONG is the length lint's problem, not this one
        return {
            "pages": fit["estimated_pages"], "missing_pages": 0.0,
            "lines": 0, "bullets": 0, "fits": False,
        }
    return {
        **fill_shortfall(
            draft,
            {**fit, "section_order": sections, "hidden_sections": hidden},
            max_pages=pages,
        ),
        "fits": True,
    }

def _bullet_key(text: Any) -> str:

    return re.sub(r"[^a-z0-9]+", " ", _LINT_BOLD_RE.sub(r"\1", str(text or "")).lower()).strip()

def _numbers_are_sourced(text: str, base_resume: str) -> bool:

    if not base_resume.strip():
        return True
    return not (_number_forms(text) - _number_forms(base_resume))

def _proof_containers(draft: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    """Every block of bullets on a resume, keyed by what identifies it.

    Roles by employer and title, projects by name — never by position, because
    the two documents being compared here were written by different passes and
    a pass is free to reorder them.
    """

    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    out: dict[tuple[str, str], dict[str, Any]] = {}
    if not isinstance(resume, dict):
        return out
    for role in resume.get("experience") or []:
        if isinstance(role, dict):
            out[("role", f"{_bullet_key(role.get('company'))}|{_bullet_key(role.get('title'))}")] = role
    projects = resume.get("projects") or {}
    for project in (projects.get("items") if isinstance(projects, dict) else []) or []:
        if isinstance(project, dict):
            out[("project", _bullet_key(project.get("name")))] = project
    return out

def _final_fill_new_lines(before: dict[str, Any], after: dict[str, Any]) -> list[tuple[bool, str]]:
    """Every bullet in `after` that was not in `before`, tagged `is_new_entry`.

    `is_new_entry` is True when the bullet's whole role/project container (by
    company+title, or by project name) did not exist in `before` at all — a
    restored project, not a restored line inside a role already on the page.
    Compared by `_proof_containers`' key (name/title, not position), so a fill
    that reorders sections is not read as "every bullet is new".
    """

    before_containers = _proof_containers(before)
    after_containers = _proof_containers(after)
    out: list[tuple[bool, str]] = []
    for key, container in after_containers.items():
        is_new_entry = key not in before_containers
        before_keys = (
            set() if is_new_entry
            else {_bullet_key(b) for b in (before_containers[key].get("bullets") or [])}
        )
        for bullet in container.get("bullets") or []:
            text = str(bullet or "").strip()
            if text and _bullet_key(text) not in before_keys:
                out.append((is_new_entry, text))
    return out

def _final_fill_new_skill_items(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Skill items in `after` that were not in `before`, whatever group holds them.

    Compared by item text, not by group: a fill call is free to move a kept
    item into a different group heading without that being read as new.
    """

    def items_of(doc: dict[str, Any]) -> set[str]:
        resume = doc.get("resume") if isinstance(doc.get("resume"), dict) else (doc or {})
        if not isinstance(resume, dict):
            return set()
        return {
            _bullet_key(item)
            for group in _named_list(resume, "skills", "groups")
            if isinstance(group, dict)
            for item in (group.get("items") or [])
            if str(item or "").strip()
        }

    before_keys = items_of(before)
    seen: set[str] = set()
    out: list[str] = []
    resume = after.get("resume") if isinstance(after.get("resume"), dict) else (after or {})
    if isinstance(resume, dict):
        for group in _named_list(resume, "skills", "groups"):
            if not isinstance(group, dict):
                continue
            for item in group.get("items") or []:
                text = str(item or "").strip()
                key = _bullet_key(text)
                if text and key not in before_keys and key not in seen:
                    seen.add(key)
                    out.append(text)
    return out

def _final_fill_summary_numbers_sourced(
    before: dict[str, Any], after: dict[str, Any], base_resume: str,
) -> bool:
    """Every number NEW to the summary (not already in `before`'s summary) must
    be one `base_resume` states.

    An unchanged summary sentence is not re-checked — only a number the fill
    call introduced or changed. `_number_forms` is the same normalizer
    `_unsourced_numbers`/`_numbers_are_sourced` use, so "12" and "12.0" are the
    same figure here too.
    """

    def summary_of(doc: dict[str, Any]) -> str:
        resume = doc.get("resume") if isinstance(doc.get("resume"), dict) else (doc or {})
        return str((resume or {}).get("summary") or "") if isinstance(resume, dict) else ""

    before_numbers = _number_forms(summary_of(before))
    after_numbers = _number_forms(summary_of(after))
    introduced = after_numbers - before_numbers
    if not introduced:
        return True
    return not (introduced - _number_forms(base_resume))

def _final_fill_source_supported(
    before: dict[str, Any], after: dict[str, Any], base_resume: str,
) -> bool:
    """Is every NEW fact in `after` (relative to `before`) grounded in the source?

    THE GAP THIS CLOSES: `_final_fill_progress` measures rendered growth and
    evidence density — it has no idea whether a line is true. `_admit_fill`
    (certificates, positioning, per-role aim) does not check source support
    either; the mid-pipeline filler's own truth checks
    (`_numbers_are_sourced`, `judge_bullet`) only run inside
    `_salvage_proof_bullets`, which this partial-accept path can skip entirely
    when the WHOLE `admitted` document already clears `_final_fill_progress`.
    A model can return a page that grows, stays dense, and is a page of
    invented numbers under an invented project name and an invented skill —
    accepted, until this runs.

    THIS IS A NARROW, MECHANICAL CHECK, NOT A SEMANTIC ONE. It verifies four
    specific kinds of newly introduced names and numbers, plus the source-owner,
    metric-framing and obvious prose regressions the editorial detectors can
    identify. An unchanged line is not re-litigated. A qualitative rewrite that
    changes a subtle claim but triggers none of those detectors is still beyond
    this check; the original source remains the model's factual authority:

    - every number in a new bullet must be one `base_resume` states
      (`_numbers_are_sourced` — the same rule `_salvage_proof_bullets` and the
      lint's `_unsourced_numbers` use: a hedge sharpened into a percentage or a
      figure computed from two others is exactly what this catches);
    - every number newly introduced into the SUMMARY must also be one
      `base_resume` states (`_final_fill_summary_numbers_sourced`) — bullets
      were the only surface checked before this addition, and the summary is a
      fill target too;
    - a WHOLE NEW entry (a role or project that did not exist in `before` at
      all) must be one the source actually names (`_word_contains`, the same
      word-boundary check `_prune_unstated_product_skills` uses for products);
    - a NEWLY ADDED skill item must be one the source itself states
      (`_skill_word_supported` against `base_resume` ALONE — the same
      prefix-tolerant word matching `_unsupported_skills` uses, so "SQLite"
      still covers a source that only says "SQL", but scoped to `base_resume`
      only, NOT the page's own prose the way `_unsupported_skills`'s lint check
      is. The page's prose is exactly what this same fill call may have just
      written; checking a new skill against content the fill pass itself
      supplied would let an invented skill corroborate its own invention).

    A qualitative inference that evades these narrow detectors is NOT verified
    by this function; callers must not describe it as a semantic truth oracle.
    """

    # Source provenance and prose are admission criteria too: a new number can
    # be present in the source but attached to the wrong project, or a fluent
    # rewrite can lose its backtest/estimate qualifier.
    if _editorial_regression(before, after, base_resume):
        return False
    new_lines = _final_fill_new_lines(before, after)
    new_skills = _final_fill_new_skill_items(before, after)
    summary_ok = _final_fill_summary_numbers_sourced(before, after, base_resume)
    if not new_lines and not new_skills and summary_ok:
        return True
    if not base_resume.strip():
        # No source to check against at all — this path's own precondition
        # (`fill_source_evidence`/`project_opportunity`) already refuses to run
        # without material, so reaching here with content but no source text
        # is a caller error, not something to wave through.
        return False
    if not summary_ok:
        return False
    before_containers = _proof_containers(before)
    new_entry_names = [
        str(container.get("name") or container.get("company") or "").strip()
        for key, container in _proof_containers(after).items()
        if key not in before_containers
    ]
    for name in new_entry_names:
        if name and not _word_contains(name, base_resume):
            return False
    for _is_new_entry, text in new_lines:
        if not _numbers_are_sourced(text, base_resume):
            return False
    if new_skills:
        source_words = _skill_words(base_resume)
        for item in new_skills:
            item_words = _skill_words(item)
            if item_words and not any(
                _skill_word_supported(word, source_words) for word in item_words
            ):
                return False
    return True

def _exchange_full_page_evidence(
    runtime: WorkflowRuntime, state: ResumeGraphState, resume: dict[str, Any],
    shape: dict[str, Any], verdict: dict[str, Any], budget: int,
) -> dict[str, Any] | None:
    """Attempt exactly one source-backed trade only on a genuinely full page.

    All rejections retain the original page. The model returns a tiny edit
    operation, never an entire resume: the candidate is built mechanically
    from the original structure so an unrequested section or title cannot be
    introduced through an apparently attractive exchange.
    """
    from app.services.resumes.tailoring.stages import exchange
    from app.services.resumes.tailoring.stages.quality import measure as measure_quality

    if not verdict.get("density_satisfied") or float(verdict.get("last_page_fill_ratio") or 0) < 0.90:
        return None  # underfilled pages belong to the fill pass
    plan = state.get("positioning_plan") or {}
    base = state.get("base_resume") or ""
    if not isinstance(plan, dict) or not base.strip():
        return None
    available = fill_source_evidence(
        resume, base, shape, state.get("job_description") or "", plan,
    )
    offer = exchange.proposal(resume, plan, base, available)
    if not offer:
        return None
    stable, variable = build_exchange_prompt(resume, offer, state.get("job_description") or "")
    runtime.event("resume_exchange", "running", "Trading one weak lower-priority line for missing planned evidence")
    response: Any = None
    try:
        response = runtime.call_json_cached("resume_exchange", stable, variable, max_tokens=1500)
    except TailoringCancelled:
        raise
    except Exception:
        logger.warning("pipeline.exchange.call_failed run_id=%s", runtime.run_id, exc_info=True)
        reason = "call_failed"
    else:
        candidate = exchange.apply(resume, offer, response, plan, base)
        reason = "invalid_or_unchanged"
        if candidate is not None:
            before_entries = exchange.entries(resume, plan)
            after_entries = exchange.entries(candidate, plan)
            # Exactly one bullet moves, no entry count/identity/visibility
            # changes, and each section remains within its chosen depth.
            same_entries = [(e["kind"], e["name"]) for e in before_entries] == [
                (e["kind"], e["name"]) for e in after_entries
            ]
            within_budget = True
            doc = candidate.get("resume") if isinstance(candidate.get("resume"), dict) else candidate
            for kind, depth in (
                ("role", resume_shape.target(shape, "experience", "role_bullets")),
                ("project", resume_shape.target(shape, "projects", "project_bullets")),
            ):
                rows = _role_depth_entries(doc, plan) if kind == "role" else _project_depth_entries(doc, plan)
                allocation = depth_allocation.allocate_section(rows, depth)
                if any(row.count > allocation.allowance(row.key) for row in rows):
                    within_budget = False
            source_ok = _final_fill_source_supported(resume, candidate, base)
            before_density = measure_quality(resume).evidence_density
            after_density = measure_quality(candidate).evidence_density
            density_ok = not _fill_density_rejected(before_density, after_density)
            measured = measure_fill(candidate, shape)
            fits = bool(measured.get("fits"))
            # The source-pinned, single-operation edit never touches sections
            # or entry counts, but still honor the saved shape explicitly.
            sections, hidden = _section_plan(candidate, shape)
            shape_ok = (sections, hidden) == _section_plan(resume, shape)
            if all((same_entries, within_budget, source_ok, density_ok, fits, shape_ok)):
                runtime.artifact("exchange_result", {"accepted": True, "term": offer["term"],
                                                     "from": offer["donor"]["name"], "to": offer["target"]["name"]})
                runtime.event("resume_exchange", "completed", "Replaced a weaker line with source-backed planned evidence")
                return candidate
            reason = ",".join(name for name, ok in (
                ("entries", same_entries), ("depth", within_budget), ("source", source_ok),
                ("density", density_ok), ("overflow", fits), ("shape", shape_ok),
            ) if not ok)
    # THE RESPONSE IS RECORDED, because "rejected" is not a diagnosis. The first
    # production run under this pass rejected with `invalid_or_unchanged` and
    # left nothing behind explaining whether the model omitted the pair, echoed
    # it differently, or wrote an ungrounded bullet.
    runtime.artifact("exchange_result", {
        "accepted": False, "reason": reason,
        "model_response": (
            {key: str(value)[:300] for key, value in response.items()}
            if isinstance(response, dict) else {"raw": str(response)[:300]}
        ),
    })
    runtime.event("resume_exchange", "info", "Kept the original page after the bounded exchange attempt", {"reason": reason})
    return None
