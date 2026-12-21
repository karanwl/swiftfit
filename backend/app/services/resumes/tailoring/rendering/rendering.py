

from __future__ import annotations

import re
from typing import Any

from app.services.resumes.tailoring.rendering import document
from app.services.resumes.tailoring.rendering.document import display_text, rich_runs


def as_list(value: Any) -> list[Any]:

    if value is None:
        return []
    return value if isinstance(value, list) else [value]


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = re.compile(r"[+]?[\d().\-\s]{7,}")
_URL_RE = re.compile(r"^(https?://|[\w-]+\.(?:com|ca|org|net|io|dev|co|ai|me|gg)(?:/\S*)?)$")


def _contact_details(source: dict[str, Any]) -> dict[str, Any]:

    raw = source.get("contact") or source.get("contact_info")
    if isinstance(raw, dict):
        return {
            "email": clean_text(raw.get("email")),
            "phone": clean_text(raw.get("phone")),
            "location": clean_text(raw.get("location")),
            "links": [clean_text(item) for item in as_list(raw.get("links")) if clean_text(item)],
        }
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(" · ")]
    else:
        items = as_list(raw)
    items = [clean_text(item) for item in items if clean_text(item)]
    email, phone, location = "", "", ""
    links: list[str] = []
    for item in items:
        if not email and _EMAIL_RE.match(item):
            email = item
        elif not phone and _PHONE_RE.match(item) and sum(ch.isdigit() for ch in item) >= 6:
            phone = item
        elif _URL_RE.match(item):
            links.append(item)
        elif not location:
            location = item
        else:
            links.append(item)
    return {"email": email, "phone": phone, "location": location, "links": links}


def _slugify(title: str) -> str:

    return re.sub(r"[^a-z0-9]+", "-", str(title or "").lower()).strip("-") or "section"


def clean_text(value: Any) -> str:

    return str(value or "").strip()


def escape_latex(value: Any) -> str:

    return escape_latex_text(display_text(value))


def escape_latex_text(text: str) -> str:

    replacements = {
        "\\": r"\textbackslash{}",
        "{": r"\{",
        "}": r"\}",
        "$": r"\$",
        "&": r"\&",
        "#": r"\#",
        "_": r"\_",
        "%": r"\%",
        "^": r"\textasciicircum{}",
        "~": r"\textasciitilde{}",
        "<": r"$<$",
        ">": r"$>$",
        # Headlines separate with both ("Data Engineer | Python · Spark"). A
        # bare `|` sets as an em dash in OT1, and the middle dot is written the
        # way the contact line already writes it.
        "|": r"\textbar{}",
        "·": r"\textperiodcentered{}",
    }
    return "".join(replacements.get(char, char) for char in str(text))


def escape_latex_runs(runs: list[dict[str, Any]]) -> str:

    out = []
    for run in runs:
        text = escape_latex_text(str(run.get("text") or ""))
        out.append(r"\textbf{" + text + "}" if run.get("bold") and text else text)
    return "".join(out)


def escape_latex_rich(value: Any) -> str:

    return escape_latex_runs(rich_runs(value))


#: Where a model puts the certificate's NAME, its ISSUER, and its DATE when it
#: returns an object instead of the string the schema asks for. Ordered by how
#: specific the key is, so "name" beats "title" beats the education-shaped
#: "degree" a model reaches for when the certificate is a licence.
_CERT_NAME_KEYS = ("name", "title", "certification", "certificate", "credential", "degree", "label", "text")
_CERT_ISSUER_KEYS = ("issuer", "authority", "organization", "organisation", "school", "institution", "provider", "board", "vendor")
_CERT_DATE_KEYS = ("date", "dates", "year", "issued", "period", "expiration", "expires", "valid_through")


def certification_text(value: Any) -> str:

    if isinstance(value, str):
        return clean_text(value)
    if not isinstance(value, dict):
        return clean_text(value)
    name = ""
    for key in _CERT_NAME_KEYS:
        name = clean_text(value.get(key))
        if name:
            break
    parts = [name]
    lowered = name.lower()
    for keys in (_CERT_ISSUER_KEYS, _CERT_DATE_KEYS):
        for key in keys:
            # A leading dash is how a model writes a continuation ("- In
            # Progress"); joined with a comma it prints as ", - In Progress".
            detail = clean_text(value.get(key)).lstrip("-–—•").strip()
            # "SHRM-CP, SHRM, 2021" is noise; "SHRM-CP" plus "2021" is not.
            if detail and detail.lower() not in lowered:
                parts.append(detail)
                lowered = f"{lowered} {detail.lower()}"
                break
    joined = ", ".join(part for part in parts if part)
    if joined:
        return joined
    # Unrecognised keys entirely: print what the object says rather than a
    # blank row, which is how a real credential used to disappear in silence.
    return ", ".join(clean_text(v) for v in value.values() if clean_text(v))


def normalize_resume_for_latex(data: dict[str, Any]) -> dict[str, Any]:

    source = data.get("resume") if isinstance(data.get("resume"), dict) else data
    skills_source = source.get("skills")
    if isinstance(skills_source, dict):
        skills = [
            {
                "label": clean_text(group.get("title") or group.get("label") or group.get("category")),
                "items": [clean_text(item) for item in as_list(group.get("items") or group.get("skills") or group.get("terms")) if clean_text(item)],
            }
            for group in as_list(skills_source.get("groups"))
            if isinstance(group, dict)
        ]
        skills_title = clean_text(skills_source.get("section_title") or "Technical Skills")
    else:
        skills = []
        for item in as_list(skills_source):
            if isinstance(item, str):
                skills.append({"label": "", "items": [clean_text(item)]})
            elif isinstance(item, dict):
                skills.append({
                    "label": clean_text(item.get("label") or item.get("category") or item.get("name") or item.get("title")),
                    "items": [clean_text(skill) for skill in as_list(item.get("items") or item.get("skills") or item.get("values")) if clean_text(skill)],
                })
        # Our own output carries the title beside the groups rather than inside
        # them, so a re-normalize would otherwise reset a custom section name.
        skills_title = clean_text(source.get("skills_section_title")) or "Technical Skills"

    projects_source = source.get("projects")
    additional = [section for section in as_list(source.get("additional_sections"))
                  if isinstance(section, dict) and section.get("items")]
    # `additional_sections` was historically the normalized Projects slot.
    # Agents also submit other named sections there. Only a Projects-labelled
    # section is Projects; preserve every other one as a custom section instead
    # of silently taking the first and discarding the rest.
    project_from_additional = None
    project_from_extra = None
    project_names = ("projects", "selected-projects", "personal-projects", "key-projects", "selected-work")
    if projects_source is None:
        project_from_additional = next((section for section in additional
            if _slugify(section.get("heading") or section.get("title") or "") in project_names), None)
        if project_from_additional is not None:
            projects_source = project_from_additional
        else:
            project_from_extra = next((section for section in as_list(source.get("extra_sections"))
                if isinstance(section, dict) and section.get("items") and
                _slugify(section.get("title") or section.get("heading") or "") in project_names), None)
            if project_from_extra is not None:
                projects_source = project_from_extra
    project_section = None
    if isinstance(projects_source, dict):
        project_items = (
            projects_source.get("items")
            or projects_source.get("projects")
        )
        project_heading = clean_text(
            projects_source.get("section_title")
            or projects_source.get("heading")
            or projects_source.get("title")
            or "Projects"
        )
    else:
        project_items = projects_source
        project_heading = "Projects"
    projects = []
    for project in as_list(project_items):
        if isinstance(project, dict):
            projects.append({
                "title": clean_text(project.get("name") or project.get("title") or project.get("heading")),
                "subtitle": clean_text(project.get("subtitle") or project.get("description")),
                "dates": clean_text(project.get("dates") or project.get("date") or project.get("period")),
                # The parsed row shape calls bullets `highlights` — same alias
                # experience already accepts. Without it, `_document_from_parsed`
                # widened an upload-only account's projects into a document
                # that kept the titles and silently dropped every bullet.
                "bullets": [clean_text(item) for item in as_list(project.get("bullets") or project.get("items") or project.get("highlights"))],
            })
    if projects:
        project_section = {"heading": project_heading, "items": projects}

    extra_sections = []
    for section in [*as_list(source.get("extra_sections")),
                    *(item for item in additional if item is not project_from_additional)]:
        if section is project_from_extra or not isinstance(section, dict):
            continue
        title = clean_text(section.get("title") or section.get("heading"))
        items = []
        for item in as_list(section.get("items")):
            if isinstance(item, str):
                if clean_text(item):
                    items.append({"heading": "", "subheading": "", "dates": "", "bullets": [clean_text(item)]})
                continue
            if not isinstance(item, dict):
                continue
            items.append({
                "heading": clean_text(item.get("heading") or item.get("name") or item.get("title")),
                "subheading": clean_text(item.get("subheading") or item.get("subtitle") or item.get("description")),
                "dates": clean_text(item.get("dates") or item.get("date") or item.get("period")),
                "bullets": [clean_text(b) for b in as_list(item.get("bullets") or item.get("items"))],
            })
        # AN EMPTY ROW IS NOT NOTHING, it is a row somebody just added. This
        # used to drop it, which meant "+ section" on the editing surface added
        # a section that vanished on the next autosave. The plan already draws
        # the distinction properly — the group comes back `printable: False`,
        # so the editor shows it and no renderer prints it — and that is a
        # better answer than deleting the user's half-finished work for them.
        # A section with NO items at all still goes: there is nothing to show.
        if title and items:
            extra_sections.append({"key": f"extra:{_slugify(title)}", "title": title, "items": items})

    return {
        "name": clean_text(source.get("name") or source.get("candidate_name")),
        "target_title": clean_text(source.get("target_title")),
        "contact": _contact_details(source),
        "summary": clean_text(source.get("summary") or source.get("professional_summary")),
        "skills_section_title": skills_title,
        "skills": skills,
        "experience": [
            {
                "title": clean_text(item.get("title") or item.get("role") or item.get("position")),
                "company": clean_text(item.get("company") or item.get("organization") or item.get("employer")),
                "location": clean_text(item.get("location")),
                "dates": clean_text(item.get("dates") or item.get("date") or item.get("period")),
                "subtitle": clean_text(item.get("subtitle")),
                "bullets": [clean_text(bullet) for bullet in as_list(item.get("bullets") or item.get("highlights") or item.get("responsibilities"))],
            }
            for item in as_list(source.get("experience") or source.get("work_experience") or source.get("employment"))
            if isinstance(item, dict)
        ],
        "education": [
            {
                "degree": clean_text(item.get("degree") or item.get("program") or item.get("title")),
                "school": clean_text(item.get("school") or item.get("institution") or item.get("company")),
                "location": clean_text(item.get("location")),
                "dates": clean_text(item.get("dates") or item.get("date") or item.get("period")),
                # `highlights` is the parsed row shape's name for bullets; the
                # pre-import floor used to drop them here for the same reason
                # projects did.
                "bullets": [clean_text(bullet) for bullet in as_list(item.get("bullets") or item.get("details") or item.get("highlights"))],
            }
            for item in as_list(source.get("education"))
            if isinstance(item, dict)
        ],
        "certifications": [
            certification_text(cert)
            for cert in as_list(source.get("certifications") or source.get("certificates"))
        ],
        "additional_sections": [project_section] if project_section else [],
        "extra_sections": extra_sections,
        "section_order_raw": [
            clean_text(entry)
            for entry in as_list(source.get("section_order") or source.get("section_order_raw"))
            if clean_text(entry)
        ],
    }

SECTION_KEYS = document.SECTION_KEYS
SECTION_LABELS = document.SECTION_LABELS


def resolve_section_order(resume: dict[str, Any]) -> list[str]:

    return document.resolve_section_order(resume)


def _section_heading(title: str) -> str:

    return (
        r"\vspace{0.6ex}"
        r"{\noindent\large\bfseries " + escape_latex(clean_text(title).upper()) + r"}\par\nopagebreak"
        r"\vspace{0.3ex}\hrule height 0.5pt\nopagebreak\vspace{0.75ex}"
    )


def _render_block(block: dict[str, Any]) -> str:

    kind = block["kind"]
    if kind == "para":
        return escape_latex_runs(block["runs"])
    if kind == "skill":
        label = block["label"]["text"]
        prefix = (r"\textbf{" + escape_latex(label) + r":} ") if label else ""
        return prefix + escape_latex(block["items"]["text"])
    if kind == "entry":
        left = escape_latex(document.join_parts(block["parts"]))
        dates = block["right"]["text"]
        return r"\textbf{" + left + "}" + (f" \\hfill {escape_latex(dates)}" if dates else "")
    if kind == "subtitle":
        return r"\textit{" + escape_latex(document.join_parts(block["parts"])) + "}"
    if kind == "bullets":
        live = document.printable_items(block)
        if not live:
            # An `itemize` with no `\item` is a LaTeX error, not a blank line.
            return ""
        items = "\n".join(f"  \\item {escape_latex_runs(item['runs'])}" for item in live)
        return "\\begin{itemize}\n" + items + "\n\\end{itemize}"
    return ""


def _render_section_lines(key: str, resume: dict[str, Any]) -> list[str]:

    section = document._section(key, resume)
    if not section:
        return []
    if not document.section_prints({**section, "hidden": False}):
        return []
    lines = [_section_heading(section["title"])]
    for group in document.printable_groups(section):
        lines.extend(_render_block(block) for block in document.printable_blocks(group))
    return [line for line in lines if line]


def available_sections(data: dict[str, Any]) -> list[str]:

    plan = document.resume_plan(normalize_resume_for_latex(data))
    return [section["key"] for section in plan["sections"]]


def build_resume_latex_body(
    data: dict[str, Any],
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
) -> str:

    plan = document.resume_plan(
        normalize_resume_for_latex(data),
        section_order=section_order,
        hidden_sections=hidden_sections,
    )
    lines: list[str] = []
    header = plan["header"]
    if header:
        lines.append(r"\begin{center}")
        if header["name"]["text"]:
            lines.append(r"{\LARGE \textbf{" + escape_latex(header["name"]["text"]) + "}}")
        if header["headline"]["text"]:
            lines.append(escape_latex(header["headline"]["text"]))
        if header["contact"]["text"]:
            lines.append(
                " \\textperiodcentered{} ".join(
                    escape_latex(part) for part in header["contact"]["text"].split(" · ")
                )
            )
        lines.append(r"\end{center}")
    for section in document.visible_sections(plan):
        lines.append(_section_heading(section["title"]))
        for group in document.printable_groups(section):
            lines.extend(_render_block(block) for block in document.printable_blocks(group))
    return "\n\n".join(line for line in lines if line)

DEFAULT_MARGIN_IN = 0.5
MIN_MARGIN_IN = 0.3
#: HALF AN INCH, and it is the default too: the owner's rule (2026-09-17) is
#: that no layout - the reader's slider, the fitter's sparse-page branch, a
#: stored preference - opens the margins past it. A short page is filled
#: with leading or left honest, never with white space at the edges.
MAX_MARGIN_IN = 0.5
DEFAULT_FONT_SIZE_PT = 10.0
#: Raised from 8.0 (owner's rule, 2026-09-21): the tight end of the fitter's
#: escalation is a size a reader has to actually read, not just a number that
#: makes a page fit. 9.5pt is still a quarter-point step below the default, so
#: `layout_at`'s font stage still has somewhere to go before falling back to
#: line spacing and margin.
MIN_FONT_SIZE_PT = 9.5
MAX_FONT_SIZE_PT = 14.0
DEFAULT_LINE_SPACING = 1.0
#: RAISED FROM 0.8 (owner's rule, 2026-09-22). The fitter had been closing
#: leading to 0.92 — below single spacing — to hold a page, and at 9.5pt that
#: reads as type set solid: the page fits and the reader can see what it cost.
#: 0.95 is the floor now, so the escalation has to find its room in type size
#: and margins first, and a page that cannot hold its content at 0.95 gets its
#: CONTENT cut rather than its leading.
MIN_LINE_SPACING = 0.95
#: 1.15, the roomy fitter's own top: past it a page reads as double-spaced
#: filler. Owner's rule, 2026-09-17, alongside the half-inch margin cap.
MAX_LINE_SPACING = 1.15


def _clamp_margin(value: float | None) -> float:
    if value is None:
        return DEFAULT_MARGIN_IN
    try:
        value = float(value)
    except (TypeError, ValueError):
        return DEFAULT_MARGIN_IN
    return max(MIN_MARGIN_IN, min(MAX_MARGIN_IN, value))


def _clamp_layout_number(value: float | None, default: float, minimum: float, maximum: float) -> float:
    if value is None:
        return default
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def _pt(value: float) -> str:

    text = f"{value:.2f}"
    return text[:-1] if text.endswith("0") else text  # two decimals in, so one always remains


def apply_latex_page_layout(
    latex: str,
    margin_vertical_in: float | None = None,
    margin_horizontal_in: float | None = None,
    font_size_pt: float | None = None,
    line_spacing: float | None = None,
) -> str:

    vertical = _clamp_margin(margin_vertical_in)
    horizontal = _clamp_margin(margin_horizontal_in)
    font_size = _clamp_layout_number(font_size_pt, DEFAULT_FONT_SIZE_PT, MIN_FONT_SIZE_PT, MAX_FONT_SIZE_PT)
    spacing = _clamp_layout_number(line_spacing, DEFAULT_LINE_SPACING, MIN_LINE_SPACING, MAX_LINE_SPACING)
    base_leading = font_size * 1.2
    geometry = f"top={vertical}in,bottom={vertical}in,left={horizontal}in,right={horizontal}in"
    geometry_line = r"\usepackage[" + geometry + r"]{geometry}"
    spacing_line = f"\\renewcommand{{\\baselinestretch}}{{{spacing:.2f}}}"
    font_line = f"\\fontsize{{{_pt(font_size)}pt}}{{{_pt(base_leading)}pt}}\\selectfont"

    updated, count = re.subn(r"\\usepackage\[[^\]]*\]\{geometry\}", lambda _: geometry_line, latex, count=1)
    if not count:
        updated = updated.replace(r"\begin{document}", geometry_line + "\n" + r"\begin{document}", 1)
    updated, count = re.subn(
        r"\\renewcommand\{\\baselinestretch\}\{[^}]*\}", lambda _: spacing_line, updated, count=1
    )
    if not count:
        updated = updated.replace(r"\begin{document}", spacing_line + "\n" + r"\begin{document}", 1)
    updated, count = re.subn(
        r"\\fontsize\{[^}]*\}\{[^}]*\}\\selectfont", lambda _: font_line, updated, count=1
    )
    if not count:
        updated = updated.replace(r"\begin{document}", r"\begin{document}" + "\n" + font_line, 1)
    return updated


def build_resume_latex(
    data: dict[str, Any],
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    margin_vertical_in: float | None = None,
    margin_horizontal_in: float | None = None,
    font_size_pt: float | None = None,
    line_spacing: float | None = None,
) -> str:

    body = build_resume_latex_body(data, section_order=section_order, hidden_sections=hidden_sections)
    latex = "\n".join([
        r"\documentclass[10pt,letterpaper]{article}",
        r"\usepackage[margin=0.55in]{geometry}",
        r"\usepackage[hidelinks]{hyperref}",
        # `mathptmx` IS Times — the same base-14 face `pdf_writer` draws
        # with, so the .tex download and the PDF are one document.
        r"\usepackage{mathptmx}",
        r"\setlength{\parindent}{0pt}",
        r"\setlength{\parskip}{3pt}",
        r"\makeatletter",
        r"\renewcommand{\@listI}{\leftmargin1.5em \itemsep0pt \parsep0pt \topsep2pt \partopsep0pt}",
        r"\makeatother",
        r"\pagenumbering{gobble}",
        r"\begin{document}",
        body,
        r"\end{document}",
    ])
    return apply_latex_page_layout(
        latex, margin_vertical_in, margin_horizontal_in, font_size_pt, line_spacing
    )
