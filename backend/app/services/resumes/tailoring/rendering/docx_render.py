

from __future__ import annotations

import io
import zipfile
from typing import Any
from xml.sax.saxutils import escape

from app.services.resumes.tailoring.rendering import document
from app.services.resumes.tailoring.rendering.layout_fit import (
    CLASS_LARGE_PT,
    CLASS_XLARGE_PT,
    HELVETICA_EX_RATIO,
    LIST_LEFTMARGIN_EM,
    LIST_TOPSEP_PT,
    PARSKIP_PT,
    _plan_for,
)
from app.services.resumes.tailoring.rendering.pdf_render import (
    HEADING_RULE_PT,
    HEADING_SPACE_AFTER_RULE_EX,
    HEADING_SPACE_AFTER_TITLE_EX,
    HEADING_SPACE_BEFORE_EX,
)
from app.services.resumes.tailoring.rendering.rendering import (
    DEFAULT_FONT_SIZE_PT,
    DEFAULT_LINE_SPACING,
    DEFAULT_MARGIN_IN,
    MAX_FONT_SIZE_PT,
    MAX_LINE_SPACING,
    MIN_FONT_SIZE_PT,
    MIN_LINE_SPACING,
    _clamp_layout_number,
    _clamp_margin,
)

#: Word measures type in half-points and everything else in twentieths of a
#: point ("twips"). Both are integers in the file, so both are rounded here
#: rather than left for the reader's Word to guess at.
_HALF_POINT = 2
_TWIPS_PER_POINT = 20
_TWIPS_PER_INCH = 1440

#: Matched to the PDF, which draws Times-Roman. "Times New Roman" is the face
#: Word actually has that is metric-compatible with it, so a document opened on
#: a machine with neither still breaks lines in roughly the same places.
_FONT = "Times New Roman"

#: Section and name sizes follow the same fixed class sizes as the PDF.
_HEADING_PT = CLASS_LARGE_PT
_NAME_PT = CLASS_XLARGE_PT


def _run_xml(text: str, *, bold: bool = False, italic: bool = False, size_pt: float) -> str:

    props = [f'<w:rFonts w:ascii="{_FONT}" w:hAnsi="{_FONT}"/>']
    if bold:
        props.append("<w:b/>")
    if italic:
        props.append("<w:i/>")
    props.append(f'<w:sz w:val="{round(size_pt * _HALF_POINT)}"/>')
    props.append(f'<w:szCs w:val="{round(size_pt * _HALF_POINT)}"/>')
    # `xml:space="preserve"` or Word eats the space between two runs, which is
    # every bold anchor in the document: "**nine years** of" becomes "nine
    # yearsof".
    return (
        f'<w:r><w:rPr>{"".join(props)}</w:rPr>'
        f'<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'
    )


def _para_xml(
    runs: list[str],
    *,
    spacing: float,
    font_pt: float,
    align: str = "",
    indent_twips: int = 0,
    space_before_pt: float = 0.0,
    space_after_pt: float = 0.0,
    bullet: bool = False,
    rule_below: bool = False,
    keep_next: bool = False,
    tab_twips: int = 0,
) -> str:

    props: list[str] = []
    if align:
        props.append(f'<w:jc w:val="{align}"/>')
    if keep_next:
        props.append('<w:keepNext/>')
    # THE TAB STOP IS DECLARED ON THE PARAGRAPH THAT USES IT, not once as a
    # document default. `<w:docDefaults>` is a styles.xml element and Word
    # rejects the whole file when it appears inside `<w:document>` — the symptom
    # is "unreadable content", not a missing tab, so it is worth the repetition.
    if tab_twips:
        props.append(f'<w:tabs><w:tab w:val="right" w:pos="{tab_twips}"/></w:tabs>')
    if bullet:
        # A literal bullet avoids a dangling numbering-part reference. The
        # first line starts where the PDF paints its bullet; both the text
        # after the tab and every continuation line start at the text indent.
        # Without an explicit stop, Word sends the literal tab in the text to
        # its next default stop (usually 0.5in), so only the first line wraps
        # much earlier than the rest of the bullet.
        hanging = round(font_pt * LIST_LEFTMARGIN_EM * 0.65 * _TWIPS_PER_POINT)
        props.append(f'<w:ind w:left="{indent_twips}" w:hanging="{hanging}"/>')
        props.append(f'<w:tabs><w:tab w:val="left" w:pos="{indent_twips}"/></w:tabs>')
    elif indent_twips:
        props.append(f'<w:ind w:left="{indent_twips}"/>')
    props.append(
        f'<w:spacing w:before="{round(space_before_pt * _TWIPS_PER_POINT)}"'
        f' w:after="{round(space_after_pt * _TWIPS_PER_POINT)}"'
        f' w:line="{round(font_pt * 1.2 * spacing * _TWIPS_PER_POINT)}" w:lineRule="exact"/>'
    )
    if rule_below:
        # Word stores border thickness in eighth-points and border-to-text
        # space in whole points. These approximate the PDF's rule and 0.3ex
        # gap without baking a different heading layout into this renderer.
        rule_size = round(HEADING_RULE_PT * 8)
        rule_space = round(HEADING_SPACE_AFTER_TITLE_EX * HELVETICA_EX_RATIO * font_pt)
        props.append(
            f'<w:pBdr><w:bottom w:val="single" w:sz="{rule_size}"'
            f' w:space="{rule_space}" w:color="000000"/></w:pBdr>'
        )
    return f'<w:p><w:pPr>{"".join(props)}</w:pPr>{"".join(runs)}</w:p>'


def _block_paragraphs(
    block: dict[str, Any], font_pt: float, spacing: float, gap_pt: float, tab_twips: int
) -> list[str]:

    kind = block["kind"]

    if kind == "para":
        runs = [
            _run_xml(run["text"], bold=bool(run.get("bold")), size_pt=font_pt)
            for run in block["runs"]
        ]
        return [_para_xml(runs, spacing=spacing, font_pt=font_pt, space_before_pt=gap_pt)]

    if kind == "skill":
        label = block["label"]["text"]
        runs = []
        if label:
            runs.append(_run_xml(f"{label}: ", bold=True, size_pt=font_pt))
        runs.append(_run_xml(block["items"]["text"], size_pt=font_pt))
        return [_para_xml(runs, spacing=spacing, font_pt=font_pt, space_before_pt=gap_pt)]

    if kind == "entry":
        # THE PDF PUSHES THE DATES TO THE RIGHT MARGIN WITH `\hfill`. Word has
        # no such primitive in a plain paragraph, so this uses the mechanism
        # Word does have: a right-aligned tab stop at the text column's edge.
        # The alternative — a two-cell table — survives round trips badly and is
        # the first thing an ATS parser reads out of order.
        left = document.join_parts(block["parts"])
        right = str((block.get("right") or {}).get("text") or "")
        runs = [_run_xml(left, bold=True, size_pt=font_pt)]
        if right:
            # THE TAB CARRIES THE FONT TOO. A run with no `rPr` inherits Word's
            # default — Times at 12pt — and a 12pt tab on a 10pt line sets the
            # whole line's height from the one character nobody can see.
            runs.append(
                f'<w:r><w:rPr><w:rFonts w:ascii="{_FONT}" w:hAnsi="{_FONT}"/>'
                f'<w:sz w:val="{round(font_pt * _HALF_POINT)}"/></w:rPr><w:tab/></w:r>'
            )
            runs.append(_run_xml(right, size_pt=font_pt))
        return [
            _para_xml(
                runs,
                spacing=spacing,
                font_pt=font_pt,
                space_before_pt=gap_pt,
                tab_twips=tab_twips,
            )
        ]

    if kind == "subtitle":
        left = document.join_parts(block["parts"])
        return [
            _para_xml(
                [_run_xml(left, italic=True, size_pt=font_pt)],
                spacing=spacing,
                font_pt=font_pt,
                space_before_pt=gap_pt,
            )
        ]

    if kind == "bullets":
        live = document.printable_items(block)
        if not live:
            return []
        indent = round(LIST_LEFTMARGIN_EM * font_pt * _TWIPS_PER_POINT)
        out = []
        for index, item in enumerate(live):
            # A tab character inside <w:t> is not a Word tab stop. Emit a real
            # <w:tab/> so Word honors the paragraph's 1.5em text position.
            runs = [
                _run_xml("•", size_pt=font_pt),
                f'<w:r><w:rPr><w:rFonts w:ascii="{_FONT}" w:hAnsi="{_FONT}"/>'
                f'<w:sz w:val="{round(font_pt * _HALF_POINT)}"/></w:rPr><w:tab/></w:r>',
            ] + [
                _run_xml(run["text"], bold=bool(run.get("bold")), size_pt=font_pt)
                for run in item["runs"]
            ]
            out.append(
                _para_xml(
                    runs,
                    spacing=spacing,
                    font_pt=font_pt,
                    indent_twips=indent,
                    bullet=True,
                    # `\topsep` charged at the top of the list and the bottom,
                    # nothing between items — the same shape the other two
                    # renderers use.
                    space_before_pt=(gap_pt + LIST_TOPSEP_PT) if index == 0 else 0.0,
                    space_after_pt=LIST_TOPSEP_PT if index == len(live) - 1 else 0.0,
                )
            )
        return out

    # An unknown kind draws nothing, which is what both the height model and the
    # PDF renderer do with it. The renderers must agree even about blocks none
    # of them understands.
    return []


def _document_xml(
    plan: dict[str, Any],
    *,
    font_pt: float,
    spacing: float,
    margin_v_in: float,
    margin_h_in: float,
) -> str:
    body: list[str] = []
    #: Where an entry line's dates land: the right edge of the text column, which
    #: is what `\hfill` reaches in the PDF.
    column_twips = round((8.5 - 2 * margin_h_in) * _TWIPS_PER_INCH)
    header = plan.get("header")
    if header:
        lines = [(key, header[key]["text"]) for key in ("name", "headline", "contact") if header[key]["text"]]
        for index, (key, text) in enumerate(lines):
            size = _NAME_PT if key == "name" else font_pt
            body.append(
                _para_xml(
                    [_run_xml(text, bold=key == "name", size_pt=size)],
                    spacing=spacing,
                    font_pt=size,
                    align="center",
                    space_before_pt=LIST_TOPSEP_PT if index == 0 else PARSKIP_PT,
                    space_after_pt=LIST_TOPSEP_PT if index == len(lines) - 1 else 0.0,
                )
            )

    heading_ex = HELVETICA_EX_RATIO * _HEADING_PT
    for section in document.visible_sections(plan):
        body.append(
            _para_xml(
                [_run_xml(section["title"].upper(), bold=True, size_pt=_HEADING_PT)],
                spacing=spacing,
                font_pt=_HEADING_PT,
                space_before_pt=PARSKIP_PT + HEADING_SPACE_BEFORE_EX * heading_ex,
                space_after_pt=HEADING_SPACE_AFTER_RULE_EX * heading_ex,
                rule_below=True,
                keep_next=True,
            )
        )
        first = True
        for group in document.printable_groups(section):
            for block in document.printable_blocks(group):
                # One `\parskip` between blocks, none before the first — the
                # rule every renderer here follows.
                body.extend(
                    _block_paragraphs(
                        block, font_pt, spacing, 0.0 if first else PARSKIP_PT, column_twips
                    )
                )
                first = False

    sect = (
        "<w:sectPr>"
        f'<w:pgSz w:w="{12240}" w:h="{15840}"/>'
        f'<w:pgMar w:top="{round(margin_v_in * _TWIPS_PER_INCH)}"'
        f' w:right="{round(margin_h_in * _TWIPS_PER_INCH)}"'
        f' w:bottom="{round(margin_v_in * _TWIPS_PER_INCH)}"'
        f' w:left="{round(margin_h_in * _TWIPS_PER_INCH)}"'
        ' w:header="0" w:footer="0" w:gutter="0"/>'
        "</w:sectPr>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body)}{sect}</w:body></w:document>"
    )


_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    "</Types>"
)

_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
    "</Relationships>"
)


def render_resume_docx(
    data: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    margin_vertical_in: float = DEFAULT_MARGIN_IN,
    margin_horizontal_in: float = DEFAULT_MARGIN_IN,
    font_size_pt: float = DEFAULT_FONT_SIZE_PT,
    line_spacing: float = DEFAULT_LINE_SPACING,
) -> bytes:

    font_pt = _clamp_layout_number(
        font_size_pt, DEFAULT_FONT_SIZE_PT, MIN_FONT_SIZE_PT, MAX_FONT_SIZE_PT
    )
    spacing = _clamp_layout_number(
        line_spacing, DEFAULT_LINE_SPACING, MIN_LINE_SPACING, MAX_LINE_SPACING
    )
    plan = _plan_for(data, section_order, hidden_sections)
    xml = _document_xml(
        plan,
        font_pt=font_pt,
        spacing=spacing,
        margin_v_in=_clamp_margin(margin_vertical_in),
        margin_h_in=_clamp_margin(margin_horizontal_in),
    )

    buffer = io.BytesIO()
    # DEFLATED and a fixed date: two downloads of an unchanged document should
    # be the same bytes, which they are not if the zip stamps "now" into every
    # entry.
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in (
            ("[Content_Types].xml", _CONTENT_TYPES),
            ("_rels/.rels", _RELS),
            ("word/document.xml", xml),
        ):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, content)
    return buffer.getvalue()


def render_resume_text(
    data: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
) -> str:

    plan = _plan_for(data, section_order, hidden_sections)
    lines: list[str] = []

    header = plan.get("header")
    if header:
        if header["name"]["text"]:
            lines.append(header["name"]["text"])
        if header["headline"]["text"]:
            lines.append(header["headline"]["text"])
        if header["contact"]["text"]:
            lines.append(header["contact"]["text"])

    for section in document.visible_sections(plan):
        lines.extend(["", section["title"].upper(), ""])
        for group in document.printable_groups(section):
            for block in document.printable_blocks(group):
                kind = block["kind"]
                if kind == "para":
                    lines.append(document.runs_text(block["runs"]))
                elif kind == "skill":
                    label = block["label"]["text"]
                    items = block["items"]["text"]
                    lines.append(f"{label}: {items}" if label else items)
                elif kind == "entry":
                    left = document.join_parts(block["parts"])
                    right = str((block.get("right") or {}).get("text") or "")
                    # AN EM DASH, NOT A TAB. A tab in a textarea is a form
                    # submission, not a column: the field loses focus and the
                    # rest of the resume goes somewhere else on the page.
                    lines.append(f"{left} — {right}" if right and left else left or right)
                elif kind == "subtitle":
                    lines.append(document.join_parts(block["parts"]))
                elif kind == "bullets":
                    for item in document.printable_items(block):
                        lines.append(f"- {document.runs_text(item['runs'])}")
    return "\n".join(lines).strip() + "\n"
