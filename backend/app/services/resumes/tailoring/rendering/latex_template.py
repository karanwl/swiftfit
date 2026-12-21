"""A user-supplied LaTeX template wrapped around the generated resume body.

The template owns the preamble and visual design. SwiftFit owns the content:
the body is produced by `build_resume_latex_body`, which escapes every user
field, and is inserted at exactly one placeholder line. Page geometry, size and
leading come from the run's resolved layout, so the fitted page settings still
apply; a template that cannot satisfy them is reported by the compile check
in the browser, never silently replaced with the default design.
"""
from __future__ import annotations

import re
from typing import Any

from app.services.resumes.tailoring.rendering.rendering import (
    apply_latex_page_layout,
    build_resume_latex_body,
)

PLACEHOLDER = "%%SWIFTFIT_RESUME_BODY%%"
MAX_TEMPLATE_BYTES = 64 * 1024
SETTING_PREFIX = "latex-template:"

#: Commands that read or write files, run programs, or change how characters
#: are tokenised (which would defeat the body's escaping). BusyTeX compiles in
#: a browser sandbox, but a template is still untrusted input, so these are
#: refused outright rather than relied on being harmless.
_FORBIDDEN = (
    r"\\write18", r"\\immediate\s*\\write", r"\\openout", r"\\openin", r"\\read\b",
    r"\\input\b", r"\\include\b", r"\\includeonly\b", r"\\InputIfFileExists",
    r"\\directlua", r"\\luaexec", r"\\catcode", r"\\ShellEscape", r"\\shellescape",
    r"\\pdfshellescape", r"\\usepackage(\[[^\]]*\])?\{[^}]*shellesc[^}]*\}",
    r"\\newwrite", r"\\newread", r"\\special\b", r"\\pdfprimitive",
)
_FORBIDDEN_RE = re.compile("|".join(_FORBIDDEN))
_PAGE_COUNT_HOOK = (
    r"\makeatletter\AtEndDocument{\typeout{SWIFTFIT-PAGES:\the\c@page}}\makeatother"
)


def setting_key(user_id: int) -> str:
    return f"{SETTING_PREFIX}{user_id}"


def validate(template: str) -> list[str]:
    """Every reason this template cannot be used, in words the user can act on."""
    problems: list[str] = []
    if not isinstance(template, str) or not template.strip():
        return ["The template is empty."]
    if len(template.encode("utf-8")) > MAX_TEMPLATE_BYTES:
        problems.append(f"The template exceeds {MAX_TEMPLATE_BYTES // 1024} KB.")
    # Strip comments before structural checks; the placeholder itself is a
    # comment, so it is counted on the raw text.
    code = re.sub(r"(?<!\\)%.*", "", template)
    if not re.search(r"\\documentclass", code):
        problems.append("Add a \\documentclass line.")
    begin, end = code.find(r"\begin{document}"), code.find(r"\end{document}")
    if begin < 0 or end < 0 or end < begin:
        problems.append("Add \\begin{document} followed by \\end{document}.")
    count = template.count(PLACEHOLDER)
    if count != 1:
        problems.append(f"Put {PLACEHOLDER} on its own line exactly once inside the document body (found {count}).")
    else:
        at = template.find(PLACEHOLDER)
        raw_begin, raw_end = template.find(r"\begin{document}"), template.rfind(r"\end{document}")
        if not (0 <= raw_begin < at < raw_end):
            problems.append(f"{PLACEHOLDER} must be between \\begin{{document}} and \\end{{document}}.")
    blocked = sorted({match.group(0).strip() for match in _FORBIDDEN_RE.finditer(code)})
    if blocked:
        problems.append("Remove unsupported commands: " + ", ".join(blocked) + ".")
    return problems


def render(
    template: str,
    data: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    margin_vertical_in: float | None = None,
    margin_horizontal_in: float | None = None,
    font_size_pt: float | None = None,
    line_spacing: float | None = None,
) -> str:
    """The complete document: template preamble, escaped body, run layout."""
    problems = validate(template)
    if problems:
        raise ValueError(" ".join(problems))
    body = build_resume_latex_body(data, section_order=section_order, hidden_sections=hidden_sections)
    # An option-less `\usepackage{geometry}` would clash with the layout's own
    # options; normalise it so the fitted margins replace it instead.
    latex = re.sub(r"\\usepackage\{geometry\}", r"\\usepackage[margin=0.5in]{geometry}", template, count=1)
    latex = latex.replace(PLACEHOLDER, body, 1)
    latex = latex.replace(r"\begin{document}", _PAGE_COUNT_HOOK + "\n" + r"\begin{document}", 1)
    return apply_latex_page_layout(
        latex, margin_vertical_in, margin_horizontal_in, font_size_pt, line_spacing,
    )


#: A minimal working template, offered as a starting point and used in tests.
EXAMPLE_TEMPLATE = "\n".join([
    r"\documentclass[10pt,letterpaper]{article}",
    r"\usepackage[margin=0.5in]{geometry}",
    r"\usepackage[hidelinks]{hyperref}",
    r"\usepackage{mathptmx}",
    r"\setlength{\parindent}{0pt}",
    r"\setlength{\parskip}{3pt}",
    r"\pagenumbering{gobble}",
    r"\begin{document}",
    PLACEHOLDER,
    r"\end{document}",
])
