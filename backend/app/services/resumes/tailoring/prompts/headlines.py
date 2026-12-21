"""Headline lines: under the name, and under each job and project title.

A HEADLINE IS A SCAN LINE. A recruiter who reads nothing but the bold titles
and the line under each one should still learn what the candidate works with —
"Data Engineer | Python · Spark · AWS" under the name, "Python · Airflow ·
Snowflake · 40 TB daily ingest" under a job. The tailoring writer's schema has
no slot for them, so they are written here, once, on the finished document and
before the page is fitted: a headline is a printed line and the fitter has to
price it.

MODEL-WRITTEN, THEN CHECKED. The model picks and phrases; nothing it returns
reaches the page until every named tool and every number in the line is found
in the original resume — in that entry's own part of it, so a tool from one job
cannot be lent to another — and no run of words was lifted from the posting.
A line that fails is dropped, not repaired: an entry with no headline is a
normal entry, and an entry with an invented one is a defect.

Each section is switched on and off by the user's resume shape
(`entry_headlines`); a section that is off has its headlines cleared, so the
switch means the same thing whatever the writer happened to emit.
"""

from __future__ import annotations

import logging
import re
from copy import deepcopy
from typing import Any

from app.services.resumes.tailoring.prompts.prompts import (
    HEADLINE_AGENT,
    HEADLINE_MAX_CHARS,
    NAME_HEADLINE_MAX_SKILLS,
    build_headline_prompt,
)
from app.services.resumes import resume_shape

logger = logging.getLogger(__name__)

#: The line under the name may run a little longer than an entry headline: it
#: is centred on a line of its own and shares it with nothing.
NAME_HEADLINE_MAX_CHARS = 100
#: A skill name longer than this is a phrase, not a skill.
SKILL_MAX_CHARS = 40
#: How much of the original resume an entry may claim when the next entry's
#: anchor is not found after it. About one long role.
SEGMENT_MAX_CHARS = 3000
#: A run of this many words shared with the posting and absent from the
#: source is copied posting prose.
COPIED_RUN_WORDS = 5

_BOLD = re.compile(r"\*\*(.+?)\*\*")
_NUMBER = re.compile(r"\d[\d,.]*")
_WORD = re.compile(r"[a-z0-9]+")


def _resume_of(draft: dict[str, Any]) -> dict[str, Any]:
    return draft["resume"] if isinstance(draft.get("resume"), dict) else draft


def _project_items(resume: dict[str, Any]) -> list[dict[str, Any]]:
    """The project entries, whichever of the shapes in flight carries them."""
    projects = resume.get("projects")
    if isinstance(projects, dict):
        items = projects.get("items") or projects.get("projects")
        return [item for item in items or [] if isinstance(item, dict)]
    if isinstance(projects, list):
        return [item for item in projects if isinstance(item, dict)]
    for section in resume.get("additional_sections") or []:
        if isinstance(section, dict) and section.get("items"):
            return [item for item in section["items"] if isinstance(item, dict)]
    return []


def entry_lists(resume: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    return {
        "experience": [item for item in resume.get("experience") or [] if isinstance(item, dict)],
        "projects": _project_items(resume),
    }


def _plain(text: Any) -> str:
    return " ".join(_BOLD.sub(r"\1", str(text or "")).split())


def _entry_title(kind: str, entry: dict[str, Any]) -> str:
    if kind == "experience":
        return _plain(entry.get("title") or entry.get("role"))
    return _plain(entry.get("name") or entry.get("title"))


def _entry_anchor(kind: str, entry: dict[str, Any]) -> str:
    """The text that finds this entry in the original resume."""
    if kind == "experience":
        return _plain(entry.get("company") or entry.get("organization") or entry.get("title"))
    return _plain(entry.get("name") or entry.get("title"))


def clean_headline(text: Any, limit: int = HEADLINE_MAX_CHARS) -> str:
    """One printable line, or "" when the text is not one."""
    raw = str(text or "")
    if "\n" in raw.strip():
        return ""
    line = " ".join(raw.replace("**", "").split()).strip(" .;,|·-")
    if len(line) < 3 or len(line) > limit:
        return ""
    return line


def _segments(base_resume: str, anchors: list[str]) -> list[str]:
    """Each entry's own stretch of the original resume, by its anchor.

    From where the entry's anchor first appears to where the next entry's
    anchor appears after it (capped), so a headline can be checked against
    what the source says about THAT job and not the whole document. An anchor
    the source does not contain yields "" and the entry is checked against its
    own tailored lines only — strict on purpose.
    """
    lowered = base_resume.lower()
    starts = [lowered.find(anchor.lower()) if anchor else -1 for anchor in anchors]
    found = sorted(start for start in starts if start >= 0)
    segments: list[str] = []
    for start in starts:
        if start < 0:
            segments.append("")
            continue
        later = [other for other in found if other > start]
        end = min([*later, start + SEGMENT_MAX_CHARS])
        segments.append(base_resume[start:end])
    return segments


def _numbers_supported(text: str, evidence: str) -> bool:
    flat = evidence.replace(",", "")
    for number in _NUMBER.findall(text):
        number = number.rstrip(".,")
        if number and number not in evidence and number.replace(",", "") not in flat:
            return False
    return True


def _copied_from_posting(text: str, jd_runs: set[tuple[str, ...]], source_runs: set[tuple[str, ...]]) -> bool:
    words = _WORD.findall(text.casefold())
    for index in range(len(words) - COPIED_RUN_WORDS + 1):
        run = tuple(words[index:index + COPIED_RUN_WORDS])
        if run in jd_runs and run not in source_runs:
            return True
    return False


def _runs(text: str) -> set[tuple[str, ...]]:
    words = _WORD.findall(text.casefold())
    return {tuple(words[i:i + COPIED_RUN_WORDS]) for i in range(len(words) - COPIED_RUN_WORDS + 1)}


def check_entry_headline(
    headline: str,
    *,
    entry_text: str,
    segment: str,
    base_resume: str,
    jd_runs: set[tuple[str, ...]],
    source_runs: set[tuple[str, ...]],
) -> str | None:
    """Why this headline may not print, or None when it may."""
    from app.services.resumes.tailoring.pipeline import _named_products_in, _word_contains

    evidence = f"{segment}\n{entry_text}"
    for product in _named_products_in(headline):
        if not _word_contains(product, evidence) or not _word_contains(product, base_resume):
            return f"names {product}, which the original resume does not state for this entry"
    if not _numbers_supported(headline, evidence):
        return "states a number the original resume does not state for this entry"
    if _copied_from_posting(headline, jd_runs, source_runs):
        return "copies wording from the posting that the original resume does not state"
    return None


def name_headline(role: str, skills: Any, base_resume: str) -> str | None:
    """`Role | Skill · Skill`, from skills the original resume states verbatim."""
    from app.services.resumes.tailoring.pipeline import _word_contains

    kept: list[str] = []
    seen: set[str] = set()
    for item in skills if isinstance(skills, list) else []:
        skill = clean_headline(item, SKILL_MAX_CHARS)
        if not skill or skill.casefold() in seen or not _word_contains(skill, base_resume):
            continue
        seen.add(skill.casefold())
        kept.append(skill)
        if len(kept) >= NAME_HEADLINE_MAX_SKILLS:
            break
    role = " ".join(str(role or "").split())
    while kept:
        line = " · ".join(kept)
        line = f"{role} | {line}" if role else line
        if len(line) <= NAME_HEADLINE_MAX_CHARS:
            return line
        kept.pop()
    return None


def _identity(key: str, entry: dict[str, Any]) -> tuple[str, ...]:
    def words(value: Any) -> str:
        return " ".join(_plain(value).split()).casefold()

    if key == "experience":
        return (words(entry.get("title") or entry.get("role")), words(entry.get("company")))
    return (words(entry.get("name") or entry.get("title")),)


def restore_headlines(draft: dict[str, Any], checked: dict[str, Any], shape: dict[str, Any] | None) -> dict[str, Any]:
    """Put the CHECKED headlines back on a document a later pass rewrote.

    THE PASSES AFTER THIS ONE REWRITE ENTRIES WHOLE. The final fill, project
    restore and evidence exchange each return a model-written resume in the
    writer's schema, which has no headline field — so a headline survived only
    when the model happened to copy it, and one job kept its line while the
    next lost it. The checked headlines are therefore re-applied after every
    such pass, the way the name line is: matched by the entry's identity, or by
    position when the list kept its length (a reworded title is still the same
    job). An entry with no checked headline gets none: a line no check has
    read never ships, whichever pass wrote it.
    """

    shape = resume_shape.normalize(shape)
    updated = deepcopy(draft)
    resume = _resume_of(updated)
    before = _resume_of(checked) if isinstance(checked, dict) else {}
    if not isinstance(resume, dict) or not isinstance(before, dict):
        return draft
    now, then = entry_lists(resume), entry_lists(before)
    for key, entries in now.items():
        previous = then.get(key) or []
        if not resume_shape.entry_headlines_on(shape, key):
            for entry in entries:
                entry["subtitle"] = ""
            continue
        by_identity: dict[tuple[str, ...], str] = {}
        for entry in previous:
            by_identity.setdefault(_identity(key, entry), str(entry.get("subtitle") or "").strip())
        same_length = len(entries) == len(previous)
        for index, entry in enumerate(entries):
            headline = by_identity.get(_identity(key, entry))
            if headline is None and same_length:
                headline = str(previous[index].get("subtitle") or "").strip()
            entry["subtitle"] = headline or ""
    return updated


def write_headlines(
    runtime: Any,
    draft: dict[str, Any],
    shape: dict[str, Any] | None,
    *,
    role: str,
    base_resume: str,
    job_description: str,
    named_tools: list[str] | None = None,
) -> tuple[dict[str, Any], str | None, dict[str, Any]]:
    """Write the headlines the shape asks for onto a copy of `draft`.

    Returns the document, the checked line for under the name (None: keep the
    fallback the shape already resolved), and a report for the run's artifacts.
    """

    shape = resume_shape.normalize(shape)
    updated = deepcopy(draft)
    resume = _resume_of(updated)
    if not isinstance(resume, dict):
        return draft, None, {}
    lists = entry_lists(resume)
    on = {key: resume_shape.entry_headlines_on(shape, key) for key in lists}
    for key, entries in lists.items():
        if not on[key]:
            for entry in entries:
                entry["subtitle"] = ""
    want_name = resume_shape.writes_name_headline(shape)

    numbered: list[dict[str, Any]] = []
    targets: dict[str, tuple[str, dict[str, Any]]] = {}
    for key, entries in lists.items():
        if not on[key]:
            continue
        for index, entry in enumerate(entries):
            entry_id = f"{key}:{index}"
            targets[entry_id] = (key, entry)
            numbered.append({
                "id": entry_id,
                "kind": "job" if key == "experience" else "project",
                "title": _entry_title(key, entry),
                "organisation": _plain(entry.get("company")) if key == "experience" else "",
                "bullets": [_plain(bullet) for bullet in entry.get("bullets") or [] if _plain(bullet)],
            })
    report: dict[str, Any] = {"written": [], "dropped": [], "name": None}
    if (not numbered and not want_name) or not base_resume.strip() or not hasattr(runtime, "call_json_cached"):
        return updated, None, report

    skills_only = resume_shape.normalize(shape)["headline_mode"] == "skills_only"
    stable_prefix, variable_suffix = build_headline_prompt(
        numbered, role, want_name, base_resume, job_description, named_tools,
        skills_only=skills_only,
    )
    from app.services.resumes.tailoring.pipeline import TailoringCancelled

    try:
        response = runtime.call_json_cached(HEADLINE_AGENT, stable_prefix, variable_suffix, max_tokens=3000)
    except TailoringCancelled:
        raise
    except Exception:
        logger.exception("pipeline.headlines.failed run_id=%s", getattr(runtime, "run_id", ""))
        runtime.event(HEADLINE_AGENT, "info", "Headline pass failed; the resume ships without written headlines")
        return updated, None, report
    if not isinstance(response, dict):
        return updated, None, report

    all_entries = [(key, entry) for key, entries in lists.items() for entry in entries]
    segments = dict(zip(
        (id(entry) for _, entry in all_entries),
        _segments(base_resume, [_entry_anchor(key, entry) for key, entry in all_entries]),
    ))
    jd_runs, source_runs = _runs(job_description), _runs(base_resume)
    for item in response.get("entries") or []:
        if not isinstance(item, dict) or item.get("id") not in targets:
            continue
        key, entry = targets[item["id"]]
        headline = clean_headline(item.get("headline"))
        if not headline:
            continue
        if headline.casefold() in {_entry_title(key, entry).casefold(), _plain(entry.get("company")).casefold()}:
            report["dropped"].append({"id": item["id"], "headline": headline, "reason": "repeats the entry title"})
            continue
        entry_text = " ".join([
            _entry_title(key, entry), _plain(entry.get("company")),
            *(_plain(bullet) for bullet in entry.get("bullets") or []),
        ])
        reason = check_entry_headline(
            headline, entry_text=entry_text, segment=segments.get(id(entry), ""),
            base_resume=base_resume, jd_runs=jd_runs, source_runs=source_runs,
        )
        if reason:
            report["dropped"].append({"id": item["id"], "headline": headline, "reason": reason})
            continue
        entry["subtitle"] = headline
        report["written"].append({"id": item["id"], "headline": headline})

    written_name = name_headline("" if skills_only else role, response.get("name_skills"), base_resume) if want_name else None
    report["name"] = written_name
    return updated, written_name, report
