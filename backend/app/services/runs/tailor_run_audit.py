"""Selection & Allocation audit for one tailoring run — read-only, deterministic.

WHAT THIS IS. The admin console's tailoring panel (`GET /api/admin/tailor-runs/
{run_id}`) returns a run's persisted artifacts. This module derives, from those
same rows and nothing else, the chain an operator needs to judge a resume's
space allocation:

    JD -> source evidence -> planner ranking -> resolved selection
       -> writer draft -> surgical repair -> post-polish -> final allocation

No model is called, nothing is written, and no pipeline decision is re-made.
Every value is either READ from a persisted artifact or COUNTED from a
persisted resume. A stage whose artifact is absent is reported `unavailable`;
an entry whose identity cannot be resolved without guessing is `unknown`.

WHY SOME CODE IS PORTED. Tailoring runs in the web service (Agentic_resume
Backend); this service only reads the shared tables and cannot import the
Backend package. The deterministic helpers below are copies of the Backend's
own functions, SAME SEMANTICS, so the admin view never applies rules of its
own to the pipeline's decisions:

    plan_entry_* accessors            app/resume_tailor/prompts.py
    entry_key / _resolved_entries /
    resolve_selection / build_execution_manifest /
    validate_execution_manifest /
    _omission_is_justified (+ checks)  app/resume_tailor/selection.py
    _role_key / _role_dates_agree /
    _role_match_score / _project_match_score /
    one-to-one assignment             app/resume_tailor/pipeline.py
    _source_projects                  app/resume_tailor/prompts.py
    hidden sections / entry caps      app/services/resume_shape.py

Ported at Backend commit 260a173. `resolve_selection` is used ONLY when a run
persisted no `resolved_selection` (neither the artifact nor the copy embedded
in `positioning_plan`); a persisted selection is always read as stored.

The one addition over the Backend's matcher is AMBIGUITY DETECTION: where the
pipeline breaks a tie by plan order, this view refuses to — an entry that ties
for a page item is shown `unknown` rather than silently mapped.
"""

from __future__ import annotations

import re
from typing import Any

# ── Constants ────────────────────────────────────────────────────────────────

#: A weaker entry receiving at least this multiple of a stronger entry's final
#: words is an allocation-inversion / trim-over-keep review flag. FIXED for this
#: implementation; not tuned from benchmark results.
ALLOCATION_RATIO_THRESHOLD = 1.5

#: What `final_word_count` counts, stated so the panel can print it verbatim.
WORD_COUNT_FIELDS = (
    "Words in the entry's printed bullets only (role: experience[].bullets; project: "
    "projects items[].bullets). Title, company, dates, location, subtitle and project "
    "name are NOT counted. A word is a whitespace-separated token containing at least "
    "one letter or digit, after removing markdown bold markers (**)."
)

_RELEVANCE_VALUES = ("primary", "supporting", "secondary", "irrelevant")
_RELEVANCE_RANK = {"primary": 3, "supporting": 2, "secondary": 1, "irrelevant": 0}
_OMISSION_REASONS = frozenset({"redundant", "entry_cap", "section_hidden", "insufficient_evidence"})
_INCLUDED_ALLOCATIONS = frozenset({"keep", "trim"})
_EXCLUDED_ALLOCATIONS = frozenset({"omit"})
_HEADER_ALLOCATIONS = frozenset({"header"})

WRITER_AGENT = "plan_and_write_tailored_resume"

# ── Ported: plan_entry_* accessors (Backend prompts.py) ─────────────────────


def plan_entry_priority(entry: object) -> int | None:
    if not isinstance(entry, dict):
        return None
    value = entry.get("priority")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def plan_entry_unique_themes(entry: object) -> list[str]:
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


def plan_entry_allocation(entry: object) -> str | None:
    if not isinstance(entry, dict):
        return None
    value = entry.get("allocation")
    if not isinstance(value, str) or not value.strip():
        value = entry.get("decision")
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().lower()


def plan_entry_relevance(entry: object) -> str | None:
    if not isinstance(entry, dict):
        return None
    value = entry.get("relevance")
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().lower()
    return normalized if normalized in _RELEVANCE_VALUES else None


def plan_entry_source_id(entry: object) -> str | None:
    if not isinstance(entry, dict):
        return None
    value = entry.get("source_id")
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def plan_entry_omission_reason(entry: object) -> str | None:
    if not isinstance(entry, dict):
        return None
    value = entry.get("omission_reason")
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().lower()
    return normalized if normalized in _OMISSION_REASONS else None


def plan_entry_ranking(plan: object) -> list[dict]:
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


# ── Ported: selection.py ─────────────────────────────────────────────────────


def _slug(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", str(text or "").lower())
    return "_".join(sorted(words))


def entry_key(source_type: str, entry: dict[str, Any] | None) -> str | None:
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
    if source_type == "role":
        return {
            "employer": str(entry.get("employer") or ""),
            "title": str(entry.get("title") or ""),
            "dates": str(entry.get("dates") or ""),
        }
    return {"name": str(entry.get("name") or "")}


def _resolved_entries(plan: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(plan, dict):
        return []
    ranking_by_source: dict[str, dict[str, Any]] = {}
    for item in plan_entry_ranking(plan):
        ranking_by_source.setdefault(item["source_id"], item)

    entries: list[dict[str, Any]] = []
    for source_type, raw_list in (("role", plan.get("role_plan")), ("project", plan.get("project_plan"))):
        if not isinstance(raw_list, list):
            continue
        for entry in raw_list:
            if not isinstance(entry, dict):
                continue
            key = entry_key(source_type, entry)
            linked = ranking_by_source.get(key) if key else None
            priority = linked.get("priority") if linked else plan_entry_priority(entry)
            relevance = linked.get("relevance") if linked else plan_entry_relevance(entry)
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
                "identity": _identity_of(source_type, entry),
            })
    entries.sort(key=lambda e: (e["priority"] is None, e["priority"] if e["priority"] is not None else 0))
    return entries


def resolve_selection(plan: dict[str, Any] | None, hidden_sections: set[str]) -> dict[str, Any]:
    """Backend `selection.resolve_selection`, with the shape's hidden sections
    passed in (the Backend derives them from the same `resume_shape` snapshot)."""

    entries = _resolved_entries(plan)
    ranked = bool(entries) and all(e["priority"] is not None for e in entries)
    if not ranked:
        return {
            "selected_entries": [e["key"] for e in entries if e["allocation"] in _INCLUDED_ALLOCATIONS],
            "header_only_entries": [e["key"] for e in entries if e["allocation"] in _HEADER_ALLOCATIONS],
            "excluded_entries": [
                {"key": e["key"], "reason": e["omission_reason"] or "insufficient_evidence",
                 "priority": e["priority"], "source_type": e["source_type"],
                 "unique_themes": e["unique_themes"]}
                for e in entries if e["allocation"] in _EXCLUDED_ALLOCATIONS
            ],
            "ranked": False,
            "entries": entries,
        }
    selected: list[str] = []
    header_only: list[str] = []
    excluded: list[dict[str, Any]] = []
    for e in entries:
        section = "experience" if e["source_type"] == "role" else "projects"
        allocation = e["allocation"]
        reason = e["omission_reason"]
        if section in hidden_sections:
            excluded.append({**e, "reason": reason or "section_hidden"})
        elif allocation in _EXCLUDED_ALLOCATIONS:
            excluded.append({**e, "reason": reason})
        elif allocation in _HEADER_ALLOCATIONS:
            header_only.append(e["key"])
        elif allocation in _INCLUDED_ALLOCATIONS:
            selected.append(e["key"])
        else:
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


def build_execution_manifest(resolved: dict[str, Any] | None) -> dict[str, Any]:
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
            })
        elif allocation in _EXCLUDED_ALLOCATIONS:
            forbidden.append({"source_type": e["source_type"], "key": e["key"], "priority": e["priority"]})
    required.sort(key=lambda e: (e["priority"] is None, e["priority"] or 0))
    return {"ranked": True, "required_entries": required, "forbidden_entries": forbidden}


def validate_execution_manifest(
    resolved: dict[str, Any] | None, present_keys: set[str], content_keys: set[str],
) -> list[dict[str, Any]]:
    manifest = build_execution_manifest(resolved)
    if not manifest.get("ranked"):
        return []
    violations: list[dict[str, Any]] = []
    for entry in manifest["required_entries"]:
        key = entry["key"]
        if key not in present_keys:
            violations.append({
                "type": "missing_required_entry", "key": key, "source_type": entry["source_type"],
                "source_id": entry["source_id"], "priority": entry["priority"],
                "allocation": entry["allocation"],
            })
            continue
        if entry["allocation"] in _INCLUDED_ALLOCATIONS and key not in content_keys:
            violations.append({
                "type": "missing_required_content", "key": key, "source_type": entry["source_type"],
                "priority": entry["priority"], "allocation": entry["allocation"],
            })
    for entry in manifest["forbidden_entries"]:
        if entry["key"] in present_keys:
            violations.append({
                "type": "forbidden_entry_present", "key": entry["key"],
                "source_type": entry["source_type"], "priority": entry["priority"],
            })
    return violations


def _omission_is_justified(
    excluded: dict[str, Any], resolved: dict[str, Any], included: set[str], context: dict[str, Any],
) -> bool:
    reason = excluded.get("reason")
    if reason == "redundant":
        priority = excluded.get("priority")
        themes = set(excluded.get("unique_themes") or [])
        if priority is None or not themes:
            return False
        stronger: set[str] = set()
        for e in resolved.get("entries") or []:
            if e["key"] in included and e.get("priority") is not None and e["priority"] < priority:
                stronger.update(e.get("unique_themes") or [])
        return themes <= stronger
    section = "experience" if excluded.get("source_type") == "role" else "projects"
    if reason == "entry_cap":
        cap = (context.get("entry_caps") or {}).get(section)
        if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
            return False
        priority = excluded.get("priority")
        if priority is None:
            return False
        stronger_in_section = sum(
            1 for e in resolved.get("entries") or []
            if e.get("source_type") == excluded.get("source_type")
            and e.get("priority") is not None and e["priority"] < priority and e["key"] in included
        )
        return stronger_in_section >= cap
    if reason == "section_hidden":
        return section in (context.get("hidden_sections") or set())
    if reason == "insufficient_evidence":
        counts = context.get("source_evidence") or {}
        key = excluded.get("key")
        return key in counts and counts[key] < 2
    return False


# ── Ported: resume_shape.py (only what selection reads) ──────────────────────


def _shape_facts(run_input: Any) -> dict[str, Any]:
    """Hidden sections, entry caps and page budget from the run's frozen shape.

    Mirrors `resume_shape.for_run` -> `hidden_section_keys` / `max_entries` /
    `max_pages`: only a `custom` shape hides sections or caps entries; a run
    queued before the snapshot existed reads as the default (nothing hidden).
    """

    snapshot = run_input.get("resume_shape") if isinstance(run_input, dict) else None
    facts: dict[str, Any] = {
        "snapshot": bool(isinstance(snapshot, dict) and snapshot),
        "hidden_sections": set(),
        "entry_caps": {"experience": None, "projects": None},
        "max_pages": None,
    }
    if not facts["snapshot"]:
        return facts
    mode = str(snapshot.get("mode") or "").strip().lower()
    try:
        pages = int(snapshot.get("max_pages") or 1)
    except (TypeError, ValueError):
        pages = 1
    if mode in {"auto", "custom"}:
        facts["max_pages"] = pages if pages in {1, 2} else 1
    else:
        facts["max_pages"] = 1
    if mode != "custom":
        return facts
    for section in snapshot.get("sections") or []:
        if not isinstance(section, dict):
            continue
        key = str(section.get("key") or "").strip().lower()
        if key not in {"experience", "projects"}:
            continue
        cap = section.get("max_entries")
        cap = cap if isinstance(cap, int) and not isinstance(cap, bool) else None
        if cap is not None:
            cap = max(0, cap)
        facts["entry_caps"][key] = cap
        # `experience` is a required section: it cannot be switched off.
        enabled = bool(section.get("enabled", True)) or key == "experience"
        if not enabled or cap == 0:
            facts["hidden_sections"].add(key)
    return facts


# ── Ported: source project parser (Backend prompts.py `_source_projects`) ────

_SOURCE_BULLET_RE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+(.+)$")
_INLINE_PROJECT_TITLE_RE = re.compile(r"^([^,|]+?)\s*\|\s*(.+)$")
_PROJECTS_HEADER_RE = re.compile(
    r"\s*(?:#{1,3}\s*)?(?:(?:selected|technical|personal|academic)\s+)?projects\s*:?\s*", re.I,
)
_SECTION_STOP_RE = re.compile(r"(?:education|certifications?|skills|experience|awards|publications)\s*:?\s*", re.I)


def _inline_project_title(line: str) -> str | None:
    match = _INLINE_PROJECT_TITLE_RE.match(line.strip())
    if not match:
        return None
    title = match.group(1).strip()
    return title or None


def _source_projects(base_resume: str) -> list[tuple[str, int]]:
    lines = (base_resume or "").splitlines()
    header = next((i for i, line in enumerate(lines) if _PROJECTS_HEADER_RE.fullmatch(line)), None)
    if header is None:
        return []
    entries: list[tuple[str, int]] = []
    name: str | None = None
    bullets = 0
    for index in range(header + 1, len(lines)):
        line = lines[index].strip()
        if _SECTION_STOP_RE.fullmatch(line):
            break
        if not line:
            continue
        if _SOURCE_BULLET_RE.match(line):
            if name is not None:
                bullets += 1
            continue
        inline_title = _inline_project_title(line)
        if inline_title is None and "," in line:
            continue
        if name is not None:
            entries.append((name, bullets))
        name = inline_title if inline_title is not None else line
        bullets = 0
    if name is not None:
        entries.append((name, bullets))
    return entries


# ── Ported: page <-> plan matchers (Backend pipeline.py) ─────────────────────

_ROLE_KEY_NOISE = {"inc", "ltd", "llc", "pvt", "co", "corp", "corporation", "company", "the", "and", "of"}


def _role_key(text: Any) -> set[str]:
    return {w for w in re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower()).split() if w not in _ROLE_KEY_NOISE}


def _role_dates_agree(plan_dates: set[str], role_dates: set[str]) -> bool | None:
    if not plan_dates or not role_dates:
        return None
    plan_years = {t for t in plan_dates if len(t) == 4 and t.isdigit()}
    role_years = {t for t in role_dates if len(t) == 4 and t.isdigit()}
    if plan_years and role_years:
        return plan_years == role_years
    return plan_dates <= role_dates or role_dates <= plan_dates


def _role_match_score(entry: dict[str, Any], role: dict[str, Any]) -> tuple[int, int, int] | None:
    if not isinstance(entry, dict) or not isinstance(role, dict):
        return None
    plan_employer = _role_key(entry.get("employer"))
    role_employer = _role_key(role.get("company"))
    plan_title = _role_key(entry.get("title"))
    role_title = _role_key(role.get("title"))
    employer_ok: bool | None = None
    if plan_employer and role_employer:
        employer_ok = plan_employer <= role_employer or role_employer <= plan_employer
    if employer_ok is False:
        return None
    title_tier = 0
    if plan_title:
        if not role_title:
            return None
        if plan_title == role_title:
            title_tier = 2
        elif plan_title <= role_title or role_title <= plan_title:
            title_tier = 1
        else:
            return None
    dates_ok = _role_dates_agree(_role_key(entry.get("dates")), _role_key(role.get("dates")))
    if employer_ok is None:
        if title_tier == 0 or dates_ok is False:
            return None
        return (title_tier, 1 if dates_ok is True else 0, 0)
    return (title_tier, 1 if dates_ok is True else 0, 1)


def _project_match_score(entry: dict[str, Any], project: Any) -> tuple[int, int] | None:
    if not isinstance(entry, dict):
        return None
    name = project.get("name") if isinstance(project, dict) else project
    key = _role_key(name)
    plan_key = _role_key(entry.get("name"))
    if not key or not plan_key:
        return None
    if plan_key == key:
        return (2, len(key))
    if plan_key <= key or key <= plan_key:
        return (1, len(plan_key & key))
    return None


def _assign(
    items: list[dict[str, Any]], entries: list[dict[str, Any]], score_fn,
) -> tuple[list[int | None], set[int], set[int]]:
    """The Backend's one-to-one assignment, plus the ties it breaks silently.

    Returns `(assigned, ambiguous_entries, ambiguous_items)`: `assigned[i]` is the
    plan-entry index the pipeline's matcher gives page item `i` (most specific
    first, then plan order, then document order — exactly as the Backend). An
    item whose best score is shared by two entries, or an entry whose best score
    is shared by two items it could claim, is AMBIGUOUS: the pipeline resolves it
    by list order, this view reports it `unknown` instead of guessing.
    """

    scores: dict[tuple[int, int], tuple] = {}
    for ei, entry in enumerate(entries):
        for ii, item in enumerate(items):
            score = score_fn(entry, item)
            if score is not None:
                scores[(ei, ii)] = score
    pairs = sorted(scores.items(), key=lambda kv: (tuple(-v for v in kv[1]), kv[0][0], kv[0][1]))
    assigned: list[int | None] = [None] * len(items)
    used: set[int] = set()
    for (ei, ii), _score in pairs:
        if assigned[ii] is not None or ei in used:
            continue
        assigned[ii] = ei
        used.add(ei)

    ambiguous_entries: set[int] = set()
    ambiguous_items: set[int] = set()
    item_candidates: dict[int, list[int]] = {}
    for ii in range(len(items)):
        cand = [(s, ei) for (ei, i2), s in scores.items() if i2 == ii]
        if not cand:
            continue
        best = max(s for s, _ in cand)
        top = [ei for s, ei in cand if s == best]
        item_candidates[ii] = top
        if len(top) > 1:
            ambiguous_items.add(ii)
            ambiguous_entries.update(top)
    for ei in range(len(entries)):
        viable = [(scores[(ei, ii)], ii) for ii, top in item_candidates.items() if ei in top]
        if len(viable) > 1:
            best = max(s for s, _ in viable)
            tied = [ii for s, ii in viable if s == best]
            if len(tied) > 1:
                ambiguous_entries.add(ei)
                ambiguous_items.update(tied)
    return assigned, ambiguous_entries, ambiguous_items


# ── Page reading and counting ────────────────────────────────────────────────


def _clean(text: Any) -> str:
    return str(text or "").replace("**", "").strip()


def substantive_bullets(bullets: Any) -> list[str]:
    """Bullets that carry text — the manifest's own `content` test (non-empty
    after stripping), applied after removing markdown bold markers."""

    return [_clean(b) for b in (bullets if isinstance(bullets, list) else []) if _clean(b)]


def count_words(text: str) -> int:
    return sum(1 for token in _clean(text).split() if re.search(r"[A-Za-z0-9]", token))


def _page_items(doc: Any) -> dict[str, list[dict[str, Any]]] | None:
    """Roles and projects exactly as a stored resume prints them.

    Reads both the model's raw shape (`projects.items[].name`) and the
    normalized artifact shape (`additional_sections[0].items[].title`), the
    same precedence `normalize_resume_for_latex` applies.
    """

    if not isinstance(doc, dict):
        return None
    body = doc.get("resume") if isinstance(doc.get("resume"), dict) else doc
    roles = [r for r in (body.get("experience") or []) if isinstance(r, dict)]
    projects_src = body.get("projects")
    if projects_src is None:
        for section in body.get("additional_sections") or []:
            if isinstance(section, dict) and section.get("items"):
                projects_src = section
                break
    if isinstance(projects_src, dict):
        projects_src = projects_src.get("items") or projects_src.get("projects")
    projects: list[dict[str, Any]] = []
    for item in projects_src if isinstance(projects_src, list) else []:
        if isinstance(item, dict):
            projects.append({
                "name": str(item.get("name") or item.get("title") or ""),
                "bullets": item.get("bullets") or item.get("items") or item.get("highlights") or [],
            })
        elif isinstance(item, str):
            projects.append({"name": item, "bullets": []})
    return {
        "role": [
            {"title": str(r.get("title") or ""), "company": str(r.get("company") or ""),
             "dates": str(r.get("dates") or ""), "bullets": r.get("bullets") or []}
            for r in roles
        ],
        "project": projects,
    }


def _item_label(source_type: str, item: dict[str, Any]) -> str:
    if source_type == "role":
        return " — ".join(part for part in (item.get("title"), item.get("company")) if part) or "untitled role"
    return item.get("name") or "untitled project"


def _item_stats(item: dict[str, Any]) -> dict[str, Any]:
    bullets = substantive_bullets(item.get("bullets"))
    return {"bullets": bullets, "bullet_count": len(bullets), "word_count": sum(count_words(b) for b in bullets)}


# ── Source text lookup (display only) ───────────────────────────────────────


def _source_block(base_resume: str, needles: list[list[str]]) -> dict[str, Any] | None:
    """The source resume's own heading line and bullets for one entry.

    Tries each needle set in turn; a set matches a non-bullet line containing
    every needle (case-insensitive). Only a UNIQUE matching line is accepted —
    two candidate headings is ambiguous and returns None rather than guessing.
    """

    lines = (base_resume or "").splitlines()
    for needle_set in needles:
        needle_set = [n.lower() for n in needle_set if n and n.strip()]
        if not needle_set:
            continue
        hits = [
            i for i, line in enumerate(lines)
            if not _SOURCE_BULLET_RE.match(line) and all(n in line.lower() for n in needle_set)
        ]
        if len(hits) != 1:
            continue
        start = hits[0]
        bullets: list[str] = []
        skipped = 0
        for following in lines[start + 1:]:
            match = _SOURCE_BULLET_RE.match(following)
            if match:
                bullets.append(match.group(1).strip())
            elif bullets or not following.strip() and skipped >= 2:
                break
            elif following.strip():
                skipped += 1
                if skipped > 2:
                    break
        return {"heading": lines[start].strip(), "bullets": bullets}
    return None


# ── Manifest / repair ────────────────────────────────────────────────────────


def _manifest_audit(
    artifacts: dict[str, Any],
    events: list[dict[str, Any]],
    resolved: dict[str, Any] | None,
    recompute,
) -> dict[str, Any]:
    """The writer's execution-manifest record, read — never re-judged.

    Sources, in order: the `writer_execution_violations` artifact (overwritten
    in place when repair runs, so its `repaired` flag says which pass it
    describes), the writer's own timeline events (the pre-repair violations
    ride on the "repairing surgically" event), and `writer_execution_failure`.
    Only when none of those survive is the post-repair state RECOMPUTED from the
    persisted post-repair `draft_resume` with the ported validator.
    """

    record = artifacts.get("writer_execution_violations")
    record = record if isinstance(record, dict) else None
    failure = artifacts.get("writer_execution_failure")
    failure = failure if isinstance(failure, dict) else None
    writer_events = [e for e in events if e.get("agent") == WRITER_AGENT]
    repair_event = next(
        (e for e in writer_events
         if e.get("status") == "running" and isinstance((e.get("data") or {}).get("violations"), list)),
        None,
    )
    restored_event = next(
        (e for e in writer_events
         if e.get("status") == "completed" and "surgical repair restored" in str(e.get("message") or "").lower()),
        None,
    )
    failed_event = next(
        (e for e in writer_events
         if e.get("status") == "failed" and isinstance((e.get("data") or {}).get("violations"), list)),
        None,
    )
    if failure is None and failed_event is not None:
        failure = {k: failed_event["data"].get(k) for k in ("stage", "reason", "violations")}

    initial: list | None = None
    post: list | None = None
    repaired_flag = record.get("repaired") if record else None
    source = "persisted"
    if record is not None and repaired_flag is False:
        initial = list(record.get("violations") or [])
        if not initial:
            post = []
    elif repair_event is not None:
        initial = list(repair_event["data"]["violations"])
    if record is not None and repaired_flag is True:
        post = list(record.get("violations") or [])
    elif failure is not None:
        post = list(failure.get("violations") or [])
    elif restored_event is not None:
        post = []

    if record is None and failure is None and repair_event is None and restored_event is None:
        recomputed = recompute()
        if recomputed is None:
            source = "unavailable"
        else:
            post = recomputed
            source = "recomputed"

    if initial:
        repair_invoked: bool | None = True
    elif initial == []:
        repair_invoked = False
    elif repaired_flag is True or failure is not None:
        repair_invoked = True
    else:
        repair_invoked = None

    if failure is not None:
        repair_status = "failed"
    elif initial == []:
        repair_status = "not_needed"
    elif repair_invoked and post == []:
        repair_status = "succeeded"
    elif repair_invoked and post:
        repair_status = "failed"
    else:
        repair_status = "unavailable"

    status = "pass" if post == [] else "fail" if post else "unavailable"
    if failure is not None:
        status = "fail"
    return {
        "status": status,
        "source": source,
        "enforced": None if resolved is None else bool(resolved.get("ranked")),
        "initial_violations": initial,
        "repair_invoked": repair_invoked,
        "repair_status": repair_status,
        "post_repair_violations": post,
        "failure": failure,
    }


# ── The audit ────────────────────────────────────────────────────────────────

_STAGES = (("draft", "draft_resume"), ("post_polish", "post_polish_resume"), ("final", "final_resume"))


def _selection_source(artifacts: dict[str, Any], plan: dict[str, Any] | None, hidden: set[str]):
    stored = artifacts.get("resolved_selection")
    if isinstance(stored, dict) and isinstance(stored.get("entries"), list):
        return stored, "resolved_selection"
    embedded = plan.get("resolved_selection") if isinstance(plan, dict) else None
    if isinstance(embedded, dict) and isinstance(embedded.get("entries"), list):
        return embedded, "positioning_plan.resolved_selection"
    if isinstance(plan, dict) and (isinstance(plan.get("role_plan"), list) or isinstance(plan.get("project_plan"), list)):
        return resolve_selection(plan, hidden), "reconstructed"
    return None, "unavailable"


def _entry_name(source_type: str, identity: dict[str, Any], plan_entry: dict[str, Any] | None) -> str:
    src = plan_entry or identity or {}
    if source_type == "role":
        return " — ".join(p for p in (str(src.get("title") or ""), str(src.get("employer") or "")) if p) or "untitled role"
    return str(src.get("name") or "") or "untitled project"


def _jd_context(run_input: dict[str, Any], artifacts: dict[str, Any]) -> dict[str, Any]:
    intent = artifacts.get("job_intent")
    fields = ("role_family", "reader_classification", "primary_function", "primary_workflow",
              "decision_criteria", "ranked_themes")
    text = run_input.get("job_description") if isinstance(run_input, dict) else None
    return {
        "text": text if isinstance(text, str) and text.strip() else None,
        "intent": {k: intent.get(k) for k in fields} if isinstance(intent, dict) else None,
    }


def build_tailor_run_audit(
    run_input: dict[str, Any] | None,
    result: dict[str, Any] | None,
    artifacts: dict[str, Any],
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    """Everything the Selection & Allocation section shows, from persisted rows."""

    run_input = run_input if isinstance(run_input, dict) else {}
    result = result if isinstance(result, dict) else {}
    artifacts = artifacts or {}
    base_resume = str(run_input.get("base_resume") or "")
    shape = _shape_facts(run_input)
    plan = artifacts.get("positioning_plan") if isinstance(artifacts.get("positioning_plan"), dict) else None
    resolved, selection_source = _selection_source(artifacts, plan, shape["hidden_sections"])

    # ── One row per plan entry, keyed like the pipeline keys it ──
    plan_lists: dict[str, list[dict[str, Any]]] = {"role": [], "project": []}
    if plan is not None:
        for source_type, field in (("role", "role_plan"), ("project", "project_plan")):
            raw = plan.get(field)
            plan_lists[source_type] = [e for e in raw if isinstance(e, dict)] if isinstance(raw, list) else []

    resolved_entries = list((resolved or {}).get("entries") or [])
    key_counts: dict[str, int] = {}
    for e in resolved_entries:
        key_counts[e.get("key")] = key_counts.get(e.get("key"), 0) + 1

    rows: list[dict[str, Any]] = []
    # Matching list per section: the plan's own entries when the plan survives
    # (the pipeline matches against those), else identities carried on the
    # persisted resolved entries.
    match_lists: dict[str, list[dict[str, Any]]] = {"role": [], "project": []}
    match_row: dict[str, list[int | None]] = {"role": [], "project": []}

    if resolved_entries:
        for e in resolved_entries:
            source_type = e.get("source_type")
            if source_type not in ("role", "project"):
                continue
            key = e.get("key")
            candidates = [
                (i, p) for i, p in enumerate(plan_lists[source_type]) if entry_key(source_type, p) == key
            ]
            plan_entry = candidates[0][1] if len(candidates) == 1 else None
            identity = e.get("identity") if isinstance(e.get("identity"), dict) else (
                _identity_of(source_type, plan_entry) if plan_entry else None
            )
            identity_state = "ok"
            if key_counts.get(key, 0) > 1 or len(candidates) > 1:
                identity_state = "ambiguous"
            elif plan_entry is None and not identity:
                identity_state = "missing"
            rows.append({
                "key": key,
                "origin": "plan",
                "source_type": source_type,
                "source_id": e.get("source_id"),
                "name": _entry_name(source_type, identity or {}, plan_entry),
                "identity": identity,
                "priority": e.get("priority"),
                "relevance": e.get("relevance"),
                "allocation": e.get("allocation"),
                "omission_reason": e.get("omission_reason"),
                "unique_themes": e.get("unique_themes") or [],
                "plan_reason": str((plan_entry or {}).get("reason") or "") or None,
                "plan_loss": str((plan_entry or {}).get("loss") or "") or None,
                "_identity_state": identity_state,
                "_plan_entry": plan_entry,
            })
    else:
        # No selection at all but a plan with entries is still listable.
        for source_type in ("role", "project"):
            for p in plan_lists[source_type]:
                rows.append({
                    "key": entry_key(source_type, p), "origin": "plan", "source_type": source_type,
                    "source_id": plan_entry_source_id(p), "name": _entry_name(source_type, {}, p),
                    "identity": _identity_of(source_type, p), "priority": plan_entry_priority(p),
                    "relevance": plan_entry_relevance(p), "allocation": plan_entry_allocation(p),
                    "omission_reason": plan_entry_omission_reason(p),
                    "unique_themes": plan_entry_unique_themes(p),
                    "plan_reason": str(p.get("reason") or "") or None,
                    "plan_loss": str(p.get("loss") or "") or None,
                    "_identity_state": "ok" if entry_key(source_type, p) else "missing", "_plan_entry": p,
                })

    # Build the match lists. With the plan present, match against ALL of its
    # entries in plan order (as the pipeline does); otherwise against the
    # identities the resolved selection carried.
    for source_type in ("role", "project"):
        if plan_lists[source_type]:
            match_lists[source_type] = plan_lists[source_type]
            index_to_row: list[int | None] = []
            for p in plan_lists[source_type]:
                hit = [ri for ri, r in enumerate(rows) if r["_plan_entry"] is p]
                index_to_row.append(hit[0] if hit else None)
            match_row[source_type] = index_to_row
        else:
            for ri, r in enumerate(rows):
                if r["source_type"] == source_type and r["identity"] and r["_identity_state"] == "ok":
                    ident = r["identity"]
                    match_lists[source_type].append(
                        {"employer": ident.get("employer"), "title": ident.get("title"), "dates": ident.get("dates")}
                        if source_type == "role" else {"name": ident.get("name")}
                    )
                    match_row[source_type].append(ri)

    selected = set((resolved or {}).get("selected_entries") or [])
    header_only = set((resolved or {}).get("header_only_entries") or [])
    excluded_by_key = {x.get("key"): x for x in (resolved or {}).get("excluded_entries") or []}
    for r in rows:
        if resolved is None:
            r["selection"] = None
        elif r["key"] in selected:
            r["selection"] = "selected"
        elif r["key"] in header_only:
            r["selection"] = "header_only"
        else:
            r["selection"] = "excluded"
        r["stages"] = {}

    # ── Stage presence ──
    stage_available: dict[str, bool] = {}
    unplanned: list[dict[str, Any]] = []
    stage_keys: dict[str, dict[str, set[str]]] = {}
    stage_mapping_clean: dict[str, bool] = {}
    for stage, artifact_name in _STAGES:
        items = _page_items(artifacts.get(artifact_name))
        stage_available[stage] = items is not None
        if items is None:
            for r in rows:
                r["stages"][stage] = {"status": "unavailable"}
            continue
        present_keys: set[str] = set()
        content_keys: set[str] = set()
        clean = True
        for source_type, score_fn in (("role", _role_match_score), ("project", _project_match_score)):
            page = items[source_type]
            assigned, amb_entries, amb_items = _assign(page, match_lists[source_type], score_fn)
            if amb_entries or amb_items:
                clean = False
            row_hits: dict[int, int] = {}
            amb_rows: set[int] = set()
            for ei in amb_entries:
                ri = match_row[source_type][ei] if ei < len(match_row[source_type]) else None
                if ri is not None:
                    amb_rows.add(ri)
            for ii, ei in enumerate(assigned):
                if ei is None:
                    if ii not in amb_items:
                        unplanned.append({"stage": stage, "source_type": source_type, "item": page[ii]})
                    continue
                ri = match_row[source_type][ei]
                if ri is not None:
                    row_hits[ri] = ii
                    key = rows[ri]["key"]
                    if key:
                        present_keys.add(key)
                        if substantive_bullets(page[ii].get("bullets")):
                            content_keys.add(key)
            # A row is only ever "missing" when it was actually matchable: a
            # resolved key that links to no plan entry (and so has no identity
            # in the match list) is UNKNOWN, never absent.
            mapped_rows = {ri for ri in match_row[source_type] if ri is not None}
            for ri, r in enumerate(rows):
                if r["source_type"] != source_type:
                    continue
                if r["_identity_state"] != "ok" or ri in amb_rows or ri not in mapped_rows:
                    r["stages"][stage] = {"status": "unknown"}
                elif ri in row_hits:
                    item = page[row_hits[ri]]
                    stats = _item_stats(item)
                    r["stages"][stage] = {
                        "status": "present", "label": _item_label(source_type, item),
                        "bullet_count": stats["bullet_count"], "word_count": stats["word_count"],
                        "bullets": stats["bullets"],
                    }
                else:
                    r["stages"][stage] = {"status": "missing", "bullet_count": 0, "word_count": 0}
        stage_keys[stage] = {"present": present_keys, "content": content_keys}
        stage_mapping_clean[stage] = clean and all(r["_identity_state"] == "ok" for r in rows)

    # Unplanned page entries: printed but matched to no plan entry. Grouped by
    # identity across stages so one row shows its whole lifecycle.
    extra: dict[tuple[str, str], dict[str, Any]] = {}
    for u in unplanned:
        label = _item_label(u["source_type"], u["item"])
        slot = extra.setdefault((u["source_type"], label.lower()), {
            "key": f"unplanned:{u['source_type']}:{_slug(label) or 'untitled'}",
            "origin": "page_only", "source_type": u["source_type"], "source_id": None,
            "name": label, "identity": None, "priority": None, "relevance": None, "allocation": None,
            "omission_reason": None, "unique_themes": [], "plan_reason": None, "plan_loss": None,
            "selection": None, "stages": {}, "_identity_state": "ok", "_plan_entry": None,
        })
        stats = _item_stats(u["item"])
        slot["stages"][u["stage"]] = {
            "status": "present", "label": label, "bullet_count": stats["bullet_count"],
            "word_count": stats["word_count"], "bullets": stats["bullets"],
        }
    for slot in extra.values():
        for stage, _ in _STAGES:
            if stage not in slot["stages"]:
                slot["stages"][stage] = {"status": "unavailable" if not stage_available[stage] else "missing"}
        rows.append(slot)

    # Source projects the plan never priced (projects only: the source's role
    # list cannot be parsed from free text without guessing).
    source_projects = _source_projects(base_resume)
    source_evidence = {}
    for name, count in source_projects:
        key = entry_key("project", {"name": name})
        if key:
            source_evidence[key] = count
    if plan is not None:
        for name, count in source_projects:
            if any(_project_match_score(p, {"name": name}) for p in plan_lists["project"]):
                continue
            if any(r["origin"] == "page_only" and r["source_type"] == "project"
                   and _project_match_score({"name": name}, {"name": r["name"]}) for r in rows):
                continue
            rows.append({
                "key": f"source:project:{_slug(name)}", "origin": "source_only", "source_type": "project",
                "source_id": None, "name": name, "identity": {"name": name}, "priority": None,
                "relevance": None, "allocation": None, "omission_reason": None, "unique_themes": [],
                "plan_reason": None, "plan_loss": None, "selection": None,
                "stages": {stage: {"status": "unknown"} for stage, _ in _STAGES},
                "_identity_state": "ok", "_plan_entry": None,
            })

    # ── Final allocation ──
    final_total = sum(
        r["stages"]["final"].get("word_count") or 0 for r in rows if r["stages"]["final"]["status"] == "present"
    )
    context = {
        "hidden_sections": shape["hidden_sections"],
        "entry_caps": shape["entry_caps"],
        "source_evidence": source_evidence,
    }
    final_present_keys = stage_keys.get("final", {}).get("present", set())
    for r in rows:
        final = r["stages"]["final"]
        status = final["status"]
        r["final_present"] = True if status == "present" else False if status == "missing" else None
        r["final_bullet_count"] = final.get("bullet_count") if status in ("present", "missing") else None
        r["final_word_count"] = final.get("word_count") if status in ("present", "missing") else None
        r["final_word_share"] = (
            round(r["final_word_count"] / final_total, 4)
            if r["final_word_count"] is not None and final_total else None
        )
        excluded = excluded_by_key.get(r["key"]) if r["origin"] == "plan" else None
        r["omission_verified"] = (
            _omission_is_justified(excluded, resolved, final_present_keys, context)
            if excluded is not None and resolved is not None else None
        )
        src_needles: list[list[str]]
        ident = r["identity"] or {}
        if r["source_type"] == "role":
            src_needles = [[ident.get("employer") or "", ident.get("title") or ""],
                           [ident.get("title") or ""], [ident.get("employer") or ""]]
        else:
            src_needles = [[ident.get("name") or r["name"]]]
        r["source"] = _source_block(base_resume, src_needles) if base_resume else None

    flags = _review_flags(rows, bool((resolved or {}).get("ranked")))
    for r in rows:
        r["flags"] = [f["id"] for f in flags if r["key"] in f["entries"]]

    # ── Manifest ──
    def recompute():
        if resolved is None or not resolved.get("ranked") or not stage_available.get("draft"):
            return None
        if not stage_mapping_clean.get("draft"):
            return None
        keys = stage_keys["draft"]
        return validate_execution_manifest(resolved, keys["present"], keys["content"])

    manifest = _manifest_audit(artifacts, events, resolved, recompute)
    if manifest["status"] == "fail":
        for v in manifest["post_repair_violations"] or []:
            for r in rows:
                if r["key"] == v.get("key") and v.get("type") not in r["flags"]:
                    r["flags"].append(v.get("type"))

    rows.sort(key=lambda r: (
        {"plan": 0, "page_only": 1, "source_only": 2}[r["origin"]],
        r["priority"] is None, r["priority"] or 0,
    ))
    for r in rows:
        r["identity_state"] = r.pop("_identity_state")
        r.pop("_plan_entry", None)

    requested_pages = result.get("page_budget")
    if not isinstance(requested_pages, int) or isinstance(requested_pages, bool):
        requested_pages = shape["max_pages"]
    return {
        "available": plan is not None or resolved is not None or any(stage_available.values()),
        "summary": {
            "requested_pages": requested_pages,
            "final_pages": result.get("estimated_page_count"),
            "final_page_fill": result.get("estimated_pages"),
            "manifest_status": manifest["status"],
            "repair_status": manifest["repair_status"],
            "flag_count": len(flags) + (len(manifest["post_repair_violations"] or []) if manifest["status"] == "fail" else 0),
        },
        "jd": _jd_context(run_input, artifacts),
        "source_resume": base_resume or None,
        "selection": {
            "source": selection_source,
            "ranked": None if resolved is None else bool(resolved.get("ranked")),
            "selected_entries": sorted(selected) if resolved is not None else None,
            "header_only_entries": sorted(header_only) if resolved is not None else None,
        },
        "stages": stage_available,
        "shape_snapshot": shape["snapshot"],
        "final_total_words": final_total,
        "word_count_fields": WORD_COUNT_FIELDS,
        "ratio_threshold": ALLOCATION_RATIO_THRESHOLD,
        "entries": rows,
        "flags": flags,
        "manifest": manifest,
    }


def _review_flags(rows: list[dict[str, Any]], ranked: bool) -> list[dict[str, Any]]:
    """Deterministic REVIEW WARNINGS over the final page. Never a verdict.

    A/B/D compare priorities, so they run only when the plan's ranking is
    comparable across sections (`resolved_selection.ranked`), the same gate the
    pipeline's own guards use. Entries whose final presence is unknown or
    unavailable never participate.
    """

    flags: list[dict[str, Any]] = []
    planned = [r for r in rows if r["origin"] == "plan" and r["final_present"] is not None]
    printing = [r for r in planned if r["final_present"]]

    def rel(r):
        return _RELEVANCE_RANK.get(r.get("relevance"))

    def name(r):
        return f"{r['name']} (#{r['priority']})" if r.get("priority") is not None else r["name"]

    if ranked:
        # A. higher-ranked omitted
        for a in planned:
            if a["final_present"] or a["priority"] is None or a["omission_verified"] is True:
                continue
            lower = [b for b in printing if b["priority"] is not None and b["priority"] > a["priority"]]
            if not lower:
                continue
            reason = a.get("omission_reason")
            why = (
                f"planned {a.get('allocation') or 'unallocated'}"
                + (f", claimed reason '{reason}' not verified" if reason else "")
            )
            flags.append({
                "id": f"higher_ranked_omitted:{a['key']}",
                "code": "higher_ranked_omitted",
                "entries": [a["key"]] + [b["key"] for b in lower],
                "subject": a["key"],
                "message": (
                    f"Higher-ranked {name(a)} is omitted while lower-ranked "
                    f"{', '.join(name(b) for b in lower)} {'is' if len(lower) == 1 else 'are'} present ({why})."
                ),
            })
        # B. allocation inversion, D. trim exceeds stronger keep
        for a in printing:
            for b in printing:
                if a is b or a["priority"] is None or b["priority"] is None or a["priority"] >= b["priority"]:
                    continue
                aw, bw = a["final_word_count"] or 0, b["final_word_count"] or 0
                if aw <= 0:
                    continue
                ratio = bw / aw
                if ratio < ALLOCATION_RATIO_THRESHOLD:
                    continue
                if rel(a) is not None and rel(b) is not None and rel(a) > rel(b):
                    flags.append({
                        "id": f"allocation_inversion:{b['key']}>{a['key']}",
                        "code": "allocation_inversion", "entries": [b["key"], a["key"]], "subject": b["key"],
                        "ratio": round(ratio, 2),
                        "message": (
                            f"{name(b)} [{b['relevance']}] receives {ratio:.2f}x the content allocation of "
                            f"higher-ranked {name(a)} [{a['relevance']}] ({bw} vs {aw} words)."
                        ),
                    })
                if b.get("allocation") == "trim" and a.get("allocation") == "keep":
                    flags.append({
                        "id": f"trim_exceeds_keep:{b['key']}>{a['key']}",
                        "code": "trim_exceeds_keep", "entries": [b["key"], a["key"]], "subject": b["key"],
                        "ratio": round(ratio, 2),
                        "message": (
                            f"Trimmed {name(b)} prints {ratio:.2f}x the words of stronger kept {name(a)} "
                            f"({bw} vs {aw} words)."
                        ),
                    })

    # C. primary evidence under-allocated (relevance only; no ranking needed)
    for a in printing:
        if a.get("relevance") != "primary" or (a["final_bullet_count"] or 0) > 1:
            continue
        heavier = [
            b for b in printing
            if rel(b) is not None and rel(b) < _RELEVANCE_RANK["primary"] and (b["final_bullet_count"] or 0) >= 3
        ]
        if not heavier:
            continue
        flags.append({
            "id": f"primary_under_allocated:{a['key']}",
            "code": "primary_under_allocated", "entries": [a["key"]] + [b["key"] for b in heavier],
            "subject": a["key"],
            "message": (
                f"Primary {name(a)} prints {a['final_bullet_count']} bullet(s) while lower-relevance "
                + ", ".join(f"{name(b)} [{b['relevance']}] prints {b['final_bullet_count']}" for b in heavier)
                + "."
            ),
        })
    return flags
