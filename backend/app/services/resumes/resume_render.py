

from __future__ import annotations

from typing import Any

SECTION_ORDER = ("experience", "projects", "education", "certifications")

SECTION_HEADINGS = {
    "experience": "EXPERIENCE",
    "projects": "PROJECTS",
    "education": "EDUCATION",
    "certifications": "CERTIFICATIONS",
}


def _entry_headline(item: dict[str, Any], section: str) -> str:

    # Each section names its headline field differently and the differences
    # are load-bearing: education stores the qualification under `degree`,
    # projects under `name`, experience under `title`. Reading only `title`
    # renders every degree as a blank line, which the next parse reads back as
    # an entry with no name.
    if section == "projects":
        parts = [str(item.get("name") or item.get("title") or "").strip()]
    elif section == "education":
        parts = [str(item.get("degree") or item.get("title") or "").strip()]
    else:
        parts = [str(item.get("title") or "").strip()]
    organization = str(item.get("company") or item.get("organization") or item.get("school") or "").strip()
    if organization:
        parts.append(organization)
    dates = str(item.get("dates") or "").strip()
    if dates:
        parts.append(dates)
    return " — ".join(part for part in parts if part)


def render_resume_text(parsed: dict[str, Any]) -> str:

    lines: list[str] = []

    name = str(((parsed.get("candidate") or {}) or {}).get("name") or "").strip()
    if name:
        lines.append(name)
        lines.append("")

    skills = [str(skill).strip() for skill in (parsed.get("skills") or []) if str(skill).strip()]
    if skills:
        lines.append("SKILLS")
        lines.append(", ".join(skills))
        lines.append("")

    for section in SECTION_ORDER:
        raw_items = parsed.get(section) or []
        # Certifications are stored as bare strings, every other section as
        # dicts. Filtering on `isinstance(dict)` alone silently dropped the
        # whole certifications section.
        items = [
            {"title": item} if isinstance(item, str) else item
            for item in raw_items
            if isinstance(item, (str, dict)) and (item if isinstance(item, dict) else item.strip())
        ]
        if not items:
            continue
        lines.append(SECTION_HEADINGS[section])
        for item in items:
            headline = _entry_headline(item, section)
            if headline:
                lines.append(headline)
            wrote_bullet = False
            for bullet in item.get("highlights") or []:
                text = str(bullet or "").strip()
                if text:
                    lines.append(f"- {text}")
                    wrote_bullet = True
            # A blank line separates entries that SPAN lines, so a reader (and
            # the next parse) can tell where one job ends and the next begins.
            # Emitting it unconditionally put a blank line between every
            # certification, turning a four-line list into an airy column that
            # re-parses as separate sections.
            if wrote_bullet:
                lines.append("")
        # One blank line ends the section — and only one. The entry loop may
        # have just written it, and two in a row is drift: a no-op re-render
        # would differ from the stored text, which `save_resume_source` reads
        # as "the resume changed" and answers by deleting every parsed row.
        if lines and lines[-1].strip():
            lines.append("")

    # One trailing newline, never a run of blank lines: the count of blank
    # lines is part of the string equality that decides whether rows get wiped.
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines) + ("\n" if lines else "")


# ── The structured document as text ──────────────────────────────────────────
#
# `render_resume_text` above renders the PARSED shape: four entry types, flat
# skills, a name. That shape cannot hold a summary, a contact line, a job's
# location, a named skill group or a section the user invented, so once the
# base resume became a structured document it needed a renderer that can see
# all of it. Everything below renders `normalize_resume_for_latex`'s output —
# the same dict the LaTeX renderer prints and the editor draws.
#
# The two are deliberately NOT merged. `render_resume_text` still has a caller
# (`restore_resume_snapshot`, whose snapshots are the parsed shape) and its
# byte-for-byte output is asserted by tests that predate all of this.

CONTACT_JOINER = " · "


def _section_lines(lines: list[str], heading: str, body: list[str]) -> None:

    body = [line for line in body if line is not None]
    while body and not body[-1].strip():
        body.pop()
    if not body:
        return
    if lines and lines[-1].strip():
        lines.append("")
    lines.append(heading.upper())
    lines.extend(body)


def _joined(*parts: Any) -> str:

    return " — ".join(str(part or "").strip() for part in parts if str(part or "").strip())


def _entry_lines(headline: str, detail: str, bullets: Any) -> list[str]:
    lines: list[str] = []
    if headline:
        lines.append(headline)
    if detail:
        lines.append(detail)
    for bullet in bullets or []:
        text = str(bullet or "").strip()
        if text:
            lines.append(f"- {text}")
    # A blank line after an entry that spans lines, so the next parse can tell
    # where one job ends and the next begins. Not after a one-line entry — that
    # turns a compact list into an airy column which re-parses as sections.
    if len(lines) > 1:
        lines.append("")
    return lines


def render_document_text(
    resume: dict[str, Any],
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
) -> str:

    from app.services.resumes.tailoring.rendering import document as document_plan

    hidden = set(hidden_sections or [])
    order = [
        key
        for key in document_plan.ordered_section_keys(resume, section_order or [])
        if key not in hidden
    ]

    lines: list[str] = []
    name = str(resume.get("name") or "").strip()
    if name:
        lines.append(name)
    from app.services.resumes.tailoring.rendering.document import contact_parts

    contact = contact_parts(resume.get("contact"))
    if contact:
        lines.append(CONTACT_JOINER.join(contact))

    for key in order:
        if key == "summary":
            _section_lines(lines, "PROFESSIONAL SUMMARY", [str(resume.get("summary") or "").strip()])
        elif key == "skills":
            body: list[str] = []
            for group in resume.get("skills") or []:
                if not isinstance(group, dict):
                    continue
                items = [str(item or "").strip() for item in group.get("items") or []]
                items = [item for item in items if item]
                if not items:
                    continue
                label = str(group.get("label") or "").strip()
                body.append(f"{label}: {', '.join(items)}" if label else ", ".join(items))
            _section_lines(lines, str(resume.get("skills_section_title") or "Skills"), body)
        elif key == "experience":
            body = []
            for item in resume.get("experience") or []:
                if not isinstance(item, dict):
                    continue
                body.extend(_entry_lines(
                    _joined(item.get("title"), item.get("company"), item.get("dates")),
                    _joined(item.get("location"), item.get("subtitle")),
                    item.get("bullets"),
                ))
            _section_lines(lines, "EXPERIENCE", body)
        elif key == "education":
            body = []
            for item in resume.get("education") or []:
                if not isinstance(item, dict):
                    continue
                body.extend(_entry_lines(
                    _joined(item.get("degree"), item.get("school"), item.get("dates")),
                    _joined(item.get("location")),
                    item.get("bullets"),
                ))
            _section_lines(lines, "EDUCATION", body)
        elif key == "certifications":
            # ONE PER LINE, NO MARKER. The PDF sets these as an itemize, but
            # this text is parser and prompt input, and a certification is a
            # whole entry rather than a bullet under one — the same shape a
            # one-line job gets a few lines up.
            body = [
                str(item or "").strip()
                for item in resume.get("certifications") or []
                if str(item or "").strip()
            ]
            _section_lines(lines, "CERTIFICATIONS", body)
        elif key == "projects":
            for section in resume.get("additional_sections") or []:
                if not isinstance(section, dict):
                    continue
                body = []
                for item in section.get("items") or []:
                    if not isinstance(item, dict):
                        continue
                    body.extend(_entry_lines(
                        _joined(item.get("title"), item.get("dates")),
                        _joined(item.get("subtitle")),
                        item.get("bullets"),
                    ))
                _section_lines(lines, str(section.get("heading") or "Projects"), body)
        elif key.startswith("extra:"):
            for section in resume.get("extra_sections") or []:
                if not isinstance(section, dict) or section.get("key") != key:
                    continue
                body = []
                for item in section.get("items") or []:
                    if not isinstance(item, dict):
                        continue
                    body.extend(_entry_lines(
                        _joined(item.get("heading"), item.get("dates")),
                        _joined(item.get("subheading")),
                        item.get("bullets"),
                    ))
                _section_lines(lines, str(section.get("title") or "Section"), body)

    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines) + ("\n" if lines else "")
