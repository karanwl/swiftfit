

from __future__ import annotations

import contextvars
import json
import re
from difflib import SequenceMatcher
from datetime import datetime, timezone

from app.services.resumes.tailoring.prompts import custom_prompt


FROZEN_TAILORING_DATE: contextvars.ContextVar[datetime | None] = contextvars.ContextVar(
    "frozen_tailoring_date", default=None,
)


def today_date_rule() -> str:

    today = FROZEN_TAILORING_DATE.get() or datetime.now(timezone.utc)
    return (
        f"Today's date is {today:%B} {today.day}, {today.year}. Preserve written dates literally and compute "
        "durations by calendar arithmetic; use today's date only for roles marked present/current."
    )


def compact_json(value: dict | list | None) -> str:

    return json.dumps(value or {}, separators=(",", ":"))


# ── AGENTIC (CONNECTED-ASSISTANT) DEPTH FLOORS ──────────────────────────────
#
# THE ESCAPE HATCHES WERE CALIBRATED FOR THE WRONG WRITER. The rulebook's
# "a short honest page is correct" and "return the draft unchanged" lines exist
# because SwiftFit's own model over-writes: it pads. A connected assistant
# answering stages through MCP does the opposite. Measured on 2026-10-17 (runs
# 860e97c4, cc226278, d856957a): every agentic draft carried 3 bullets per
# kept role and 1 per project, the filler asked for 17 bullets added about 3,
# and project restore returned fewer than 2 — each answer taking the exit the
# prompt offered. The SAME jobs through the model API drafted 4-7 per role.
# So on agentic runs only, the aims become explicit, source-bounded MINIMUMS.
# They never exceed what the source states for that entry, so the floor cannot
# ask for invention; the page ceiling and every truth guard still apply.

_SOURCE_BULLET_RE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+(.+)$")

#: Bullets a plan-`trim` role or a plan-kept project must carry at minimum.
AGENTIC_TRIM_ROLE_FLOOR = 3
AGENTIC_PROJECT_KEEP_FLOOR = 3
AGENTIC_PROJECT_TRIM_FLOOR = 2


def source_entry_bullets(base_resume: str, name: str, secondary: str = "") -> list[str]:
    """The original resume's own bullets under the entry headed by `name`.

    The header is the first non-bullet line naming `name` (and `secondary`, a
    role's title, when one is given and a line names both). A technology line
    directly under the header is skipped; anything else ends the entry.
    """

    name = (name or "").strip()
    if not name or not base_resume:
        return []
    lines = base_resume.splitlines()

    def headers(require_secondary: bool) -> list[int]:
        found = []
        for index, line in enumerate(lines):
            lowered = line.lower()
            if _SOURCE_BULLET_RE.match(line) or name.lower() not in lowered:
                continue
            if require_secondary and secondary.strip().lower() not in lowered:
                continue
            found.append(index)
        return found

    candidates = (headers(True) if secondary.strip() else []) or headers(False)
    for start in candidates:
        bullets: list[str] = []
        skipped = 0
        for following in lines[start + 1:]:
            match = _SOURCE_BULLET_RE.match(following)
            if match:
                bullets.append(match.group(1).strip())
            elif bullets or not following.strip() and skipped:
                break
            elif following.strip():
                skipped += 1
                if skipped > 1:   # one technology line, never a whole section
                    break
        if bullets:
            return bullets
    return []


def agentic_depth_floors(
    base_resume: str, positioning_plan: dict | None, shape: dict | None,
) -> list[dict]:
    """Per-entry minimum bullet counts for an agentic run, bounded by the source."""

    from app.services.resumes import resume_shape

    plan = positioning_plan if isinstance(positioning_plan, dict) else {}
    shape = shape or resume_shape.default_shape()
    role_aim = int(resume_shape.target(shape, "experience", "role_bullets") or 5)
    hidden = resume_shape.hidden_section_keys(shape)
    floors: list[dict] = []
    for entry in plan.get("role_plan") or []:
        if not isinstance(entry, dict):
            continue
        allocation = str(entry.get("allocation") or "").lower()
        aim = {"keep": role_aim, "trim": min(role_aim, AGENTIC_TRIM_ROLE_FLOOR)}.get(allocation)
        employer = str(entry.get("employer") or entry.get("company") or "").strip()
        if not aim or not employer:
            continue
        available = len(source_entry_bullets(base_resume, employer, str(entry.get("title") or "")))
        floor = min(aim, available)
        if floor > 0:
            floors.append({
                "kind": "role", "name": employer, "title": str(entry.get("title") or "").strip(),
                "allocation": allocation, "floor": floor, "source_bullets": available,
            })
    if "projects" not in hidden:
        for entry in plan.get("project_plan") or []:
            if not isinstance(entry, dict):
                continue
            allocation = str(entry.get("allocation") or "").lower()
            aim = {"keep": AGENTIC_PROJECT_KEEP_FLOOR, "trim": AGENTIC_PROJECT_TRIM_FLOOR}.get(allocation)
            name = str(entry.get("name") or "").strip()
            if not aim or not name:
                continue
            available = len(source_entry_bullets(base_resume, name))
            floor = min(aim, available)
            if floor > 0:
                floors.append({
                    "kind": "project", "name": name, "title": "",
                    "allocation": allocation, "floor": floor, "source_bullets": available,
                })
    return floors


def agentic_writer_floor_block(
    base_resume: str, positioning_plan: dict | None, shape: dict | None,
) -> str:
    """The writer's explicit minimum depth for an agentic run, or ""."""

    floors = agentic_depth_floors(base_resume, positioning_plan, shape)
    if not floors:
        return ""
    lines = [
        "",
        "MINIMUM DEPTH FOR THIS RUN — THIS SUPERSEDES \"no minimum bullet count is prescribed\" AND "
        "\"a short page is finished\" ABOVE. Each entry below must carry AT LEAST the stated number of "
        "bullets. Every floor is already capped at the bullets the original resume itself states for "
        "that entry, so meeting it never needs an invented, merged, split or repeated claim: choose the "
        "strongest distinct source bullets for this job and rewrite them faithfully. A thin draft is "
        "the failure this run is guarding against; a measured page that runs long is trimmed "
        "afterwards by SwiftFit, so do not pre-shorten:",
    ]
    for entry in floors:
        label = (
            f"role {entry['title']} — {entry['name']}" if entry["kind"] == "role" and entry["title"]
            else f"{entry['kind']} {entry['name']}"
        )
        lines.append(
            f"- {label} ({entry['allocation']}): at least {entry['floor']} bullet(s) "
            f"(the original states {entry['source_bullets']})"
        )
    return "\n".join(lines)


def agentic_fill_floor(headroom: int, source_evidence_count: int) -> int:
    """The minimum a filler must add on an agentic run: half the ask, at least 2,
    never more than the ask or the source facts listed for it."""

    if headroom <= 0 or source_evidence_count <= 0:
        return 0
    return min(headroom, source_evidence_count, max(2, (headroom + 1) // 2))


#: `positioning` mirrors the independent positioning plan beside the visible
#: resume.  It is not rendered; it makes the frozen decision available to the
#: deterministic lints while `normalize_resume_for_latex` reads only `resume`.
FINAL_RESUME_SCHEMA = (
    '{"positioning":{"literal_recent_title":"","target_title":"","functional_identity":"",'
    '"identity_type":"literal|synthesized_functional","evidence":[],"avoid":[]},'
    '"resume":{"name":"","contact":[],"summary":"","skills":{"section_title":"","groups":[{"title":"","items":[]}]},'
    '"experience":[{"title":"","company":"","location":"","dates":"","bullets":[]}],'
    '"projects":{"section_title":"","items":[{"name":"","bullets":[]}]},'
    '"education":[{"degree":"","school":"","location":"","dates":""}],'
    '"certifications":[],"extra_sections":[{"title":"","items":[{"heading":"","subheading":"","dates":"","bullets":[]}]}],'
    '"section_order":[]}}'
)


#: These contracts separate three decisions that used to be made inside the
#: same completion that wrote the page.  The JD contract is deliberately
#: produced without the resume in context, so a candidate's loudest historical
#: domain cannot redefine the job.  The positioning plan then joins that fixed
#: target to source evidence, and the final audit judges only the visible page.
JOB_INTENT_SCHEMA = (
    '{"header_title":"",'
    '"role_family":"","reader_classification":"","primary_function":"",'
    '"primary_workflow":[{"step":"","outcome":""}],"decision_criteria":[],'
    '"secondary_context":[],'
    '"ranked_themes":[{"id":"","theme":"","priority":1,"jd_evidence":[]}],'
    '"domain_context":[],"required_outputs":[],"named_tools":[],'
    '"screening_terms":[{"term":"","aliases":[],"kind":"tool|certification|competency|method|title|domain","required":true}]}'
)

#: THE EXAMPLE `priority` VALUES ARE A LABELED ILLUSTRATION FOR ONE NAMED
#: SCENARIO, NOT A NEUTRAL TEMPLATE. This schema holds exactly one role and
#: one project, so its only valid "no ties, no gaps" numbering on a shared
#: scale is the pair {1, 2} — any other pairing (equal values, or values with
#: a gap between them such as 2/5) either ties or skips a rank on a two-entry
#: scale, contradicting `SELECTION_PRIORITY_CONTRACT` itself. That constraint
#: leaves exactly one honest choice to make: WHICH of the two entries is `1`.
#: There is no numerically "neutral" answer to that question with only two
#: slots to fill — this comment does not claim there is. The choice made
#: here is deliberate and scenario-specific: `project_plan[0].priority = 1`
#: (stronger) and `role_plan[0].priority = 2` (weaker), illustrating the
#: task-1 reported scenario — a software-engineering JD where the source
#: project directly proves a required theme and the source role (e.g. an
#: unrelated operations-coordinator stint) does not. THE INVERSE CASE IS
#: DOCUMENTED HERE, NOT LEFT IMPLICIT: `SELECTION_PRIORITY_CONTRACT` states,
#: in the same sentence as this example's numbers, that "a role that
#: uniquely proves a required capability outranks a project that restates
#: it" — when the role is the direct evidence and the project is the
#: unrelated or duplicative entry, `role_plan[0]` would be the `1` and
#: `project_plan[0]` the `2` instead. Neither pairing is the rule; the real
#: output's ranking is decided by evidence through the prose contract and
#: `plan_entry_outranks`, never by this literal — but the literal itself
#: does favor the project in this illustration, and a model reading only
#: this schema, out of context, could reasonably infer "project first" for
#: this concrete two-entry shape. That is accepted as the honest cost of a
#: schema that cannot both name a scenario and stay numerically silent about
#: it; the surrounding contract text and this file's own tests (see
#: `test_jd_project_selection.py`) are what keep the general rule symmetric.
POSITIONING_PLAN_SCHEMA = (
    '{"desired_reader_classification":"","literal_recent_title":"","target_title":"",'
    '"functional_identity":"","identity_type":"literal|synthesized_functional",'
    '"lead_story":"","evidence":[],"avoid":[],"theme_evidence":'
    '[{"theme_id":"","support":"direct|transferable|unsupported",'
    '"source_evidence":[],"use":"lead|support|omit"}],'
    '"primary_function_support":"direct|transferable|unsupported",'
    '"primary_function_evidence":[],"primary_function_bridge":"",'
    '"de_emphasize":[{"focus":"","reason":""}],"top_third_must_signal":[], '
    '"top_third_must_not_lead_with":[],"section_strategy":[],'
    '"entry_ranking":[{"source_type":"project|role","source_id":"","priority":1,'
    '"relevance":"primary|supporting|secondary|irrelevant"}],'
    '"role_plan":[{"source_id":"","employer":"","title":"","dates":"",'
    '"relevance":"primary|supporting|secondary|irrelevant",'
    '"allocation":"keep|trim|header|omit","omission_reason":"redundant|entry_cap|section_hidden|insufficient_evidence",'
    '"reason":"","priority":2,"unique_themes":[],"loss":""}],'
    '"project_plan":[{"source_id":"","name":"",'
    '"relevance":"primary|supporting|secondary|irrelevant",'
    '"allocation":"keep|trim|omit","omission_reason":"redundant|entry_cap|section_hidden|insufficient_evidence",'
    '"reason":"","priority":1,"unique_themes":[],"loss":""}],'
    '"term_map":[{"term":"","support":"direct|transferable|unsupported","source_evidence":"",'
    '"print_as":"","placement":"skills|bullet|both|omit"}],'
    '"gaps":[]}'
)

#: ONE SCALE, TWO SECTIONS. The plan used to decide employment roles and
#: projects in two separate vocabularies (`keep|trim|header|omit` against
#: `keep|trim|omit`), which is enough to execute a decision but not to COMPARE
#: one: nothing in the plan let the page fitter ask whether an unrelated paid
#: role was worth more space than a project that uniquely proves a required
#: theme. The fields below are additive and carry that comparison — `priority`
#: on one integer scale shared by both lists, `unique_themes` for the coverage
#: only that entry supplies, and `loss` for the evidence a cut costs. The
#: fields are not retrofitted onto stored plans: every reader treats a missing
#: or malformed value as "no rank stated" and falls back to `decision`, which
#: is what keeps this contract backward compatible.
SELECTION_PRIORITY_CONTRACT = """CROSS-SECTION SELECTION PRIORITY — every role and every project on ONE hiring-value scale
- `priority` is ONE integer scale shared by `role_plan` and `project_plan`. Every source role and every source project gets an entry and a `priority` where 1 is the strongest hiring value for THIS posting and higher numbers are weaker. Number them together across both lists, with no ties and no gaps, so the two are directly comparable: a project at 2 outranks a role at 5, and a role at 2 outranks a project at 5.
- THE NUMBER IS WHAT THIS POSTING IS BUYING, NEVER EMPLOYMENT STATUS. Paid employment, recency, tenure, employer prestige, title, section membership, and source order must not raise a priority. A uniquely relevant project outranks an unrelated or duplicative job however recent or senior that job is, and a role that uniquely proves a required capability outranks a project that restates it. For a software engineering posting: a candidate's built software projects that demonstrate the actual required implementation work outrank a paid but unrelated role such as an operations coordinator position, however recent or full-time that role was — the projects are what this posting is buying, and the unrelated job is not. The same holds between two ROLES: a role that is itself software engineering — Python backend, REST API integration, data validation, testing — outranks an operations or coordination role for a software posting, even when the software role's broad themes overlap a stronger software entry. Distinct process or coordination evidence in an operations role is not a reason to rank it above direct engineering evidence.
- `unique_themes` lists the `fixed_job_intent.ranked_themes` ids this entry ALONE proves on the page, copied exactly as the job intent spells them. It is empty ONLY when another retained entry at an equal or stronger `priority` already proves the SAME evidence — the same fact, mechanism, or claim — not merely because it touches the same broad theme. Two software entries proving different engineering work each supply distinct evidence, not redundancy. Never invent a theme id, and never claim one the source evidence does not support.
- `loss` names the specific source evidence that disappears when the entry is cut — the fact, mechanism, scope, or credential itself, not a restatement of the reason. State it for `trim`, `header` and `omit`; leave it empty only for `keep`.
- `priority` orders hiring value. It is NOT a keyword count, a matched-term total, a bullet count, or a length, and no entry's rank may be raised because the posting names a term that entry can claim.
- Where an entry states no `priority` (an older stored plan, or one saved before this contract), every later pass falls back to the `decision` order and invents no rank."""

#: The same comparison, stated to the passes that WRITE or CUT the page. It
#: lives outside `CORE_TAILORING_RULES` so a candidate's custom rulebook cannot
#: delete it: the plan's ranking is a supplied contract, not editorial guidance.
SELECTION_PRIORITY_ENFORCEMENT = """- THE PLAN'S `priority` RANKS ROLES AND PROJECTS ON ONE SCALE (lower is stronger), and it OUTRANKS EMPLOYMENT STATUS. Where the plan states it, depth and survival follow that single order across BOTH sections: a project whose `priority` is stronger than a role's keeps its depth and its place ahead of that role, and an unrelated or duplicative role yields before a project that uniquely proves `unique_themes`. Never promote a role because it is paid employment, recent, senior, or longer-tenured, and never rank by section. Where an entry states no `priority` (an older plan), fall back to its `decision` and invent no rank.
- `unique_themes` names what only that entry proves: keep those entries and their proof on the page when space is short, and never print the theme in a form the source does not support."""

#: ONE CROSS-SECTION SELECTION, STATED AS A SEQUENCE. `role_plan` and
#: `project_plan` price entries INSIDE their sections; the final resume has ONE
#: page budget, so a weakly relevant role must not out-survive a directly
#: relevant project merely because they live in different lists. This block
#: makes the planner produce a single `entry_ranking` and a relevance/allocation
#: split, in an order that forces the cross-section decision FIRST.
ENTRY_SELECTION_CONTRACT = """GLOBAL ENTRY SELECTION — solve the cross-section problem BEFORE any per-section decision
- `entry_ranking` IS ONE BINDING LIST of EVERY employment role and EVERY project the original resume states, ordered by hiring value for THIS posting on one global `priority` scale (1 is strongest, no ties, no gaps). Each item is `{source_type, source_id, priority, relevance}`. `source_type` is `role` or `project`; `source_id` is the SAME stable slug the matching `role_plan`/`project_plan` entry carries, so the ranking, the plan and the page all name one entry. Section type NEVER protects an employment role from competition with a more relevant project, and employment status NEVER raises a priority: a directly relevant project outranks a weakly relevant job.
- `relevance` IS A PURE HIRING-VALUE JUDGEMENT, SEPARATE FROM SPACE. Use exactly: `primary` (directly proves important work this JD hires for), `supporting` (meaningfully strengthens that target profile), `secondary` (legitimate experience but weak evidence for THIS target), `irrelevant` (contributes essentially nothing useful to the target positioning).
- `allocation` IS A DOWNSTREAM SPACE DECISION, not a relevance judgement. `keep`/`trim`/`header`/`omit` says how much room the entry currently gets; an `omit` never means "this evidence is not useful" — it means the page does not print it, and the reason goes in `omission_reason`.
- `omission_reason` IS REQUIRED whenever `allocation` is `omit`, and ONLY one of: `redundant` (a stronger selected entry already proves its `unique_themes`), `entry_cap` (the user's entry ceiling excludes it), `section_hidden` (the user hid its section), `insufficient_evidence` (the source genuinely does not support enough). No other text is accepted.
- A `unique_themes` CLAIM IS A COMMITMENT YOUR OWN `relevance`/`priority` MUST HONOUR, CHECKED BEFORE YOU FINALIZE EITHER. `unique_themes` on an entry means no other retained entry proves that theme — that is what "unique" asserts. Production defect (run fe851dcb093d47c0a36655a1d24c0fb0): an entry was given `unique_themes: ["aws_software_engineering", ...]` — the JD's #2-ranked theme, and a named minimum qualification ("1+ years building and operating solutions on AWS") — while its OWN `relevance` was set to `supporting` and its `priority` ranked below two projects that proved unrelated themes and were never even kept, because the model scored "how impressive or on-theme is this work in general" and never checked that back against the specific unique-coverage it had just claimed. AN ENTRY THAT ALONE PROVES A `ranked_themes` ID IN THE TOP HALF OF THE JOB INTENT'S LIST CANNOT BE RANKED `secondary` OR `irrelevant`, AND ITS `priority` CANNOT BE WORSE (numerically higher) THAN AN ENTRY THAT PROVES NO UNIQUE THEME AT ALL — an entry being more impressive, more recent, or more on-brand for the target identity is not a reason to rank it below the page's only evidence for a named requirement. Do this check explicitly, entry by entry, AFTER you have written every entry's `unique_themes` and BEFORE you finalize `relevance`/`priority`: for each entry, does its own `unique_themes` list include a theme no other kept entry's `unique_themes` also lists? If so, its relevance floor is `supporting` and its priority must beat every entry that adds no unique coverage — regardless of how the two entries otherwise compare on general impressiveness or fit.
- WORK IN THIS ORDER: (1) evaluate every role and project against the fixed job intent; (2) write the global `entry_ranking`; (3) identify redundancy among the higher-ranked entries; (4) determine the selected evidence set; (5) derive `role_plan`; (6) derive `project_plan`. Deriving the two lists LAST is what keeps a section from being priced before it competes."""

#: Read-only accessors for the comparable fields above. They exist so the
#: deterministic page fitter has ONE definition of "ranked" instead of
#: re-deriving it from raw dicts: a positive int (never a bool) is a rank,
#: anything else is an absent rank, and absent is a decision the caller must
#: honour by falling back to `decision` rather than inventing an order. The
#: helpers never raise and never mutate the plan.
def plan_entry_priority(entry: object) -> int | None:
    """The planner's cross-section hiring priority for one plan entry, or None."""

    if not isinstance(entry, dict):
        return None
    value = entry.get("priority")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def plan_entry_unique_themes(entry: object) -> list[str]:
    """The theme ids this entry alone proves, deduplicated and order-preserving."""

    if not isinstance(entry, dict):
        return []
    raw = entry.get("unique_themes")
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    themes: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        key = text.lower()
        if text and key not in seen:
            seen.add(key)
            themes.append(text)
    return themes


def plan_entry_loss(entry: object) -> str:
    """The evidence a cut of this entry costs, as the planner priced it."""

    if not isinstance(entry, dict):
        return ""
    return str(entry.get("loss") or "").strip()


def plan_entry_outranks(first: object, second: object) -> bool | None:
    """Does `first` carry the stronger cross-section priority than `second`?

    Answers what the page fitter has to ask before it cuts a project ahead of a
    role. `None` when either entry is unranked or the two state the same rank:
    the caller falls back to `decision` order instead of inventing a comparison.
    """

    first_rank = plan_entry_priority(first)
    second_rank = plan_entry_priority(second)
    if first_rank is None or second_rank is None or first_rank == second_rank:
        return None
    return first_rank < second_rank


#: The relevance tiers an entry may state. Relevance is a PURE hiring-value
#: judgement, kept separate from `allocation` (how much room the page gives the
#: entry) so an `omit` is never read as "this evidence is not useful".
_RELEVANCE_VALUES = ("primary", "supporting", "secondary", "irrelevant")

#: The only permitted reasons a higher-priority entry may be omitted while a
#: lower-priority one prints. Free-form LLM reasoning is not accepted: the
#: selection-inversion guard raises anything outside this set. NOTE these are
#: PROPOSED reasons — the guard verifies each one deterministically; a validly
#: shaped reason is not itself proof that the reason is true.
_OMISSION_REASONS = frozenset({
    "redundant",
    "entry_cap",
    "section_hidden",
    "insufficient_evidence",
})


def plan_entry_allocation(entry: object) -> str | None:
    """The space decision for one plan entry, or None.

    Reads the current `allocation` field first and falls back to the legacy
    `decision` field, so stored plans and fixtures that still write `decision`
    keep working. The value is lowercased and stripped but NOT section-validated:
    callers compare it against the vocabulary their section allows (roles carry
    `header`, projects do not).
    """

    if not isinstance(entry, dict):
        return None
    value = entry.get("allocation")
    if not isinstance(value, str) or not value.strip():
        value = entry.get("decision")
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().lower()


def plan_entry_relevance(entry: object) -> str | None:
    """The relevance tier (primary/supporting/secondary/irrelevant), or None."""

    if not isinstance(entry, dict):
        return None
    value = entry.get("relevance")
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().lower()
    return normalized if normalized in _RELEVANCE_VALUES else None


def plan_entry_source_id(entry: object) -> str | None:
    """The stable source id linking a role/project entry to `entry_ranking`."""

    if not isinstance(entry, dict):
        return None
    value = entry.get("source_id")
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def plan_entry_omission_reason(entry: object) -> str | None:
    """A permitted structural reason for omitting an entry, or None."""

    if not isinstance(entry, dict):
        return None
    value = entry.get("omission_reason")
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().lower()
    return normalized if normalized in _OMISSION_REASONS else None


def plan_entry_ranking(plan: object) -> list[dict]:
    """The single cross-section `entry_ranking`, validated, or [] when absent.

    Each kept item is `{source_type, source_id, priority, relevance}`. Items
    with an unusable source_type, source_id or priority are dropped rather than
    guessed — a partial ranking is not a comparable one, exactly like the
    existing per-entry `priority` rule. Absent or empty means "no global ranking
    stated" and every downstream pass falls back to the legacy `decision` order.
    """

    if not isinstance(plan, dict):
        return []
    raw = plan.get("entry_ranking")
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        source_type = str(item.get("source_type") or "").strip().lower()
        if source_type not in {"role", "project"}:
            continue
        source_id = str(item.get("source_id") or "").strip()
        priority = plan_entry_priority(item)
        if not source_id or priority is None:
            continue
        out.append({
            "source_type": source_type,
            "source_id": source_id,
            "priority": priority,
            "relevance": plan_entry_relevance(item),
        })
    return out


#: `findings` is declared as objects, not as a list of strings, because that is
#: what the contract above asks each finding to carry (the visible signal and
#: the smallest truthful repair) and what the model actually returns. Leaving
#: the item type open let production return objects while every test fixture
#: used plain strings, so the one place that read a finding — the sentence the
#: failed run shows the user — stringified a dict on real runs.
POSITIONING_AUDIT_SCHEMA = (
    '{"pass":true,"expected_reader_classification":"","perceived_reader_classification":"",'
    '"primary_function_visible":true,"dominant_signal_matches_primary_function":true,'
    '"top_third_signals":[],"conflicting_signals":[],'
    '"findings":[{"issue":"","visible_signal":"","smallest_truthful_repair":""}]}'
)


def first_draft_length_contract(shape: dict | None) -> str:

    from app.services.resumes import resume_shape

    raw_shape = shape
    shape = resume_shape.normalize(shape or resume_shape.default_shape())
    pages = resume_shape.max_pages(shape)
    budget = "one page" if pages == 1 else f"up to {pages} pages"
    ceilings = entry_ceiling_lines(raw_shape, indent="")
    ceiling_note = (
        "\n- THE CANDIDATE'S ENTRY CEILINGS bind selection, not the page: "
        + "; ".join(line.rstrip(".").split(" — ")[0] for line in ceilings)
        + ". Print fewer entries when fewer carry distinct supported evidence, and never add or pad an entry to reach one."
        if ceilings else ""
    )
    # THE NUMBERS, NOT THE PHRASE. "The selected layout" does not let a writer
    # tell a 14pt/0.5in page from a 9.5pt/0.3in one. The bounded values come
    # from the service, and the line forbids turning them into a capacity
    # estimate.
    layout_note = "\n".join(layout_geometry_lines(shape))
    return f"""LENGTH — write to the candidate's selected layout, with a maximum of {budget}. The page ceiling is not a content quota and neither a minimum nor maximum bullet, skill, group, or project count is prescribed. Allocate space according to the source's truthful evidence and this posting's priorities:
- Select and organize supported experience, projects, skills, credentials, and other visible sections by distinct hiring value. Choose the most informative supported depth for each entry; do not impose a fixed count or discard distinct relevant facts merely because an entry reached a customary length.{ceiling_note}
{layout_note}
- Use concise, natural wording without deleting decision-critical specifics, and do not repeat or split claims to occupy space. Add no content merely because room remains.
- Treat the supplied structure, visible sections, and the selected layout's exact typography and margins above as fixed user choices. Do not hide, restore, reorder, or silently reformat sections/settings to reach a target. You cannot determine final geometry from text alone; the renderer will measure the complete document and any repair must use source-supported material.
- Source exhaustion is honest, but do not conclude it from a preferred bullet count. Review the entire source for distinct relevant facts; when truthful material is insufficient for the required page density, report the shortfall and ask the candidate for more material rather than inventing or repeating."""


# Shared by the strategist and the editors so evidence interpretation is allowed
# before positioning is fixed, and survives the later editing passes.
EVIDENCE_INTERPRETATION_RULES = """EVIDENCE INTERPRETATION AND ATS ALIGNMENT
- Use professional judgment to recognize competencies demonstrated by concrete source actions, even when the source never names the competency. Translate internal jargon into the posting's standard terminology when the underlying work is equivalent; a literal word match in the source is not required.
- For example, interviewing users about workflow needs and documenting acceptance criteria can support "requirements gathering"; attending a meeting alone cannot. Comparing expected and actual behavior and recording defects can support "functional testing"; it does not by itself establish ownership of a formal UAT program.
- Synthesize supported patterns across roles and projects into a coherent capability or professional narrative. Keep each achievement, tool, metric, and outcome attached to its actual role or project; separate experiences do not become one engagement, an end-to-end delivery, or a causal chain the source never states.
- Distinguish interpretation of demonstrated work from addition of career facts. Named tools, methodologies, architectures, credentials, proficiency levels, professional seniority, and outcomes require direct evidence or explicit candidate confirmation. When support is ambiguous, use narrower wording or omit the claim.
- Applicant-tracking screens and recruiter searches can recognize named tools and specific techniques. Use a posting's canonical product spelling for a concrete skill the ORIGINAL RESUME establishes: "PowerBI" may print as "Power BI" and "Postgres" as "PostgreSQL". Do not translate entire duties, competency lists, or responsibility sentences into the posting's wording to chase exact matches. A supported fact matters more than a matching phrase.
- `fixed_positioning_plan.term_map`, when supplied, records what the source supports; it is NOT a quota of words to print. Select a small set of relevant, distinct, source-backed named skills for Skills, and tell the rest through the candidate's actual actions and results in natural language. A `direct` or `transferable` competency need not print as `print_as` or appear at all when the resume already conveys its substance; `placement: both` does not require repetition. An entry marked `unsupported` appears nowhere as a claimed qualification. Never write a clause merely to discharge a term-map entry.
- A competency term from the posting ("stakeholder management", "root-cause analysis") may name work the source describes in other words only when the source's actions ARE that competency at its actual scope; meeting attendance does not establish stakeholder management. Prefer describing the source action. Use the term in a bullet only when it is the natural, precise name for that action, not as a label added for coverage.
- A TERM BELONGS ONLY IF THE BULLET IS ACTUALLY ABOUT IT, NEVER AS A CLAUSE BOLTED ONTO THE END OF IT. "Replaced ad hoc background threads with a durable PostgreSQL job queue, applying operating system fundamentals to reliable service operation" and "...retries, and failure handling, demonstrating networking concepts" are the failure: the term was appended to the nearest available line, the work described is not that term, and a reader sees the posting's vocabulary stapled to someone else's sentence. If the bullet already describes the thing, the term replaces the source's own word for it inside the sentence; if it does not, the term does not belong on that bullet at all, and a term with no bullet that is genuinely about it is unsupported. Never end a bullet with ", demonstrating X", ", applying X", ", showcasing X", ", leveraging X" or "; this supported X" where X is a posting term.
- When tools differ from the JD, retain the actual tool and emphasize the supported shared capability, printing the source's own product beside it rather than the posting's: "HubSpot CRM pipeline reporting" against a Salesforce posting, never "Salesforce". "Spreadsheet" does not establish Excel; "CRM" does not establish Salesforce. Never introduce "X-like," "X-style," "familiar with X," or "exposure to X" to capture an unsupported keyword. Preserve genuine source limitations consistently across sections.
- Coverage is not density. A term prints where it proves something and is matched once; repeating it across the summary, a group title, and three bullets adds nothing to a screen and reads as stuffing to the recruiter who follows it. Do not repeat keywords to reach a frequency target, copy JD sentences, or insert unsupported terms.
- Make transferable evidence legible by naming the shared action and preserving its original context. An analogous workflow can establish a competency; it does not establish employment in the target industry. Improve supported screening coverage and credible fit together, without claiming or inventing an ATS score."""


CORE_TAILORING_RULES = f"""Tailor the resume to improve candidate positioning and ATS alignment for this specific job. Make the strongest credible case that this candidate can do the work the employer is hiring for, and make every important supported qualification easy to recognize in the posting's language.

PRIORITIES
When objectives compete, prioritize:
1. Factual integrity.
2. Clear candidate positioning and evidence satisfying the job's central responsibilities and explicit qualifications.
3. ATS alignment through supported terminology, screening coverage, and recognizable structure.
4. Specificity, credibility, and readable evidence.
5. Brevity and layout targets.

HARD REQUIREMENTS
- Use the original resume and explicit candidate-confirmed additions or corrections as the only sources of career facts. The JD determines emphasis and terminology, never facts. A request to match the JD does not confirm missing qualifications.
- Preserve employers, employment titles, dates, locations, education, credentials, actual tools, metrics, ownership, and causality. Keep historical employment titles unchanged. Never turn participation into leadership, familiarity into expertise, or personal projects into paid employment.
- Never invent, estimate, round, or derive metrics. Preserve units, precision, direction (time saved is not time taken), and the TYPE of evidence: a backtest, offline evaluation, benchmark, estimate, "about", "up to", and a live production result are not interchangeable. Keep every metric's qualification and its actual source role or project attached to the work that produced it. Do not claim an offline comparison changed real-world operations.
- Copy retained credentials and contact details exactly. Preserve source contact details and relevant portfolio or repository links. Exact source fields take precedence over style rules.
- Risk notes may explain a gap or transition, never authorize fabricated experience. Do not infer an explanation for an omitted period.
- Honor explicit candidate instructions about sections, order, length, and exclusions within factual limits. Follow the supplied output schema and application constraints. `section_order` must list exactly the populated, enabled sections.
- Follow `fixed_job_intent` and `fixed_positioning_plan` when supplied. Copy the fixed plan's positioning fields; its role and project selection remains binding. Editorial freedom concerns how to communicate the supported case, not permission to substitute a different job target or invent facts.

EDITORIAL JUDGMENT
The guidance below describes useful defaults and decision criteria, not a mandatory drafting sequence or a sentence template. Within the hard requirements, choose the wording, synthesis, grouping, emphasis, and allocation that best improve this candidate's positioning and supported ATS coverage. Prefer a clear, specific case over mechanical compliance with a stylistic preference; factual limits and supplied contracts still apply throughout.

{EVIDENCE_INTERPRETATION_RULES}

POSITIONING AND NARRATIVE
- Use a supported literal title or synthesized functional identity whose components the selected evidence substantially demonstrates. Prefer a functional identity when the historical title obscures genuine target-relevant capability. Never adopt an unsupported target title or infer professional seniority from personal projects.
- Build the page around the employer's central work and the candidate's strongest direct or transferable evidence for it. An unquantified relevant contribution can lead ahead of an impressive but secondary metric. Preserve relevant technical work from nontraditional roles.
- Establish the professional identity, strongest relevant capability, and meaningful differentiators early. Avoid empty identities such as "Experienced professional" or "Business professional." The identity is a name, never a list; let the surrounding prose explain what the candidate does.
- Populate `positioning` with `literal_recent_title`, `target_title`, `functional_identity`, `identity_type` ("literal" or "synthesized_functional"), `evidence`, and `avoid`. Copy corresponding fields from `fixed_positioning_plan` when supplied. Do not claim an identity listed in `avoid`.

EVIDENCE SELECTION
- Review evidence across the entire source: every role, project, credential, and skill. Identify direct, transferable, and unsupported matches to the hiring priorities. Consider each item on its merits; source order and section membership do not decide its value.
- Allocate space to explicit qualifications, central responsibilities, and distinct supporting evidence, in that order. Preserve the details that establish personal contribution, mechanism, scope, complexity, or credibility. Requirements not supported by the source remain gaps.
- Select source bullets for their hiring value, not because their keywords match. Metrics, technical vocabulary, recency, and seniority alone do not earn space. Multiple examples can earn space when they demonstrate materially different scope, contexts, or depth for a priority; repeated claims cannot. When a selected bullet is badly written, rewrite it fluently with its meaning intact; deleting it is not an editorial repair.
- Before cutting useful evidence, ask: What would the recruiter no longer know? Does another retained line establish the same fact with equal specificity? Is the replacement more useful to this hiring decision? Delete only when the information is irrelevant, genuinely redundant, or less valuable than competing evidence.
- THE CANDIDATE'S ENTRY CEILINGS, WHEN STATED, ARE MAXIMUMS. At most N experience roles, N projects, N skills groups: print fewer whenever fewer carry distinct supported evidence, and never add, restore, repeat, or pad an entry to reach a ceiling. A ceiling is not an amount owed, and it is never a reason to keep a weak entry.
- COMPARE ROLES AND PROJECTS AGAINST EACH OTHER, NOT ONLY AGAINST THE ROLES. Depth follows distinct signal: a project that uniquely proves a required capability, implementation depth, or the career-transition case can carry more space than an additional role whose signal another retained entry already establishes. Allocate to the strongest distinct evidence, not role-first, not evenly, and not to fill a section. When `fixed_positioning_plan` states a cross-section `priority`, that single ranking IS this comparison: apply it instead of re-deriving an order, and treat each entry's `loss` as the price of cutting it.
- Shorten wording before deleting substantive evidence. Preserve technical mechanisms, ownership, testing, deployment, and evaluation when they strengthen fit; lifecycle coverage is conditional, not a checklist. Do not replace a precise implementation with a generic capability label merely to save words.

WORK EXPERIENCE - REVIEW EVERY SOURCE ROLE
- Choose keep, trim, header only, or omit for every source role based on its distinct hiring value. When `fixed_positioning_plan.role_plan` is supplied, apply its decisions rather than re-deciding them. A kept role gets depth, a trimmed role its strongest supporting evidence, a header-only role no bullets, and an omitted role no entry. For a short employment history, date-bearing roles are the credibility and timeline anchor: ordinarily retain at least one distinct evidence bullet for each substantive role in the relevant date range. A stronger project or an explicit user entry/section limit may still displace a weak role; record that exception in the plan's reason/loss, never retain or pad an irrelevant role to meet a quota.
- Judge each role by what it CONVEYS to this posting, not by its title, employer, or recency: name the concrete capability, scope, complexity, or credential signal it contributes to the positioning, and whether another retained role already establishes the same thing. A cut has a price — the specific evidence that disappears — so omit or trim the role whose signal is already covered elsewhere or least relevant, and only after you can say what the page loses. A role that conveys nothing this posting is buying earns no more than a header, whatever its title.
- You may omit whole roles from any point in the history when no fixed plan says otherwise. Recency or chronological continuity alone does not require a role; older or nontraditional work may carry the strongest evidence. A header can be useful when it establishes qualification, progression, or context.
- Keep retained roles in reverse chronological order using their original dates, irrespective of the planner's relevance ranking or the order in which source roles are discussed. The latest ongoing role comes first. Omission never licenses changing dates, merging separate jobs, moving achievements between employers, or implying uninterrupted employment. Keep tenure and seniority claims supported by the displayed history. A personal project must remain under Projects, never under an employer merely because its subject is relevant to that job.

EXPERIENCE AND PROJECT BULLETS
- Lead each entry with its strongest relevant evidence. Give each bullet one coherent contribution; related action, mechanism, and result may share a bullet. Explain what the candidate actually did and what makes it credible. If no outcome is established, describe the concrete contribution or scope without inventing impact.
- A bullet is one coherent contribution, not a quota unit. Do not weld unrelated contributions together to evade a count, and do not split a contribution into repetitive lines. Combine related source details only when they come from the SAME source role or project and clarify one contribution without changing attribution or causality. No bullet may mention another resume entry (including "see ... project") or transfer its facts to this one.
- Describe each piece of work under its SOURCE entry only. A metric or accomplishment appears in one bullet on the page, even when the sentences differ by one word; do not repeat it under another role or project. The summary can describe the professional identity but must not claim the same numeric result twice. Skills may name the competencies that the evidence demonstrates. Do not duplicate the same achievement across experience and projects.
- Begin EVERY bullet with an action verb, never a metric or a "Label:" prefix. Follow the base resume's tense for that entry and keep the verbs within one bullet and across its role consistent; do not join a past-tense verb to a present-tense one. Write each idea once as a fluent sentence: never paste the posting's phrase into a source clause or make a posting slogan the actor. Use the JD's terminology only when the original work genuinely supports it. Do not join clauses with a hyphen ("size-not", "safety-ruling", "constraints-including"); use a grammatical comma, conjunction, or separate clause. Compression must preserve its action verb, tense, subject and causal link; when it cannot, keep the longer clear source-grounded fact instead of cutting it.

PROJECTS
- Show a project only when its distinct, source-supported contribution earns space. Preserve each coherent contribution that helps explain relevant capability; omit irrelevant or genuinely redundant fragments rather than enforcing a minimum/maximum bullet count or matching every project's depth. When `fixed_positioning_plan.project_plan` is supplied, apply its decisions rather than re-deciding them: a project it decided `omit` does not appear, one it decided `trim` carries only its strongest evidence, and one it decided `keep` retains its distinct supported depth.
- Select projects for the capabilities, implementation depth, or career-transition evidence they add. A project carrying the main career-transition case deserves comparable depth to a lead role. Prefer the entry that adds distinct evidence over another example of a capability already established equally well.
- Judge each project by what it CONVEYS that the kept roles and the Skills section do not already establish: the distinct capability, implementation depth, or career-transition evidence it adds. A project earns its space only while that signal is unique and worth its lines; before cutting one, name the evidence that disappears and confirm it is covered elsewhere or less valuable than what the freed space will hold. Do not keep a project that merely restates an employment bullet under a different heading.
- Judge academic, personal, and course work by the candidate's demonstrated contribution and the posting's needs. A project name and a tool list alone are weak evidence; concrete relevant work can be valuable even without a metric or paid context.
- Preserve the source's stated personal, academic, team, or client context and the candidate's actual contribution. Do not relabel work as production, shipped, professional, or for clients unless the source supports it. A project establishes capability, not employment or seniority.
- Order projects and allocate their depth by hiring value. Omit the section when no project earns space; there is no project-count target.

CERTIFICATIONS
Review every source certification individually. Do not select from memory or stop after finding a few matches. KEEP a certification when:
- the certificate the ORIGINAL RESUME states is one the JD explicitly names.
- the certificate the ORIGINAL RESUME states covers a subject this posting raises.
- the certificate the ORIGINAL RESUME states is a prerequisite or recognized qualification for the target work.
- the certificate the ORIGINAL RESUME states supplies distinct evidence for a central priority.
A certificate the original resume does not state does not exist for this task, however strongly the JD requests it. Do not infer syllabus content beyond the supplied credential information.
Retain direct matches by default; restore omitted direct matches unless the candidate explicitly excludes them. Another certification, a related skill in experience, or a preferred bullet count is not a reason to drop one. Preserve names, issuers, and dates exactly. Omit credentials with only a generic "technical" or "professional" connection. An intent check may remove tangential credentials, but must not override a direct match. A credential establishes the qualification held, not professional experience using its subject.

SKILLS
- A SKILL IS A THING WITH A NAME, AND EVERY ITEM HERE IS ONE AN INTERVIEWER CAN TEST. Select concrete tools, systems, methods, standards, processes, and techniques appropriate to THIS field: for example a language or database in software, a named analysis method in research, or a specific workflow in operations. A credential belongs in Certifications, not Skills. The test for every item: could an interviewer say "tell me how you used that" and get a specific answer? If the answer would be a sentence about the employer's need rather than about a thing, it is not a skill.
- WHAT IS NOT AN ITEM, EVEN WHEN IT IS TRUE AND EVEN WHEN THE POSTING SAYS IT. The posting's own sentences flattened into noun phrases — "Scalable, Reliable Backend Services", "Evaluation Strategies", "Benchmarking Processes", "Data-Driven Decision Making"; capability labels that name what the work achieves rather than the thing used to do it; category headings ("Software Engineering", "Machine Learning", "Data Analysis" where no artifact stands behind them); and generic concepts — "AI/ML Concepts", "Strong Problem Solving", "Best Practices". None of these can be demonstrated on request, the recruiter learns nothing from them, and a list carrying them reads as the posting written back rather than a person described. The fix is not to reword the phrase, it is to remove it: name the tool the work used, or leave the capability to the bullet that proves it. Experience is where capability lives and Skills is where the named things live.
- CUTTING AN ITEM LIKE THIS IS ALWAYS PERMITTED, whatever a keyword contract asks for. The section shrinks honestly when the alternative is padding it with labels, and a shorter Skills list of real technology beats a longer one of capability phrases.
- Before selecting items, inventory the ORIGINAL resume's tools and concrete techniques across skills, experience, and projects. For each item, assess source support and relevance to this posting, then prioritize the strongest distinct items. Do not stop at literal JD terms, the fixed positioning term map, or tools repeated in final bullets; equally do not inflate the inventory with weak, redundant, or unrelated items to reach a count. Every item must be supported by the original resume.
- For a selected source-backed named tool, use its canonical product spelling when the posting names it. `term_map.print_as` is guidance for an item that earns space, not an obligation to print or repeat every mapped term.
- A skill can be supported anywhere in the original resume, including a role or project omitted from the final page. Omitting that entry for space does not erase the evidence, but a long list of tools with no visible demonstration reads as keyword stuffing. Prioritize tools the retained bullets actually show in use; for any source-only skill retained, be able to point to its specific original evidence and avoid implying professional use of a tool known only from a personal project. Do not include broad placeholders such as "Technology" or add a tool just because the job posting names it.
- Regroup, rename, merge, or retain skills groups to make the most relevant capabilities easy to find. Preserve useful source groupings when they serve the application; group sizes and source headings are not quotas or immutable facts. Never add filler to reach a group size.
- Order groups and their items by relevance and strength of support, strongest first. A skill explicitly listed in the source may lead a group when it is an important supported match, even without a retained demonstration bullet. Do not invent proficiency or experience to strengthen it.
- Write each item as its plain canonical name, one skill per item: no proficiency levels, no "(basic)" or "(familiar)" qualifiers, no two tools joined by a slash, no sentences. A parser reads the list item by item, and a qualifier is the tell of a skill the source never showed in use. An acronym and its expansion together — "Warehouse Management Systems (WMS)" — is not a qualifier and is the right form where the posting screens for either.
- THE SECTION IS READ BY A PERSON TOO, AND THIS IS WHERE IT FAILS THEM. Passing the screen puts the right terms on the page; it does not organize them, and a recruiter who scans an uncategorized block of terms reads the whole section as generated. Label each group with the domain it actually covers. A label may pair two related domains — "Languages & Backend", "Databases & Data", "Testing & Reliability", "Cloud & Systems", "Web & Development Tools" — and that reads naturally. What does not is a label naming no subject at all: "Data & Other", "Tools & Methods", "Miscellaneous". If a reader cannot tell from the heading what kind of thing is in the row, it is the wrong heading.
- Organize named skills into distinct, relevant groups that help readers scan. Choose the domains from THIS candidate and THIS posting, not a stock template. Let the relevant source-backed inventory and available layout determine the number and depth of groups; grouping never licenses invention, duplication, or a target count.
- READ THE ENTIRE ORIGINAL RESUME for Skills candidates, including entries omitted from the final page. A named tool or technique belongs here when it serves this JD directly or is a concrete way to deliver one of its broader requirements. The finished bullets are evidence to review, not the boundary of the inventory. Leave unrelated source-only items out. Write selected products in their own spelling.
- WHEN A SLOT IS CONTESTED, JD RELEVANCE WINS. A concrete tool that implements the posting's work beats an abstract competency phrase, but a source-only product does not beat a JD-named method. For a data engineering JD, "AWS Glue" and "PySpark" beat unrelated "React" or "Caddy" even when the latter are well proven. A phrase lifted from a degree requirement ("Software Engineering" from "a degree in Computer Science, Software Engineering, ...") is not a skill. NEVER WIDEN A GROUP'S LABEL TO JUSTIFY AN ITEM: drop the item and keep the label honest.
- THE SECTION IS BUILT FROM THE PLAN'S TERM MAP, AND YOU ARE THE ONE WHO CAN GROUP IT. This is the only pass in the pipeline that knows what these things MEAN, so the grouping is yours and no later pass can supply it. Work through the finished section like this:
  1. Take every `fixed_positioning_plan.term_map` entry marked `direct` or `transferable` whose `placement` is `skills` or `both`, in its `print_as` wording. Those are decided: they print here.
  2. Examine the ORIGINAL resume's complete skills list and all role and project evidence. Consider each distinct named technology or specific technique that answers a JD need or concretely implements a broader one, even when final bullets do not repeat it. The term map is a minimum coverage contract for supported terms assigned to Skills, not a target inventory size.
  3. Rank direct required skills first, then preferred skills and source-backed implementations of the work. Keep complementary tools when they make the candidate's relevant workflow credible; exclude unrelated history, aliases and duplicates.
  4. Exclude everything marked `unsupported` or `omit`, and everything no bullet and no source line establishes. A gap stays a gap.
- THEN GROUP THEM BY WHAT THEY ARE, which is the step that decides whether this section reads as a person's skills or as a keyword dump. Name each row for the kind of thing in it, and put each item in the row a practitioner of this field would look in first: languages and query tools together, storage and pipeline tools together, cloud and delivery tools together, engineering practice together, analytics and ML together. Two things a practitioner would never file together must not share a row: "Power BI" is not an AI tool, "systemd" is not a language, "Data Validation" is not a cloud platform. A "…II" row holding one leftover item means the grouping failed — fold it into the row it belongs to.
- A one-page layout without a summary changes available geometry, not what the source supports. Group and wrap relevant skills naturally within the selected layout. Never split synonyms, stretch a group with filler, or copy generic capability phrases to meet a target count.
- GIVE THE SELECTED JD-RELEVANT SKILLS REAL SPACE. They may displace a generic or repetitive duty bullet or weak supporting project line; preserve quantified results, distinctive systems and the strongest role evidence first. A source-only product unrelated to this posting does not earn that trade. When the page is already full, compare the hiring value of the weakest prose with the supported skills left out instead of automatically shrinking Skills.
- DO NOT MISTAKE SPARSE ROWS FOR COMPLETE SELECTION. Before leaving a group with only a few items, recheck the source for distinct tools and techniques that serve the same JD need. Combine adjacent domains only when a reader would look for their items together; "Web, Databases & Systems" over unrelated technologies is not a useful heading. A group with three items is finished only when the relevant source inventory for that domain is exhausted. Never pad it with a capability phrase.
- Put each item with its own kind, so the grouping survives a reader who knows the field: two libraries belong together rather than split across "Data Analysis" and "Machine Learning"; a version-control tool is not a methodology; a technique is not a platform. Where an item is genuinely the only one of its kind, it belongs in the nearest group a practitioner would expect it in, not in a group of its own.
- Certifications and education have their own sections. A credential is not a skills item, and a DEGREE never is: a posting whose minimum qualification reads "a Bachelor's degree" is stating an entry condition, not a skill, and printing "Bachelor's degree" under Skills — inches above the Education section that already says it — tells the reader the page was assembled by matching words. Where the credential's subject is a capability the source shows in use, the capability is what belongs here.
- An item never repeats its own group's heading, and never joins two skills with "and": "Software Engineering" inside a group titled Software Engineering, or "REST API design and integration" as one item, is a list that was written and not read back. One skill per item; an established compound name that a reader takes as one thing ("Health & Safety Compliance", "Sales & Operations Planning") is one skill and stays.
- CAPITALIZATION IS THE SECTION'S, NOT THE POSTING'S. Use the posting's exact casing for a PRODUCT NAME — "Power BI", "PostgreSQL", "pytest", "scikit-learn" are spelled the way their authors spell them — but an ordinary competency lifted from the posting's prose arrives in that sentence's case, and "quality assurance (QA), testing, debugging, machine learning" sitting beside "Python" and "FastAPI" is visibly copied text. Title-case the competency phrases so the section reads as one list written by one person.

SUMMARY AND PRESENTATION
- Explain fit through concrete work rather than capability lists. Make the chosen identity and connection to this job clear in the opening, using natural phrasing rather than a prescribed sentence pattern. Synthesize the strongest supported evidence without implying that separate achievements happened in one role. Never append a generic benefit such as "resolving business challenges", "through debugging and problem-solving", "supporting human-centred experiences", or "to address business challenges" to echo a JD need; an unsupported requirement belongs in the coverage report, not filler on the resume.
- Two or three concise sentences are a useful default, not a requirement. Choose the length and differentiators that earn their space; include an exact source metric when it strengthens the case. Omit the summary if it adds no useful positioning beyond the rest of the page.
- Omit the candidate's name, personal pronouns, objectives, future intentions, and selling adjectives. Use plain, active language with accurate ownership; preserve effective source wording and avoid cliches, inflated claims, and abstract purpose tails.
- Order sections by where the strongest hiring evidence sits. Projects, education, or required credentials may precede experience when they carry the case. Use standard, recognizable section names unless the candidate specifies them.
- Allocate depth by source evidence and relevance. Supporting entries may naturally have different lengths. Do not use a fixed bullet count as a target, ceiling, or quality test; retain distinct supported details that earn their space and remove only irrelevant, redundant, or unsupported content.
- The supplied page budget is a CEILING, not a target: the page is whatever height the kept evidence produces, and 1.3 pages of a two-page budget is finished. Never add weak material to fill space. No irrelevant bullet survives merely to add depth or fill space. If the evidence exceeds the budget, rank and cut; use measured layout feedback to adjust and do not claim exact fit before it is measured.
- Give the strongest roughly half of the experience and project bullets one short bold anchor each: a measured result, a concrete outcome, or a distinctive piece of work that helps this job's reader understand the candidate quickly. Mark it with **double asterisks** (2-6 words, under 80 characters). Choose some meaningful qualitative anchors when the evidence warrants them; numbers are not the only proof. Keep the remaining bullets plain so the anchors stand out. Never bold a bare tool name, a generic duty, an unsupported result, or an entire bullet. HTML tags such as <b> are NOT markup here.

FINAL REVIEW
Check the finished page against the source and the JD: factual support and attribution; clear, credible positioning in the top third; coverage of important supported screening terms; preservation of decision-critical evidence and direct-match credentials; readable, nonredundant content; and compliance with explicit structure and output requirements. Correct omissions and unsupported claims without sacrificing stronger evidence to a cosmetic preference.

OUTPUT
Follow the supplied output schema, including `positioning` and `section_order`. Return the complete tailored resume without commentary or internal analysis beyond required fields."""


#: The sections whose entry COUNT a candidate can cap, with the label the
#: prompt uses. These are the same keys the settings page serves.
ENTRY_CAP_KEYS: tuple[str, ...] = ("experience", "projects", "skills")

_ENTRY_CAP_LABELS: dict[str, tuple[str, str]] = {
    "experience": ("work experience role", "work experience roles"),
    "projects": ("project entry", "project entries"),
    "skills": ("skills group", "skills groups"),
}


def _shape_entry_cap(shape: dict | None, key: str) -> int | None:
    """The candidate's explicit entry ceiling for one section, or None.

    THE SERVICE IS AUTHORITATIVE, INCLUDING WHEN IT ANSWERS `None`. Auto mode
    promises the writer no quotas, and `resume_shape.max_entries` returns None
    there *by design*; a raw-section fallback behind that answer would honour a
    cap the user saved under custom in the one mode that promises none. So when
    the reader exists its answer is final and there is no fallback. The raw scan
    is only for a module without `max_entries`, and it is gated on custom mode
    for the same reason.
    """

    if not isinstance(shape, dict):
        return None

    from app.services.resumes import resume_shape as shape_module

    reader = getattr(shape_module, "max_entries", None)
    if callable(reader):
        try:
            value = reader(shape, key)
        except Exception:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return max(0, value)

    # A shape stored before the field existed, or an older service without the
    # API: the cap is still custom-only, and absent means dynamic.
    if str(shape.get("mode") or "").strip().lower() != "custom":
        return None
    for section in shape.get("sections") or []:
        if not isinstance(section, dict) or str(section.get("key") or "").lower() != key:
            continue
        value = section.get("max_entries")
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return max(0, value)
    return None


def entry_ceiling_lines(shape: dict | None, *, indent: str = "- ") -> list[str]:
    """The candidate's explicit entry ceilings, as prompt lines.

    Stated as ceilings rather than aims for the same reason the page budget is:
    a saved number is a maximum the page may print, never an amount it owes.
    A cap of zero for a section the candidate dropped is handled by the omit
    line, so only positive caps are printed here.
    """

    if not isinstance(shape, dict):
        return []
    lines: list[str] = []
    for key in ENTRY_CAP_KEYS:
        cap = _shape_entry_cap(shape, key)
        if cap is None or cap == 0:
            continue
        singular, plural = _ENTRY_CAP_LABELS[key]
        lines.append(
            f"{indent}AT MOST {cap} {singular if cap == 1 else plural} — the candidate's explicit maximum, "
            "never a target: print fewer when fewer carry distinct supported evidence, and never "
            "add, repeat, or pad an entry to reach it."
        )
    return lines


def layout_geometry_lines(shape: dict | None, *, indent: str = "- ") -> list[str]:
    """The saved typography and margins the document is measured at.

    A planner or writer cannot tell a 14pt/0.5in page from a 9.5pt/0.3in one
    from a sentence that says "the selected layout", and the difference decides
    how much evidence fits. The values come from `resume_shape.selected_layout`,
    so they are the same bounded, clamped numbers the renderer uses.

    This is NOT a capacity model. It states the settings, and explicitly
    forbids the arithmetic a model would otherwise attempt: page capacity is
    the renderer's measurement of the complete document, and per-section
    heights are not additive, so no per-section estimate is offered.
    """

    if not isinstance(shape, dict):
        return []

    from app.services.resumes import resume_shape as shape_module

    layout = shape_module.selected_layout(shape)
    return [
        f"{indent}SELECTED LAYOUT — fixed measured settings: font size {layout['font_size_pt']:g}pt; "
        f"vertical margins {layout['margin_vertical_in']:g}in; horizontal margins "
        f"{layout['margin_horizontal_in']:g}in; line spacing {layout['line_spacing']:g}×. The complete "
        "document is measured at exactly these values; do not change them. Do not estimate page "
        "capacity from them or from per-section heights — section heights are not additive, and only "
        "the renderer's measurement of the whole document decides what fits."
    ]


def exact_bullet_instructions(shape: dict | None) -> str:
    from app.services.resumes import resume_shape as shape_module

    counts = shape_module.normalize(shape).get("exact_bullets") or {}
    requirements = [f"exactly {count} bullets under every included {key} entry"
                    for key, count in counts.items() if count is not None]
    if not requirements:
        return ""
    return ("\nEXACT BULLET CONTRACT: Write " + " and ".join(requirements)
            + ". This user-selected count outranks default depth targets. Preserve one bullet per distinct supported contribution; shorten wording before removing evidence. "
            "If the source cannot honestly support this many distinct bullets, do not fabricate: return fewer and let the final report mark the contract unmet.\n")


def shape_block(shape: dict | None) -> str:

    from app.services.resumes import resume_shape as shape_module

    if not shape or shape.get("mode") != "custom":
        return exact_bullet_instructions(shape)

    raw_shape = shape
    shape = shape_module.normalize(shape)
    caps = {key: _shape_entry_cap(raw_shape, key) for key in ENTRY_CAP_KEYS}
    enabled = [s for s in shape["sections"] if s["enabled"] and caps.get(s["key"]) != 0]
    dropped = [
        s["key"] for s in shape["sections"]
        if not s["enabled"] or caps.get(s["key"]) == 0
    ]
    pages = int(shape.get("max_pages") or 1)

    lines = [
        "\nTHE CANDIDATE'S OWN STRUCTURE — preserve this explicit selection of page ceiling, section visibility/order, and per-section depth preferences. It does not require a page to be full and does not create fixed content quotas. Truth, relevance, and the final measured page thresholds remain hard requirements.",
        f"- LENGTH: at most {pages} page{'s' if pages > 1 else ''}; the complete rendered resume is measured against the selected layout after writing.",
    ]
    lines.extend(layout_geometry_lines(raw_shape))
    lines.append("- VISIBLE SECTIONS, in this order, and `section_order` must match exactly:")
    for index, section in enumerate(enabled, start=1):
        meta = next(m for m in shape_module.SECTIONS if m["key"] == section["key"])
        depth = section.get("depth") or shape_module.DEFAULT_DEPTH
        lines.append(f"  {index}. {meta['label']} — relative depth preference: {depth}. Use the preference to allocate evidence relative to other sections, not as a fixed count or a reason to omit supported facts.")
    if dropped:
        lines.append(
            f"- OMIT ENTIRELY: {', '.join(dropped)}. The candidate has chosen to leave "
            f"{'these' if len(dropped) > 1 else 'this'} out; do not reintroduce "
            f"{'them' if len(dropped) > 1 else 'it'} anywhere, including inside another section."
        )
    ceilings = entry_ceiling_lines(raw_shape)
    if ceilings:
        lines.append("- ENTRY CEILINGS the candidate selected (hard maximums, never fills):")
        lines.extend(f"  {line.lstrip('- ')}" for line in ceilings)
    return "\n".join(lines) + "\n" + exact_bullet_instructions(raw_shape)


def positioning_space_block(shape: dict | None) -> str:
    """The fixed geometry and entry ceilings the positioning plan allocates within.

    The planner decides which roles and projects earn depth, and it cannot do
    that honestly without knowing the space those decisions must fit. This
    block states the selected page ceiling, the typography and margins the
    document is measured at, the visible/absent sections, the relative depth
    preferences, and any explicit entry maximum — all as constraints, never as
    amounts to fill. AUTO MODE GETS THE SAME GEOMETRY: it has no section
    preferences, but it still has a page ceiling and a saved layout, and a plan
    made blind to a 9.5pt/0.3in page is a plan for a different document. It
    also says the one thing the planner must not forget when it starts doing
    arithmetic on sections: the renderer measures the whole document after
    writing, and per-section heights are not additive across a page break, so a
    plan may not treat the space a trimmed section appears to free as
    guaranteed capacity.
    """

    from app.services.resumes import resume_shape as shape_module

    if not isinstance(shape, dict) or not shape:
        return ""

    raw_shape = shape
    normalized = shape_module.normalize(shape)
    mode = normalized.get("mode")
    if mode not in {"auto", "custom"}:
        return ""

    pages = int(normalized.get("max_pages") or 1)
    lines = [
        "\nSELECTED PAGE GEOMETRY AND ENTRY CEILINGS — the plan is made inside this fixed space. "
        "The page ceiling and the typography and margins below are the candidate's saved choices; "
        "they are not levers, and the layout will not open up to hold a longer document.",
        f"- LENGTH: at most {pages} page{'s' if pages > 1 else ''}. The complete rendered document is "
        "measured against it after writing, and per-section heights are NOT additive across a page "
        "break — never treat the space a trimmed section seems to free as guaranteed room. Allocate "
        "by hiring relevance and evidence strength, then let the measurement decide what fits.",
    ]
    lines.extend(layout_geometry_lines(raw_shape))
    if mode == "custom":
        caps = {key: _shape_entry_cap(raw_shape, key) for key in ENTRY_CAP_KEYS}
        enabled = [s for s in normalized["sections"] if s["enabled"] and caps.get(s["key"]) != 0]
        dropped = [
            s["key"] for s in normalized["sections"]
            if not s["enabled"] or caps.get(s["key"]) == 0
        ]
        if enabled:
            lines.append(
                "- PRESENT SECTIONS, in this order: "
                + ", ".join(f"{s['key']} ({s.get('depth') or shape_module.DEFAULT_DEPTH})" for s in enabled)
                + ". The parenthesised depth is a RELATIVE preference between sections, never a count."
            )
        if dropped:
            lines.append(
                f"- ABSENT SECTIONS: {', '.join(dropped)}. Plan no content for "
                f"{'them' if len(dropped) > 1 else 'it'} and never reintroduce "
                f"{'them' if len(dropped) > 1 else 'it'} anywhere."
            )
        ceilings = entry_ceiling_lines(raw_shape)
        if ceilings:
            lines.append("- ENTRY CEILINGS the candidate selected (hard maximums, never fills):")
            lines.extend(f"  {line.lstrip('- ')}" for line in ceilings)
    else:
        lines.append(
            "- NO SECTION OR DEPTH PREFERENCES ARE SAVED (auto mode): choose the visible sections, "
            "their order, and each entry's depth from the source evidence and the fixed job intent. "
            "The page ceiling and the selected layout above still bound the result."
        )
    lines.append(
        "- These constraints bound selection only. They are not content targets: plan fewer entries "
        "when fewer carry distinct evidence, never retain, restore, or pad a weak, redundant, or "
        "unsupported entry to reach a number, and no page height is owed."
    )
    return "\n".join(lines) + "\n"


def audit_structure_block(shape: dict | None) -> str:
    """Tell the auditor what this document is allowed to contain.

    The auditor is handed a JSON page, not a layout, so a section the candidate
    switched off simply is not there. Without this block that deliberate
    omission reads as a lost identity anchor: the audit fails the page for an
    empty summary, `build_positioning_repair_prompt` then hands the repair a
    finding it is forbidden to act on (`shape_block` says a dropped section is
    never to be reintroduced), and the repair returns the same document for the
    same finding. That loop is deterministic — run b9463cd0 (2026-09-22) ended
    in a terminal "your resume cannot support this role" over it — so the
    document's structure is stated here rather than left to judgment.

    The block is deliberately narrow. A section the candidate KEPT still has to
    be present and carry content; only the absence of a dropped one is off
    limits as a reason to fail.
    """

    if not shape or shape.get("mode") != "custom":
        return ""

    caps = {key: _shape_entry_cap(shape, key) for key in ENTRY_CAP_KEYS}
    sections = [s for s in shape["sections"] if isinstance(s, dict)]
    enabled = [
        s["key"] for s in sections
        if s.get("enabled") and s.get("key") and caps.get(s["key"]) != 0
    ]
    dropped = [
        s["key"] for s in sections
        if s.get("key") and (not s.get("enabled") or caps.get(s["key"]) == 0)
    ]

    lines = [
        "\nTHE CANDIDATE'S OWN STRUCTURE. This page was written to the structure below, and the "
        "candidate chose it. Judge the document it is, not one that lost a section.",
        f"- Sections in the document, in this order: {', '.join(enabled) or 'none'}.",
    ]
    if dropped:
        lines.append(
            f"- Deliberately absent: {', '.join(dropped)}. The candidate chose to leave "
            f"{'these' if len(dropped) > 1 else 'this'} out, so the absence is NOT a "
            f"misclassification and must never be named as the reason the page fails. Judge the "
            "visible signals that remain."
        )
    lines.append(
        "- A section that IS in the document must be present and carry content. A heading with "
        "nothing under it is still a defect, and the smallest truthful repair is always allowed to "
        "use a section that exists."
    )
    return "\n".join(lines) + "\n"


def _risk_notes_block(risk_notes: str) -> str:

    if not risk_notes.strip():
        return ""
    return (
        "\nRISK NOTES — the candidate's own explanations for employment gaps or short-stint runs a recruiter "
        "would otherwise flag. Use them to frame that history honestly and briefly where it naturally fits (a "
        "short clause in the summary, or a plain one-line note beside the relevant role) so the reader isn't left "
        "guessing — never as a separate 'explanations' section, never apologetic, and NEVER beyond what the "
        "candidate actually stated (these are facts from the candidate, held to the same TRUTH rule as everything "
        f"else):\n{risk_notes.strip()}\n"
    )


#: `strict` names WHICH failure the retry is answering, because the two fill
#: rejections need opposite instructions: the density one is told to add less
#: and prove more, the overshoot one is told the page has a hard ceiling. A
#: single "try harder" block cannot say both, and the overshoot path used to
#: have no retry at all — it shipped the short draft on the first miss.
def _strict_block(strict: bool | str) -> str:

    if not strict:
        return ""
    if strict == "overshoot":
        return (
            "\nYOU OVERSHOT THE PAGE. Your previous attempt was typeset and measured, and it spilled "
            "past the one page this resume has - which is a worse document than the short draft you "
            "were given, because a second page holding a few lines is the least professional length "
            "available and nothing downstream can pull it back. The bullet count above is a HARD "
            "CEILING, not a target and not a suggestion. Add FEWER bullets than it states rather than "
            "more, keep only the strongest of the candidates you found, and if that leaves the page "
            "slightly short, that is the correct answer - RETURN THE DRAFT UNCHANGED rather than "
            "overflowing it.\n"
        )
    if strict == "unchanged":
        return (
            "\nYOUR PREVIOUS FILL RETURNED THE SAME PAGE. Recheck the measured source bullets "
            "and named Skills candidates listed above against the draft and this job. Restore "
            "distinct relevant work or concrete details that the draft generalized away. Keep "
            "Skills groups coherent and stay on one page. Return unchanged only if every listed "
            "candidate is already covered or would weaken this application.\n"
        )
    if strict == "underfilled":
        return (
            "\nYOUR PREVIOUS FILL STILL LEFT MORE THAN 3% OF THIS COMPACT PAGE EMPTY. "
            "Review the original resume's omitted projects and the source facts listed above. "
            "A second or third distinct project may add stronger proof than stretching one "
            "project's bullets. Add only what the original "
            "resume supports and what fits on one page. If none qualifies, return this draft.\n"
        )
    return (
        "\nEVIDENCE REQUIRED THIS TIME. Your previous attempt was measured and dropped because the "
        "bullets you added carried no proof — no number the original resume states, and no named "
        "system plus what changed about it — so the page got longer while its evidence density fell. "
        "Add a bullet ONLY when the original resume supplies a number for it or a named system and a "
        "change that system produced. If the original resume cannot supply enough such bullets, "
        "RETURN THE DRAFT UNCHANGED rather than padding it with duties.\n"
    )


def build_job_intent_prompt(
    job_description: str,
    company: str = "",
    role_title: str = "",
) -> tuple[str, str]:

    stable_prefix = f"""You are the job-intent analyst in a resume tailoring system. Reduce one job posting to the work the employer is actually hiring, before any candidate resume is seen. Return only valid JSON in the exact schema below.

INDEPENDENCE CONTRACT:
- You have no candidate information. Do not imagine a candidate, transferable skills, or a resume.
- `header_title` IS THE LINE THE FINISHED RESUME PRINTS DIRECTLY UNDER THE CANDIDATE'S NAME, on the same centred line as their email address and phone number, and it is the first thing a recruiter reads. It is the ROLE THIS POSTING IS FOR, written the way a resume states it: "Operations Analyst", "Senior Data Engineer", "Warehouse Supervisor". Give the ROLE AND NOTHING ELSE. A job board pads its own title with its own bookkeeping, and none of it belongs on the candidate's resume: the location ("(Toronto-based)", "- Toronto Based", ", ON"), the work arrangement ("- Remote", "(Hybrid)", "(On-site)"), the employer, the requisition or store number, the shift, the pay rate. Leave all of that out EVEN WHEN the `Role` line below is nothing but that padding and you have to name the role from the responsibilities instead. Use the posting's own words for the role and keep its spelling and capitalization; a hiring employer's own title beats a synonym you prefer. IDENTIFY THE OCCUPATION; DO NOT COPY THE POSTING LINE. A hiring cohort or applicant-level label describes WHO the employer is seeking, not WHAT the job is, and is not part of `header_title`: remove labels such as "New Grad", "Recent Graduate", "Entry Level", or "Early Career" wherever they appear around the role. For example, if the posting says "Software Engineer (New Grad)", output exactly "Software Engineer"; do not echo "Software Engineer (New Grad)". Remove employer-internal numeric job grades that do not name an occupation level: for example, "Data Engineer II" becomes exactly "Data Engineer". Treat suffixes such as I, II, III, IV, and "Level II" as grade labels unless the posting makes clear they are part of a distinct occupational certification or specialty. Keep genuine role names, functions and specialisms (for example, "Backend Software Engineer", "Senior Software Engineer", or "Lead Data Engineer"). MOST IMPORTANTLY, DO NOT MAKE UP A NEW TITLE: when the `Role` line already names a recognizable occupation, preserve that occupation and remove only its job-board metadata, cohort labels, and internal grade markers. Do not replace it with a title inferred from responsibilities, `role_family`, or `reader_classification`. Derive a title from the JD only if the `Role` line is absent or genuinely is not a job title. Before returning JSON, check `header_title` against the `Role` line for these exclusions. Two to six words. Never a sentence, never a list of skills or tools, never the candidate's identity, and never empty.
- Infer the role family from day-to-day responsibilities, deliverables, and decision ownership. The title is context, not proof; titles can be broad or misleading.
- `primary_workflow` is the sequence of work the hire must repeatedly perform, from trigger to finished outcome. `decision_criteria` are the 2-4 facts that would make a recruiter believe someone can own that workflow. Separate these from tools, industry nouns, and broadly useful skills.
- RELEVANCE BEFORE IMPRESSIVENESS: a quantified, technical, or unusually large secondary responsibility never becomes the primary function merely because it is easier to measure or sounds stronger. Identify what the employer is buying before considering how evidence might prove it.
- Rank 4-6 hiring themes by decision importance, not keyword frequency. Give each a short stable snake_case `id` and quote or closely paraphrase the JD evidence that establishes it.
- `reader_classification` is the specific candidate pool a recruiter should place a well-positioned applicant in after a seven-second scan, such as "call-center operations business analysis", not merely the posted title.
- `domain_context` contains only domains that materially shape the work. Company marketing and incidental nouns are not domains.
- `required_outputs` are the concrete artifacts or outcomes this person produces: dashboards, recommendations, workflow maps, tested system changes, forecasts, and similar deliverables.
- `named_tools` contains only tools or platforms the posting explicitly names. Do not infer equivalents.
- `screening_terms` are the exact surface forms an applicant-tracking keyword screen or a recruiter's search would match against this posting: named tools and platforms, certifications and licences, methodologies, NAMED PRACTICES AND DISCIPLINES the posting lists among its responsibilities, and the posting title. Copy each verbatim from the posting, in its spelling and capitalization, once; where the posting uses both an acronym and its expansion, `term` holds the form it uses first and `aliases` the other. `kind` is one of tool, certification, competency, method, title, domain, and it must be the honest one: a capability phrase the posting states as a requirement ("strong problem solving", "scalable backend services") is a competency and never a tool, however much the posting's own heading calls it a skill. `required` is true only where the posting states required, must, or a minimum. List no inferred equivalents and no generic soft skills ("communication", "team player") unless the posting states them as requirements.
  GO THROUGH THE RESPONSIBILITIES SECTION TOO, NOT JUST THE QUALIFICATIONS. A posting names real, screenable vocabulary in its duties that it never repeats in its requirements list — "participate in code reviews, testing, debugging, documentation" is four named practices, "contribute to data documentation, lineage, quality, and governance" is four more, and a posting that spells out its version-control tool, its cloud platform and its data tools in prose expects all of them to be found. Harvest those as `method` or `competency` terms with the posting's own wording.
  DO NOT THIN THE LIST TO WHAT LOOKS IMPORTANT. Order by how likely a screen is to filter on a term, and keep the 20-35 that plausibly would. A list of every noun in the posting is not a screen — but neither is a list that stopped at the tools while the posting's own named practices went unrecorded.

Output schema:
{JOB_INTENT_SCHEMA}"""
    variable_suffix = f"""

job_context:
Company: {company or "(not provided)"}
Role: {role_title or "(not provided)"}

job_description:
{job_description or "(not provided)"}"""
    return stable_prefix, variable_suffix


def build_positioning_plan_prompt(
    base_resume: str,
    job_intent: dict,
    company: str = "",
    role_title: str = "",
    custom_rules: str = "",
    risk_notes: str = "",
    page_budget: int = 1,
    shape: dict | None = None,
) -> tuple[str, str]:

    from app.services.resumes import resume_shape as shape_module

    optional_rules = (
        "\nTHE CANDIDATE'S OWN TAILORING RULEBOOK — the writer downstream executes these rules, so honour any "
        "constraint they state about what this page may say, emphasise or leave out. They do not change the "
        f"positioning contract above or the schema below:\n{custom_rules.strip()}\n"
        if custom_rules.strip() else ""
    )
    # THE SAVED SHAPE OWNS THE GEOMETRY when it is supplied. `page_budget` stays
    # for callers that have no shape yet, so a plan is always stated against the
    # ceiling the document will actually be measured at.
    if isinstance(shape, dict) and shape:
        pages = shape_module.max_pages(shape)
    else:
        pages = max(1, int(page_budget or 1))
    page_budget_note = (
        f"The selected layout has a ceiling of {pages} page(s), but it creates no content quotas. Do not change selected settings to force fit. The complete document will be measured after generation; retain supported, distinct evidence according to hiring relevance and let measured geometry—not conventional bullet counts—guide any later repair."
    )
    space_block = positioning_space_block(shape)
    stable_prefix = f"""You are the positioning strategist in a resume tailoring system. Join a FIXED job-intent contract to the evidence in one original resume, before another model writes the page. Return only valid JSON in the exact schema below.

POSITIONING CONTRACT:
- `job_intent` was derived from the JD alone. Do not redefine its role family, primary function, ranked themes, or reader classification around the candidate's historical industry.
- The original resume is the only source of candidate facts. Map exact facts to the fixed themes as direct, genuinely transferable, or unsupported. Similar words without the underlying work are unsupported.
- Assess evidence across EVERY employment role, including older roles and roles with unrelated titles. In `section_strategy`, identify which roles carry distinct hiring evidence and which can be shortened or omitted; no role is mandatory solely for recency or chronological continuity.
- `role_plan` IS THE EMPLOYMENT SELECTION, and the writer executes it rather than re-deciding it. List EVERY employment role the original resume states — one entry each, employer and title copied exactly, `source_id` set to the SAME slug the `entry_ranking` item uses — and state each role's `relevance` (primary/supporting/secondary/irrelevant) and `allocation`: `keep` (strong, distinct evidence for central responsibilities or qualifications; retain relevant depth), `trim` (supports the case but only some evidence merits space), `header` (title, employer and dates alone establish a qualification, progression or context worth a line; no bullets), or `omit` (adds no material hiring value, duplicates stronger retained evidence, or loses to more relevant evidence within the page budget). `relevance` is a pure hiring-value judgement; `allocation` is how much room the page gives it now, and an `omit` requires an `omission_reason` from the permitted set. Decide each role by what it CONVEYS, not by title or recency: the concrete capability, scope, complexity, or credential signal it contributes to the fixed primary function and decision criteria. Give a specific hiring reason that names that signal; for `trim`, `header`, and `omit`, also name what the page LOSES by the cut — the evidence that disappears — so a cut is a priced decision, never a default. "recent", "senior", "long tenure" and "fills a gap" are not reasons to keep. In a short employment history, substantive date-bearing roles ordinarily retain at least one distinct evidence bullet as a credibility anchor; if a role is header-only or omitted because a stronger project, a user cap or truly redundant evidence wins, name that exception and its evidence loss explicitly. This is a defeasible default, not a quota or an excuse to pad weak material. {page_budget_note} Roles are only omitted whole: an omitted role's dates, employer and achievements never move to another entry. Protect the strongest available evidence for a required qualification before omitting the role that carries it, and keep at least one role. When an experience entry ceiling is stated, it is a MAXIMUM and not an amount to fill: if the source has more roles than it allows, decide `omit` for the lowest-value ones instead of compressing every kept role. Give EVERY role a `priority` on the one cross-section scale stated below, the theme ids in `unique_themes` that this role alone proves, and in `loss` the evidence the page loses when the role is trimmed, reduced to a header, or omitted.
- When measured geometry shows the document exceeds its page ceiling, compare whole-role omission, shortening, and other edits by hiring relevance and evidence loss. Do not automatically drop a role or compress every section; preserve the most decision-relevant supported evidence and never rewrite dates or attribution. A later bounded repair will use actual rendering at the selected settings.
- A PROJECT YIELDS TO JD-RELEVANT SKILLS, AND SAY SO IN `section_strategy`. Projects are compressible supporting evidence; the Skills section is parsed and scanned early. Judge each project by what it CONVEYS beyond the roles and skills already on the page — the distinct capability, implementation depth, or career-transition evidence it adds — and record in `section_strategy` what the page LOSES when a project is cut, so the space trade is a priced decision rather than a default. When the original resume supports named tools or testable techniques the ACTUAL JD asks for or clearly calls for as implementations, reserve room for them before a weak project bullet. Do not trade a strong project bullet for a source-only tool from an unrelated project. Decide this before the writer allocates depth so the space trade reflects this employer's needs.
- ALLOCATE DEPTH BY DISTINCT SIGNAL, ROLE AGAINST PROJECT, BEFORE ANY SPACE IS SPENT. Compare each relevant role with the alternative evidence across the other sections, and each project with both the kept roles and the other projects, on the concrete capability, implementation depth, scope, credential, or JD/ATS/recruiter signal it uniquely adds. A project whose distinct signal is stronger than an additional weak, duplicative, or already-covered role earns its depth first: prefer fewer, stronger employment entries over more weak ones, and do not reserve depth for an entry merely because it is paid employment. Spend the space where the evidence is strongest, not evenly, and not role-first. State that comparison as the single `priority` number shared by `role_plan` and `project_plan`, so the fitter can rank a role against a project without re-reading the prose: a higher-ranked project is never the one sacrificed to keep a lower-ranked role.
- `project_plan` IS THE PROJECT SELECTION when the projects section is present. List every source project the original resume states, one entry each with its name copied exactly and `source_id` set to the SAME slug the `entry_ranking` item uses, and state each project's `relevance` and `allocation`: `keep` (retains its distinct supported depth), `trim` (only its strongest evidence earns space), or `omit` (adds nothing beyond the kept roles, skills and other projects, or loses to stronger evidence within the page budget). An `omit` requires an `omission_reason` from the permitted set. Give a hiring reason that names the distinct signal, and for `trim`/`omit` name the evidence the page loses. When the projects section is absent, hidden, or capped to zero entries, return an empty `project_plan` and plan no project content. Give EVERY project a `priority` on the SAME cross-section scale as the roles, its `unique_themes`, and the `loss` its cut costs, and rank it against the roles rather than within the projects section alone. The writer executes these decisions rather than re-deciding them.
{ENTRY_SELECTION_CONTRACT}
{SELECTION_PRIORITY_CONTRACT}
- Choose the clearest truthful `functional_identity` that positions the candidate for this employer: ONE noun phrase of at most six words naming what the candidate is ("Junior software developer", "Operations and reporting coordinator"), never a capability list. Evaluate demonstrated work across the source rather than anchoring automatically on the most recent title or existing summary. Reuse an existing identity when it communicates the supported fit best; synthesize a functional identity when that makes the relevant capability clearer. Do not claim the target title unless the source establishes it.
- Copy the source's most recent employment title into `literal_recent_title` and the posting title into `target_title`. Put the target title and close equivalents in `avoid` whenever the source does not establish them as the candidate's identity. `avoid` and `functional_identity` must not overlap: a term you chose as the identity is, by that choice, established, and listing it under `avoid` hands the writer two instructions that cannot both be followed.
- `desired_reader_classification` is the honest adjacent pool the visible page should signal. It must connect to the job intent while staying within the source evidence.
- Decide `primary_function_support` before selecting the lead story. Use `direct` only for source evidence of the fixed primary workflow itself, `transferable` for the same underlying action in another context, and `unsupported` when neither exists. Record the exact source facts in `primary_function_evidence` and state the honest connection in `primary_function_bridge`.
- RELEVANCE OUTRANKS PROOF STRENGTH. A measured result, named system, technical project, senior scope, or familiar industry is not lead evidence unless it proves the fixed primary function or one of its highest-priority decision criteria. An unquantified direct or genuinely transferable fact outranks an impressive lower-priority metric.
- When primary-function support is only transferable, lead with the shared action and preserve the source context; do not retreat to the candidate's loudest historical identity. When it is unsupported, keep the gap honest rather than manufacturing a bridge.
- `lead_story` states the one case the page will make. `evidence` names the 2-5 source facts that prove every noun in the functional identity and lead story.
- `de_emphasize` names true source themes that would pull the page toward a different candidate pool. They may remain as necessary factual context, but must not dominate the summary, skills opening, first bullets, project titles, or section order.
- `top_third_must_signal` names the supported job themes a seven-second scan must reveal. `top_third_must_not_lead_with` names source-domain signals that would misclassify the candidate.
- `term_map` IS A SOURCE-SUPPORT MAP, not a checklist of words to print. The writer uses it to avoid unsupported claims and prioritize a few concrete skills, never to force every supported JD phrase onto the page. For EVERY entry in `fixed_job_intent.screening_terms`, one entry with `term` copied exactly: find what the ORIGINAL RESUME states for it. `direct` when the original names the same tool, credential, method, or activity under any spelling, abbreviation, or product edition; `transferable` when the original states the same underlying work in other words, at a scope the posting's term honestly describes; `unsupported` when nothing in the original does. Quote the original in `source_evidence`.
  ADJACENT SOURCE EVIDENCE IS `transferable`, NEVER `unsupported`. The original does not have to state the posting's exact activity to be evidence for it: evaluating, comparing, prototyping, or building an abstraction over the thing the posting asks for is real, honest work toward that requirement, even when the original never claims day-to-day production use of it. A posting asking for "agent orchestration framework" experience against an original stating "evaluated agent frameworks including LangChain and LangGraph against a purpose-built tool registry, and documented the trade-offs" is `transferable` with `print_as` naming exactly what was done ("evaluated LangChain and LangGraph"), never `unsupported` — the candidate did real, JD-relevant work and a `term_map` that calls it unsupported erases evidence the original resume actually states. The same holds for a posting term like "LLM inference/serving frameworks" against an original stating "a provider abstraction that allows self-hosted models": that abstraction IS transferable evidence for serving/inference infrastructure, not a gap. `unsupported` is reserved for a term the original resume says nothing related to at all — never used merely because the original's wording falls short of the posting's day-to-day framing.
  ONE ENTRY PER SCREENING TERM, INCLUDING THE ONES THE CANDIDATE LACKS. The map is the writer's only inventory of what this posting asks for, so it is never thinned to the supported half: an `unsupported` entry is not noise, it is the gap made explicit, and the writer needs it to avoid claiming the term and to know what the page cannot say. Marking a term `unsupported` is what keeps it off the page — the entry's presence does not put it there.
  `print_as` IS A SUGGESTED NAME FOR A SELECTED, SOURCE-BACKED TERM, NOT A REQUIREMENT TO PRINT IT: the posting's own surface form for a direct match (the original's "Excel" prints as the posting's "Microsoft Excel"; the original's "Postgres" prints as "SQL (PostgreSQL)" when the posting screens for SQL), the original's own product plus the shared capability when the products differ (the original's "HubSpot" against a posting's "Salesforce" prints as "HubSpot CRM", never "Salesforce"), and empty for unsupported. `placement` says where the page proves it: `skills`, `bullet`, or `both`; `omit` for unsupported. `skills` IS FOR NAMED THINGS ONLY — a tool, product, platform, certification or established named technique STATED IN THE ORIGINAL'S OWN WORDING, which is what a keyword parser reads reliably in that list and a recruiter can ask about in an interview. A term that is a capability, competency or domain phrase gets `bullet` however it is worded, because that is the only place it can arrive with proof, and a phrase lifted from the posting's prose sitting in the skills list is the stuffing a reader recognizes immediately. Do not round a capability term up to a tool so it can take a skills slot: a real run against an "AI Engineer (Agentic Workflows)" posting shipped `print_as` values "Prompts", "Test Suites", "Observability Tooling", "Evaluation Harnesses" and "RAG Architecture" at `placement: skills` — every one is the posting's OWN capability phrase copied as if it were a product name, and none is a thing an interviewer can ask "tell me how you used that" about. THE TEST IS NOT WHETHER THE PHRASE SOUNDS LIKE A TOOL, IT IS WHETHER THE ORIGINAL NAMES ONE: the original resume's own wording is what decides `print_as`, never the posting's noun-phrase framing of a duty or a discipline. Similar words in the original without the underlying work are unsupported. An unsupported term is a gap: list it in `gaps` when the posting requires it, and it appears on the page in no form, no "familiar with", no "exposure to", no group title.
- Unsupported JD themes go in `gaps` and are omitted from the resume. Never solve a gap with adjacent terminology.
- Employment titles, employers, dates, tools, numbers, education, and certifications are immutable facts.
{space_block}
{EVIDENCE_INTERPRETATION_RULES}
{optional_rules}{_risk_notes_block(risk_notes)}
Output schema:
{POSITIONING_PLAN_SCHEMA}

original_resume:
{base_resume or "(not provided)"}"""
    variable_suffix = f"""

job_context:
Company: {company or "(not provided)"}
Role: {role_title or "(not provided)"}

fixed_job_intent:
{compact_json(job_intent)}"""
    return stable_prefix, variable_suffix


def build_exact_fit_prompt(base_resume: str, draft: dict, counts: dict[str, int | None]) -> tuple[str, str]:
    prefix = f"""You are a resume line editor. Return the COMPLETE resume JSON in the exact schema below. This is a wording-only attempt to reduce page height under an exact bullet-count contract.
{FINAL_RESUME_SCHEMA}

- Keep the SAME entries, section order, role/project names, titles, dates and EXACTLY THE SAME NUMBER of bullets under each entry. Do not add, remove, combine, split or reorder bullet slots.
- Shorten long sentences by cutting filler and redundant wording while preserving every distinct action, tool, scope, result, number, unit, qualifier and employer/project attribution.
- Do not change an invented project into a verified job. Do not add new facts, estimated metrics, technologies or JD phrases. Do not replace specifics with vague slogans.
- If a sentence cannot be shortened without losing evidence, leave it unchanged. A page limit is not permission to break the contract.

original_resume:
{base_resume or '(not provided)'}"""
    return prefix, f"\nexact_bullet_counts:\n{compact_json(counts)}\n\nvisible_resume:\n{compact_json(draft)}"


def build_positioning_audit_prompt(
    visible_resume: dict,
    job_intent: dict,
    positioning_plan: dict,
    shape: dict | None = None,
) -> tuple[str, str]:

    stable_prefix = f"""You are the independent role-perception gate for a tailored resume. Judge the visible page as a skeptical recruiter would; do not rewrite it. Return only valid JSON in the exact schema below.

AUDIT CONTRACT:
- Read only what is visibly printed: the summary, skills group titles and first items, first two bullets of the leading relevant section, project names, and section order first; then use the rest of the page only to confirm or contradict that scan.
- Ignore any hidden positioning declaration. A page cannot pass by saying what it intended to communicate.
- State the candidate pool the page ACTUALLY signals in `perceived_reader_classification`.
- `pass` is true only when that perceived pool matches the positioning plan's honest `desired_reader_classification` and visibly connects to the fixed job intent's primary function.
- Set `primary_function_visible` true only when the top third shows direct evidence of the primary workflow or explicitly legible transferable evidence for the same underlying actions. Shared tools, industry vocabulary, generic competencies, and adjacent outputs are not enough.
- Set `dominant_signal_matches_primary_function` false when a lower-priority metric, technical project, historical domain, or secondary capability is more memorable than the primary-function bridge. A page fails in that state even when every statement is true and several JD keywords appear.
- Fail a page when an unrelated historical domain or project cluster dominates the top third, even if two or three generic words overlap the JD.
- Do not fail merely because an unsupported requirement is absent. Honest gaps are preferable to fabricated fit.
- Each finding must identify the visible signal causing the misclassification and the smallest truthful repair: reframe, reorder, demote, or cut. Never ask for invented experience, tools, metrics, or titles.
{audit_structure_block(shape)}
Output schema:
{POSITIONING_AUDIT_SCHEMA}"""
    variable_suffix = f"""

fixed_job_intent:
{compact_json(job_intent)}

fixed_positioning_plan:
{compact_json(positioning_plan)}

visible_resume:
{compact_json(visible_resume)}"""
    return stable_prefix, variable_suffix


def _retry_block(retry: bool) -> str:
    """What the repair is told when its own last output failed the same gate.

    Two things depend on this note existing. It is the only thing that tells the
    second pass it is looking at its own failed work rather than a fresh page,
    and it is what makes the second pass happen at all: `run_checkpoint.step_key`
    hashes the prompt, so without a changed prompt the retry would be served the
    failed repair straight out of the checkpoint and the gate would learn
    nothing from it.
    """

    if not retry:
        return ""
    return (
        "\nA PREVIOUS REPAIR ALREADY RAN AND DID NOT MOVE THE PAGE. The page below is your own last "
        "output and the audit below is the verdict on it: the page still failed even if some wording "
        "changed, so repeating the same emphasis produces the same verdict. Take the FIRST finding "
        "below and resolve it directly and visibly. If it names the summary, or says the page's "
        "identity cannot be read from the top third, that edit is what this page is missing.\n"
    )


def build_positioning_repair_prompt(
    base_resume: str,
    job_description: str,
    draft_resume: dict,
    job_intent: dict,
    positioning_plan: dict,
    positioning_audit: dict,
    risk_notes: str = "",
    shape: dict | None = None,
    retry: bool = False,
) -> tuple[str, str]:

    stable_prefix = f"""You are the positioning repair editor. The final visible resume failed an independent recruiter-style role-perception gate. Make the smallest truthful changes that make the page signal the FIXED positioning plan, then return the complete resume as valid JSON. Do not explain your work.
{_retry_block(retry)}
REPAIR CONTRACT:
- The job intent and positioning plan are fixed. Do not replace them with a story that is easier to write from the candidate's historical domain.
- Resolve every audit finding through selection, framing, ordering, and emphasis: summary first, then skills opening, first bullets, project selection/order, and section order.
- Employment roles ship in reverse chronological order based on their original dates. Do not put an older role above a newer one to satisfy a finding: that order will be restored before audit and completion. Keep each achievement under its true employer; when the strongest transferable evidence belongs to an older role, surface the supported bridge in the summary and lead that older role's own bullets with it. In the recent role, lead with its own closest supported workflow or integration evidence ahead of secondary metrics, if the source provides any. Do not move an older role's bullets into another employer's role.
- A FINDING OUTRANKS THE OPTIONAL-SUMMARY GUIDANCE. The rulebook below allows the page to omit the summary when it adds nothing, and that remains true of a page no gate has failed. It does not survive a finding that names the summary: when the audit says the page's identity is unreadable or that the summary is empty, the identity is stated there. Write it from source evidence and keep it short.
- Restore the fixed primary-function bridge before optimizing metrics, technical depth, breadth, or page fill. The most impressive source fact is supporting evidence unless it proves what the employer is chiefly hiring the person to do.
- A mismatched historical domain may remain where a fact needs context, but may not be the page's identity or center of gravity.
- Do not claim the target title unless the original resume establishes it. Do not add a JD tool, duty, metric, domain, or keyword the original resume does not independently support.
- Preserve employment titles, employers, dates, locations, education, certifications, tools, numbers, ownership, and causality exactly. A project heading may be shortened or functionally framed only when it still names the same artifact without broadening its claim.
- Copy the fixed plan's `literal_recent_title`, `target_title`, `functional_identity`, `identity_type`, `evidence`, and `avoid` into the output `positioning` object.
- Preserve strong unaffected material. This is a positioning repair, not a wholesale rewrite.

Rules that still govern the page:
{CORE_TAILORING_RULES}
{today_date_rule()}
{_risk_notes_block(risk_notes)}{shape_block(shape)}
Output schema:
{FINAL_RESUME_SCHEMA}

original_resume:
{base_resume or "(not provided)"}"""
    variable_suffix = f"""

job_description:
{job_description or "(not provided)"}

fixed_job_intent:
{compact_json(job_intent)}

fixed_positioning_plan:
{compact_json(positioning_plan)}

failed_positioning_audit:
{compact_json(positioning_audit)}

resume_to_repair:
{compact_json(draft_resume)}"""
    return stable_prefix, variable_suffix


def build_single_stage_tailoring_prompt(
    base_resume: str,
    job_description: str,
    company: str = "",
    role_title: str = "",
    custom_rules: str = "",
    risk_notes: str = "",
    shape: dict | None = None,
    job_intent: dict | None = None,
    positioning_plan: dict | None = None,
    execution_manifest: dict | None = None,
    skeleton: dict | None = None,
    agentic: bool = False,
) -> tuple[str, str]:

    agentic_floor = agentic_writer_floor_block(base_resume, positioning_plan, shape) if agentic else ""
    stable_prefix = f"""You are an expert tailored-resume writer. Improve the candidate's positioning and supported ATS alignment for this job. Use the supplied job analysis and positioning plan as constraints, and exercise editorial judgment to turn the source evidence into the strongest clear, credible application. Follow the hard requirements and use the editorial guidance to make decisions suited to this candidate and posting.
Return only the complete resume as valid JSON in the exact schema below. Do not explain your work.

FIXED-POSITIONING CONTRACT:
- Do not re-plan the job around the candidate's loudest historical domain. `fixed_job_intent` defines what the employer hires; `fixed_positioning_plan` defines the honest bridge this page must signal.
- The visible top third — summary, skills opening, first bullets, project names, and section order — must produce `desired_reader_classification`, not merely contain a few shared JD keywords.
- True material named in `de_emphasize` may remain as necessary context, but it must not become the page's identity or center of gravity.
- Relevance outranks proof strength: a quantified result or sophisticated project cannot lead merely because it is the strongest-looking fact. The summary and first evidence must prove `primary_function_bridge`; lower-priority evidence supports that case or moves down the page.
- Copy the fixed plan's `literal_recent_title`, `target_title`, `functional_identity`, `identity_type`, `evidence`, and `avoid` into the output `positioning` object. Do not substitute a positioning decision of your own.
- `role_plan` in the fixed plan is the employment selection. A role decided `omit` does not appear on the page at all, header included; `header` appears as title, employer and dates with no bullets; `trim` carries fewer bullets than `keep`, in proportion to how much this posting needs that role; `keep` carries its full supported depth. The depth preference you were handed states the aim; the page's measured capacity, not a bullet count, is the ceiling. Do not restore an omitted role for chronology or for space, and do not omit a kept one — the plan weighed each role against the page budget before you were handed it.
- `project_plan` in the fixed plan, when present, is the project selection in the same way. A project decided `omit` does not appear at all; `trim` carries only its strongest evidence; `keep` retains its distinct supported depth. When the projects section is absent, hidden, or capped to zero entries, print no project content. Never restore a project the plan omitted to balance sections, use space, or fill a page.
- ENTRY CEILINGS ARE HARD MAXIMUMS. Where the structure block states a maximum number of experience roles, projects, or skills groups, print at most that many and print fewer whenever fewer carry distinct supported evidence. A ceiling is never a target, never a reason to retain a weak or duplicate entry, and never a reason to pad a group to reach it.
- SPEND DEPTH BY DISTINCT SIGNAL, NOT BY SECTION. Where the plan or evidence gives a project a stronger unique JD/ATS/recruiter signal than an additional role, the project keeps its depth and the weaker role does not gain bullets or return to the page. Do not distribute depth evenly across sections, and do not treat employment status alone as a reason to prefer a role.
{SELECTION_PRIORITY_ENFORCEMENT}

Rules:
{custom_prompt.writer_rules_block(custom_rules)}
{today_date_rule()}
{_risk_notes_block(risk_notes)}{shape_block(shape)}
{custom_prompt.JSON_OUTPUT_CONTRACT}

{execution_manifest_block(execution_manifest, skeleton)}

Output schema:
{FINAL_RESUME_SCHEMA}

original_resume:
{base_resume or "(not provided)"}"""
    variable_suffix = f"""

job_context:
Company: {company or "(not provided)"}
Role: {role_title or "(not provided)"}

job_description:
{job_description or "(not provided)"}

fixed_job_intent:
{compact_json(job_intent)}

fixed_positioning_plan:
{compact_json(positioning_plan)}

FINAL LENGTH CHECK BEFORE RETURNING:
{first_draft_length_contract(shape)}{agentic_floor}"""
    return stable_prefix, variable_suffix


def execution_manifest_block(manifest: dict | None, skeleton: dict | None) -> str:
    """The writer's final entry-execution contract, rendered for the prompt.

    Sits immediately before the output instruction so it is the last thing the
    writer reads before generating. It states WHICH entries are required (and at
    what depth), which are forbidden, and — when a skeleton is supplied — the
    exact slots to populate. Empty when the plan carries no comparable ranking.
    """

    manifest = manifest or {}
    if not manifest.get("ranked"):
        return ""
    required = manifest.get("required_entries") or []
    forbidden = manifest.get("forbidden_entries") or []
    substantive = [e for e in required if e.get("allocation") in {"keep", "trim"}]
    header_only = [e for e in required if e.get("allocation") == "header"]

    lines = [
        "FINAL ENTRY EXECUTION CONTRACT",
        "You are NOT deciding which employment roles or projects belong in this resume. That decision has already been made.",
    ]
    if substantive:
        lines.append("Required substantive entries (must appear WITH their supported evidence):")
        for e in substantive:
            lines.append(f"- {e['source_type']}: {e['source_id']} (priority {e['priority']}, {e['allocation']})")
    if header_only:
        lines.append("Required header-only entries (identity line must appear; bullets optional):")
        for e in header_only:
            lines.append(f"- {e['source_type']}: {e['source_id']} (priority {e['priority']}, header)")
    if forbidden:
        lines.append("Forbidden entries (must NOT appear in any form):")
        for e in forbidden:
            lines.append(f"- {e['source_type']}: {e['key']}")
    lines += [
        "Every required entry must appear in its corresponding output section.",
        "A project has exactly the same inclusion authority as an employment role. Do not omit a required project in order to preserve a lower-priority employment role.",
    ]
    if skeleton:
        lines.append(
            "POPULATE THIS SKELETON. The source_id and names below are already decided — keep them exactly "
            "and write the bullets (or the header identity for a header slot):"
        )
        lines.append(json.dumps(skeleton, ensure_ascii=False))
    return "\n".join(lines)


def build_selection_repair_prompt(
    base_resume: str,
    draft_resume: dict,
    missing: list[dict],
    lower_printed: list[dict],
    source_evidence: dict,
) -> tuple[str, str]:
    """The SURGICAL repair prompt: restore only the missing required entries.

    Narrow by design — the model is handed the existing draft, the exact missing
    entries, the lower-priority entries it may reduce only if necessary, and the
    source evidence for the missing entries. It is NOT asked to re-plan or
    re-write anything else.
    """

    evidence_lines = []
    for entry in missing:
        key = entry.get("source_id") or entry.get("key")
        bullets = source_evidence.get(key) or []
        evidence_lines.append(f"{entry['source_type']}: {key} (priority {entry['priority']})")
        if bullets:
            for bullet in bullets:
                evidence_lines.append(f"  - {bullet}")
        else:
            evidence_lines.append("  - (no source bullets recovered — reconstruct from the original resume below)")

    stable_prefix = f"""You are repairing a tailored resume that is missing required entries. The positioning plan already decided which entries belong; restore ONLY the missing ones. Return the complete resume as valid JSON in the same schema. Do not explain your work.

EXISTING DRAFT (preserve exactly, except where a required entry must be restored or a lower-priority entry reduced to make room):
{compact_json(draft_resume)}

MISSING REQUIRED ENTRIES:
{compact_json(missing)}

LOWER-PRIORITY ENTRIES CURRENTLY PRINTED — reduce these ONLY if necessary to accommodate a required entry, and never remove a required one:
{compact_json(lower_printed)}

SOURCE EVIDENCE FOR THE MISSING ENTRIES:
{chr(10).join(evidence_lines)}

RULES:
- Restore every missing required entry using ONLY its supplied source evidence or the original resume.
- Preserve all existing entries and facts exactly.
- A keep/trim entry must appear with substantive bullets; a header entry needs its identity line with no bullets.
- Do not remove or introduce any entry other than restoring a missing required one or reducing a lower-priority one to make room.
- Do not invent facts, numbers, tools, or roles the source does not state."""
    variable_suffix = f"""

ORIGINAL RESUME:
{base_resume or "(not provided)"}"""
    return stable_prefix, variable_suffix
#: the title sits before a `|` delimiter and carries no comma itself, while
#: everything after the `|` is the comma-separated technology list. Real
#: production resumes write both a STANDALONE technology row on its own line
#: ("Alpha Pipeline\nPython, SQL, AWS\n- ...", the case the codebase already
#: handled) and this SAME-LINE form ("Job Search Platform | Python, FastAPI,
#: PostgreSQL, React, TypeScript, Docker" — reproduced verbatim in
#: `audit/synthetic-tailoring-profile.txt`). Before this fix every reader here
#: treated ANY comma on the line as proof of a pure technology row and
#: skipped it outright, so a title camouflaged by its own same-line tech list
#: vanished along with the tech list it was attached to: `_source_projects`
#: returned `[]` and `_source_project_count` fell back to its one-entry floor
#: for a source that actually named three distinct projects.
#:
#: The delimiter is deliberately just `|` (not `:` or `-`) so an ordinary
#: title that happens to use a colon or dash is not reinterpreted, and the
#: title side is required to be COMMA-FREE so a line like
#: "Backend, Data, and Platform Engineering | Python, SQL" (a title that
#: itself lists domains) is left to the existing, more conservative
#: "any comma is a tech row" rule rather than risk cutting a real title at
#: the wrong comma.
_INLINE_PROJECT_TITLE_RE = re.compile(r"^([^,|]+?)\s*\|\s*(.+)$")


def _inline_project_title(line: str) -> str | None:
    """The title portion of a same-line `Title | tech, list` heading, or None.

    Returns None for anything that is not this exact shape: no `|`, a comma
    before the `|` (the title side must be a clean name, not itself a
    tool/domain list), or an empty title after trimming. Callers still decide
    what a bare comma-only line (no `|` at all) means; this only recognises
    the specific delimiter pattern the reported profiles use.
    """

    match = _INLINE_PROJECT_TITLE_RE.match(line.strip())
    if not match:
        return None
    title = match.group(1).strip()
    return title or None


def _source_project_count(base_resume: str) -> int:
    """Count source project entries without treating a technology row as a title."""

    lines = (base_resume or "").splitlines()
    header = next((index for index, line in enumerate(lines) if re.fullmatch(
        r"\s*(?:#{1,3}\s*)?(?:(?:selected|technical|personal|academic)\s+)?projects\s*:?\s*",
        line, re.I,
    )), None)
    if header is None:
        return 0
    count = 0
    has_entry = False
    for index in range(header + 1, len(lines)):
        line = lines[index].strip()
        if re.fullmatch(r"(?:education|certifications?|skills|experience|awards|publications)\s*:?\s*", line, re.I):
            break
        if line and not _SOURCE_BULLET_RE.match(line):
            has_entry = True
        if not line or _SOURCE_BULLET_RE.match(line):
            continue
        # A same-line heading ("Title | Python, FastAPI, ...") carries many
        # commas after the delimiter but is still a title line, not a pure
        # technology row: recognise it before the comma-count skip below
        # would otherwise discard it (see `_inline_project_title`).
        if _inline_project_title(line) is None and line.count(",") > 1:
            continue
        following = [candidate.strip() for candidate in lines[index + 1:index + 3]]
        if any(_SOURCE_BULLET_RE.match(candidate) for candidate in following):
            count += 1
    return max(1, count) if has_entry else 0


def _normalized_entry_name(value: object) -> str:
    """A project name reduced to the words a match can be decided on."""

    return " ".join(re.findall(r"[a-z0-9]+", str(value or "").lower()))


def _source_projects(base_resume: str) -> list[tuple[str, int]]:
    """Source project entries as (name, source bullet count), best effort.

    The count is the evidence the source actually carries for the entry, not a
    quota: `fill_headroom` uses it to size the room a restored project could
    honestly fill, so a project the source supports richly is not held to the
    same two-bullet placeholder as one the source states in a single line.
    """

    lines = (base_resume or "").splitlines()
    header = next((index for index, line in enumerate(lines) if re.fullmatch(
        r"\s*(?:#{1,3}\s*)?(?:(?:selected|technical|personal|academic)\s+)?projects\s*:?\s*",
        line, re.I,
    )), None)
    if header is None:
        return []
    stop = re.compile(r"(?:education|certifications?|skills|experience|awards|publications)\s*:?\s*", re.I)
    entries: list[tuple[str, int]] = []
    name: str | None = None
    bullets = 0
    for index in range(header + 1, len(lines)):
        line = lines[index].strip()
        if re.fullmatch(stop, line):
            break
        if not line:
            continue
        if _SOURCE_BULLET_RE.match(line):
            if name is not None:
                bullets += 1
            continue
        inline_title = _inline_project_title(line)
        if inline_title is None and "," in line:
            # A technology row inside an entry, not a new project title. A
            # project name with a comma is rarer than a tool list, and missing
            # one undercounts the opportunity rather than inventing slots.
            continue
        if name is not None:
            entries.append((name, bullets))
        name = inline_title if inline_title is not None else line
        bullets = 0
    if name is not None:
        entries.append((name, bullets))
    return entries


def _project_source_entries(base_resume: str) -> list[tuple[str, int]]:
    """`_source_projects`, with the legacy header-only case preserved.

    A stored resume can list a Projects heading whose entries the title parser
    does not recognise. `_source_project_count` still reports at least one
    entry there, so a slot is not lost merely because the parser could not name
    it; the unnamed entry carries no evidence count, which the opportunity
    estimate treats as the two-bullet floor.
    """

    entries = _source_projects(base_resume)
    if entries:
        return entries
    legacy = _source_project_count(base_resume)
    return [("", 0)] * legacy


def _project_entry_slots(
    shape: dict, base_resume: str, draft_names: list[str]
) -> int:
    """How many project entries the selected shape may print.

    THE COMPACT-ONE-PAGE CASE WAS NEVER SPECIAL. The old count allowed at most
    three projects only when the page was one page with the summary hidden,
    which made a two-page or auto-mode document unable to restore a distinct
    source project the draft had dropped. Visibility and the candidate's
    explicit entry ceiling are the real constraints, and with no explicit cap
    the source's own project count is the only bound.
    """

    from app.services.resumes import resume_shape

    entries = _project_source_entries(base_resume)
    if not entries:
        return 0
    if "projects" in resume_shape.hidden_section_keys(shape):
        return 0
    selected = _shape_entry_cap(shape, "projects")
    if selected == 0:
        return 0
    if selected is None:
        return len(entries)
    return max(0, min(selected, len(entries)))


def _project_opportunity(
    shape: dict, base_resume: str, draft_names: list[str], slots: int, project_cap: int
) -> int:
    """The bullet room the omitted source projects can honestly fill.

    Sized from the source's own bullet counts rather than a fixed per-project
    quota: a restored project is worth at least two bullets when the source
    supports that much, and more when it supports more, never beyond the
    project aim. It is an estimate of available evidence, not a promise of
    capacity — the renderer measures the document afterwards.
    """

    remaining = max(0, slots - len(draft_names))
    if remaining <= 0:
        return 0
    entries = _project_source_entries(base_resume)
    known = {_normalized_entry_name(name) for name in draft_names if _normalized_entry_name(name)}
    available = [count for name, count in entries if _normalized_entry_name(name) not in known]
    if not available:
        available = [count for _name, count in entries]
    available.sort(reverse=True)
    total = 0
    for index in range(remaining):
        source_bullets = available[index] if index < len(available) else 0
        total += max(2, min(project_cap, source_bullets))
    return total


def fill_headroom(
    draft_resume: dict, shape: dict | None, base_resume: str = "",
    positioning_plan: dict | None = None,
) -> dict:
    """How many new bullets the role and project aims leave room for.

    THE ASK AND THE CEILING WERE STATED AS TWO UNRELATED NUMBERS. The
    measurement block said "about 11 more bullets" and the rules below it said
    a role stops at six - and on a three-role page already at 6/5/5 those two
    sentences leave room for two. A real run was handed exactly that
    contradiction and returned the draft unchanged, which the prompt names as
    a correct answer; the page shipped at 76%. The model was never told that
    most of its gap could not be bullets at all, so it never got to the lever
    that could close it: specifics restored to the lines already on the page,
    which lengthen a role without adding to it.

    Uses the same aims the linter enforces, plus the source-backed project
    slots the selected shape allows, so the prompt and acceptance gate agree.

    SECTION-BUDGET AWARE (task-4, USER DECISION 2026-09-25). `cap`/`counts`/
    `headroom` are UNCHANGED for backward compatibility — every caller reading
    only those keys, and every draft with no usable plan priority, sees the
    exact numbers this function has always returned. `positioning_plan` is new
    and additive: when supplied and the experience or projects section has a
    usable ranking (`depth_allocation.allocate_section`'s own fallback rule —
    at least two ranked entries in the section), `role_allowances`/
    `project_allowances` report each entry's PLAN-AWARE room instead of the
    flat aim alone — a priority-1 role already at its own aim can still have
    room funded by a lower-priority sibling's slack, which the flat `cap`
    comparison could never see. `role_allocation`/`project_allocation` (the
    full `depth_allocation.SectionAllocation`) are exposed too, for a caller
    that wants the `funded_by_slack` breakdown `build_fill_prompt` uses to
    name where a role's extra room came from.
    """

    from app.services.resumes import resume_shape
    from app.services.resumes.tailoring import depth_allocation

    # THE TARGET, NOT THE CEILING. The fill pass restores evidence to a role
    # up to the number the page aims at (five); the sixth and seventh bullets
    # a role may carry are for a writer with proof for every line, never for
    # a pass whose brief is height.
    shape = shape or resume_shape.default_shape()
    cap = resume_shape.target(shape, "experience", "role_bullets")
    project_cap = resume_shape.target(shape, "projects", "project_bullets")
    resume = (draft_resume or {}).get("resume") or draft_resume or {}
    roles = [role for role in (resume.get("experience") or []) if isinstance(role, dict)]
    counts = [len(role.get("bullets") or []) for role in roles]
    role_plan_entries = (
        (positioning_plan or {}).get("role_plan")
        if isinstance((positioning_plan or {}).get("role_plan"), list) else []
    )
    role_priorities = [
        depth_allocation.match_priority_by_name(
            str(role.get("company") or ""), str(role.get("title") or ""), role_plan_entries,
        )
        for role in roles
    ]
    role_allocation = depth_allocation.allocate_section(
        [
            depth_allocation.Entry(key=index, count=count, priority=priority)
            for index, (count, priority) in enumerate(zip(counts, role_priorities))
        ],
        cap,
    )
    role_allowances = [role_allocation.allowance(index) for index in range(len(counts))]
    # PROJECTS COUNT TOO, AND LEAVING THEM OUT BECAME A HOLE IN THE PAGE.
    # "Roles only" was a fair simplification while every page carried three
    # roles: roles at their aim meant a full page. It stopped being one the
    # day the planner was told to drop a role rather than compress every
    # section (owner's rule, 2026-09-22). Measured on the first run under
    # that rule: two roles at 5/5 bullets, headroom 0, the fill pass skipped
    # — and the page shipped at 88.3% with both projects stripped to ONE
    # bullet each and the project carrying 25.6%/23.4%/38% dropped entirely.
    # The router asked "is a role short?", the answer was no, and nothing
    # looked at the twelve percent of blank page underneath it.
    projects = (resume.get("projects") or {})
    items = projects.get("items") if isinstance(projects, dict) else projects
    if not items:
        project_section = next(
            (section for section in ((resume.get("additional_sections") or []) + (resume.get("extra_sections") or []))
             if isinstance(section, dict) and str(section.get("heading") or "").lower() == "projects"),
            {},
        )
        items = project_section.get("items") or []
    project_names: list[str] = []
    project_counts: list[int] = []
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("title") or "").strip()
        if not name:
            continue
        project_names.append(name)
        project_counts.append(len(item.get("bullets") or []))
    # THE SELECTED SHAPE DECIDES HOW MANY PROJECTS THE PAGE MAY CARRY, and the
    # source decides how much evidence each can fill. The candidate's explicit
    # ceiling and the section's visibility are hard; with no explicit ceiling
    # the source's own project count is the only bound — in EVERY mode and at
    # EVERY page count, because a distinct source project can be the strongest
    # evidence a short page has left to restore. Nothing here is a quota: the
    # estimate is sized from the source's own bullets, never from a fixed
    # per-project allowance or a page-height target.
    project_slots = _project_entry_slots(shape, base_resume, project_names)
    project_opportunity = _project_opportunity(
        shape, base_resume, project_names, project_slots, project_cap
    )
    project_plan_entries = (
        (positioning_plan or {}).get("project_plan")
        if isinstance((positioning_plan or {}).get("project_plan"), list) else []
    )
    project_priorities = [
        depth_allocation.match_priority_by_name(name, "", project_plan_entries)
        for name in project_names
    ]
    project_allocation = depth_allocation.allocate_section(
        [
            depth_allocation.Entry(key=index, count=count, priority=priority)
            for index, (count, priority) in enumerate(zip(project_counts, project_priorities))
        ],
        project_cap,
    )
    project_allowances = [project_allocation.allowance(index) for index in range(len(project_counts))]
    return {
        "cap": cap,
        "counts": counts,
        "project_cap": project_cap,
        "project_counts": project_counts,
        "project_slots": project_slots,
        "project_remaining": max(0, project_slots - len(project_names)),
        "project_opportunity": project_opportunity,
        "headroom": (
            sum(max(0, allowance - count) for allowance, count in zip(role_allowances, counts))
            + sum(max(0, allowance - count) for allowance, count in zip(project_allowances, project_counts))
            + project_opportunity
        ),
        # NEW, ADDITIVE (task-4): plan-aware per-entry room, in document order.
        # Equal to `[max(0, cap-c) for c in counts]`/`project_cap` analog when
        # the section has no usable plan ranking — see `depth_allocation`.
        "role_allowances": role_allowances,
        "project_allowances": project_allowances,
        "role_allocation": role_allocation,
        "project_allocation": project_allocation,
    }


_SOURCE_BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.+)$")
_SOURCE_NUMBER_RE = re.compile(r"(?<![A-Za-z])\d[\d,.]*(?:%|\+)?")

#: Stopwords for the relevance scorer below — common enough to appear in any
#: bullet or posting and never themselves a sign of JD relevance.
_EVIDENCE_RELEVANCE_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "at", "by", "as", "is",
    "are", "was", "were", "be", "been", "being", "this", "that", "these", "those", "it", "its",
    "from", "into", "over", "across", "per", "via", "using", "used", "use", "including", "such",
})


def _evidence_words(text: str) -> set[str]:
    return {
        word for word in re.findall(r"[a-z][a-z0-9]+", str(text or "").lower())
        if word not in _EVIDENCE_RELEVANCE_STOPWORDS
    }


def _evidence_relevance_terms(
    job_description: str, positioning_plan: dict | None, unique_themes: list[str] | None = None,
) -> tuple[set[str], set[str]]:
    """The two term pools a candidate bullet is scored against.

    Returns `(strong, weak)`: `strong` is the plan's own decided vocabulary —
    `term_map` entries marked `direct` or `transferable` (the plan already
    settled that the source supports these; a candidate naming one is
    restoring exactly what the plan wants on the page) plus this entry's own
    `unique_themes` (what ONLY it proves) — and `weak` is the posting's own
    words, for a bullet the plan never named a term for. A candidate matching
    `strong` always outranks one matching only `weak`.
    """

    strong: set[str] = set()
    for theme in unique_themes or []:
        strong |= _evidence_words(theme)
    for entry in (positioning_plan or {}).get("term_map") or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("support") or "").strip().lower() in {"direct", "transferable"}:
            strong |= _evidence_words(entry.get("term"))
            strong |= _evidence_words(entry.get("print_as"))
    weak = _evidence_words(job_description)
    return strong, weak


def _evidence_relevance_rank(
    bullet: str, strong_terms: set[str], weak_terms: set[str], novel_words: int,
) -> tuple[int, int, int]:
    """Rank key for one candidate bullet, HIGHEST wins (used with `reverse=True`).

    `(matches a strong/plan term, matches a posting word, novel words over
    what is already kept)` — relevance to the posting and the plan decides
    first, and only a genuine tie falls back to "how much of this is not
    already said", which is the whole ranking the old code used. A
    JD-relevant qualitative bullet with no number now outranks an irrelevant
    bullet that merely happens to carry one — the defect the task names.
    """

    words = _evidence_words(bullet)
    strong_hit = 1 if words & strong_terms else 0
    weak_hit = 1 if words & weak_terms else 0
    return (strong_hit, weak_hit, novel_words)


def fill_source_evidence(
    draft_resume: dict, base_resume: str, shape: dict | None = None,
    job_description: str = "", positioning_plan: dict | None = None,
) -> list[str]:
    """Surface omitted source evidence from roles and projects with remaining room.

    This is a prompt aid, not an automatic addition to the resume. The model
    still judges relevance and duplication against the posting and draft.

    SECTION-BUDGET AWARE, RELEVANCE RANKED (task-4, USER DECISION 2026-09-25).
    Two changes from the flat-aim, number-novelty version:

    - AN ENTRY IS ELIGIBLE WHEN IT HAS REMAINING ALLOWANCE, not merely when it
      sits below the flat aim. `fill_headroom`'s `role_allowances`/
      `project_allowances` (this function calls it once, with the same
      `positioning_plan`, so the two never disagree) are plan-aware: a
      priority-1 role already AT the flat aim can still be offered evidence
      when a lower-priority sibling's slack funds more room for it. Entries
      are walked HIGHEST PRIORITY FIRST (`depth_allocation.lowest_priority_first`,
      reversed), so when the section can only afford to surface evidence for
      some of its short entries, the ones the plan values most are asked
      about first.
    - CANDIDATES ARE RANKED BY RELEVANCE, NOT BY "CARRIES A NUMBER NOT
      ALREADY KEPT". A source bullet naming a planned `term_map` term (direct
      or transferable), this entry's own `unique_themes`, or a posting word
      outranks one that merely has an unseen figure — see `_evidence_relevance_rank`.
      A qualitative, JD-relevant bullet with no number can now surface ahead
      of an irrelevant numbered one, which the flat number-novelty rule could
      never produce.

    With no `job_description`/`positioning_plan` supplied (both optional,
    default empty), every candidate's relevance score is `(0, 0, novel_words)`
    for every candidate alike, which collapses back to "most novel words
    first" — the project side's PRE-EXISTING behavior — while the role side
    gains a stable, deterministic novelty ranking it never had before (it
    used to keep the FIRST company match's bullets with any new number, in
    source order). See RESULT for why that is not treated as a break: no
    existing test pinned the role side's unranked iteration order, and every
    number-bearing candidate the old code surfaced is still eligible.
    """

    from app.services.resumes import resume_shape
    from app.services.resumes.tailoring import depth_allocation

    resume = draft_resume.get("resume") if isinstance(draft_resume.get("resume"), dict) else draft_resume
    if not isinstance(resume, dict) or not base_resume:
        return []
    aim = resume_shape.target(shape or resume_shape.default_shape(), "experience", "role_bullets")
    lines = base_resume.splitlines()
    candidates: list[str] = []

    room = fill_headroom(draft_resume, shape, base_resume, positioning_plan)
    role_allowances = room.get("role_allowances") or []
    roles = [role for role in (resume.get("experience") or []) if isinstance(role, dict)]
    role_plan_entries = (
        (positioning_plan or {}).get("role_plan")
        if isinstance((positioning_plan or {}).get("role_plan"), list) else []
    )
    role_priorities = [
        depth_allocation.match_priority_by_name(
            str(role.get("company") or ""), str(role.get("title") or ""), role_plan_entries,
        )
        for role in roles
    ]
    role_order = depth_allocation.lowest_priority_first([
        depth_allocation.Entry(key=index, count=0, priority=priority)
        for index, priority in enumerate(role_priorities)
    ])
    role_visit_order = [entry.key for entry in reversed(role_order)]   # highest priority first

    for role_index in role_visit_order:
        role = roles[role_index]
        allowance = role_allowances[role_index] if role_index < len(role_allowances) else aim
        if len(role.get("bullets") or []) >= allowance:
            continue
        company = str(role.get("company") or "").strip()
        if len(company) < 4:
            continue
        kept_bullets_lower = [str(b).lower() for b in role.get("bullets") or []]
        kept_numbers = {
            match.group(0).lower()
            for bullet in role.get("bullets") or []
            for match in _SOURCE_NUMBER_RE.finditer(str(bullet))
        }
        kept_words = set().union(*(_evidence_words(b) for b in kept_bullets_lower)) if kept_bullets_lower else set()
        strong_terms, weak_terms = _evidence_relevance_terms(
            job_description, positioning_plan, plan_entry_unique_themes(
                _role_plan_entry_for_name(company, role_plan_entries)
            ),
        )
        for offset, line in enumerate(lines):
            if company.lower() not in line.lower() or _SOURCE_BULLET_RE.match(line):
                continue
            source_bullets: list[str] = []
            for following in lines[offset + 1:]:
                match = _SOURCE_BULLET_RE.match(following)
                if match:
                    source_bullets.append(match.group(1).strip())
                elif source_bullets:
                    break
                elif following.strip():
                    break
            if not source_bullets:
                continue
            scored: list[tuple[tuple[int, int, int], str]] = []
            for bullet in source_bullets:
                numbers = {match.group(0).lower() for match in _SOURCE_NUMBER_RE.finditer(bullet)}
                novel_words = len(_evidence_words(bullet) - kept_words)
                # ELIGIBLE THE SAME WAY AS BEFORE: a genuinely new number, OR
                # (new, task-4) a word the plan/posting names that the kept
                # bullets do not already carry — a qualitative JD-relevant
                # line with no number was invisible to the old gate entirely.
                has_new_number = bool(numbers - kept_numbers)
                has_relevant_word = bool(_evidence_words(bullet) & (strong_terms | weak_terms) - kept_words)
                if not (has_new_number or has_relevant_word):
                    continue
                scored.append((_evidence_relevance_rank(bullet, strong_terms, weak_terms, novel_words), bullet))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            for _rank, bullet in scored:
                candidates.append(f"{company}: {bullet}")
                # This is an evidence menu, not a request to add eight lines.
                # A fixed eight-item cutoff hid direct provider/orchestration
                # evidence lower in the founder role of the Protocase case.
                if len(candidates) >= 40:
                    break
            break
    project_aim = resume_shape.target(shape or resume_shape.default_shape(), "projects", "project_bullets")
    projects = resume.get("projects")
    if not isinstance(projects, dict):
        projects = next(
            (section for section in ((resume.get("additional_sections") or []) + (resume.get("extra_sections") or []))
             if isinstance(section, dict) and str(section.get("heading") or "").lower() == "projects"),
            {},
        )
    project_allowances = room.get("project_allowances") or []
    project_items = [p for p in (projects.get("items") or []) if isinstance(p, dict)]
    project_plan_entries = (
        (positioning_plan or {}).get("project_plan")
        if isinstance((positioning_plan or {}).get("project_plan"), list) else []
    )
    project_priorities = [
        depth_allocation.match_priority_by_name(
            str(project.get("title") or project.get("name") or ""), "", project_plan_entries,
        )
        for project in project_items
    ]
    project_order = depth_allocation.lowest_priority_first([
        depth_allocation.Entry(key=index, count=0, priority=priority)
        for index, priority in enumerate(project_priorities)
    ])
    project_visit_order = [entry.key for entry in reversed(project_order)]

    for project_index in project_visit_order:
        project = project_items[project_index]
        allowance = (
            project_allowances[project_index] if project_index < len(project_allowances) else project_aim
        )
        if len(project.get("bullets") or []) >= allowance:
            continue
        title = str(project.get("title") or project.get("name") or "").strip()
        if len(title) < 4:
            continue
        strong_terms, weak_terms = _evidence_relevance_terms(
            job_description, positioning_plan, plan_entry_unique_themes(
                _role_plan_entry_for_name(title, project_plan_entries)
            ),
        )
        for offset, line in enumerate(lines):
            if title.lower() not in line.lower() or _SOURCE_BULLET_RE.match(line):
                continue
            source_bullets: list[str] = []
            for following in lines[offset + 1:]:
                match = _SOURCE_BULLET_RE.match(following)
                if match:
                    source_bullets.append(match.group(1).strip())
                elif source_bullets or not following.strip():
                    break
                # A project title is often followed by one technology line.
            kept_bullets = [str(b).lower() for b in project.get("bullets") or []]
            kept_words = set().union(*(_evidence_words(b) for b in kept_bullets)) if kept_bullets else set()
            scored: list[tuple[tuple[int, int, int], str]] = []
            for bullet in source_bullets:
                if any(SequenceMatcher(None, bullet.lower(), old).ratio() > 0.82 for old in kept_bullets):
                    continue
                novel_words = len(_evidence_words(bullet) - kept_words)
                scored.append((_evidence_relevance_rank(bullet, strong_terms, weak_terms, novel_words), bullet))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            for _rank, bullet in scored:
                candidates.append(f"{title}: {bullet}")
                if sum(candidate.startswith(f"{title}:") for candidate in candidates) >= 20:
                    break
            break
    return candidates


def _role_plan_entry_for_name(name: str, plan_entries: list) -> dict | None:
    """The single plan entry naming `name`, for callers (relevance scoring)
    that want the entry itself, not just its priority. Thin wrapper over the
    public `depth_allocation.match_entry_by_name`."""

    from app.services.resumes.tailoring import depth_allocation

    return depth_allocation.match_entry_by_name(name, "", plan_entries)


def build_fill_prompt(
    base_resume: str,
    job_description: str,
    draft_resume: dict,
    shortfall: dict,
    risk_notes: str = "",
    shape: dict | None = None,
    strict: bool | str = False,
    density: float | None = None,
    density_floor: float = 0.35,
    job_intent: dict | None = None,
    positioning_plan: dict | None = None,
    skills_candidates: list[str] | None = None,
    agentic: bool = False,
) -> tuple[str, str]:

    pages = shortfall.get("pages") or 0.0
    bullets = int(shortfall.get("bullets") or 0)
    lines = int(shortfall.get("lines") or 0)
    from app.services.resumes import resume_shape
    from app.services.resumes.tailoring.rendering.layout_fit import skills_group_lines

    compact = (
        resume_shape.max_pages(shape or resume_shape.default_shape()) == 1
        and "summary" in resume_shape.hidden_section_keys(shape or resume_shape.default_shape())
    )
    # MEASURED AT THE SAVED LAYOUT, the one the page will ship at. This used to
    # count the draft's printed Skills lines at the pipeline's retired
    # hard-coded 9.5pt/0.3in "compact pins" and then tell the model the number
    # was taken "under its selected settings" — a claim the pipeline no longer
    # earns, because it no longer chooses the typography. Resume Shape font
    # size, margins and spacing are a saved, hard constraint.
    skills_lines = sum(count for _label, count in skills_group_lines(
        draft_resume,
        resume_shape.selected_layout(shape or resume_shape.default_shape()),
        section_order=resume_shape.enabled_section_keys(shape or resume_shape.default_shape()),
        hidden_sections=resume_shape.hidden_section_keys(shape or resume_shape.default_shape()),
    )) if compact else 0
    resume = draft_resume.get("resume") if isinstance(draft_resume.get("resume"), dict) else draft_resume
    skills = resume.get("skills") if isinstance(resume, dict) else None
    groups = skills.get("groups") if isinstance(skills, dict) else skills if isinstance(skills, list) else []
    skills_count = sum(len(group.get("items") or []) for group in groups if isinstance(group, dict))
    named_options = ", ".join(skills_candidates or [])
    source_evidence = fill_source_evidence(
        draft_resume, base_resume, shape, job_description, positioning_plan,
    )
    source_evidence_note = (
        "- SOURCE FACTS IN SHORT ROLES OR PROJECTS THAT THE DRAFT MAY NOT SHOW: These are "
        "verbatim source bullets to evaluate, not an instruction to include them all. "
        "Check each against the job and the kept bullets; restore the strongest distinct, "
        "relevant evidence before concluding the source is exhausted.\n"
        + "".join(f"  - {candidate}\n" for candidate in source_evidence)
        if source_evidence else ""
    )
    skills_note = (
        f"- The current draft has {skills_lines} printed Skills line(s) under its selected settings. "
        + (f"The source and direct JD evidence name omitted candidates: {named_options}. "
           "Check each for distinct value and put supported, relevant items in their proper groups. "
           if named_options else "Review the whole source for omitted concrete JD implementations. ")
        + "Use only source-supported, relevant items and let the selected layout and actual rendered measurement govern their organization; no item or group count is required.\n"
        if skills_candidates or skills_count else ""
    )
    compact_fill_goal = ""

    # THE SECOND BUDGET, and the pass used to be blind to it. It was told how
    # many bullets the page had room for and nothing about what they had to
    # carry, so on a draft whose bullets were already thin the cheapest way to
    # meet the count was to restore the thin ones - a real run added 8 bullets
    # of which 1 carried proof, took the page 71% -> 90%, and took evidence
    # 33% -> 24%.
    #
    # AND THE PAGE IS NOT THE ASK. The page has room for `bullets`; the roles
    # have room for `room["headroom"]` under the five-per-role aim; the ask is
    # the SMALLER of the two. The earlier block said "of those 10 bullets the
    # ceiling leaves room for none - the other 10 bullets' worth must come
    # from specifics and omitted sections", which still names the page as the
    # thing owed, and a real run at 8/9/7 against an aim of 5 added two more
    # bullets to its first role anyway. Owner's rule, 2026-09-18: the page
    # count is a ceiling; 1.3 pages of it is finished.
    room = fill_headroom(draft_resume, shape, base_resume, positioning_plan)
    headroom = min(bullets, room["headroom"])
    counts = "/".join(str(c) for c in room["counts"]) or "none"
    project_counts = "/".join(str(c) for c in room.get("project_counts") or []) or "none"
    remaining_projects = int(room.get("project_remaining") or 0)
    project_note = (
        f"The original resume supports up to {room.get('project_slots', 0)} project entries "
        f"within the selected shape; {remaining_projects} slot(s) remain. Restore up to "
        f"{remaining_projects} distinct omitted project(s) whose unique JD/ATS/recruiter signal "
        "earns the space, with the strongest source-supported depth each honestly carries. "
        if remaining_projects else ""
    )
    # SECTION BUDGET, SPENT BY PLAN PRIORITY (task-4, USER DECISION 2026-09-25).
    # "against an aim of {cap}" used to be the WHOLE per-role ceiling — flat,
    # identical for every role whatever the plan thought of it — and the very
    # next sentence in this prompt told the model a role at that number takes
    # NO MORE, full stop. Production run 4648b28c is the proof that broke: a
    # plan priority-1 role at 7 bullets, told to shed 2 because "the aim is
    # 5", while a priority-5 role sat at 2 — the SECTION (7+4+2=13) had three
    # unspent bullets of budget (15) the flat sentence could not see. The role
    # allowances line below states the per-role room the section's own
    # priority-aware allocation actually leaves — `room["cap"]` if the plan
    # ranks nothing usably, more for a higher-priority role funded by a
    # lower-priority sibling's slack.
    role_allowances = room.get("role_allowances") or [room["cap"]] * len(room["counts"])
    project_allowances = room.get("project_allowances") or [
        room.get("project_cap", room["cap"])
    ] * len(room.get("project_counts") or [])
    role_allowance_text = "/".join(str(a) for a in role_allowances) or "none"
    project_allowance_text = "/".join(str(a) for a in project_allowances) or "none"
    allowances_differ = (
        role_allowance_text != "/".join(str(room["cap"]) for _ in role_allowances)
        or project_allowance_text != "/".join(
            str(room.get("project_cap", room["cap"])) for _ in project_allowances
        )
    )
    where = (
        f"the roles carry {counts} bullets against an aim of {room['cap']}, and the projects carry "
        f"{project_counts} against an aim of {room.get('project_cap', room['cap'])}"
    )
    allocation_note = (
        f" THE PLAN FUNDS UNEVEN ROOM THIS RUN: the per-role room each entry actually has, after "
        f"the positioning plan's priority moves a lower-priority role's unused depth to a "
        f"higher-priority one in the SAME section, is {role_allowance_text} (roles) and "
        f"{project_allowance_text} (projects), in that document order — use THOSE numbers per "
        f"entry, not the flat aim above, when deciding whether a specific role or project has room."
        if allowances_differ else ""
    )
    if headroom <= 0:
        headroom_block = (
            f"- THE AIMS LEAVE ROOM FOR NONE OF THEM: {where}, so the page is as full as this "
            f"history honestly gets in bullets. The remaining edits are supported Skills items "
            f"identified above and (2) below - specifics the original resume states, restored "
            f"to lines already on the page. If the original states none, return the draft unchanged.\n"
        )
    else:
        headroom_block = (
            f"- THE AIMS LEAVE ROOM FOR {headroom} OF THEM, AND {headroom} IS THE ASK: {where}. {project_note}A "
            f"PROJECT STRIPPED TO ONE BULLET IS THE COMMONEST PLACE THIS ROOM IS HIDING, and the "
            f"bullet to restore is the one carrying the number - a project that states what it "
            f"measured is the strongest line on most pages. "
            + (
                "Use the remaining compact-page room for the strongest distinct source-backed "
                "JD skills and bullet specifics; stop when that inventory runs out.\n"
                if compact and pages < 0.97 else
                "The rest of the page's room is not owed to anyone: a page that stops where the "
                "evidence stops is finished, and nothing below asks you to reach the page.\n"
            )
        )
    density_block = "" if density is None else (
        (
            f"- Evidence density is {density:.0%}, ALREADY BELOW the {density_floor:.0%} "
            "quality floor. A source-backed proof bullet that maintains or raises density can "
            "still be accepted even when the page remains below that floor. Do not leave a "
            "relevant measured result unused merely because this pass cannot repair the whole "
            "page's density. Avoid duty bullets that dilute it.\n"
        ) if density < density_floor else (
            f"- Evidence density is {density:.0%}, above the {density_floor:.0%} quality "
            "floor. Added bullets must preserve the page's proof; a fill that dilutes it too "
            f"far is rejected and the page stays at {pages:.0%}.\n"
        )
    )
    # AGENTIC RUNS GET A FLOOR, NOT AN EXIT. The two "return what you have"
    # lines below are right for a model that pads and wrong for an assistant
    # that under-answers (see `agentic_depth_floors`). The overshoot and the
    # evidence-required retries keep their exits on every route: those are
    # answers to a measured overflow or dilution, not to a thin page.
    fill_floor = (
        agentic_fill_floor(headroom, len(source_evidence))
        if agentic and strict not in ("overshoot", True) else 0
    )
    if fill_floor:
        fill_shortfall_rule = (
            f"THIS RUN HAS A MINIMUM: ADD AT LEAST {fill_floor} BULLETS through (1) to (3). That floor "
            f"is already bounded by the {len(source_evidence)} source facts listed above and by the "
            f"{headroom}-bullet ask, so it never requires an invented, repeated or split claim - only "
            "the strongest distinct listed facts, faithfully restated."
        )
        fill_exhaustion_rule = (
            f"- DO NOT RETURN THE DRAFT UNCHANGED OR NEARLY UNCHANGED. Returning fewer than {fill_floor} "
            "added bullets is acceptable ONLY when every source fact listed above is already stated on "
            "the page or would contradict the fixed positioning plan; a thin answer is the failure this "
            "pass exists to correct, and a measured page that runs long is trimmed afterwards by SwiftFit."
        )
    else:
        fill_shortfall_rule = (
            "IF (1) TO (3) DO NOT REACH THE ASK ABOVE, THE ASK IS NOT REACHED - return what you have; "
            "a role with four supported bullets is a four-bullet role."
        )
        fill_exhaustion_rule = (
            "- IF THE ORIGINAL RESUME GENUINELY HAS NOTHING MORE TO GIVE, RETURN THE DRAFT UNCHANGED. That "
            "is a correct answer, not a failure. A short honest resume is the right output for a short "
            "honest history, and the page will ship at whatever height the evidence produces — that is "
            "the honest document, not a defect to paper over."
        )
    stable_prefix = f"""You are the writer of a tailored resume, returning to a draft whose roles or projects came up SHORT of their evidence aims. Restore the strongest real evidence left out of those entries, then return the complete resume as JSON. Do not explain your work.

THE MEASUREMENT — this is not an impression, it is the typeset height of your draft:
- The draft fills about {pages:.0%} of its page CEILING. The page has room for about {bullets} more bullets ({lines} lines).
{compact_fill_goal}{skills_note}{source_evidence_note}{headroom_block}{allocation_note}
{density_block}

WHAT TO ADD, RANKED BY ITS CONTRIBUTION TO POSITIONING AND SUPPORTED ATS COVERAGE. Restore concrete evidence for important hiring criteria before secondary detail. A number or named system can strengthen a relevant contribution, but does not establish relevance by itself; specific qualitative evidence can establish the work just as clearly. THE ASK IS A TOTAL ACROSS ROLES AND PROJECTS, NOT A ROLE-FIRST FILL: compare the entries against each other and spend it where the distinct hiring signal is strongest. A project that uniquely proves a required capability, implementation depth, or the career-transition case may take the depth ahead of an additional weak, duplicative, or already-covered role, and a role may take it ahead of a weak project. Do not distribute it evenly, and do not choose by which entry is lower on its aim.
{SELECTION_PRIORITY_ENFORCEMENT}
1. OMITTED CONTRIBUTIONS THAT STRENGTHEN THE CASE - source-supported work that demonstrates a central responsibility, qualification, or useful differentiator the draft does not establish well enough. Preserve available results, mechanisms, ownership, and scope; use accurate JD competency terms when the underlying action supports them.
2. SPECIFICS THE KEPT BULLETS ARE MISSING - the system, the action, the scale, the outcome - where the original resume states them and the draft generalized them away. This is the cheapest evidence on the page and the most commonly skipped, because it lengthens lines that already earn their place instead of adding lines that do not, and so raises fill and density together. A draft reading "Coordinated transportation across dispatch, drivers and vendors" over a source stating "3 drivers covering roughly 40 deliveries daily" is a bullet with its proof deleted; restoring it costs no new line.
3. A SECTION THE ORIGINAL RESUME SUPPORTS AND THE DRAFT OMITTED, if one exists and it earns its space - judged by the same test, on the evidence its bullets carry rather than on the fact that the source lists it.
4. CUT BULLETS THAT PROVE NOTHING. Last, and usually not at all: this is how a fill pass turns a short honest page into a long weak one. {fill_shortfall_rule}

WHAT NOT TO DO — these outrank the page:
- POSITIONING IS FROZEN. Added material must support the fixed positioning plan below. Do not restore a cluster from a mismatched historical domain merely because it is true and available; material named in `de_emphasize` stays subordinate and cannot take over the top third, project order, or page-level center of gravity.
- NEVER FILL WITH THE LOUDEST AVAILABLE EVIDENCE. A strong metric, named system, technical project, senior scope, or familiar industry remains secondary when it does not prove the fixed primary function. Fill lower on the page with it only when the primary-function bridge remains unmistakably dominant.
- A role `fixed_positioning_plan.role_plan` decided `omit` is NEVER restored, and one decided `header` never gains bullets: the plan weighed them against this page already, and space is not evidence. A project `fixed_positioning_plan.project_plan` decided `omit` is likewise NEVER restored, and one decided `trim` does not regain its full depth. Restore any other omitted role only when it adds distinct evidence for a hiring priority that the draft does not already establish as well; a chronological gap alone is not a reason.
- DO NOT SELECT BY COUNT, AND DO NOT RESTORE A LOWER-VALUE ENTRY BECAUSE A CEILING OR A SECTION HAS ROOM. The entry ceilings in the structure block are maximums; the shape block's page ceiling is not a target. Never add or restore a weak role or project to reach a number, never pad a skills group to fill a row, and never trade a project's unique signal for an extra weak role. If the strongest distinct evidence sits in a project, it gets the depth and the weaker role stays as it is.
- Never invent career facts, estimate metrics, or embellish scope. Every added claim must be supported by the original resume; interpreting demonstrated actions in accurate competency language is allowed under the rulebook below. A full page bought with a fabricated bullet is a worse document than a short one.
- Do not pad: no restating a bullet you already have in other words, no splitting one bullet into two, no filler bullets about "responsibilities", no inflating the summary past what it needs, no stretching skills groups with near-synonyms.
- THE PER-ROLE AIM STILL HOLDS WITHOUT A USABLE PLAN PRIORITY: EACH ROLE AND PROJECT HAS ITS OWN ROOM, AND THIS PASS IS WHERE IT BREAKS. That room is {room['cap']} bullets per role and {room.get('project_cap', room['cap'])} per project — past {room['cap']} a role dilutes rather than adds, and a page filled by overloading one entry is padded in the exact place the reader looks hardest — UNLESS the line above this one states different, uneven numbers per entry. When it does, THOSE numbers are each entry's actual room this run, because the positioning plan moved a lower-priority sibling's unused depth to a higher-priority entry in the SAME section; a role can be told to add past its own flat aim by that line and still be correct, up to the per-entry HARD ceiling of 8 and never past the section's own total. An entry already at or past its stated room (the flat number, or the plan-funded one when stated) is returned with EXACTLY the bullets it has; use only the supported Skills, project, or bullet-specific opportunities named above. Any bullet added past an entry's room is removed mechanically before the page ships, so it buys nothing.
- A RESTORED BULLET MUST PROVE SOMETHING NO KEPT BULLET ALREADY PROVES. Read each addition against the bullets already in that section: a line that repeats a claim already made, however different its wording, verbs and grammar, adds height and subtracts credibility. That is padding wearing a new sentence, and it is the specific way this pass fails.
- Do not touch what is already there beyond the additions and the specifics in (2). Titles, employers, dates, locations, education and numbers stay exactly as they are, and a certificate's wording is never altered. CERTIFICATIONS ARE SETTLED AND YOU RETURN THEM UNCHANGED - the exact list the draft carries, in its order, adding none. Use supported skills, project evidence, or bullet specifics instead.
- ADD AT MOST {headroom} BULLETS across the roles and projects. That number is the room those entries have under their aims: a CEILING and not a target. Never exceed it. If you find yourself with more candidates than {headroom}, that is a ranking problem: keep the {headroom} best and stop.
{fill_exhaustion_rule}
{_strict_block(strict)}{today_date_rule()}

The rulebook the draft was written under, which still applies to everything you add:
{CORE_TAILORING_RULES}
{_risk_notes_block(risk_notes)}{shape_block(shape)}
Output schema:
{FINAL_RESUME_SCHEMA}

original_resume:
{base_resume or "(not provided)"}"""
    variable_suffix = f"""

job_description:
{job_description or "(not provided)"}

fixed_job_intent:
{compact_json(job_intent)}

fixed_positioning_plan:
{compact_json(positioning_plan)}

draft_resume:
{compact_json(draft_resume)}"""
    return stable_prefix, variable_suffix


def build_exchange_prompt(
    draft_resume: dict, offer: dict, job_description: str,
) -> tuple[str, str]:
    """One source-backed trade on an already full page; never a new entry."""
    stable = """You are editing a tailored resume already at its page ceiling. Return ONE JSON object with exactly three keys: remove, target, add. Copy remove and target verbatim from exchange_offer. add is ONE resume bullet, accurately paraphrased only from exchange_offer.source_bullet, about the missing planned hiring requirement. Never invent numbers, scope, tools, or outcomes. Do not produce an entire resume, alter any other line, add an entry or skill, or increase the net bullet count. A shorter honest bullet is better than an embellished one. If you cannot make a truthful, JD-relevant exchange, set add to an empty string. No commentary.\n"""
    variable = (
        "exchange_offer: " + compact_json(offer) + "\n"
        "job_description: " + job_description + "\n"
        "current_resume: " + compact_json(draft_resume) + "\n"
        "Return: {\"remove\": exchange_offer.donor, \"target\": exchange_offer.target, \"add\": \"...\"}"
    )
    return stable, variable


def build_project_restore_prompt(
    project: dict, source_bullets: list[str], draft_resume: dict, job_description: str,
    agentic: bool = False,
) -> tuple[str, str]:
    """Write one plan-KEPT project's bullets from its own source evidence.

    The page is already full, so the caller — not this prompt — decides what
    comes off to make room. The model writes only what the source states, and
    the caller verifies every number and name against the original resume
    before the project is allowed on the page.
    """
    stable = """You are adding ONE project to a tailored resume that is already at its page ceiling. Return one JSON object with exactly two keys: name and bullets. Copy name verbatim from project_to_add.name. bullets is an array of 2 or 3 strings, each a resume bullet that restates ONLY what source_bullets states about this project - same systems, same numbers, same scope, nothing invented, nothing borrowed from the employment history. Lead with the strongest evidence for the job description. Do not write more than 3 bullets, do not add other keys, do not return the whole resume, and do not comment. If the source bullets cannot support even two distinct honest bullets, return an empty bullets array."""
    if agentic and len(source_bullets) >= 2:
        # The caller only asks when the source states at least two bullets for
        # this project, so on an agentic run the empty-array exit is replaced
        # by the number the source actually supports.
        stable = stable.replace(
            " If the source bullets cannot support even two distinct honest bullets, return an empty bullets array.",
            f" source_bullets states {len(source_bullets)} bullets, so return exactly "
            f"{min(3, len(source_bullets))} bullets: the strongest for this job, each restating one source "
            "bullet faithfully with its qualifiers (backtest, benchmark, estimate, about) kept. Do not "
            "return fewer, and do not return an empty array.",
        )
    variable = (
        "project_to_add: " + compact_json(project) + "\n"
        "source_bullets: " + compact_json(source_bullets) + "\n"
        "job_description: " + job_description + "\n"
        "current_resume: " + compact_json(draft_resume) + "\n"
        'Return: {"name": project_to_add.name, "bullets": ["...", "..."]}'
    )
    return stable, variable


def polish_length_contract(
    pages: float | None,
    page_budget: int,
    cut_budget: int | None,
    *,
    aim_excess: int = 0,
    aim: int = 5,
    compact_page: bool = False,
) -> str:
    """The length the polish pass must return, in the numbers of THIS draft.

    THE WRITER HAD A LENGTH CONTRACT AND THE PASS AFTER IT DID NOT. The polish
    prompt states nothing at all about length, hands the model a list of
    findings that mostly say "cut", and is framed as a minimal-diff editor —
    so the one pass that removes lines was the only pass with no opinion about
    the page it left behind. A real run went 22 bullets and a full page in, 13
    bullets and 84% out, and no later stage could undo it: see
    `pipeline._cut_budget`.

    A prompt is a request, not a guarantee — which is why the deletions are
    also capped in the findings themselves. This states the target the findings
    are capped against, so the two cannot be read as contradicting each other.

    AND THE PAGE IS A CEILING. This used to end "Return the resume filling
    95-99% of {budget}", which on a two-page account with three roles is an
    instruction to keep 8/9/7 bullets, and the polisher did — it ADDED two.
    `aim_excess` is how many bullets the draft carries above the per-role aim;
    those are always deletable, and the length to return is the one the aim
    produces, whatever fraction of the ceiling that is.
    """

    budget = "one page" if page_budget == 1 else f"{page_budget} pages"
    if pages is None:
        return ""
    if cut_budget is None:
        return f"""POLISH LENGTH CONTRACT — measured on the draft you were handed:
- The draft runs about {pages:.2f} of its {budget} and does not fit. It has to lose lines; the length finding says roughly how many. Cut the weakest supported evidence first."""

    fill = f"{pages / max(1, page_budget):.0%}"
    over_aim = (
        f" {aim_excess} of those are bullets above the {aim}-per-role aim, and cutting them is the "
        f"length finding's own ask, not a loss."
        if aim_excess > 0 else ""
    )
    allowance = (
        f"- You may delete at most {cut_budget} bullet(s) outright.{over_aim} Every deletion beyond "
        f"that is permitted only where a replacement takes its place: the best distinct fact the "
        f"original resume supports that this draft has not used."
        if cut_budget > 0 else
        f"- You may not delete a line without putting a supported one in its place. Every role is "
        f"at or under its {aim}-bullet aim already, so a deletion here is a role losing evidence, "
        f"not a page losing padding."
    )
    # THE LAYOUT IS THE SAVED ONE, so the contract must not promise a type size
    # the pipeline no longer chooses. The compact branch used to name the old
    # hard-coded 9.5pt/0.3in/0.95 pins, which no longer exist: Resume Shape
    # typography is now a hard constraint and the page is measured at it.
    layout_name = "requested layout" if compact_page else "standard 10pt/0.5in layout (or the layout saved in Resume Shape)"
    return f"""POLISH LENGTH CONTRACT — measured on the draft you were handed, and an acceptance condition on what you return:
- The draft fills {fill} of its {budget} CEILING at the {layout_name}. Use available space for distinct source-supported skills and evidence up to the section aims; a page that stops where the evidence stops is finished. Never add a line to reach the page merely for height.
{allowance}
- THE LAYOUT IS FIXED: it does not open up to cover a shorter document, so a line you delete becomes white space. Replacing a weak line with a stronger supported one is always allowed and is what most of these findings are asking for; deleting a line that a role needs to reach {aim} and leaving the gap is not.
- Nothing downstream restores a line you remove. The pass that tries writes new material and is rejected when it cannot prove anything, so a role shortened here ships short."""


def build_simple_polish_prompt(
    base_resume: str,
    job_description: str,
    draft_resume: dict,
    lint_findings: list[str] | None = None,
    risk_notes: str = "",
    shape: dict | None = None,
    job_intent: dict | None = None,
    positioning_plan: dict | None = None,
    length_contract: str = "",
) -> tuple[str, str]:

    from app.services.resumes import resume_shape

    shape = shape or resume_shape.default_shape()
    skills_goal = (
        "- AUDIT SKILLS AGAINST THE ENTIRE ORIGINAL RESUME AND THIS JD, not merely the current "
        "list or the final bullets. The writer may have underselected. For a source rich in "
        "JD-related tools and concrete techniques, rebuild Skills with every distinct supported "
        "item the page can print, in as many coherent groups as those items need and no more. "
        "Include specific source-backed implementations of broader JD requirements even "
        "when the JD does not name the tool. Use row width first; no group exceeds two lines. "
        "Do not pad a source with fewer relevant skills or turn generic JD phrases into items. "
        "If expansion needs space, cut the weakest repetitive duty before a quantified result "
        "or distinctive system. Keep the whole document to one page.\n"
        if resume_shape.max_pages(shape) == 1
        and "summary" in resume_shape.hidden_section_keys(shape)
        and "skills" not in resume_shape.hidden_section_keys(shape)
        else ""
    )
    stable_prefix = f"""You are the final editor for a tailored resume — a skeptical recruiter and a professional editor in one. The draft was written under the rulebook below; your job is to enforce it with a MINIMAL diff, then return the complete corrected resume as JSON. Do not explain your work.

How to edit:
{skills_goal}- Treat automated_style_findings as issues to inspect, not permission to alter facts. Resolve each valid issue, but ignore or resolve conservatively any finding that would require claiming the target title, inventing evidence, changing immutable facts, or making the prose less natural. Style findings about summary phrasing or missing literal source terms do not override evidence-backed interpretation and editorial choices allowed by the rulebook. Check the actual source support before changing a competency label; preserve useful supported screening terms.
- SKILLS IS AN EXCEPTION TO THE MINIMAL-DIFF RULE WHEN THE WRITER LEFT OUT A RICH RELEVANT INVENTORY. Recheck every source Skills row and the named methods in all roles and projects against the JD. Add supported tools and techniques that directly answer or concretely implement its requirements, even when the current page has no bullet naming them. Rename vague groups, remove credentials and unrelated tools, and keep a source-backed implementation even if a literal keyword checker fails to recognize its semantic connection. Never invent a replacement to keep a row full.
- PROTECT JD-RELEVANT SKILLS WHEN FITTING THE PAGE. A generic or repetitive duty bullet can yield space to several supported skills; a quantified result or distinctive system should not. A tool from an unrelated project has no protected slot merely because the source states it. After the quality edits, let coherent groups use a second line if needed, never a third. The source and the posting decide how many items and groups that is — a rich profile prints as many distinct supported items as the page holds, a narrow profile stays shorter, and no item or group count is the target.
- CUT LIKE AN EDITOR, NOT LIKE A SHORTER. The instruction to fit a page is not an instruction to trim every section at once — that is the failure this page's own history records: every role losing its specifics, the projects dropping off, the skills section collapsing, so the page gets shorter everywhere and better nowhere. Rank by what a recruiter loses. A bullet that states no number and names no system goes before one that does; a project's third line goes before an employment bullet; the oldest or least related role goes before the leading one is touched. When you have cut the weakest evidence, STOP — a page that ends where its evidence ends is finished, and 1.3 pages of genuine proof beats one page of compressed prose.
- TRUTH first: the original resume is the source of career facts; candidate-provided risk notes only support their stated explanation for a gap or transition. Delete or soften every other claim, skill, tool, or metric the original doesn't support. Never alter names, employers, titles, dates, education, locations, numbers, or the wording of a certification from the original, and never add a certification the original does not state - but DROPPING a certification this posting gives no reason to keep is a permitted edit, not an alteration.
- Keep the draft's strongest honest tailoring; do not add JD requirements the candidate can't support; change nothing a rule doesn't require, and return every unchanged part verbatim.
- `fixed_positioning_plan.role_plan` decides which employment roles appear: remove a role it decided `omit` (header included), strip the bullets from one it decided `header`, and restore one it decided `keep` or `trim` that the draft dropped, from the original resume. Do not restore a job the plan omitted, for chronology or for space. Preserving factual fields applies to retained roles.
- `fixed_positioning_plan.project_plan`, when present, decides which projects appear the same way: remove a project it decided `omit`, strip one it decided `trim` to its strongest evidence, and keep one it decided `keep`. Do not restore or pad a project the plan omitted, and do not add a project to use up white space.
{SELECTION_PRIORITY_ENFORCEMENT}
- THE ENTRY CEILINGS AND THE PAGE ARE CEILINGS, NOT TARGETS. Where the structure block states a maximum number of roles, projects, or skills groups, return at most that many and return fewer when fewer earn their space. Do not restore a lower-value role or project to reach a number, and do not lengthen a section because the page has room; there is nothing owed to the page.
- Treat `fixed_job_intent` and `fixed_positioning_plan` as acceptance contracts created before the page was written. Do not let a true but mismatched historical domain dominate the summary, skills opening, first bullets, project order, or page-level center of gravity. Copy the fixed plan's positioning fields into the returned `positioning` object.
- Preserve the primary-function bridge ahead of impressive secondary evidence. A metric or technical artifact does not earn the opening unless it proves the work the employer is principally buying.
- Recheck the full decision chain: priority alignment, evidence support, explicit gaps kept absent, honest positioning, relevant selection and order, natural rewriting, and recruiter credibility.
{today_date_rule()}

The rulebook:
{CORE_TAILORING_RULES}
{_risk_notes_block(risk_notes)}{shape_block(shape)}
Output schema:
{FINAL_RESUME_SCHEMA}

original_resume:
{base_resume or "(not provided)"}"""
    findings = "\n".join(f"- {item}" for item in (lint_findings or [])) or "- None"
    # IN THE VARIABLE HALF, because it carries this draft's own measurements and
    # `stable_prefix` is the cached one.
    contract = f"\n\n{length_contract}" if length_contract else ""
    variable_suffix = f"""{contract}

job_description:
{job_description or "(not provided)"}

fixed_job_intent:
{compact_json(job_intent)}

fixed_positioning_plan:
{compact_json(positioning_plan)}

automated_style_findings:
{findings}

draft_resume:
{compact_json(draft_resume)}"""
    return stable_prefix, variable_suffix


def build_emphasis_prompt(
    bullets: list[dict],
    job_description: str,
    positioning_plan: dict | None = None,
) -> tuple[str, str]:
    """Ask the final polisher to select exact visual anchors, not rewrite text."""

    stable_prefix = """You are the final resume polisher. Select visual emphasis for the finished experience and project bullets. Return JSON only:
{"anchors":[{"index":0,"span":"exact contiguous words from that bullet"}]}

Choose the strongest roughly 35-50% of bullets, in order of importance to this posting. Include both measured results and distinctive qualitative contributions when they deserve a recruiter's first glance. A useful anchor can describe what changed, the system behavior delivered, a specific validation or data pipeline mechanism, or a result. A number by itself is rarely the whole message. Spread anchors across relevant roles and projects rather than concentrating them in one section.

Each span must be copied EXACTLY from its numbered bullet, including case and punctuation, as one contiguous 2-6 word phrase under 80 characters. Choose at most one span per bullet. Do not return an entire bullet, a bare tool name, a generic duty, or an unsupported claim. The rest of the resume stays plain. You are choosing markup only: do not rewrite, remove, or add any text. Existing bold choices are not binding; select the final set a reader should see.
"""
    variable_suffix = f"""\njob_description:
{job_description or '(not provided)'}

fixed_positioning_plan:
{compact_json(positioning_plan)}

numbered_bullets_without_markup:
{compact_json(bullets)}"""
    return stable_prefix, variable_suffix


#: The longest headline the pass may print. One line under an entry title at
#: the default type, with room left for the location it shares that line with.
HEADLINE_MAX_CHARS = 80
#: How many skills may follow the role in the line under the name.
NAME_HEADLINE_MAX_SKILLS = 5

#: The headline pass's OWN contract. It must not borrow another pass's agent
#: name: `json_output` binds each agent to a strict provider schema, and under
#: `resume_polisher` the model was forced to return a whole resume, so not one
#: headline ever came back.
HEADLINE_SCHEMA = '{"name_skills":[""],"entries":[{"id":"","headline":""}]}'
HEADLINE_AGENT = "resume_headliner"


def build_headline_prompt(
    entries: list[dict],
    role: str,
    want_name_skills: bool,
    original_resume: str,
    job_description: str,
    named_tools: list[str] | None = None,
    *,
    skills_only: bool = False,
) -> tuple[str, str]:
    """Ask for the headline lines: under the name, and under each entry title.

    A HEADLINE IS A SCAN LINE, NOT A SENTENCE. It lets a reader who reads
    nothing else learn what an entry was built with or about. Every word must
    come from the original resume; the pipeline re-checks each named tool and
    each number against it and drops any line that fails.
    """

    name_rule = (
        f'- "name_skills": the {NAME_HEADLINE_MAX_SKILLS} or fewer skills that best tell a reader of THIS posting what the candidate works with, most important first. Each must be written exactly as the original resume writes it. '
        + ('They print alone under the name: "Skill · Skill · Skill". Do not add a role or job title.\n'
           if skills_only else f'They print after the role: "{role or "Role"} | Skill · Skill · Skill".\n')
        if want_name_skills else '- "name_skills": return [].\n'
    )
    stable_prefix = f"""You are the resume headliner. Write the short headline lines a recruiter reads before any bullet. Return JSON only, in exactly this shape:
{HEADLINE_SCHEMA}

{name_rule}- "entries": one headline per numbered entry you were given, by its id. The line prints in italics directly under that job's or project's title, so it must not repeat the title, company, dates, or location.

A good entry headline tells the reader at a glance what the work was built with or about: its core tech stack, platform, domain, scale, or team context — whichever this posting cares about most. Prefer the tools and context that matter to the posting. Write fragments separated by " · " (for example "Python · Airflow · Snowflake · 40 TB daily ingest" or "B2B payments platform · Java · Kafka"), not a sentence: no first person, no period at the end, no bold markup.

Hard rules:
- At most {HEADLINE_MAX_CHARS} characters per headline.
- Every tool, product, number, and claim must be stated in the original resume FOR THAT SAME ENTRY. Never take a tool from one job and put it under another. Never take wording from the job description that the original resume does not state.
- If the original resume states nothing useful to put on an entry's headline, return "" for it rather than inventing or padding.
"""
    variable_suffix = f"""
headline_role_for_this_posting:
{role or '(none)'}

tools_and_terms_the_posting_names:
{compact_json(named_tools or [])}

job_description:
{job_description or '(not provided)'}

original_resume:
{original_resume}

numbered_entries:
{compact_json(entries)}"""
    return stable_prefix, variable_suffix


DEFAULT_TAILORING_PROMPT = f"""Improve candidate positioning and supported ATS alignment for the specific job while preserving factual integrity.

{CORE_TAILORING_RULES}

For revisions, follow the user's requested change while preserving every unaffected part of the resume. Return the complete resume, not a patch or explanation."""


def build_schema_repair_prompt(payload: dict, problems: list[str]) -> tuple[str, str]:
    """Ask a model to reshape its own resume output without rewriting it.

    THIS IS NOT THE JSON REPAIR PASS. That one fixes text that will not parse.
    This one fixes text that parsed fine and came back in the wrong shape —
    bullets as one string, `experience` as an object, sections renamed — which
    is what a custom tailoring prompt produces when it describes a resume
    without restating the schema. Every rule here is about MOVING content, and
    the writing rules are deliberately absent: a model given room to rewrite
    here will quietly re-tailor the page a second time.
    """

    stable_prefix = f"""You are the output-schema repairer in a resume tailoring system. A previous step produced a tailored resume whose CONTENT is correct and whose STRUCTURE does not match the application's schema. Restructure it. Return only valid JSON in the exact schema below.

REPAIR CONTRACT:
- Preserve every word of the content. Do not rewrite, shorten, improve, re-order, or re-tailor anything. Your only job is to move existing content into the correct keys and types.
- Do not add content. If the draft has no certifications, `certifications` is an empty array — never a plausible-sounding entry.
- Split any bullet text that arrived as one joined string into the separate bullets it was written as. Join nothing.
- If a section exists under a different name than the schema uses, move it to the schema's name. If it fits nowhere, put it in `extra_sections` rather than dropping it.
- Keep `positioning` exactly as the draft states it. If the draft has no `positioning`, return it with empty strings and empty arrays.

Output schema:
{FINAL_RESUME_SCHEMA}"""
    listed = "\n".join(f"- {problem}" for problem in problems)
    variable_suffix = f"""

schema_violations_found:
{listed}

draft_to_restructure:
{compact_json(payload)}"""
    return stable_prefix, variable_suffix
