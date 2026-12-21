

from __future__ import annotations

import re
from typing import Any

# ── Inline text ──────────────────────────────────────────────────────────────

#: `escape_latex` folds every dash variant to a hyphen before it escapes, so
#: the PDF says "supply chain - pricing" where the model wrote an em dash. The
#: canvas showed the em dash, which is a visibly different character in the
#: line the user is reading. The fold belongs to the DOCUMENT, not to the LaTeX
#: escaper, so both renderers get the folded text and neither has to know.
_DASH_SUBSTITUTIONS = ((" — ", " - "), (" – ", " - "), ("—", "-"), ("–", "-"))

_BOLD_MARKER_RE = re.compile(r"\*\*([^*\n]{1,80}?)\*\*")

#: HTML EMPHASIS THE MODEL WAS NEVER ASKED FOR, folded here rather than printed.
#:
#: The rulebook asks for a bold span and `_BOLD_MARKER_RE` is the only markup
#: that reaches the page, so a model that reaches for `<b>` instead puts the
#: tags THEMSELVES on the resume: LaTeX escapes them to `$<$b$>$` and the PDF
#: shows the angle brackets to the recruiter. Reported from a live run 2026-09-14
#: on "contributed to a <b>25.6% reduction in fleet travel distance</b>".
#:
#: TELLING THE PROMPT WHICH MARKER TO USE IS THE FIX FOR THE CAUSE, and it is
#: made again in the rulebook. This is the fix for the CLASS: any model, any
#: prompt revision, any user's own custom prompt can emit these, and none of
#: them should be able to put a tag on a PDF.
#:
#: FOLDED IN `display_text`, WHICH IS THE ONE CHOKEPOINT. `rich_runs` calls it,
#: and `rich_runs` feeds the LaTeX renderer, the shared document plan that the
#: editor and DOCX read, AND `layout_fit`'s line counting — which was measuring
#: the width of the tag characters too.
#:
#: NARROW ON PURPOSE. Bold becomes bold; emphasis the page cannot render is
#: dropped rather than approximated; nothing else that looks like a tag is
#: touched, because "C++ <-> Python" and "<10ms" are real resume text.
_HTML_BOLD_RE = re.compile(r"</?(?:b|strong)\s*/?>", re.I)
_HTML_DROP_RE = re.compile(r"</?(?:i|em|u|span|p|li|ul|ol)\s*/?>", re.I)
_HTML_BREAK_RE = re.compile(r"<br\s*/?>", re.I)


def display_text(value: Any) -> str:

    text = str(value or "").strip()
    for old, new in _DASH_SUBSTITUTIONS:
        text = text.replace(old, new)
    text = _HTML_BREAK_RE.sub(" ", text)
    text = _HTML_BOLD_RE.sub("**", text)
    text = _HTML_DROP_RE.sub("", text)
    return text.strip()


def rich_runs(value: Any) -> list[dict[str, Any]]:

    text = display_text(value)
    runs: list[dict[str, Any]] = []
    cursor = 0
    for match in _BOLD_MARKER_RE.finditer(text):
        if match.start() > cursor:
            runs.append({"text": text[cursor:match.start()].replace("**", ""), "bold": False})
        runs.append({"text": match.group(1), "bold": True})
        cursor = match.end()
    if cursor < len(text):
        runs.append({"text": text[cursor:].replace("**", ""), "bold": False})
    return [run for run in runs if run["text"]] or ([{"text": "", "bold": False}] if text else [])


def runs_text(runs: list[dict[str, Any]]) -> str:

    return "".join(str(run.get("text") or "") for run in runs)


# ── Plan pieces ──────────────────────────────────────────────────────────────

Ref = list[Any]


def _field(text: Any, ref: Ref | None = None, placeholder: str = "") -> dict[str, Any]:

    return {"text": display_text(text), "ref": ref, "placeholder": placeholder}


def join_parts(parts: list[dict[str, Any]], joiner: str = " - ") -> str:

    return joiner.join(part["text"] for part in parts if part["text"])


def _entry_block(
    parts: list[dict[str, Any]], right: dict[str, Any], printable: bool = True
) -> dict[str, Any]:

    return {"kind": "entry", "parts": parts, "right": right, "printable": printable}


def _bullets_block(
    items: list[Any], ref_base: Ref, keep_empty: bool = False
) -> dict[str, Any] | None:

    if not items and not keep_empty:
        return None
    entries = [
        {
            "runs": rich_runs(value),
            "ref": [*ref_base, index],
            "printable": bool(display_text(value)),
        }
        for index, value in enumerate(items)
    ]
    return {
        "kind": "bullets",
        # The LIST's own path, not just each line's. An entry with no bullets
        # yet has no first item to read it off, and that is exactly the case
        # where the editor needs it — to append the first one.
        "ref": list(ref_base),
        "items": entries,
        "printable": any(e["printable"] for e in entries),
    }


def printable_items(block: dict[str, Any]) -> list[dict[str, Any]]:

    return [item for item in block["items"] if item["printable"]]


def _dated_entry_group(
    ref: Ref,
    title_parts: list[dict[str, Any]],
    dates: dict[str, Any],
    subtitle_parts: list[dict[str, Any]],
    bullets: list[Any],
    bullets_ref: Ref,
) -> dict[str, Any]:

    blocks: list[dict[str, Any]] = []
    if join_parts(title_parts) or dates["text"]:
        blocks.append(_entry_block(title_parts, dates))
    if join_parts(subtitle_parts):
        blocks.append({"kind": "subtitle", "parts": subtitle_parts, "printable": True})
    bullet_block = _bullets_block(bullets, bullets_ref, keep_empty=True)
    if bullet_block:
        blocks.append(bullet_block)
    if any(block["printable"] for block in blocks):
        return {"ref": ref, "printable": True, "blocks": blocks}
    # An entry the user just added has nothing in it yet. The PDF prints
    # nothing for it, and the editor MUST still show a row — otherwise "add a
    # job" appears to do nothing at all. Neither side can work that out from a
    # plan that simply omits it, so the plan says which it is: an empty title
    # line to click into, marked as not printing.
    return {
        "ref": ref,
        "printable": False,
        "blocks": blocks or [_entry_block(title_parts, dates, printable=False)],
    }


# ── Sections ─────────────────────────────────────────────────────────────────

SECTION_KEYS = ("summary", "experience", "skills", "projects", "education", "certifications")
SECTION_LABELS = {
    "summary": "Professional Summary",
    "experience": "Work Experience",
    "skills": "Technical Skills",
    "projects": "Projects",
    "education": "Education",
    "certifications": "Certifications",
}


def _section(key: str, resume: dict[str, Any]) -> dict[str, Any] | None:

    if key == "summary":
        text = display_text(resume["summary"])
        if not text:
            return None
        return {
            "key": key,
            "title": SECTION_LABELS["summary"],
            "title_ref": None,
            "groups": [{"ref": None, "printable": True, "blocks": [{"kind": "para", "runs": rich_runs(text), "ref": ["summary"], "printable": True}]}],
        }

    if key == "skills":
        groups = []
        for index, group in enumerate(resume["skills"]):
            # KEEP THE EMPTY ONE. "+ skill group" writes {label: "", items: []},
            # and dropping it here made that button do nothing visible.
            items = [display_text(item) for item in group["items"] if display_text(item)]
            groups.append({
                "ref": ["skills", index],
                "printable": bool(items),
                "blocks": [{
                    "kind": "skill",
                    "printable": bool(items),
                    # An unlabelled group is a bare list of skills in the PDF.
                    # The canvas printed the colon anyway, so every resume with
                    # a loose skill list opened with a stray ": ".
                    "label": _field(group["label"], ["skills", index, "label"], "Group"),
                    "items": _field(", ".join(items), ["skills", index, "items"], "comma, separated, skills"),
                }],
            })
        if not groups:
            return None
        return {
            "key": key,
            "title": display_text(resume["skills_section_title"]) or SECTION_LABELS["skills"],
            "title_ref": ["skills_section_title"],
            "groups": groups,
        }

    if key == "experience":
        groups = []
        for index, item in enumerate(resume["experience"]):
            group = _dated_entry_group(
                ["experience", index],
                [
                    _field(item["title"], ["experience", index, "title"], "Title"),
                    _field(item["company"], ["experience", index, "company"], "Company"),
                ],
                _field(item["dates"], ["experience", index, "dates"], "Dates"),
                [
                    _field(item["location"], ["experience", index, "location"], "Location"),
                    _field(item["subtitle"], ["experience", index, "subtitle"], ""),
                ],
                item["bullets"],
                ["experience", index, "bullets"],
            )
            groups.append(group)
        if not groups:
            return None
        return {"key": key, "title": SECTION_LABELS["experience"], "title_ref": None, "groups": groups}

    if key == "education":
        groups = []
        for index, item in enumerate(resume["education"]):
            group = _dated_entry_group(
                ["education", index],
                [
                    _field(item["degree"], ["education", index, "degree"], "Degree"),
                    _field(item["school"], ["education", index, "school"], "School"),
                ],
                _field(item["dates"], ["education", index, "dates"], "Dates"),
                [_field(item["location"], ["education", index, "location"], "Location")],
                item["bullets"],
                ["education", index, "bullets"],
            )
            groups.append(group)
        if not groups:
            return None
        return {"key": key, "title": SECTION_LABELS["education"], "title_ref": None, "groups": groups}

    if key == "certifications":
        base: Ref = ["certifications"]
        block = _bullets_block(resume["certifications"], base)
        if not block:
            return None
        return {
            "key": key,
            "title": SECTION_LABELS["certifications"],
            "title_ref": None,
            # ONE group: this is a single itemize, and its `\topsep` is charged
            # once around the whole list rather than per line.
            #
            # `printable` FOLLOWS THE ITEMS, and used to be hardcoded True —
            # the one section that opted out of the rule `section_prints`
            # exists to enforce. A list of rows that all print nothing (a model
            # returning certificate objects whose keys the normalizer did not
            # recognise, or an editor row the user added and never filled)
            # still counted as printable, so the PDF drew the heading and its
            # rule over empty space and then ended. Seen in production output:
            # a nurse's CERTIFICATIONS heading as the last line of the page
            # with her RN licence nowhere on it.
            "groups": [{
                "ref": None,
                "printable": any(item["printable"] for item in block["items"]),
                "blocks": [block],
            }],
        }

    if key == "projects":
        # The renderer treats Projects as one section even though the field is
        # a list, and it takes the HEADING from the resume — a model that calls
        # them "Selected Projects" gets that in the PDF. The canvas hardcoded
        # "Projects", so the two documents disagreed about a section title in
        # 12pt bold capitals at the top of a band.
        section = next(
            (item for item in resume["additional_sections"] if item and item["items"]),
            None,
        )
        if not section:
            return None
        position = resume["additional_sections"].index(section)
        groups = []
        for index, item in enumerate(section["items"]):
            base: Ref = ["additional_sections", position, "items", index]
            group = _dated_entry_group(
                base,
                [_field(item["title"], [*base, "title"], "Project")],
                _field(item["dates"], [*base, "dates"], "Dates"),
                [_field(item["subtitle"], [*base, "subtitle"], "")],
                item["bullets"],
                [*base, "bullets"],
            )
            groups.append(group)
        if not groups:
            return None
        return {
            "key": key,
            "title": display_text(section["heading"]) or SECTION_LABELS["projects"],
            "title_ref": ["additional_sections", position, "heading"],
            "groups": groups,
        }

    if key.startswith("extra:"):
        for position, section in enumerate(resume.get("extra_sections", [])):
            if section["key"] != key:
                continue
            groups = []
            for index, item in enumerate(section["items"]):
                base: Ref = ["extra_sections", position, "items", index]
                group = _dated_entry_group(
                    base,
                    [_field(item["heading"], [*base, "heading"], "")],
                    _field(item["dates"], [*base, "dates"], "Dates"),
                    [_field(item["subheading"], [*base, "subheading"], "")],
                    item["bullets"],
                    [*base, "bullets"],
                )
                groups.append(group)
            if not groups:
                return None
            return {
                "key": key,
                "title": display_text(section["title"]),
                "title_ref": ["extra_sections", position, "title"],
                "groups": groups,
            }
    return None


def _slugify(title: str) -> str:

    return re.sub(r"[^a-z0-9]+", "-", str(title or "").lower()).strip("-") or "section"


#: What a model calls a standard section when it does not use the schema key.
#:
#: MATCHED AGAINST `_canonical_section_term`, NOT THE RAW STRING. The table used
#: to be looked up with `raw.lower().strip()`, so it knew "technical skills" and
#: missed "technical_skills" — and a model writing `section_order` beside a
#: `section_title` of "Technical Skills" reaches for the snake_case form about
#: as often as the spaced one. When the lookup missed, the entry was dropped and
#: the section fell to the bottom of the page in the "forgot to list it" sweep:
#: Skills shipped BELOW Education and Certifications on a resume whose author
#: had ranked it third. Measured over 37 runs, 9 shipped in an order the model
#: did not ask for.
_SECTION_ALIASES = {
    "professional summary": "summary",
    "summary of qualifications": "summary",
    "professional profile": "summary",
    "profile": "summary",
    "career summary": "summary",
    "objective": "summary",
    "about": "summary",
    "work experience": "experience",
    "professional experience": "experience",
    "relevant experience": "experience",
    "employment": "experience",
    "employment history": "experience",
    "work history": "experience",
    "career history": "experience",
    "experience and achievements": "experience",
    "technical skills": "skills",
    "core skills": "skills",
    "key skills": "skills",
    "core competencies": "skills",
    "competencies": "skills",
    "skills and tools": "skills",
    "tools and technologies": "skills",
    "technical proficiencies": "skills",
    "areas of expertise": "skills",
    "certification": "certifications",
    "certifications and licenses": "certifications",
    "licenses and certifications": "certifications",
    "licenses": "certifications",
    "licences": "certifications",
    "licensure": "certifications",
    "credentials": "certifications",
    "education and certifications": "education",
    "academic background": "education",
    "selected projects": "projects",
    "key projects": "projects",
    "personal projects": "projects",
    "project experience": "projects",
}

#: Separators a model uses in place of a space, plus the noise words that turn
#: one name into three ("skills section", "the skills").
_SECTION_TERM_NOISE = ("section", "the")


def _canonical_section_term(raw: str) -> str:

    text = re.sub(r"[^a-z0-9]+", " ", str(raw or "").lower()).strip()
    words = [w for w in text.split() if w not in _SECTION_TERM_NOISE]
    return " ".join(words)


def resolve_section_order(resume: dict[str, Any]) -> list[str]:

    extra_by_slug = {
        section["key"].removeprefix("extra:"): section["key"]
        for section in resume.get("extra_sections", [])
    }
    order: list[str] = []
    for raw in resume.get("section_order_raw", []):
        lowered = raw.lower().strip()
        term = _canonical_section_term(raw)
        # "extra_sections" is the SCHEMA KEY, echoed by a model listing the
        # field rather than the sections inside it. Expanding it in place is
        # what keeps a career-break note where the model put it (right after
        # experience) instead of at the bottom under the certifications.
        if term in ("extra sections", "extra", "additional sections", "other sections"):
            for section in resume.get("extra_sections", []):
                if section["key"] not in order:
                    order.append(section["key"])
            continue
        key = (
            term.replace(" ", "") if term.replace(" ", "") in SECTION_KEYS else None
        ) or (term if term in SECTION_KEYS else None) or _SECTION_ALIASES.get(term)
        if not key:
            slug = _slugify(raw)
            key = extra_by_slug.get(slug) or (
                lowered if lowered.startswith("extra:") and lowered in extra_by_slug.values() else None
            )
        if key and key not in order:
            order.append(key)
    for key in SECTION_KEYS:
        # `_section` is truthy for a section holding only an unfilled row, and
        # that is deliberate — but a section that prints NOTHING must not be
        # appended here as though the model had forgotten it.
        section = _section(key, resume)
        if key not in order and section and any(g["printable"] for g in section["groups"]):
            order.append(key)
    for section in resume.get("extra_sections", []):
        if section["key"] not in order:
            order.append(section["key"])
    return order


def ordered_section_keys(
    resume: dict[str, Any],
    section_order: list[str] | None = None,
) -> list[str]:

    model_order = resolve_section_order(resume)
    if not section_order:
        return model_order
    valid = set(model_order) | set(SECTION_KEYS)
    order = [key for key in section_order if key in valid]
    return order + [key for key in model_order if key not in order]


def contact_parts(contact: Any) -> list[str]:

    if isinstance(contact, dict):
        parts = [
            display_text(contact.get("email")),
            display_text(contact.get("phone")),
            display_text(contact.get("location")),
        ]
        parts += [display_text(item) for item in (contact.get("links") or [])]
        return [part for part in parts if part]
    if isinstance(contact, str):
        items = [part.strip() for part in contact.split(" · ")]
    else:
        items = contact or []
    return [display_text(item) for item in items if display_text(item)]


def resume_plan(
    resume: dict[str, Any],
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
) -> dict[str, Any]:

    hidden = set(hidden_sections or [])
    sections = []
    for key in ordered_section_keys(resume, section_order):
        section = _section(key, resume)
        if section:
            sections.append({**section, "hidden": key in hidden})

    header = None
    name = display_text(resume["name"])
    contact = contact_parts(resume.get("contact"))
    target_title = display_text(resume.get("target_title"))
    if name or target_title or contact:
        header = {
            "name": _field(name, ["name"], "Your name"),
            # THE HEADLINE IS ITS OWN LINE under the name. It used to lead the
            # contact line, which was fine for a bare job title and unreadable
            # once it carried the stack ("Data Engineer | Python · Spark ·
            # dana@example.com · ..."). Empty means no line, not a blank one.
            "headline": _field(target_title, ["target_title"], "Headline"),
            "contact": _field(" · ".join(contact), ["contact"], "email · phone · city"),
        }
    return {"header": header, "sections": sections}


def section_prints(section: dict[str, Any]) -> bool:

    return not section["hidden"] and any(group["printable"] for group in section["groups"])


def visible_sections(plan: dict[str, Any]) -> list[dict[str, Any]]:

    return [section for section in plan["sections"] if section_prints(section)]


def printable_groups(section: dict[str, Any]) -> list[dict[str, Any]]:

    return [group for group in section["groups"] if group["printable"]]


def printable_blocks(group: dict[str, Any]) -> list[dict[str, Any]]:

    return [block for block in group["blocks"] if block["printable"]]
