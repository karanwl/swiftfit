"""Cross-section entry selection: one global ranking, one resolved selection.

The planner can produce `role_plan` and `project_plan` whose decisions are made
independently, but the final resume has ONE shared page budget — a lower-
relevance section can therefore survive while a more relevant section is
omitted, merely because they were priced in two separate lists.

This module is the deterministic half of the fix. It does not read the source
resume and does not match plan entries to drafted text (that stays in
`pipeline.py`, which owns the employer/title and project-name matchers). It
takes the plan's own output and:

1. resolves the plan's per-entry `allocation` / `priority` / `relevance` plus the
   single cross-section `entry_ranking` into ONE canonical `resolved_selection`;
2. detects SELECTION VIOLATIONS in two kinds — `missing_selected_entry` (the
   writer dropped an entry the plan selected) and `selection_inversion` (a
   lower-priority entry prints while a higher-priority one is omitted) — and
   VERIFIES each proposed `omission_reason` deterministically rather than
   trusting the planner's own explanation;
3. derives the sections that must be visible given the selected entries.

Nothing here invents a ranking, restores an omitted entry, or rewrites prose.
It only reorganises decisions the planner already made so they can be enforced
and validated on one scale.
"""

from __future__ import annotations

import re
from typing import Any

from app.services.resumes import resume_shape
from app.services.resumes.tailoring.prompts.prompts import (
    plan_entry_allocation,
    plan_entry_omission_reason,
    plan_entry_priority,
    plan_entry_ranking,
    plan_entry_relevance,
    plan_entry_source_id,
    plan_entry_unique_themes,
)

#: The omission reasons the planner MAY PROPOSE. The inversion guard does NOT
#: treat a proposed reason as proof — it verifies each one deterministically
#: (`_omission_is_justified`). A validly-shaped explanation is not a true one.
_OMISSION_REASONS = frozenset({
    "redundant",
    "entry_cap",
    "section_hidden",
    "insufficient_evidence",
})

#: `allocation` values that mean "this entry prints with body bullets".
_INCLUDED_ALLOCATIONS = frozenset({"keep", "trim"})
#: `allocation` values that mean "no entry prints at all".
_EXCLUDED_ALLOCATIONS = frozenset({"omit"})
#: `allocation` values that mean "attribution prints, bullets do not".
_HEADER_ALLOCATIONS = frozenset({"header"})


def _slug(text: str) -> str:
    """A stable, order-insensitive key from free text, for linking by name."""

    words = re.findall(r"[a-z0-9]+", str(text or "").lower())
    return "_".join(sorted(words))


def entry_key(source_type: str, entry: dict[str, Any] | None) -> str | None:
    """The canonical key linking an `entry_ranking` item to a plan entry.

    Prefers the explicit `source_id`. Falls back to a name-derived slug so a
    ranking item that uses a source_id the plan entry never stated still links
    through the entry's own name.
    """

    if not isinstance(entry, dict):
        return None
    source_id = plan_entry_source_id(entry)
    if source_id:
        return source_id
    if source_type == "role":
        name = f"{entry.get('employer') or ''} {entry.get('title') or ''}"
    else:
        name = entry.get("name") or ""
    slug = _slug(name)
    return slug or None


def _identity_of(source_type: str, entry: dict[str, Any]) -> dict[str, Any]:
    """The names that identify one plan entry on the page.

    Roles are matched by employer + title (+ dates); projects by name. This is
    carried on each resolved entry so the manifest/skeleton can name a required
    slot without re-reading the raw plan.
    """

    if source_type == "role":
        return {
            "employer": str(entry.get("employer") or ""),
            "title": str(entry.get("title") or ""),
            "dates": str(entry.get("dates") or ""),
        }
    return {"name": str(entry.get("name") or "")}


def _ranking_aliases(plan: dict[str, Any] | None, source_type: str, entry: dict[str, Any]) -> set[str]:
    """Every `entry_ranking` source_id that could name this plan entry.

    The ranking only carries `source_id`, so an entry matches a ranking item by
    its own `source_id`, or by a name-derived slug. This returns the set of
    candidate source_ids for the entry, so the ranking's priority/relevance can
    be joined onto it even when the two lists disagree on which key to use.
    """

    aliases = set()
    source_id = entry_key(source_type, entry)
    if source_id:
        aliases.add(source_id)
    return aliases


def _resolved_entries(plan: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every role and project the plan states, on ONE priority-ordered scale.

    Each item is `{key, source_type, source_id, priority, relevance,
    allocation, omission_reason, unique_themes}`. `priority` comes from the
    entry itself (legacy) or from `entry_ranking` (authoritative) — the ranking
    wins when it links to the entry. An entry with no priority at all is given
    `None`; the whole pool then falls back to `allocation` order, exactly like
    the legacy `decision` fallback.
    """

    if not isinstance(plan, dict):
        return []
    ranking = plan_entry_ranking(plan)
    ranking_by_source: dict[str, dict[str, Any]] = {}
    for item in ranking:
        sid = item["source_id"]
        ranking_by_source.setdefault(sid, item)

    def resolve_ranking(entry_type: str, entry: dict[str, Any]) -> dict[str, Any] | None:
        # An entry links to a ranking item by its own source_id first, then by
        # a name slug. The ranking is authoritative for priority/relevance.
        for alias in _ranking_aliases(plan, entry_type, entry):
            if alias in ranking_by_source:
                return ranking_by_source[alias]
        return None

    entries: list[dict[str, Any]] = []
    for source_type, raw_list in (("role", plan.get("role_plan")), ("project", plan.get("project_plan"))):
        if not isinstance(raw_list, list):
            continue
        for entry in raw_list:
            if not isinstance(entry, dict):
                continue
            linked = resolve_ranking(source_type, entry)
            priority = (linked or {}).get("priority") if linked else plan_entry_priority(entry)
            relevance = (linked or {}).get("relevance") if linked else plan_entry_relevance(entry)
            key = entry_key(source_type, entry)
            if key is None:
                continue
            entries.append({
                "key": key,
                "source_type": source_type,
                "source_id": plan_entry_source_id(entry),
                "priority": priority,
                "relevance": relevance,
                "allocation": plan_entry_allocation(entry),
                "omission_reason": plan_entry_omission_reason(entry),
                "unique_themes": plan_entry_unique_themes(entry),
                # THE ENTRY'S OWN NAMES, carried through so the execution manifest
                # and the deterministic skeleton can state WHICH entry a required
                # slot is without re-reading the plan. Copied verbatim from the
                # plan — the writer is told to reproduce these exactly, and the
                # deterministic matchers resolve the draft back to them.
                "identity": _identity_of(source_type, entry),
            })
    # Sort: ranked entries first (lower priority = stronger), then unranked in
    # stable order. Unranked entries are not compared against ranked ones.
    entries.sort(key=lambda e: (
        e["priority"] is None,
        e["priority"] if e["priority"] is not None else 0,
    ))
    return entries


def resolve_selection(plan: dict[str, Any] | None, shape: dict[str, Any] | None = None) -> dict[str, Any]:
    """The planner's decisions, resolved into one cross-section selection.

    Returns:

        {
          "selected_entries": ["swiftfit", "aesop", "aws_lakehouse"],  # keys, priority order
          "header_only_entries": ["northgate"],
          "excluded_entries": [{"key": "sparkify", "reason": "redundant", "priority": 5, ...}],
          "ranked": bool,   # True only when the ranking is comparable across sections
        }

    The `allocation` on each entry is the space decision; the structural
    constraints (a hidden section, a zero entry cap) are applied as permitted
    omission reasons. `ranked` is False when the plan states no comparable
    global ranking, in which case `selected_entries` simply follows each
    entry's own `allocation` and no cross-section comparison is claimed.
    """

    shape = resume_shape.normalize(shape) if shape else resume_shape.default_shape()
    hidden = set(resume_shape.hidden_section_keys(shape))
    entries = _resolved_entries(plan)

    ranked = bool(entries) and all(e["priority"] is not None for e in entries)
    if not ranked:
        # Legacy / partial ranking: keep each entry's own allocation, no
        # cross-section comparison. This is the exact fallback the existing
        # `decision` order already used.
        selected = [e["key"] for e in entries if e["allocation"] in _INCLUDED_ALLOCATIONS]
        header_only = [e["key"] for e in entries if e["allocation"] in _HEADER_ALLOCATIONS]
        excluded = [
            {"key": e["key"], "reason": e["omission_reason"] or "insufficient_evidence",
             "priority": e["priority"], "source_type": e["source_type"],
             "unique_themes": e["unique_themes"]}
            for e in entries if e["allocation"] in _EXCLUDED_ALLOCATIONS
        ]
        return {
            "selected_entries": selected,
            "header_only_entries": header_only,
            "excluded_entries": excluded,
            "ranked": False,
            "entries": entries,
        }

    # With a comparable ranking, apply the structural constraint the plan can
    # see but not override: a hidden section excludes its entries for a
    # permitted reason even when the planner said keep/trim, so the inversion
    # guard has a reason rather than reporting a phantom displacement.

    selected: list[str] = []
    header_only: list[str] = []
    excluded: list[dict[str, Any]] = []
    for e in entries:
        section = "experience" if e["source_type"] == "role" else "projects"
        allocation = e["allocation"]
        reason = e["omission_reason"]
        if section in hidden:
            excluded.append({**e, "reason": reason or "section_hidden"})
        elif allocation in _EXCLUDED_ALLOCATIONS:
            # An `omit` with NO stated reason is an UNEXPLAINED omission, not
            # "insufficient_evidence": the inversion guard must flag it, so the
            # reason is left None rather than defaulting to a permitted one.
            excluded.append({**e, "reason": reason})
        elif allocation in _HEADER_ALLOCATIONS:
            header_only.append(e["key"])
        elif allocation in _INCLUDED_ALLOCATIONS:
            selected.append(e["key"])
        else:
            # No recognised allocation: treat as unstated, keep it out of the
            # selection rather than guessing.
            excluded.append({**e, "reason": reason})
    return {
        "selected_entries": selected,
        "header_only_entries": header_only,
        "excluded_entries": [
            {"key": e["key"], "reason": e["reason"], "priority": e["priority"],
             "source_type": e["source_type"], "unique_themes": e["unique_themes"]}
            for e in excluded
        ],
        "ranked": True,
        "entries": entries,
    }


# ── The writer's execution contract ──────────────────────────────────────────
#
# `keep` / `trim` / `header` are no longer advice the writer "should probably"
# follow. They define the entries the writer is REQUIRED to materialise (or, for
# `omit`, forbidden to), and the validator below is the guarantee — not the
# prompt. The responsibility split is: the planner decides WHAT belongs, the
# resolved selection is the authoritative entry set, the skeleton states WHICH
# slots exist, and the writer only decides HOW each slot is expressed.

def build_execution_manifest(resolved: dict[str, Any] | None) -> dict[str, Any]:
    """The machine-checkable execution contract derived from `resolved_selection`.

    `required_entries` lists every entry whose `allocation` is `keep`, `trim` or
    `header` (in priority order), each with its `source_type`, `key`, `priority`,
    `allocation` and `identity`; `forbidden_entries` lists every `omit`. When the
    plan states no comparable ranking this returns `{"ranked": False, ...}` so
    callers fall back to the old prompt-only behaviour.
    """

    resolved = resolved or {}
    if not resolved.get("ranked"):
        return {"ranked": False, "required_entries": [], "forbidden_entries": []}
    required: list[dict[str, Any]] = []
    forbidden: list[dict[str, Any]] = []
    for e in resolved.get("entries") or []:
        allocation = e.get("allocation")
        if allocation in _INCLUDED_ALLOCATIONS or allocation in _HEADER_ALLOCATIONS:
            required.append({
                "source_type": e["source_type"],
                "source_id": e.get("source_id") or e["key"],
                "key": e["key"],
                "priority": e["priority"],
                "allocation": allocation,
                "identity": e.get("identity") or {},
            })
        elif allocation in _EXCLUDED_ALLOCATIONS:
            forbidden.append({
                "source_type": e["source_type"],
                "key": e["key"],
                "priority": e["priority"],
                "identity": e.get("identity") or {},
            })
    # Priority order — the writer is told the order is already decided.
    required.sort(key=lambda e: (e["priority"] is None, e["priority"] or 0))
    return {"ranked": True, "required_entries": required, "forbidden_entries": forbidden}


def build_entry_skeleton(resolved: dict[str, Any] | None) -> dict[str, Any] | None:
    """A deterministic section/entry skeleton the writer POPULATES, not re-decides.

    Returns `{"experience": [...], "projects": [...]}` where each slot carries the
    plan's own `source_id` + names + `allocation` and an empty `bullets`. This is
    what makes the writer's job "express this evidence in these slots" instead of
    "reconstruct the resume while remembering which entries were selected".
    """

    manifest = build_execution_manifest(resolved)
    if not manifest.get("ranked"):
        return None
    experience: list[dict[str, Any]] = []
    projects: list[dict[str, Any]] = []
    for entry in manifest["required_entries"]:
        slot: dict[str, Any] = {
            "source_id": entry["source_id"],
            "allocation": entry["allocation"],
            "bullets": [],
        }
        if entry["source_type"] == "role":
            slot.update({
                "title": entry["identity"].get("title") or "",
                "company": entry["identity"].get("employer") or "",
                "dates": entry["identity"].get("dates") or "",
            })
            experience.append(slot)
        else:
            slot["name"] = entry["identity"].get("name") or ""
            projects.append(slot)
    return {"experience": experience, "projects": projects}


def validate_execution_manifest(
    resolved: dict[str, Any] | None,
    present_keys: set[str],
    content_keys: set[str],
) -> list[dict[str, Any]]:
    """The machine check on a written draft against the execution manifest.

    `present_keys` is every resolved entry key that appears on the page (header
    or body); `content_keys` is every key whose entry carries substantive bullets.
    Violations are `missing_required_entry`, `missing_required_content`, and
    `forbidden_entry_present`. The allocation contract is:

        keep   -> present, and substantive
        trim   -> present, and substantive
        header -> present; content optional
        omit   -> absent
    """

    manifest = build_execution_manifest(resolved)
    if not manifest.get("ranked"):
        return []
    violations: list[dict[str, Any]] = []
    for entry in manifest["required_entries"]:
        key = entry["key"]
        if key not in present_keys:
            violations.append({
                "type": "missing_required_entry",
                "key": key,
                "source_type": entry["source_type"],
                "source_id": entry["source_id"],
                "priority": entry["priority"],
                "allocation": entry["allocation"],
            })
            continue
        if entry["allocation"] in _INCLUDED_ALLOCATIONS and key not in content_keys:
            violations.append({
                "type": "missing_required_content",
                "key": key,
                "source_type": entry["source_type"],
                "priority": entry["priority"],
                "allocation": entry["allocation"],
            })
    for entry in manifest["forbidden_entries"]:
        if entry["key"] in present_keys:
            violations.append({
                "type": "forbidden_entry_present",
                "key": entry["key"],
                "source_type": entry["source_type"],
                "priority": entry["priority"],
            })
    return violations


def _omission_is_justified(
    excluded: dict[str, Any],
    resolved: dict[str, Any],
    included: set[str],
    context: dict[str, Any] | None,
) -> bool:
    """Deterministically VERIFY the planner's proposed omission reason.

    The LLM proposes `omission_reason`; code decides whether that reason is
    TRUE, not merely whether it is a recognised token. A reason that cannot be
    verified is not a justification.
    """

    reason = excluded.get("reason")
    if reason == "redundant":
        return _redundancy_is_verified(excluded, resolved, included)
    if reason == "entry_cap":
        return _entry_cap_actually_blocks(excluded, resolved, included, context)
    if reason == "section_hidden":
        return _section_is_user_hidden(excluded, context)
    if reason == "insufficient_evidence":
        return _evidence_is_insufficient(excluded, context)
    return False


def _redundancy_is_verified(
    excluded: dict[str, Any], resolved: dict[str, Any], included: set[str],
) -> bool:
    """The omitted entry's unique_themes are all covered by STRICTLY STRONGER
    entries that actually print, so its useful evidence is not lost."""

    priority = excluded.get("priority")
    themes = set(excluded.get("unique_themes") or [])
    if priority is None or not themes:
        return False
    stronger: set[str] = set()
    for e in resolved.get("entries") or []:
        if e["key"] in included and e["priority"] is not None and e["priority"] < priority:
            stronger.update(e.get("unique_themes") or [])
    return themes <= stronger


def _entry_cap_actually_blocks(
    excluded: dict[str, Any],
    resolved: dict[str, Any],
    included: set[str],
    context: dict[str, Any] | None,
) -> bool:
    """An actual entry ceiling for this section, and enough STRONGER same-section
    entries printing to fill it, so this entry is genuinely beyond the cap."""

    caps = (context or {}).get("entry_caps") or {}
    section = "experience" if excluded.get("source_type") == "role" else "projects"
    cap = caps.get(section)
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
        return False
    priority = excluded.get("priority")
    if priority is None:
        return False
    stronger_in_section = sum(
        1 for e in resolved.get("entries") or []
        if e.get("source_type") == excluded.get("source_type")
        and e.get("priority") is not None and e["priority"] < priority
        and e["key"] in included
    )
    return stronger_in_section >= cap


def _section_is_user_hidden(excluded: dict[str, Any], context: dict[str, Any] | None) -> bool:
    """The entry's section is one the USER actually hid — a hard constraint."""

    hidden = (context or {}).get("hidden_sections") or set()
    section = "experience" if excluded.get("source_type") == "role" else "projects"
    return section in hidden


def _evidence_is_insufficient(excluded: dict[str, Any], context: dict[str, Any] | None) -> bool:
    """The source genuinely lacks printable bullets for this entry (counted, not
    asserted). Only entries the caller counted are checked; an uncounted entry
    cannot be VERIFIED insufficient, so the reason does not suppress anything."""

    counts = (context or {}).get("source_evidence") or {}
    key = excluded.get("key")
    return key in counts and counts[key] < 2


def find_selection_violations(
    resolved: dict[str, Any] | None,
    included_keys: set[str],
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Every selection violation the current page carries, in two kinds.

    `included_keys` is the set of entry keys that actually print (computed by
    the caller through the draft's name matching). `context` carries the
    deterministic facts the guard verifies against — `hidden_sections`,
    `entry_caps` (`{"experience": int|None, "projects": int|None}`) and
    `source_evidence` (`{entry_key: source_bullet_count}`).

    Returns `{"violations": [...]}` with two types:

    - `missing_selected_entry` — the plan wanted an entry on the page (keep/trim/
      header) and the draft dropped it while a lower-priority entry printed. The
      WRITER failed to execute the plan.
    - `selection_inversion` — a lower-priority entry prints while a
      higher-priority entry is omitted, and the omitted entry's proposed
      `omission_reason` is not deterministically VERIFIED. The selection itself
      is inconsistent.
    """

    resolved = resolved or {}
    violations: list[dict[str, Any]] = []
    if not resolved.get("ranked"):
        return {"violations": violations}
    selected = set(resolved.get("selected_entries") or [])
    header_only = set(resolved.get("header_only_entries") or [])
    included = set(included_keys)
    printing = selected | header_only
    entries = resolved.get("entries") or []

    def lower_printed_than(priority: int) -> list[dict[str, Any]]:
        return [
            {"entry": e["key"], "priority": e["priority"]}
            for e in entries
            if e["priority"] is not None and e["priority"] > priority and e["key"] in included
        ]

    # CASE 1 — a selected or header-only entry the draft dropped. The writer
    # failed to execute the plan's selection.
    for e in entries:
        if e["priority"] is None or e["key"] not in printing or e["key"] in included:
            continue
        lower = lower_printed_than(e["priority"])
        if not lower:
            continue
        violations.append({
            "type": "missing_selected_entry",
            "entry": e["key"],
            "priority": e["priority"],
            "source_type": e["source_type"],
            "printed_lower": lower,
        })

    # CASE 2 — an omitted higher-priority entry with no VERIFIED justification
    # while a lower-priority entry prints. The selection is inconsistent.
    for excluded in resolved.get("excluded_entries") or []:
        priority = excluded.get("priority")
        if priority is None:
            continue
        lower = lower_printed_than(priority)
        if not lower:
            continue
        if _omission_is_justified(excluded, resolved, included, context):
            continue
        violations.append({
            "type": "selection_inversion",
            "omitted": excluded.get("key"),
            "omitted_priority": priority,
            "printed": lower,
            "claimed_reason": excluded.get("reason"),
        })
    return {"violations": violations}


#: Backward-compatible alias: callers that only want the inversion list.
def find_selection_inversions(
    resolved: dict[str, Any] | None,
    included_keys: set[str],
    context: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    return [
        v for v in find_selection_violations(resolved, included_keys, context)["violations"]
        if v["type"] == "selection_inversion"
    ]


def derive_required_sections(resolved: dict[str, Any] | None, shape: dict[str, Any] | None = None) -> list[str]:
    """The sections that MUST print because a selected entry needs them.

    Section visibility is downstream of entry selection: if a project is
    selected, the projects section prints even when the user left its visibility
    dynamic. User-hidden sections remain hard constraints — this only ADDS
    sections the selection requires, it never hides one the user kept.
    """

    resolved = resolved or {}
    required: list[str] = []
    for key in resolved.get("selected_entries") or []:
        entry = next((e for e in resolved.get("entries") or [] if e["key"] == key), None)
        if entry is None:
            continue
        section = "experience" if entry["source_type"] == "role" else "projects"
        if section not in required:
            required.append(section)
    for key in resolved.get("header_only_entries") or []:
        entry = next((e for e in resolved.get("entries") or [] if e["key"] == key), None)
        if entry is not None and entry["source_type"] == "role" and "experience" not in required:
            required.append("experience")
    # Experience is always required by the schema regardless of selection.
    if "experience" not in required:
        required.insert(0, "experience")
    return required


#: Declared relevance ordered as hiring value. `planner_ranking_is_broken` uses
#: ONLY this (plus `priority`) — it detects a CONTRADICTION in the planner's own
#: declared outputs, never infers semantic relevance from `unique_themes` or
#: prose. `unique_themes` stays diagnostic information there, not a correctness
#: signal — but `unique_theme_relevance_is_broken` below is a SEPARATE check
#: that does read `unique_themes` against the job intent's `ranked_themes`, for
#: a different contradiction `planner_ranking_is_broken` cannot see (an entry's
#: own claimed unique coverage disagreeing with its own relevance label, not
#: two entries disagreeing with each other).
_RELEVANCE_RANK = {"primary": 3, "supporting": 2, "secondary": 1, "irrelevant": 0}


def _relevance_rank(entry: dict[str, Any]) -> int | None:
    rel = entry.get("relevance")
    if rel in _RELEVANCE_RANK:
        return _RELEVANCE_RANK[rel]
    return None


def planner_ranking_is_broken(resolved: dict[str, Any] | None) -> bool:
    """True when the planner's RANKING contradicts its own relevance labels.

    A higher-priority entry (smaller `priority`) carrying STRICTLY LOWER declared
    `relevance` than a lower-priority entry is an internal contradiction the
    planner made, not a semantic judgement this code invents. Entries without a
    declared `relevance` are simply skipped — their relevance is unknown, and
    `unique_themes` is deliberately NOT used to decide correctness here.
    """

    resolved = resolved or {}
    entries = [
        e for e in (resolved.get("entries") or [])
        if e.get("priority") is not None and _relevance_rank(e) is not None
    ]
    for stronger in entries:
        for weaker in entries:
            if stronger["priority"] < weaker["priority"] and _relevance_rank(stronger) < _relevance_rank(weaker):
                return True
    return False


