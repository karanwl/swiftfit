

from __future__ import annotations

import math
from typing import Any

from app.services.resumes.tailoring.rendering.rendering import (
    DEFAULT_FONT_SIZE_PT, DEFAULT_LINE_SPACING, DEFAULT_MARGIN_IN,
    MAX_FONT_SIZE_PT, MAX_LINE_SPACING, MAX_MARGIN_IN,
    MIN_FONT_SIZE_PT, MIN_LINE_SPACING, MIN_MARGIN_IN,
)

#: Depth levels, and what each one BUYS in the sections that carry bullets.
#: These are the numbers the prompt states and the linter enforces, so a user
#: choosing "brief" gets a measurably shorter resume rather than a hint.
#: Updated 2026-08-26 to increase capacity post-spacing reduction (0.5in margins,
#: 2pt parskip, 1pt list topsep): ~15% more space available per page.
DEPTHS: dict[str, dict[str, Any]] = {
    "brief": {
        "label": "Brief",
        "hint": "The strongest evidence only",
        "role_bullets": 4,
        "project_bullets": 3,
        "skill_groups": 2,
        "summary_words": 24,
    },
    "standard": {
        "label": "Standard",
        "hint": "A full, balanced section",
        "role_bullets": 5,
        "project_bullets": 5,
        "skill_groups": 3,
        "summary_words": 36,
    },
    "detailed": {
        "label": "Detailed",
        "hint": "Everything the evidence supports",
        "role_bullets": 7,
        "project_bullets": 7,
        "skill_groups": 4,
        "summary_words": 48,
    },
}

DEFAULT_DEPTH = "standard"

#: What the linter enforces when the APP is deciding — the rulebook's own
#: ceilings, not any depth level.
#:
#: Deliberately NOT `DEPTHS["standard"]`. "Standard" is a choice a user makes
#: and sits mid-range on purpose; the rulebook allows a highly relevant role up
#: to six bullets, and quietly tightening that to five for everyone would have
#: changed the output of every account that never opted into any of this. A
#: preference feature must be inert until someone uses it.
#: Updated 2026-08-26: now pushes to 7 bullets per role (near ceiling) since the
#: layout is ~15% denser with 0.5in margins and tighter spacing.
#: 2026-09-17, owner's rule: SEVEN is the ceiling for a role AND a project,
#: six is the number to aim at. The rulebook says "prefer six"; these are the
#: hard caps the linter holds the page to.
AUTO_BUDGETS: dict[str, int] = {
    "role_bullets": 7,
    "project_bullets": 7,
    "skill_groups": 3,
    "summary_words": 42,
}

#: THE NUMBER TO AIM AT, as distinct from the ceiling above. Owner's rule,
#: 2026-09-18: "aim for 5, occasionally go to 7." The fill pass fills a role
#: or project to this and no further; the linter lets a sixth or seventh
#: bullet stand only when every bullet on the entry carries proof, which is
#: what "occasionally" means on a page. In custom mode the depth the user
#: chose is both the aim and the ceiling.
AUTO_TARGETS: dict[str, int] = {
    "role_bullets": 5,
    "project_bullets": 5,
}

#: The sections a resume can carry, in the order they are offered.
#:
#: `depth` marks the ones where "how much" is a real question. Education and
#: certifications are FACTS — a degree is a degree — so offering a depth
#: control on them would be a knob wired to nothing, which is worse than no
#: knob. They can still be reordered and switched off.
SECTIONS: list[dict[str, Any]] = [
    {"key": "summary", "label": "Professional summary", "depth": True,
     "hint": "Two lines connecting your background to the posting"},
    {"key": "skills", "label": "Skills", "depth": True,
     "hint": "Grouped tools and methods the posting asks for"},
    {"key": "experience", "label": "Work experience", "depth": True,
     "hint": "Your roles, and what you did in them", "required": True},
    {"key": "projects", "label": "Projects", "depth": True,
     "hint": "Evidence your jobs do not already prove"},
    {"key": "education", "label": "Education", "depth": False,
     "hint": "Degrees, exactly as your resume states them"},
    {"key": "certifications", "label": "Certifications", "depth": False,
     "hint": "Licences and certificates"},
]

SECTION_KEYS = [section["key"] for section in SECTIONS]

#: Work experience cannot be switched off. A resume without it is not a shorter
#: resume, it is a different document, and every downstream rule (allocation,
#: evidence decay, the identity check) assumes it exists.
REQUIRED_SECTIONS = {section["key"] for section in SECTIONS if section.get("required")}

PAGE_CHOICES = [
    {"value": 1, "label": "One page", "hint": "The default almost everywhere"},
    {"value": 2, "label": "Two pages", "hint": "Longer histories, academic and senior roles"},
]

MODES = ("auto", "custom")

#: HOW MANY ENTRIES A SECTION MAY CARRY, when the user says so.
#:
#: A DEPTH IS A WITHIN-ENTRY ANSWER ("how much of this role?"); an entry limit is
#: a BETWEEN-ENTRY one ("how many roles, projects, skill groups?"). The depth
#: knobs could never express the second question, so a person who wanted three
#: strong roles instead of six thin ones had no control that said so — and every
#: run wrote the source's own role count.
#:
#: `min`/`max` are the values a person may SAVE, not a promise about content:
#: `projects` may go to zero (the section is then omitted, not faked), while
#: skills and experience keep at least one entry because a skills block with no
#: group and a work history with no role are not shorter documents, they are
#: different ones. `None` (absent, null, or an invalid value) is DYNAMIC — the
#: planner, the writer and measured space decide, and nothing here caps them. A
#: cap is therefore always OPT-IN: an account that never touches these controls
#: gets exactly the output it got before this feature existed.
ENTRY_LIMITS: list[dict[str, Any]] = [
    {"key": "skills", "label": "Skill groups", "min": 1, "max": 8},
    {"key": "experience", "label": "Work roles", "min": 1, "max": 8},
    {"key": "projects", "label": "Projects", "min": 0, "max": 8},
]

ENTRY_LIMIT_BY_KEY: dict[str, dict[str, Any]] = {spec["key"]: spec for spec in ENTRY_LIMITS}


#: THE LINE UNDER THE NAME. `written` is the tailoring run's own line — the
#: posting's role plus the few skills from the source resume that matter most
#: to it ("Data Engineer | Python · Spark · AWS") — so a reader learns the stack
#: before the first bullet. `job_title` is the role alone, `custom` the user's
#: own fixed line, `none` no line at all.
HEADLINE_MODES = ("written", "job_title", "skills_only", "custom", "none")
DEFAULT_HEADLINE_MODE = "written"
TAILORING_MODES = ("strict", "extended")

#: The sections whose entries carry a headline line under their title: the
#: stack, scope or domain of that job or project, written per posting. On by
#: default; each section can be switched off on its own.
ENTRY_HEADLINE_SECTIONS: list[dict[str, str]] = [
    {"key": "experience", "label": "Under each job"},
    {"key": "projects", "label": "Under each project"},
]
ENTRY_HEADLINE_KEYS = [spec["key"] for spec in ENTRY_HEADLINE_SECTIONS]


LAYOUT_DEFAULTS: dict[str, float] = {
    "font_size_pt": DEFAULT_FONT_SIZE_PT,
    "margin_vertical_in": DEFAULT_MARGIN_IN,
    "margin_horizontal_in": DEFAULT_MARGIN_IN,
    "line_spacing": DEFAULT_LINE_SPACING,
}
LAYOUT_BOUNDS: dict[str, tuple[float, float, float]] = {
    "font_size_pt": (MIN_FONT_SIZE_PT, MAX_FONT_SIZE_PT, 0.25),
    "margin_vertical_in": (MIN_MARGIN_IN, MAX_MARGIN_IN, 0.01),
    "margin_horizontal_in": (MIN_MARGIN_IN, MAX_MARGIN_IN, 0.01),
    "line_spacing": (MIN_LINE_SPACING, MAX_LINE_SPACING, 0.01),
}

#: The four saved typography controls, in the order the settings page draws
#: them. THEIR NUMBERS ARE SERVED, NOT COPIED: `_normalized_layout` clamps to
#: `LAYOUT_BOUNDS`, so a control range invented in the browser would let the
#: reader pick a value the document never uses. `layout_vocabulary()` joins
#: these labels to the one tuple that both the slider and the clamp read.
LAYOUT_CONTROLS: list[dict[str, str]] = [
    {"key": "font_size_pt", "label": "Text size", "suffix": "pt"},
    {"key": "margin_vertical_in", "label": "Top/bottom margin", "suffix": "in"},
    {"key": "margin_horizontal_in", "label": "Left/right margin", "suffix": "in"},
    {"key": "line_spacing", "label": "Line spacing", "suffix": "×"},
]


def _normalized_layout(raw: Any) -> dict[str, float]:
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, float] = {}
    for key, (minimum, maximum, quantum) in LAYOUT_BOUNDS.items():
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        number = float(value)
        if not math.isfinite(number):
            continue
        number = min(maximum, max(minimum, number))
        clean[key] = round(round(number / quantum) * quantum, 2 if quantum < 0.25 else 2)
    return clean


def _entry_cap(section: dict[str, Any]) -> int | None:
    """The stored cap on a normalized section, or None when dynamic.

    Only a REAL int counts. `True`/`False` are ints in Python and would sail
    through a naive comparison (and `False == 0` would silently mean "omit
    projects"), so booleans are rejected explicitly. Strings and floats are
    rejected too: a value the browser sent as "3" or 3.0 is not an answer the
    server is willing to guess at, and guessing is how a control ends up doing
    something the reader never asked for.
    """

    value = section.get("max_entries")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _normalized_max_entries(key: str, raw: Any) -> int | None:
    """The cap to STORE for `key`, or None for dynamic.

    Invalid values (strings, floats, booleans, objects) are ignored — the same
    rule `_normalized_layout` applies to typography. Numeric values outside the
    offered range are CLAMPED to it rather than refused: a saved preference must
    never fail a save, and 40 projects honestly means "as many as this section
    can hold", which is the offered maximum. The clamp and the served `min`/`max`
    come from one tuple (`ENTRY_LIMITS`), so a control the browser draws and the
    value the server stores can never disagree.
    """

    spec = ENTRY_LIMIT_BY_KEY.get(key)
    if spec is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return min(int(spec["max"]), max(int(spec["min"]), raw))


def selected_layout(shape: Any) -> dict[str, float]:
    """Return a complete, bounded copy of the user's saved layout choices.

    Missing and legacy fields independently use the renderer's defaults. This
    function never infers typography from section visibility and never mutates
    the supplied shape.
    """
    normalized = normalize(shape)
    return {**LAYOUT_DEFAULTS, **normalized.get("layout", {})}


def default_shape() -> dict[str, Any]:

    return {
        "mode": "",
        "max_pages": 1,
        "sections": [
            {"key": section["key"], "enabled": True, "depth": DEFAULT_DEPTH, "max_entries": None}
            for section in SECTIONS
        ],
        "layout": {},
        "tailoring_mode": "strict",
        "exact_bullets": {"experience": None, "projects": None},
        # Independent of auto/custom section layout. An account that saved a
        # mode keeps it; one that never chose gets the written line.
        "headline_mode": DEFAULT_HEADLINE_MODE,
        "custom_headline": "",
        "entry_headlines": {key: True for key in ENTRY_HEADLINE_KEYS},
    }


def headline_for(shape: Any, job_title: str) -> str:
    """The exact line below the name, from the run's frozen shape.

    In `written` mode this is the fallback — the role alone — for when the
    run could not write a checked line of its own. In `skills_only` mode no
    source-backed skills means no line, never an unwanted role title.
    """
    saved = normalize(shape)
    if saved["headline_mode"] in {"none", "skills_only"}:
        return ""
    if saved["headline_mode"] == "custom":
        return saved["custom_headline"]
    return job_title


def writes_name_headline(shape: Any) -> bool:
    return normalize(shape)["headline_mode"] in {"written", "skills_only"}


def entry_headlines_on(shape: Any, key: str) -> bool:
    """Does this section's entries get a headline line under their title?"""
    return bool(normalize(shape)["entry_headlines"].get(key, False))


def normalize(raw: Any) -> dict[str, Any]:

    shape = default_shape()
    if not isinstance(raw, dict):
        return shape

    mode = str(raw.get("mode") or "").strip().lower()
    shape["mode"] = mode if mode in MODES else ""

    try:
        pages = int(raw.get("max_pages") or 1)
    except (TypeError, ValueError):
        pages = 1
    shape["max_pages"] = pages if pages in {choice["value"] for choice in PAGE_CHOICES} else 1
    shape["layout"] = _normalized_layout(raw.get("layout"))
    tailoring_mode = raw.get("tailoring_mode")
    if tailoring_mode in TAILORING_MODES:
        shape["tailoring_mode"] = tailoring_mode
    exact = raw.get("exact_bullets")
    if isinstance(exact, dict):
        for key in ("experience", "projects"):
            value = exact.get(key)
            if type(value) is int and 1 <= value <= 7:
                shape["exact_bullets"][key] = value
    mode = raw.get("headline_mode")
    if mode in HEADLINE_MODES:
        shape["headline_mode"] = mode
    entry_headlines = raw.get("entry_headlines")
    if isinstance(entry_headlines, dict):
        for key in ENTRY_HEADLINE_KEYS:
            if isinstance(entry_headlines.get(key), bool):
                shape["entry_headlines"][key] = entry_headlines[key]
    headline = raw.get("custom_headline")
    if isinstance(headline, str):
        shape["custom_headline"] = " ".join(headline.split())[:80].strip()

    stored = raw.get("sections")
    if not isinstance(stored, list):
        return shape

    by_key: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for entry in stored:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("key") or "").strip().lower()
        if key not in SECTION_KEYS or key in by_key:
            continue
        depth = str(entry.get("depth") or DEFAULT_DEPTH).strip().lower()
        by_key[key] = {
            "key": key,
            "enabled": bool(entry.get("enabled", True)) or key in REQUIRED_SECTIONS,
            "depth": depth if depth in DEPTHS else DEFAULT_DEPTH,
            "max_entries": _normalized_max_entries(key, entry.get("max_entries")),
        }
        order.append(key)

    for key in SECTION_KEYS:
        if key not in by_key:
            by_key[key] = {"key": key, "enabled": True, "depth": DEFAULT_DEPTH, "max_entries": None}
            order.append(key)

    shape["sections"] = [by_key[key] for key in order]
    return shape


def is_chosen(raw: Any) -> bool:

    return normalize(raw)["mode"] in MODES


def is_custom(raw: Any) -> bool:
    return normalize(raw)["mode"] == "custom"


def tailoring_mode_setting_key(user_id: int) -> str:
    return f"resume-tailoring-mode:{user_id}"


def admin_tailoring_mode(db, user_id: int) -> str:
    """An explicit operator grant is required for Extended, even on legacy rows."""
    from app.models.tables import AdminSetting

    grant = db.get(AdminSetting, tailoring_mode_setting_key(user_id))
    value = (grant.value or {}).get("tailoring_mode") if grant else None
    return value if value in TAILORING_MODES else "strict"


def load(db, user_id: int) -> dict[str, Any]:
    from app.models.tables import UserSettings

    row = db.get(UserSettings, user_id)
    shape = normalize(getattr(row, "resume_shape", None) if row else None)
    shape["tailoring_mode"] = admin_tailoring_mode(db, user_id)
    return shape


def authorized_for_user(db, user_id: int, supplied: Any = None) -> dict[str, Any]:
    """Freeze caller layout with the operator-owned mode, never caller mode."""
    saved = load(db, user_id)
    requested = supplied if isinstance(supplied, dict) and supplied else saved
    frozen = normalize(requested)
    frozen["tailoring_mode"] = saved["tailoring_mode"]
    return frozen


def for_run(run_input: Any, result: Any = None) -> dict[str, Any]:
    """The shape a RUN was queued with. Never the account's current settings.

    `AgentRun.input["resume_shape"]` is frozen at enqueue time, so a download
    or a run description reads this snapshot instead of `load()`: opening a
    finished resume and finding it re-fit to settings chosen after it was
    written is the account speaking for a document it never saw. Reading the
    run's own work order is what makes the document stable.

    A run queued before the snapshot existed has none. It falls back to the
    published defaults, and to `page_budget` on the run's OWN stored result
    when that result recorded one — a run may remember its own budget; it is
    the account's later edit that may not answer for it.
    """

    snapshot = run_input.get("resume_shape") if isinstance(run_input, dict) else None
    if isinstance(snapshot, dict) and snapshot:
        return normalize(snapshot)

    shape = default_shape()
    legacy = result.get("page_budget") if isinstance(result, dict) else None
    if isinstance(legacy, int) and not isinstance(legacy, bool) and legacy in {
        choice["value"] for choice in PAGE_CHOICES
    }:
        # `max_pages()` reads the budget off a CHOSEN shape; the mode is what
        # says the number is an answer rather than the placeholder one.
        shape["mode"] = "custom"
        shape["max_pages"] = int(legacy)
    return shape


# ── What the rest of the pipeline asks this module ───────────────────────────


def _zero_capped(section: dict[str, Any]) -> bool:
    """Is this section's explicit entry cap an instruction to omit it?

    `projects` is the only section whose offered range reaches zero, and zero
    projects is an answer, not an empty list: the heading must not print with
    nothing under it. Derived from the cap rather than written back into
    `enabled`, because the two are different statements — a person who switches
    Projects off and a person who asks for zero projects both get no Projects
    section, but only one of them switched the section off, and re-reading the
    saved shape should say which.
    """

    return _entry_cap(section) == 0


def enabled_section_keys(shape: dict[str, Any]) -> list[str]:

    if shape.get("mode") != "custom":
        return []
    return [s["key"] for s in shape["sections"] if s["enabled"] and not _zero_capped(s)]


def hidden_section_keys(shape: dict[str, Any]) -> list[str]:
    if shape.get("mode") != "custom":
        return []
    return [s["key"] for s in shape["sections"] if not s["enabled"] or _zero_capped(s)]


def depth_of(shape: dict[str, Any], key: str) -> str:
    for section in shape.get("sections") or []:
        if section["key"] == key:
            return section["depth"]
    return DEFAULT_DEPTH


def budget(shape: dict[str, Any], key: str, field: str) -> int:

    if shape.get("mode") != "custom":
        return int(AUTO_BUDGETS[field])
    return int(DEPTHS[depth_of(shape, key)][field])


def target(shape: dict[str, Any], key: str, field: str) -> int:
    """The bullet count to aim at; `budget` is the most an entry may carry."""

    if shape.get("mode") != "custom":
        return int(AUTO_TARGETS.get(field, AUTO_BUDGETS[field]))
    return int(DEPTHS[depth_of(shape, key)][field])


def max_pages(shape: dict[str, Any]) -> int:
    """The page budget every stage writes and fits to.

    THE USER'S IN BOTH MODES. Auto mode hands the writer the choice of
    sections and depth; it was also silently forcing one page, so a person
    with a two-page history who picked "let the writer decide" could not get
    a second page without also taking on every section control. Length is
    not a section decision. Unchosen (no mode yet) stays one page.
    """

    return int(shape["max_pages"]) if is_chosen(shape) else 1


def max_entries(shape: Any, key: str) -> int | None:
    """The user's explicit entry cap for a section, or None for dynamic.

    This is the BETWEEN-ENTRY control: how many skill groups, work roles or
    projects may appear. `None` means nobody said, and what the planner, the
    writer and the measured page decide stands.

    CUSTOM ONLY, and that is the whole feature. Auto mode is "let the writer
    decide": honouring a count a person saved while in custom would make the
    one mode that promises no quotas the one mode with hidden ones. The stored
    numbers survive a switch to auto and are honoured again on the way back,
    which is why this resolves the cap at CALL time instead of erasing it at
    save time.

    Accepts raw or normalized shapes: the value is read through `normalize`,
    so a legacy shape with no `max_entries` yields None and a hand-written one
    with `"3"` yields None rather than a guess.
    """

    normalized = normalize(shape)
    if normalized.get("mode") != "custom":
        return None
    for section in normalized.get("sections") or []:
        if section.get("key") == key:
            return _entry_cap(section)
    return None


def entry_limit_vocabulary() -> list[dict[str, Any]]:
    """The offered entry counts, with the bounds the server stores by.

    `min`/`max` come from `ENTRY_LIMITS` — the same tuple
    `_normalized_max_entries` clamps to — so the control the browser draws and
    the value the server persists can never disagree. There is no `default`:
    the dynamic state is expressed by `max_entries: null`, not by a number, and
    a served default would invite a client to fill it in and silently turn an
    opt-in feature on for everyone.
    """

    return [dict(spec) for spec in ENTRY_LIMITS]


def layout_vocabulary() -> list[dict[str, Any]]:
    """The saved typography controls, with the bounds the server enforces.

    `min`/`max`/`step` come from `LAYOUT_BOUNDS` — the same tuple
    `_normalized_layout` clamps to — and `default` from `LAYOUT_DEFAULTS`, so
    the settings page can show the reader what an unset field will actually
    render at instead of guessing at a default of its own.
    """

    out: list[dict[str, Any]] = []
    for control in LAYOUT_CONTROLS:
        minimum, maximum, quantum = LAYOUT_BOUNDS[control["key"]]
        out.append({
            **control,
            "min": minimum,
            "max": maximum,
            "step": quantum,
            "default": LAYOUT_DEFAULTS[control["key"]],
        })
    return out


def vocabulary() -> dict[str, Any]:

    return {
        "sections": SECTIONS,
        "depths": [
            {"value": key, "label": value["label"], "hint": value["hint"]}
            for key, value in DEPTHS.items()
        ],
        "pages": PAGE_CHOICES,
        "layout": layout_vocabulary(),
        "entry_limits": entry_limit_vocabulary(),
        "entry_headlines": [dict(spec) for spec in ENTRY_HEADLINE_SECTIONS],
        "required_sections": sorted(REQUIRED_SECTIONS),
    }
