

from __future__ import annotations

import math
from typing import Any

from app.services.resumes.tailoring.rendering import document
from app.services.resumes.tailoring.rendering.rendering import (
    DEFAULT_FONT_SIZE_PT,
    DEFAULT_LINE_SPACING,
    DEFAULT_MARGIN_IN,
    MAX_FONT_SIZE_PT,
    MAX_LINE_SPACING,
    MAX_MARGIN_IN,
    MIN_FONT_SIZE_PT,
    MIN_LINE_SPACING,
    MIN_MARGIN_IN,
    normalize_resume_for_latex,
)

# ── Page geometry ────────────────────────────────────────────────────────────

PAGE_WIDTH_PT = 8.5 * 72
PAGE_HEIGHT_PT = 11.0 * 72

#: The native renderer draws literal margins: a selected 0.50in margin means the
#: content box runs from 36.0pt to 576.0pt, with no inherited LaTeX `geometry`
#: overshoot. The old slack (+2.00pt width, +2.67pt height) was measured from
#: pdfLaTeX compiles and made every download print past its far edge by that
#: amount once the renderer took over drawing. Zeroed so the estimator, the
#: renderer and the physical PDF all share the same box. The remaining LaTeX
#: discrepancy lives in `TYPESET_CALIBRATION`, opt-in for `typesetter="latex"`.
_GEOMETRY_WIDTH_SLACK_PT = 0.0
_GEOMETRY_HEIGHT_SLACK_PT = 0.0

#: The structural model runs slightly long: it breaks lines greedily at spaces,
#: while TeX also hyphenates and shrinks interword glue. Measured against `\ht`
#: of the typeset body across eight layouts of one resume:
#:
#:     font/margin/spacing   TeX     model    error
#:     8.0 / 0.55 / 1.0      685.0   711.1    +3.8%
#:     8.5 / 0.55 / 1.0      746.0   790.9    +6.0%
#:     9.0 / 0.30 / 1.0      767.0   811.9    +5.9%
#:     9.0 / 0.40 / 1.0      809.1   822.7    +1.7%
#:     9.0 / 0.55 / 0.9      776.4   783.9    +1.0%
#:     9.0 / 0.55 / 1.0      829.6   855.1    +3.1%
#:     9.5 / 0.55 / 1.0      898.6   957.1    +6.5%
#:     10.0 / 0.55 / 1.0    1035.1  1102.3    +6.5%
#:
#: Mean ratio 1.043, stdev 0.022. Divided out so `estimate_pages` means what it
#: says; the safety margin a fitter wants is the FITTER'S to choose and lives in
#: `FIT_MAX_PAGE_FILL`, never hidden inside the measurement.
#:
#: IT CORRECTS FOR PDFLATEX, AND PDFLATEX NO LONGER DRAWS THE PAGE. `pdf_render`
#: does, and it is this same greedy model drawing rather than counting — so for
#: the document the user downloads the correction is not merely unnecessary, it
#: is wrong by 4.3% in the dangerous direction: it tells the fitter the page
#: holds more than the renderer will draw.
#:
#: Measured on 35 tailored resumes fitted to one page and then actually
#: rendered: 22 of them came out as TWO pages, every one with a calibrated fill
#: at or under 1.000 and an uncalibrated fill above it. What the reader got was
#: a full page plus a second page carrying one heading and one line — the exact
#: length the rulebook calls the least professional available.
#:
#: So the calibration is now opt-in per typesetter, and the default is the one
#: that ships. `typesetter="latex"` restores it for anything measuring the
#: Advanced tab's BusyTeX output, which is still a real path.
TYPESET_CALIBRATION = 1.043

#: Which typesetter a height measurement is predicting.
TYPESETTER_RENDERER = "renderer"
TYPESETTER_LATEX = "latex"


def _calibration_for(typesetter: str) -> float:

    return TYPESET_CALIBRATION if typesetter == TYPESETTER_LATEX else 1.0

#: `\documentclass[10pt]` fixes these regardless of any `\fontsize` override.
CLASS_LARGE_PT = 12.0
CLASS_XLARGE_PT = 17.28

#: From the preamble: `\setlength{\parskip}{2pt}` and the `\@listI` redefinition
#: (`\itemsep0pt \parsep0pt \topsep1pt \partopsep0pt \leftmargin1.5em`).
#: Reduced from 3pt and 2pt to increase content density and reduce fitter adjustment.
PARSKIP_PT = 2.0
LIST_TOPSEP_PT = 1.0
LIST_LEFTMARGIN_EM = 1.5

#: Times x-height (450/1000), for resolving the `ex` units in
#: `_section_heading`. Helvetica's was 0.523 — a heading rule sized against
#: the wrong one sits at the wrong distance from its own text at every size.
HELVETICA_EX_RATIO = 0.450

_HEADING_RULE_PT = 0.5
_HEADING_VSPACE_EX = 0.6 + 0.3 + 0.75

# ── Adobe Times advance widths, in 1/1000 em ─────────────────────────────────
#
# TIMES, NOT HELVETICA (owner, 2026-09-21), to match the serif resume the
# product is being measured against. Both are PDF base-14, so nothing is
# embedded and the output stays ~11 KB — see `pdf_writer._BASE_FONTS`.
#
# NOT the same font as that resume, and the difference is worth naming: it set
# Latin Modern, which is not one of the base-14 and would have to be embedded
# and subset. Times is the base-14 serif and is slightly NARROWER than Latin
# Modern, so it holds marginally more per line, not less.
#
# ITALIC HAS ITS OWN TABLE HERE, which Helvetica did not need: Helvetica-Oblique
# is the same outlines slanted and shares every advance width, so measuring an
# italic subtitle with the regular table was exact. Times-Italic is a separately
# drawn face and is narrower almost everywhere.

_W = (
    "32:250 33:333 34:408 35:500 36:500 37:833 38:778 39:180 40:333 41:333 42:500 43:564 "
    "44:250 45:333 46:250 47:278 48:500 49:500 50:500 51:500 52:500 53:500 54:500 55:500 "
    "56:500 57:500 58:278 59:278 60:564 61:564 62:564 63:444 64:921 65:722 66:667 67:667 "
    "68:722 69:611 70:556 71:722 72:722 73:333 74:389 75:722 76:611 77:889 78:722 79:722 "
    "80:556 81:722 82:667 83:556 84:611 85:722 86:722 87:944 88:722 89:722 90:611 91:333 "
    "92:278 93:333 94:469 95:500 96:333 97:444 98:500 99:444 100:500 101:444 102:333 "
    "103:500 104:500 105:278 106:278 107:500 108:278 109:778 110:500 111:500 112:500 "
    "113:500 114:333 115:389 116:278 117:500 118:500 119:722 120:500 121:500 122:444 "
    "123:480 124:200 125:480 126:541"
)
_WB = (
    "32:250 33:333 34:555 35:500 36:500 37:1000 38:833 39:278 40:333 41:333 42:500 43:570 "
    "44:250 45:333 46:250 47:278 48:500 49:500 50:500 51:500 52:500 53:500 54:500 55:500 "
    "56:500 57:500 58:333 59:333 60:570 61:570 62:570 63:500 64:930 65:722 66:667 67:722 "
    "68:722 69:667 70:611 71:778 72:778 73:389 74:500 75:778 76:667 77:944 78:722 79:778 "
    "80:611 81:778 82:722 83:556 84:667 85:722 86:722 87:1000 88:722 89:722 90:667 91:333 "
    "92:278 93:333 94:581 95:500 96:333 97:500 98:556 99:444 100:556 101:444 102:333 "
    "103:500 104:556 105:278 106:333 107:556 108:278 109:833 110:556 111:500 112:556 "
    "113:556 114:444 115:389 116:333 117:556 118:500 119:722 120:500 121:500 122:444 "
    "123:394 124:220 125:394 126:520"
)
_WI = (
    "32:250 33:333 34:420 35:500 36:500 37:833 38:778 39:214 40:333 41:333 42:500 43:675 "
    "44:250 45:333 46:250 47:278 48:500 49:500 50:500 51:500 52:500 53:500 54:500 55:500 "
    "56:500 57:500 58:333 59:333 60:675 61:675 62:675 63:500 64:920 65:611 66:611 67:667 "
    "68:722 69:611 70:611 71:722 72:722 73:333 74:444 75:667 76:556 77:833 78:667 79:722 "
    "80:611 81:722 82:611 83:500 84:556 85:722 86:611 87:833 88:611 89:556 90:556 91:389 "
    "92:278 93:389 94:422 95:500 96:333 97:500 98:500 99:444 100:500 101:444 102:278 "
    "103:500 104:500 105:278 106:278 107:444 108:278 109:722 110:500 111:500 112:500 "
    "113:500 114:389 115:389 116:278 117:500 118:444 119:667 120:444 121:444 122:389 "
    "123:400 124:275 125:400 126:541"
)


def _table(spec: str) -> dict[str, int]:
    return {chr(int(k)): int(v) for k, v in (p.split(":") for p in spec.split())}


TIMES_WIDTHS = _table(_W)
TIMES_BOLD_WIDTHS = _table(_WB)
TIMES_ITALIC_WIDTHS = _table(_WI)

#: Anything outside Latin-1 printable ASCII: use lowercase-average width.
_FALLBACK_WIDTH = 500

def text_width_pt(
    text: str, font_size_pt: float, *, bold: bool = False, italic: bool = False
) -> float:

    table = TIMES_BOLD_WIDTHS if bold else TIMES_ITALIC_WIDTHS if italic else TIMES_WIDTHS
    total = sum(table.get(ch, _FALLBACK_WIDTH) for ch in str(text))
    return total * font_size_pt / 1000.0


# ── Vertical accounting ──────────────────────────────────────────────────────
#
# Everything below measures a `document.resume_plan`, not the resume dict. It
# used to walk the resume itself, mirroring `rendering.py` section by section
# and hoping the two stayed in step — they are one traversal now, so a section
# this model does not know how to measure is a section that does not exist.


#: One typeset line: the pieces to draw, in order, each with its own face.
#: Spaces are attributed to whichever piece precedes them, which costs nothing
#: because Helvetica and Helvetica-Bold give the space the same 278/1000 advance
#: — checked, because if they differed the drawn width would stop matching the
#: measured one and every `\hfill` would land in the wrong place.
WrappedLine = list[tuple[str, bool]]


def wrap_runs(
    runs: list[dict[str, Any]], column_pt: float, font_size_pt: float
) -> list[WrappedLine]:

    if not any(str(run.get("text") or "").strip() for run in runs):
        return []
    if column_pt <= 0:
        return [[(str(run.get("text") or ""), bool(run.get("bold"))) for run in runs]]

    space = text_width_pt(" ", font_size_pt)
    lines: list[WrappedLine] = []
    current: WrappedLine = []
    used = 0.0

    def place(text: str, bold: bool) -> None:

        if current and current[-1][1] == bold:
            current[-1] = (current[-1][0] + text, bold)
        else:
            current.append((text, bold))

    # WHETHER A SPACE BELONGS HERE IS A PROPERTY OF THE TEXT, NOT OF THE LOOP.
    #
    # This used to decide it positionally — "not at the start of a line, so
    # emit a space" — and separately emit one for the empty string that
    # `"...roughly ".split(" ")` leaves at the end of a run. Both fired at a run
    # boundary, so every bold anchor arrived with TWO spaces in front of it and
    # any punctuation after one arrived with a space in front of it:
    #
    #     Owned the disbursement platform moving roughly  $4B a year across 70…
    #     …serving 900 requests/second at peak .
    #
    # The rulebook asks for a bold anchor on about half the bullets, so this was
    # a visible typographic fault on about half the lines of every resume the
    # product has ever rendered — and `pdf_render` draws these lines directly,
    # so it reached the download, not just the preview.
    #
    # Splitting the runs into chunks first, and recording for each chunk
    # whether the SOURCE text put a space before it, decides it once. A chunk
    # with no space before it is a continuation of the same word across a face
    # change ("Power**BI**"), and must neither gain a space nor start a line.
    chunks: list[tuple[str, bool, bool]] = []
    gap = False
    for run in runs:
        bold = bool(run.get("bold"))
        for index, word in enumerate(str(run.get("text") or "").split(" ")):
            if index:
                gap = True
            if not word:
                continue
            chunks.append((word, bold, gap and bool(chunks)))
            gap = False

    for word, bold, space_before in chunks:
        width = text_width_pt(word, font_size_pt, bold=bold)
        if not current:
            place(word, bold)
            used = width
            continue
        advance = (space if space_before else 0.0) + width
        if used + advance <= column_pt or not space_before:
            if space_before:
                place(" ", current[-1][1])
            place(word, bold)
            used += advance
        else:
            lines.append(current)
            current = [(word, bold)]
            used = width
    lines.append(current)
    return [line for line in lines if line]


def runs_line_count(runs: list[dict[str, Any]], column_pt: float, font_size_pt: float) -> int:

    return len(wrap_runs(runs, column_pt, font_size_pt))


def wrapped_line_count(text: str, column_pt: float, font_size_pt: float) -> int:

    return runs_line_count(document.rich_runs(text), column_pt, font_size_pt)


def _runs_height_pt(runs, column_pt: float, font_pt: float, spacing: float) -> float:
    return runs_line_count(runs, column_pt, font_pt) * font_pt * 1.2 * spacing


def _para_height_pt(text: str, column_pt: float, font_pt: float, spacing: float) -> float:
    return wrapped_line_count(text, column_pt, font_pt) * font_pt * 1.2 * spacing


def _heading_height_pt(spacing: float) -> float:

    ex = HELVETICA_EX_RATIO * CLASS_LARGE_PT
    return CLASS_LARGE_PT * 1.2 * spacing + _HEADING_VSPACE_EX * ex + _HEADING_RULE_PT


#: Clear space kept between an entry title and the dates set beside it.
ENTRY_DATE_GAP_PT = 12.0


def entry_title_column_pt(
    block: dict[str, Any], column_pt: float, font_pt: float
) -> float:

    right = str((block.get("right") or {}).get("text") or "")
    if not right:
        return column_pt
    return max(1.0, column_pt - text_width_pt(right, font_pt) - ENTRY_DATE_GAP_PT)


def block_height_pt(
    block: dict[str, Any], column_pt: float, font_pt: float, spacing: float
) -> float:

    kind = block["kind"]
    if kind == "para":
        return _runs_height_pt(block["runs"], column_pt, font_pt, spacing)
    if kind == "skill":
        label = block["label"]["text"]
        runs = ([{"text": f"{label}: ", "bold": True}] if label else []) + [
            {"text": block["items"]["text"], "bold": False}
        ]
        return _runs_height_pt(runs, column_pt, font_pt, spacing)
    if kind == "entry":
        # The dates sit on the same line, pushed right by `\hfill`, so the
        # title gets the column MINUS their width — see `entry_title_column_pt`.
        left = document.join_parts(block["parts"])
        return _runs_height_pt(
            [{"text": left, "bold": True}],
            entry_title_column_pt(block, column_pt, font_pt),
            font_pt, spacing,
        )
    if kind == "subtitle":
        left = document.join_parts(block["parts"])
        return _runs_height_pt([{"text": left, "bold": False}], column_pt, font_pt, spacing)
    if kind == "bullets":
        # `\topsep` top and bottom, no inter-item space, and items indented by
        # `\leftmargin1.5em` — so they wrap in a narrower column than body
        # paragraphs, which is precisely where a 19-word bullet turns into two
        # lines.
        inner = max(1.0, column_pt - LIST_LEFTMARGIN_EM * font_pt)
        live = document.printable_items(block)
        if not live:
            return 0.0
        height = 2 * LIST_TOPSEP_PT
        for item in live:
            height += _runs_height_pt(item["runs"], inner, font_pt, spacing)
        return height
    return 0.0


def section_content_height_pt(
    section: dict[str, Any], column_pt: float, font_pt: float, spacing: float
) -> float:

    total = 0.0
    first = True
    for group in document.printable_groups(section):
        for block in document.printable_blocks(group):
            total += (0.0 if first else PARSKIP_PT) + block_height_pt(block, column_pt, font_pt, spacing)
            first = False
    return total


def _column_pt(margin_horizontal_in: float) -> float:
    return PAGE_WIDTH_PT - 2 * float(margin_horizontal_in) * 72 + _GEOMETRY_WIDTH_SLACK_PT


def _plan_for(
    data: dict[str, Any],
    section_order: list[str] | None,
    hidden_sections: list[str] | None,
) -> dict[str, Any]:
    return document.resume_plan(
        normalize_resume_for_latex(data),
        section_order=section_order,
        hidden_sections=hidden_sections,
    )


def _header_height_pt(header, column_pt: float, font_pt: float, spacing: float) -> float:
    if not header:
        return 0.0
    # `center` is a trivlist: topsep above and below, plus its own lines.
    total = 2 * LIST_TOPSEP_PT
    if header["name"]["text"]:
        total += CLASS_XLARGE_PT * 1.2 * spacing
    if header["headline"]["text"]:
        total += PARSKIP_PT + _para_height_pt(header["headline"]["text"], column_pt, font_pt, spacing)
    if header["contact"]["text"]:
        total += PARSKIP_PT + _para_height_pt(header["contact"]["text"], column_pt, font_pt, spacing)
    return total


def section_heights_pt(
    data: dict[str, Any],
    *,
    font_size_pt: float = DEFAULT_FONT_SIZE_PT,
    margin_horizontal_in: float = DEFAULT_MARGIN_IN,
    line_spacing: float = DEFAULT_LINE_SPACING,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    typesetter: str = TYPESETTER_RENDERER,
) -> list[tuple[str, float]]:

    plan = _plan_for(data, section_order, hidden_sections)
    font = float(font_size_pt)
    spacing = float(line_spacing)
    column = _column_pt(margin_horizontal_in)

    calibration = _calibration_for(typesetter)
    out: list[tuple[str, float]] = []
    header = _header_height_pt(plan["header"], column, font, spacing)
    if header:
        out.append(("header", header / calibration))
    for section in document.visible_sections(plan):
        block = (
            PARSKIP_PT
            + _heading_height_pt(spacing)
            + section_content_height_pt(section, column, font, spacing)
        )
        out.append((section["key"], block / calibration))
    return out


def estimate_body_height_pt(
    data: dict[str, Any],
    *,
    font_size_pt: float = DEFAULT_FONT_SIZE_PT,
    margin_horizontal_in: float = DEFAULT_MARGIN_IN,
    line_spacing: float = DEFAULT_LINE_SPACING,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    typesetter: str = TYPESETTER_RENDERER,
) -> float:

    return sum(
        height
        for _, height in section_heights_pt(
            data,
            font_size_pt=font_size_pt,
            margin_horizontal_in=margin_horizontal_in,
            line_spacing=line_spacing,
            section_order=section_order,
            hidden_sections=hidden_sections,
            typesetter=typesetter,
        )
    )


def usable_height_pt(margin_vertical_in: float = DEFAULT_MARGIN_IN) -> float:

    return PAGE_HEIGHT_PT - 2 * float(margin_vertical_in) * 72 + _GEOMETRY_HEIGHT_SLACK_PT


def estimate_pages(
    data: dict[str, Any],
    *,
    font_size_pt: float = DEFAULT_FONT_SIZE_PT,
    margin_vertical_in: float = DEFAULT_MARGIN_IN,
    margin_horizontal_in: float = DEFAULT_MARGIN_IN,
    line_spacing: float = DEFAULT_LINE_SPACING,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    typesetter: str = TYPESETTER_RENDERER,
) -> float:

    height = estimate_body_height_pt(
        data,
        font_size_pt=font_size_pt,
        margin_horizontal_in=margin_horizontal_in,
        line_spacing=line_spacing,
        section_order=section_order,
        hidden_sections=hidden_sections,
        typesetter=typesetter,
    )
    return height / usable_height_pt(margin_vertical_in)


# ── Choosing a layout that lands on a clean page ─────────────────────────────

#: How full a page must be before the layout is allowed to stop shrinking.
#: TeX discards trailing glue at a break, so a body measuring a few percent
#: over `\textheight` still sets on one page — measured, the real 1→2 boundary
#: for the calibration resume sits between 1.036 and 1.050. The fitter stops
#: short of a full page anyway: it must never promise a page it cannot deliver.
#:
#: NOT EXACTLY 1.0, and the half percent is doing real work. `estimate_pages`
#: compares one total height against one usable height, while `pdf_render`
#: breaks per BLOCK — every line asks `cursor.ensure` for room and a block that
#: does not fit moves whole. So a document measuring exactly 1.000 pages can
#: still put its last line on a second sheet, and one did: a senior engineer's
#: resume fitted at "1.0 pages, fits" and drew two, the second carrying a
#: single line. The fitter needs the slack its own comment says belongs here.
FIT_MAX_PAGE_FILL = 0.995

#: Below this, a page reads as under-sold rather than concise. Reached only
#: when the layout has already opened as far as `_ROOMY` allows (on the
#: rendering paths, which pass `relax=True`), or at the anchor on the
#: measurement paths, which must never see a relaxed number — see `fit_layout`.
FIT_MIN_PAGE_FILL = 0.82

#: THE DEAD ZONE. A resume that spills just past one page is the worst length
#: available: the reader turns to a page carrying a couple of centimetres of
#: text. If the content genuinely cannot be squeezed onto one page, the layout
#: should stop fighting it and USE the second page instead of straddling.
#:
#: THIS ONLY BITES ABOVE A ONE-PAGE BUDGET, and for four years of this file it
#: did not bite at all: the constant was defined, documented, and referenced
#: NOWHERE. At `max_pages=2` the fitter optimised fill against TWO pages, so a
#: document landing at 1.05 pages was "fits" and shipped as a full page plus
#: three lines — the exact shape this comment calls the worst available.
#:
#: `page_budget` is 1 or 2 and nothing else (`resume_shape.PAGE_CHOICES`), so
#: the only boundary this can be about is 1 -> 2. Below the line the layout
#: tightens onto one page; above it the second page has been earned and the
#: fitter stops fighting.
DEAD_ZONE_TOP = 1.3

#: One knob, monotonic in height, so the search is a bisection rather than a
#: grid. t <= 0.5 is THE ANCHOR — 10.0pt / 0.50in / 1.00, the layout a resume
#: is supposed to ship at — and t=1 is the tightest. There is no roomy half any
#: more.
#:
#: THE ANCHOR, AND THE TWO REVERSALS AROUND IT. The fitter once opened up to
#: 11.5pt/0.80in/1.15 — later 12.5pt/1.00in/1.25 — to fill a short page, so a
#: sparse draft shipped as a sparse page set in BIGGER TYPE: the same white
#: space, dressed differently. That was removed, and the knob was left flat
#: below t=0.5, which produced the opposite failure — a resume whose content
#: was honestly exhausted shipped at 0.75 of a page with 0.5in margins and
#: single leading, a quarter of the sheet blank, because the only mechanism
#: allowed to close the gap was one that adds sentences the source does not
#: support.
#:
#: THE ROOMY HALF IS BACK, AND IT IS NOT WHAT WAS REMOVED. Two differences,
#: both load-bearing:
#:
#:   1. TYPE NEVER MOVES. `_ROOMY` has no `font_size_pt`: 10pt is the size a
#:      resume is read at, and enlarging it is the move that made the old
#:      policy read as padding. Only the space BETWEEN and AROUND the lines
#:      opens — margins and leading, both landing inside the range a typeset
#:      document normally occupies (0.70in is still tighter than Word's 1in).
#:   2. IT IS THE LAST STEP, NOT THE FIRST. Only callers rendering a FINISHED
#:      document pass `relax=True` (see `layout_policy.resolve`). Every path
#:      that measures a content gap — `fill_shortfall`, `trim_budget`, the
#:      length lint — prices it at the anchor, so relaxing can never shrink
#:      the ask the fill pass is given. Content is spent first; the layout
#:      closes only what content could not.
#:
#: A page the roomy half still cannot fill is genuinely short, and says so
#: (`page_verdict(...)["under_filled"]`).
_NORMAL = {"font_size_pt": 10.0, "margin_in": 0.50, "line_spacing": 1.00}
#: font_size_pt raised from 8.0 to MIN_FONT_SIZE_PT (owner's rule, 2026-09-21):
#: the tight end of the knob must still be a size someone reads, not just a
#: number that makes a page fit.
_TIGHT = {"font_size_pt": MIN_FONT_SIZE_PT, "margin_in": 0.30, "line_spacing": MIN_LINE_SPACING}

#: The roomy end. LEADING ONLY: margins are capped at MAX_MARGIN_IN (0.5in,
#: the default) by the owner's rule, so a short page is opened with line
#: spacing or left honest - never with white space at the edges. A document
#: that leading alone cannot fill is not one more inch of margin away from
#: being honest either.
_ROOMY = {"line_spacing": 1.15}

#: WHERE EACH LEVER IS SPENT, on the tight half of the knob.
#:
#: THE LEVERS ARE NOT EQUALLY EXPENSIVE TO THE READER, and moving them together
#: was the bug. Measured on a resume sitting at 1.097 pages at the defaults:
#:
#:     one knob, all three together   ->  9.5pt type, 0.54in margin
#:     margin alone, to 0.40in        -> 10.0pt type, fits
#:
#: The margin had barely moved — 0.55in to 0.54in — while half a point came off
#: the type. Nobody notices 0.40in margins; everybody notices small print, which
#: is why `LINT_COMFORTABLE_FONT_PT` exists to complain about it. So the tight
#: half spends the cheap lever to exhaustion before touching the next one:
#:
#:     0.50 - 0.70   margin   0.50in -> 0.30in   (MIN_MARGIN_IN; invisible)
#:     0.70 - 0.80   spacing  1.00   -> 0.95     (tighter leading, same glyphs)
#:     0.80 - 1.00   font     10.0pt -> 9.5pt   (MIN_FONT_SIZE_PT; the one a reader sees)
#:
#: `line_spacing` stops at MIN_LINE_SPACING, which is 0.95 rather than the 0.92
#: this staircase originally spent (owner's rule, 2026-09-22): below that the
#: page reads as type set solid, and a page held together by solid leading is
#: one whose CONTENT should have come down instead. A document that cannot fit
#: at 9.5pt / 0.30in / 0.95 is a document to cut, which is what `fit_to_budget`
#: and the length lint are for.
#:
#: Still monotone in height — every segment only ever removes space, and only
#: one parameter moves at a time — so the bisection in `fit_layout` is as valid
#: as it was with the straight line this replaced.
#:
#: t=0.5 is the anchor. Below it the same principle runs in reverse — one
#: lever at a time, cheapest to the reader first — and `font_size_pt` is
#: absent from it on purpose (see `_ROOMY`).
#:
#:     0.00 - 0.50   spacing  1.00   -> 1.15      (margins never open past 0.50in)
#:
#: Still monotone in t across the WHOLE range: every segment, in both halves,
#: moves exactly one parameter and only ever in the direction that adds height
#: as t falls. `test_height_never_rises_as_the_knob_tightens` samples 201
#: points across [0, 1] and is the guard.
_STAGES = (
    (0.50, 0.70, "margin_in"),
    (0.70, 0.80, "line_spacing"),
    (0.80, 1.00, "font_size_pt"),
)

_ROOMY_STAGES = (
    (0.00, 0.50, "line_spacing"),
)


def _staged(t: float, key: str) -> float:

    start, end, _ = next(stage for stage in _STAGES if stage[2] == key)
    if t <= start:
        return _NORMAL[key]
    if t >= end:
        return _TIGHT[key]
    fraction = (t - start) / (end - start)
    return _NORMAL[key] + fraction * (_TIGHT[key] - _NORMAL[key])


def _roomed(t: float, key: str) -> float:
    """The roomy half, mirroring `_staged` below the anchor.

    A key with no roomy stage (`font_size_pt`, `margin_in`) never leaves `_NORMAL`.
    """

    stage = next((s for s in _ROOMY_STAGES if s[2] == key), None)
    if stage is None:
        return _NORMAL[key]
    start, end, _ = stage
    if t >= end:
        return _NORMAL[key]
    if t <= start:
        return _ROOMY[key]
    fraction = (end - t) / (end - start)
    return _NORMAL[key] + fraction * (_ROOMY[key] - _NORMAL[key])


def _held_values(hold: dict[str, float] | None, layout: dict[str, float]) -> dict[str, float]:
    """The subset of `hold` that names a real page metric with a real number."""

    out: dict[str, float] = {}
    for key, value in (hold or {}).items():
        if key not in layout or isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if math.isfinite(float(value)):
            out[key] = float(value)
    return out


def layout_at(tightness: float, hold: dict[str, float] | None = None) -> dict[str, float]:

    t = max(0.0, min(1.0, float(tightness)))
    step = _roomed if t < 0.5 else _staged
    font = step(t, "font_size_pt")
    margin = step(t, "margin_in")
    spacing = step(t, "line_spacing")
    layout = {
        # Quarter-point font steps: finer than that is invisible on paper and
        # only makes the chosen layout look arbitrary in the panel.
        "font_size_pt": round(max(MIN_FONT_SIZE_PT, min(MAX_FONT_SIZE_PT, font)) * 4) / 4,
        "margin_vertical_in": round(max(MIN_MARGIN_IN, min(MAX_MARGIN_IN, margin)), 2),
        "margin_horizontal_in": round(max(MIN_MARGIN_IN, min(MAX_MARGIN_IN, margin)), 2),
        "line_spacing": round(max(MIN_LINE_SPACING, min(MAX_LINE_SPACING, spacing)), 2),
    }
    # A PINNED NUMBER IS NOT ON THE KNOB ANY MORE. `hold` replaces it at every
    # t, so the search chooses the numbers that are still free AROUND it —
    # rather than around a document the reader is not getting. The bisection
    # stays valid: a held axis is constant in t, and every stage that still
    # moves only ever removes space as t rises.
    return {**layout, **_held_values(hold, layout)}


def _pages_at(data, tightness, section_order, hidden_sections, hold=None) -> tuple[float, dict]:
    layout = layout_at(tightness, hold)
    return estimate_pages(
        data,
        font_size_pt=layout["font_size_pt"],
        margin_vertical_in=layout["margin_vertical_in"],
        margin_horizontal_in=layout["margin_horizontal_in"],
        line_spacing=layout["line_spacing"],
        section_order=section_order,
        hidden_sections=hidden_sections,
    ), layout


#: How far past a whole page the body may measure and still set on it.
#:
#: TeX discards trailing glue at a break, so a body a few percent over
#: `\textheight` still fits. Measured across the eight calibration layouts, the
#: highest estimate that really fit one page was 1.0547 and the lowest that
#: really needed two was 1.0688 — the classes separate, but by 1.4 points.
PAGE_BREAK_TOLERANCE = 0.06


#: Below this share of its budget a page is UNDER-FILLED, and the caption on
#: the tailor page says so instead of "Fits one page".
#:
#: THE SHORT PAGE HAD NO VERDICT. Over-length got `over_budget`, a red caption
#: and a "Fit to one page" button; a 0.77-page resume got "Fits one page ·
#: 0.77 pages · Estimated." in the same neutral tone as a good one. The
#: pipeline had already concluded, in its own event log, that "the original
#: resume may not state enough outcomes to do better" - and nothing carried
#: that sentence to the one person who can add an outcome.
#:
#: The floor the pipeline writes to is 95%; the fitter's own noise is ~3% and a
#: well-fitted page settles at 0.97-0.99. 0.90 is below anything a fitted page
#: lands at, so it never flags the ordinary case, and above every sparse final
#: measured on real runs (0.54-0.77).
UNDER_FILL_FLOOR = 0.90


def page_count(pages: float) -> int:

    import math

    return max(1, math.ceil(float(pages) - PAGE_BREAK_TOLERANCE))


def page_verdict(
    data: dict[str, Any], layout: dict[str, Any] | None, *, max_pages: int = 1
) -> dict[str, Any]:
    """Measure the exact rendered document and judge it against the density rules.

    This is the acceptance oracle: it renders the native PDF plan and reads each
    page's line-box occupancy, not a rounded estimate. One page must fill >=95%
    of its usable height; a multi-page document must fill >50% of its final
    page's usable height, and may never exceed the requested page ceiling or
    print outside the selected margins. Legacy estimate fields are preserved
    beside the measured numbers so existing readers keep working.
    """

    budget = max(1, int(max_pages or 1))
    layout = layout or {}

    def number(key: str, fallback: float) -> float:
        value = layout.get(key)
        try:
            return float(value) if value is not None else fallback
        except (TypeError, ValueError):
            return fallback

    try:
        from app.services.resumes.tailoring.rendering.pdf_render import render_resume_metrics

        metrics = render_resume_metrics(
            data,
            section_order=layout.get("section_order") or None,
            hidden_sections=layout.get("hidden_sections") or None,
            font_size_pt=number("font_size_pt", DEFAULT_FONT_SIZE_PT),
            margin_vertical_in=number("margin_vertical_in", DEFAULT_MARGIN_IN),
            margin_horizontal_in=number("margin_horizontal_in", DEFAULT_MARGIN_IN),
            line_spacing=number("line_spacing", DEFAULT_LINE_SPACING),
        )
    except Exception:  # pragma: no cover - measurement must fail closed, never guess
        return {
            "estimated_pages": None,
            "estimated_page_count": None,
            "page_count_uncertain": True,
            "page_budget": budget,
            "over_budget": None,
            "under_filled": None,
            "measurement": "failed",
            "density_satisfied": False,
            "findings": layout_findings(data, layout),
        }

    count = int(metrics["page_count"])
    page_fill_ratios = [float(page["fill_ratio"]) for page in metrics["pages"]]
    last_fill = page_fill_ratios[-1] if page_fill_ratios else 0.0
    over_budget = count > budget
    within_bounds = bool(metrics["within_bounds"])
    measurement_ok = bool(metrics["measurement_supported"])

    if count == 1:
        density_ok = last_fill >= 0.95
    elif count > 1:
        density_ok = last_fill > 0.50
    else:
        density_ok = False

    satisfied = density_ok and not over_budget and within_bounds and measurement_ok
    # WHAT MADE THE MEASUREMENT UNSUPPORTED, kept so the run can name it. The
    # renderer already folds every character with a plain equivalent, so what
    # is left here is something only the user can replace.
    unsupported = metrics.get("unsupported_text") or []
    unsupported_characters = sorted({ch for item in unsupported for ch in item.get("characters") or []})
    unsupported_samples = [str(item.get("text") or "")[:120] for item in unsupported[:3]]
    return {
        # Legacy estimate surface: total fill across pages is the closest
        # analogue to the old fractional page count.
        "estimated_pages": round(sum(page_fill_ratios), 3),
        "estimated_page_count": count,
        "measured_page_count": count,
        "page_count_uncertain": False,
        "page_budget": budget,
        "over_budget": over_budget,
        "under_filled": not density_ok,
        "density_satisfied": satisfied,
        "last_page_fill_ratio": round(last_fill, 4),
        "page_fill_ratios": [round(value, 4) for value in page_fill_ratios],
        "within_bounds": within_bounds,
        "measurement_supported": measurement_ok,
        "unsupported_characters": unsupported_characters,
        "unsupported_samples": unsupported_samples,
        "measurement": "rendered",
        # DEFECTS, NOT LENGTH. These say what is wrong with the paper — a word
        # printing past the margin, a summary that sets as one line.
        "findings": layout_findings(data, layout),
    }


def pages_for_layout(data: dict[str, Any], layout: dict[str, Any] | None) -> float:

    layout = layout or {}

    def number(key: str, fallback: float) -> float:
        value = layout.get(key)
        try:
            return float(value) if value is not None else fallback
        except (TypeError, ValueError):
            return fallback

    return round(
        estimate_pages(
            data,
            font_size_pt=number("font_size_pt", DEFAULT_FONT_SIZE_PT),
            margin_vertical_in=number("margin_vertical_in", DEFAULT_MARGIN_IN),
            margin_horizontal_in=number("margin_horizontal_in", DEFAULT_MARGIN_IN),
            line_spacing=number("line_spacing", DEFAULT_LINE_SPACING),
            section_order=layout.get("section_order") or None,
            hidden_sections=layout.get("hidden_sections") or None,
        ),
        3,
    )


# ── Defects a layout can CREATE, and must not ────────────────────────────────
#
# The fitter's objective is page fill, and two defects are reachable by making
# that objective true. Both were seen in shipped resumes; both are exactly
# computable from the metrics already here, so neither has to be discovered by
# looking at the PDF.
#
#   OVERFLOW. A token with no break opportunity — a URL, a hyphen-free compound,
#   a long email — is set on its own line and runs past the right margin. It is
#   worst at the ANCHOR, which is the counter-intuitive part and the reason
#   this exists: t=0 is 10.0pt type in a 542.0pt column, t=1 is 8.0pt in
#   570.8pt, so the anchor holds ~1.3x FEWER characters in one unbreakable
#   token than the tightest. And `fit_layout` returns t=0 (the anchor) for any
#   content that fits the budget — the policy wants that layout, and it is
#   precisely the one that pushes a long token off the edge.
#
#   A ONE-LINE SUMMARY. A ruled heading with a single line under it reads as a
#   fragment, not a section. Measured on real prose: at the tightest layout even
#   a 26-word summary sets as one line, and at mid-tightness anything under 22
#   words does — so this is the common case, not an exotic one.
#
# THEY PULL IN OPPOSITE DIRECTIONS, which is why only one of them steers the
# fitter. Tightening widens the column AND lowers the page count, so an overflow
# floor never fights the page budget and is applied as a hard constraint.
# Loosening is what buys the summary a second line, which does fight it — so
# that one is REPORTED rather than enforced, and when the loosest fitting layout
# still leaves one line, no layout can fix it and the honest answer is that the
# summary is too short.

#: A summary under this many typeset lines is a heading with a fragment below.
MIN_SUMMARY_LINES = 2


def _block_tokens(block: dict[str, Any]) -> list[tuple[str, bool, bool]]:

    kind = block["kind"]
    out: list[tuple[str, bool, bool]] = []

    def add(text: str, bold: bool, indented: bool = False) -> None:
        out.extend((token, bold, indented) for token in str(text or "").split() if token)

    if kind == "para":
        for run in block["runs"]:
            add(run.get("text"), bool(run.get("bold")))
    elif kind == "skill":
        add(block["label"]["text"], True)
        add(block["items"]["text"], False)
    elif kind == "entry":
        add(document.join_parts(block["parts"]), True)
        add((block.get("right") or {}).get("text"), False)
    elif kind == "subtitle":
        add(document.join_parts(block["parts"]), False)
    elif kind == "bullets":
        for item in document.printable_items(block):
            for run in item["runs"]:
                add(run.get("text"), bool(run.get("bold")), True)
    return out


def document_tokens(
    data: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
) -> list[tuple[str, bool, bool]]:

    plan = _plan_for(data, section_order, hidden_sections)
    tokens: list[tuple[str, bool, bool]] = []
    header = plan["header"]
    if header:
        for line in ("headline", "contact"):
            tokens.extend(
                (token, False, False) for token in str(header[line]["text"] or "").split()
            )
        # The NAME is set at `\LARGE` (17.28pt) regardless of the body font, so
        # it is measured separately by `overflowing_tokens` rather than here.
    for section in document.visible_sections(plan):
        for group in document.printable_groups(section):
            for block in document.printable_blocks(group):
                tokens.extend(_block_tokens(block))
    return tokens


def overflowing_tokens(
    data: dict[str, Any],
    layout: dict[str, Any] | None = None,
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
) -> list[str]:

    def number(key: str, fallback: float) -> float:
        try:
            value = (layout or {}).get(key)
            return float(value) if value is not None else fallback
        except (TypeError, ValueError):
            return fallback

    font_pt = number("font_size_pt", DEFAULT_FONT_SIZE_PT)
    column = _column_pt(number("margin_horizontal_in", DEFAULT_MARGIN_IN))
    indented = max(1.0, column - LIST_LEFTMARGIN_EM * font_pt)

    found: list[tuple[float, str]] = []
    for token, bold, is_indented in document_tokens(
        data, section_order=section_order, hidden_sections=hidden_sections
    ):
        width = text_width_pt(token, font_pt, bold=bold)
        if width > (indented if is_indented else column):
            found.append((width, token))

    plan = _plan_for(data, section_order, hidden_sections)
    header = plan["header"]
    if header and header["name"]["text"]:
        # Fixed at `\LARGE` by the 10pt class, so a long name does not get
        # smaller when the body does — see CLASS_XLARGE_PT.
        for token in str(header["name"]["text"]).split():
            width = text_width_pt(token, CLASS_XLARGE_PT, bold=True)
            if width > column:
                found.append((width, token))

    return [token for _, token in sorted(found, reverse=True)]


def min_tightness_without_overflow(
    data: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    hold: dict[str, float] | None = None,
) -> float:

    def fits(t: float) -> bool:
        return not overflowing_tokens(
            data, layout_at(t, hold), section_order=section_order, hidden_sections=hidden_sections
        )

    if fits(0.0):
        return 0.0
    if not fits(1.0):
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(20):
        mid = (lo + hi) / 2
        if fits(mid):
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-3:
            break
    return hi


def summary_lines(
    data: dict[str, Any],
    layout: dict[str, Any] | None = None,
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
) -> int:

    def number(key: str, fallback: float) -> float:
        try:
            value = (layout or {}).get(key)
            return float(value) if value is not None else fallback
        except (TypeError, ValueError):
            return fallback

    font_pt = number("font_size_pt", DEFAULT_FONT_SIZE_PT)
    column = _column_pt(number("margin_horizontal_in", DEFAULT_MARGIN_IN))
    plan = _plan_for(data, section_order, hidden_sections)
    for section in document.visible_sections(plan):
        if section["key"] != "summary":
            continue
        return sum(
            runs_line_count(block["runs"], column, font_pt)
            for group in document.printable_groups(section)
            for block in document.printable_blocks(group)
            if block["kind"] == "para"
        )
    return 0


def skills_group_lines(
    data: dict[str, Any],
    layout: dict[str, Any] | None = None,
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
) -> list[tuple[str, int]]:
    """Each skills group's label and the number of TYPESET lines it occupies.

    Measured the way the page draws it — bold "Label: " followed by the items
    joined with commas, wrapped at the real column — so a rule about how many
    lines a group fills is enforced against the document rather than against a
    character count that drifts with the layout.
    """

    def number(key: str, fallback: float) -> float:
        try:
            value = (layout or {}).get(key)
            return float(value) if value is not None else fallback
        except (TypeError, ValueError):
            return fallback

    font_pt = number("font_size_pt", DEFAULT_FONT_SIZE_PT)
    column = _column_pt(number("margin_horizontal_in", DEFAULT_MARGIN_IN))
    plan = _plan_for(data, section_order, hidden_sections)
    out: list[tuple[str, int]] = []
    for section in document.visible_sections(plan):
        if section["key"] != "skills":
            continue
        for group in document.printable_groups(section):
            for block in document.printable_blocks(group):
                if block["kind"] != "skill":
                    continue
                label = block["label"]["text"]
                runs = ([{"text": f"{label}: ", "bold": True}] if label else []) + [
                    {"text": block["items"]["text"], "bold": False}
                ]
                out.append((label, runs_line_count(runs, column, font_pt)))
    return out


def layout_findings(
    data: dict[str, Any],
    layout: dict[str, Any] | None = None,
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
) -> list[dict[str, Any]]:

    findings: list[dict[str, Any]] = []

    overflowing = overflowing_tokens(
        data, layout, section_order=section_order, hidden_sections=hidden_sections
    )
    if overflowing:
        floor = min_tightness_without_overflow(
            data, section_order=section_order, hidden_sections=hidden_sections
        )
        fixable = floor < 1.0
        findings.append({
            "kind": "overflow",
            "tokens": overflowing[:5],
            "fixable_by_layout": fixable,
            "detail": (
                f"{overflowing[0]!r} is wider than the text column and will print past "
                + (
                    "the margin — narrow the left/right margins."
                    if fixable
                    else "the margin at every layout offered — shorten it."
                )
            ),
        })

    lines = summary_lines(
        data, layout, section_order=section_order, hidden_sections=hidden_sections
    )
    if 0 < lines < MIN_SUMMARY_LINES:
        findings.append({
            "kind": "summary_too_short",
            "lines": lines,
            # Never fixable by layout in the direction the fitter travels: it
            # would have to open UP, which costs page fill and is exactly what
            # the fitter has already refused.
            "fixable_by_layout": False,
            "detail": (
                "The summary sets as a single line under its heading, which reads as a "
                "fragment rather than a section. Write it out, or drop the section."
            ),
        })

    return findings


def levers_spent_roomy(layout: dict[str, Any]) -> list[str]:
    """The mirror of `levers_spent`, for a layout that was OPENED.

    Separate because the two read in opposite directions and a reader has to
    be told which happened: "margins at 0.3in" is an apology for cramming,
    "leading at 1.15" is an account of where the white space went. Leading is
    the only roomy lever now that margins are capped at their default.
    """

    spent: list[str] = []
    if float(layout.get("line_spacing", 0.0)) >= _ROOMY["line_spacing"] - 1e-9:
        spent.append(f"leading at {_ROOMY['line_spacing']:g}")
    return spent


def levers_spent(layout: dict[str, Any]) -> list[str]:

    spent: list[str] = []
    if float(layout.get("margin_horizontal_in", MAX_MARGIN_IN)) <= MIN_MARGIN_IN + 1e-9:
        spent.append(f"margins at {MIN_MARGIN_IN:g}in")
    if float(layout.get("line_spacing", DEFAULT_LINE_SPACING)) <= _TIGHT["line_spacing"] + 1e-9:
        spent.append(f"leading at {_TIGHT['line_spacing']:g}")
    if float(layout.get("font_size_pt", DEFAULT_FONT_SIZE_PT)) <= MIN_FONT_SIZE_PT + 1e-9:
        spent.append(f"type at {MIN_FONT_SIZE_PT:g}pt")
    return spent


def fit_layout(
    data: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    max_pages: int = 1,
    relax: bool = False,
    hold: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Choose a layout for this document.

    `hold` PINS AN AXIS AND FITS THE REST AROUND IT. A number the reader named
    is not the fitter's to move, but the other three still are — and choosing
    them for a document at the UNPINNED numbers is choosing them for a document
    nobody is looking at. Measured on the corpus fixture: one pinned 0.75in
    margin came back with 10.0pt type and 0.98 leading, both fitted at a 0.30in
    margin, and the page went to 1.083 — while 9.75pt at 0.94 holds the same
    content on one page with the pin intact. The reader saw a one-page resume
    become two by touching one slider, and the only way back was a button that
    threw their choice away.

    `relax` OPENS THE ROOMY HALF, and defaults to off because most callers of
    this function are not rendering a page — they are measuring a content gap.
    `fill_shortfall`, `trim_budget` and the length lint all ask "how much is
    missing", and the only honest answer is the one at the anchor: a relaxed
    measurement would report a page nearly full and stand the fill pass down
    before it had restored anything, which is the layout-hides-the-gap failure
    `_NORMAL` describes. Only `layout_policy.resolve` — the last step, after
    content is settled — passes `relax=True`.
    """

    # THE FLOOR, AND WHY IT IS A FLOOR RATHER THAN A WARNING. A token with no
    # break opportunity overflows the column at the anchor, not at tight
    # layouts — t=0 is 10.0pt in a 542.0pt column, t=1 is 8.0pt in 570.8pt —
    # so the anchor is the layout that prints a URL past the right margin.
    # Every branch below can return t=0, and the short-content branch does ON
    # PURPOSE: the policy keeps the anchor and fills the page with content,
    # which is exactly how a long token ends up past the margin at the very
    # layout the policy wants.
    #
    # Tightening both widens the column and lowers the page count, so this
    # constraint never fights the page budget: it can only ever be free.
    overflow_floor = min_tightness_without_overflow(
        data, section_order=section_order, hidden_sections=hidden_sections, hold=hold
    )
    # THE ONE LINE THE SEAM IS MADE OF. Without `relax` the search may not go
    # below the anchor, so every measurement path sees exactly the numbers it
    # saw before the roomy half existed.
    #
    # `overflow_floor` is kept separate and is the one the REASON reads: it
    # means "a long token moved me", and clamping it to the anchor here would
    # make every unrelaxed short page claim an overflow it never had.
    lo = overflow_floor if relax else max(overflow_floor, 0.5)
    hi = 1.0
    tightest_pages, _ = _pages_at(data, hi, section_order, hidden_sections, hold)
    roomiest_pages, _ = _pages_at(data, lo, section_order, hidden_sections, hold)
    ceiling = float(max(1, int(max_pages)))

    # THE DEAD ZONE, and the reason it is applied HERE rather than in the
    # bisection below. With a two-page budget the search target is two pages,
    # so a document measuring 1.05 at the anchor already "fits" and the loop
    # never tightens it — the straddle is the OPTIMUM of the stated objective,
    # not a failure to reach it. The only place to say otherwise is before the
    # search, by lowering the ceiling it optimises against.
    #
    # Conditional on one page being REACHABLE. If even the tightest layout
    # cannot hold it, the second page is not a straddle, it is the document,
    # and tightening toward a page it will never reach would spend type size
    # for nothing.
    effective = ceiling
    if ceiling > 1 and 1.0 < roomiest_pages <= DEAD_ZONE_TOP and tightest_pages <= FIT_MAX_PAGE_FILL:
        effective = 1.0

    if tightest_pages > ceiling:
        # Cannot be squeezed onto the allowed pages by layout alone. Do NOT
        # ship the tightest possible page anyway: that is how a resume ends up
        # at 8pt AND still spilling. Open it back up to the anchor and let the
        # length lint say the content itself has to come down.
        pages, layout = _pages_at(data, max(lo, 0.5), section_order, hidden_sections, hold)
        return {
            **layout,
            "estimated_pages": round(pages, 3),
            "fits": False,
            "reason": (
                f"content needs {tightest_pages:.2f} pages with "
                + (
                    ", ".join(levers_spent(layout_at(1.0, hold)))
                    or "every layout lever spent"
                )
                + " — the layout is out of room, so trim content"
            ),
        }

    if roomiest_pages < FIT_MIN_PAGE_FILL and ceiling == 1:
        # SHORT EVEN AT THE ROOMIEST LAYOUT THIS CALLER IS ALLOWED. On a
        # measurement call that means "short at the anchor", and the shortfall
        # is the fill pass's to close with content. On a rendering call the
        # roomy half has already been spent and the page is STILL short, which
        # is the honest end of the line: no layout and no pass can close it,
        # only the candidate adding a fact the source does not state.
        pages, layout = _pages_at(data, lo, section_order, hidden_sections, hold)
        spent = ", ".join(levers_spent_roomy(layout))
        return {
            **layout,
            "estimated_pages": round(pages, 3),
            "fits": True,
            "reason": (
                f"content fills only {pages:.0%} of a page"
                + (f" with {spent}" if spent else " at the standard 10pt/0.5in layout")
                + ("" if overflow_floor == 0.0 else " that holds every unbreakable word")
            ),
        }

    # Bisect for the LOOSEST layout that still fits: the most readable one.
    for _ in range(24):
        mid = (lo + hi) / 2
        pages, _ = _pages_at(data, mid, section_order, hidden_sections, hold)
        if pages > min(effective, FIT_MAX_PAGE_FILL * effective):
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-3:
            break
    hi = max(hi, lo)
    pages, layout = _pages_at(data, hi, section_order, hidden_sections, hold)
    if pages > effective:  # rounding to quarter-points can overshoot; step tighter
        for step in (0.02, 0.05, 0.1, 0.2):
            pages, layout = _pages_at(data, min(1.0, hi + step), section_order, hidden_sections, hold)
            if pages <= effective:
                break
    spent = levers_spent(layout) + levers_spent_roomy(layout)
    return {
        **layout,
        "estimated_pages": round(pages, 3),
        # AGAINST THE READER'S BUDGET, NOT THE SEARCH'S. When the dead zone
        # lowered the ceiling, a document that came out at 1.02 pages missed
        # the one page the search aimed at while comfortably meeting the two
        # the reader asked for, and reporting that as "does not fit" would
        # send the length lint after content nobody needs cut.
        "fits": pages <= ceiling,
        "reason": (
            f"largest readable layout that holds {effective:.0f} page(s)"
            + (
                f" — {ceiling:.0f} were allowed, but {roomiest_pages:.2f} pages would leave "
                f"the second one nearly empty"
                if effective < ceiling
                else ""
            )
            + (f" — {', '.join(spent)}" if spent else "")
            # SAY WHEN THE ROOMY HALF WAS NOT ENOUGH. Otherwise a page that
            # opened every lever it has and still came out at 85% is reported
            # in the same words as one that chose its layout comfortably.
            + (
                f" — still {pages:.0%} of the page with the layout fully opened"
                if relax and pages < UNDER_FILL_FLOOR
                else ""
            )
        ),
    }


# ── What is MISSING, in the units a writer works in ──────────────────────────


def _bullet_lines(data: dict[str, Any], column_pt: float, font_pt: float) -> list[int]:

    resume = normalize_resume_for_latex(data)
    bullets: list[str] = []
    for role in resume.get("experience") or []:
        bullets.extend(str(b) for b in (role.get("bullets") or []))
    for section in resume.get("extra_sections") or []:
        for item in section.get("items") or []:
            if isinstance(item, dict):
                bullets.extend(str(b) for b in (item.get("bullets") or []))
    return [wrapped_line_count(text, column_pt, font_pt) for text in bullets if text.strip()]


def _page_arithmetic(data: dict[str, Any], layout: dict[str, Any]) -> tuple[float, float, float]:
    """The height of one line, the height of one of THIS draft's bullets, and
    the height of the page they sit on — the three numbers both the shortfall
    and the trim budget are computed from.

    Shared rather than duplicated because the two measurements have to agree:
    a budget that says a page can lose two bullets, computed against a bullet
    height the shortfall would not recognise, is how a page ends up cut by
    more than it could afford and then reported as short by the same module.
    """

    def number(key: str, fallback: float) -> float:
        try:
            value = layout.get(key)
            return float(value) if value is not None else fallback
        except (TypeError, ValueError):
            return fallback

    font_pt = number("font_size_pt", DEFAULT_FONT_SIZE_PT)
    spacing = number("line_spacing", DEFAULT_LINE_SPACING)
    margin_v = number("margin_vertical_in", DEFAULT_MARGIN_IN)
    column_pt = _column_pt(number("margin_horizontal_in", DEFAULT_MARGIN_IN))

    line_pt = font_pt * 1.2 * spacing
    measured = _bullet_lines(data, column_pt, font_pt)
    # A bullet also costs the `\parskip` above it, so the page a bullet buys is
    # more than its own text. Falling back to 1.5 lines only matters for a draft
    # with no bullets at all, which is a different defect.
    lines_per_bullet = (sum(measured) / len(measured)) if measured else 1.5
    return line_pt, lines_per_bullet * line_pt + PARSKIP_PT, usable_height_pt(margin_v)


def fill_shortfall(
    data: dict[str, Any], layout: dict[str, Any], *, max_pages: int = 1
) -> dict[str, Any]:

    pages = pages_for_layout(data, layout)
    ceiling = float(max(1, int(max_pages)))
    missing_pages = ceiling - pages
    if missing_pages <= 0:
        return {"pages": round(pages, 3), "missing_pages": 0.0, "lines": 0, "bullets": 0}

    line_pt, bullet_pt, height_pt = _page_arithmetic(data, layout)
    missing_pt = missing_pages * height_pt

    return {
        "pages": round(pages, 3),
        "missing_pages": round(missing_pages, 3),
        "lines": int(missing_pt / line_pt) if line_pt > 0 else 0,
        "bullets": int(missing_pt // bullet_pt) if bullet_pt > 0 else 0,
    }


def trim_budget(
    data: dict[str, Any],
    *,
    max_pages: int = 1,
    floor: float,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    hold: dict[str, float] | None = None,
) -> dict[str, Any]:
    """How many bullets this page can LOSE before it under-fills.

    THE MIRROR OF `fill_shortfall`, and it exists because the lint was writing
    cut instructions with no idea what they cost. A draft filling its page is
    handed "fix the weakest 9 non-proof bullets. Cut them rather than rewording
    them" — an instruction whose own size decides the page that comes back.
    Nine bullets off a full page lands at roughly 0.6, and the pass that can
    take a deletion back does not exist: the fill pass asks a model to write
    new evidence, and the density guard throws most of its answers away. The
    page is lost at the moment it is cut.

    So the number of deletions a page can afford is arithmetic, and it belongs
    next to the arithmetic that says how many it is short by. `floor` is the
    fill the caller is protecting (`FIRST_DRAFT_TARGET_FILL` for the lint).

    MEASURED AT THE ANCHOR (with any user-pinned axes), and it has to be. The fitted layout is the wrong
    ruler for this question: a draft that overflows is SET TIGHTER until it
    fits, so it reports 0.98 of a page whatever is in it, and cutting from it
    only relaxes the squeeze — the fixture in the tests loses fourteen bullets
    and stays at 0.985 fitted. Read against that, a page carrying half a page
    of surplus looks one bullet from the floor. The anchor is where the fill
    floor is defined and where the reader's white space appears; pinned axes
    stay fixed there, so a deletion is priced on the page the reader receives.
    """

    layout = {
        **layout_at(0.5, hold),
        "section_order": section_order,
        "hidden_sections": hidden_sections,
    }
    pages = pages_for_layout(data, layout)
    ceiling = float(max(1, int(max_pages)))
    spare_pages = pages - float(floor) * ceiling
    if spare_pages <= 0:
        return {"pages": round(pages, 3), "spare_pages": 0.0, "bullets": 0}

    _line_pt, bullet_pt, height_pt = _page_arithmetic(data, layout)
    spare_pt = spare_pages * height_pt
    return {
        "pages": round(pages, 3),
        "spare_pages": round(spare_pages, 3),
        "bullets": int(spare_pt // bullet_pt) if bullet_pt > 0 else 0,
    }


#: A representative run of English resume prose, used only to convert a line
#: of column width into an approximate character count for a writer.
_SAMPLE_PROSE = "Built reporting pipelines that cut manual reconciliation time for finance teams"


def capacity_for_layout(layout: dict[str, float]) -> dict[str, int]:
    """Approximate raw body-line capacity at the given, fully specified layout.

    This is a planning upper bound, not a fit verdict: the name, headings,
    dates, list indentation, wrapping, and paragraph gaps use that space too.
    """
    line_pt = layout["font_size_pt"] * 1.2 * layout["line_spacing"]
    sample = text_width_pt(_SAMPLE_PROSE, layout["font_size_pt"])
    column = _column_pt(layout["margin_horizontal_in"])
    return {
        "lines_per_page": int(usable_height_pt(layout["margin_vertical_in"]) / line_pt) if line_pt > 0 else 0,
        "characters_per_line": int(len(_SAMPLE_PROSE) * column / sample) if sample > 0 else 100,
    }


def page_capacity(hold: dict[str, float] | None = None) -> dict[str, dict[str, int]]:
    """Planning capacity at the standard and tightest permitted layouts."""
    return {label: capacity_for_layout(layout_at(tightness, hold))
            for label, tightness in (("standard", 0.5), ("tightest", 1.0))}


def overflow_report(
    data: dict[str, Any],
    *,
    max_pages: int = 1,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    hold: dict[str, float] | None = None,
) -> dict[str, Any]:
    """How far content runs past the budget AFTER typography has done all it can.

    Measured at the tightest layout the reader permits (`layout_at(1.0, hold)`),
    because that is the honest residue: anything the layout could still absorb
    is not the writer's to cut. The target is `FIT_MAX_PAGE_FILL` of the budget,
    not the budget itself, so a rewrite that lands exactly on it does not
    straddle the page break inside the estimator's error.

    Reported in the units a writer acts on: lines, characters, average bullets,
    and per-section line totals so it can choose WHERE to cut.
    """

    layout = layout_at(1.0, hold)
    measured = {**layout, "section_order": section_order, "hidden_sections": hidden_sections}
    pages = pages_for_layout(data, measured)
    ceiling = float(max(1, int(max_pages)))
    target = FIT_MAX_PAGE_FILL * ceiling
    line_pt, bullet_pt, height_pt = _page_arithmetic(data, measured)
    column = _column_pt(layout["margin_horizontal_in"])
    sample = text_width_pt(_SAMPLE_PROSE, layout["font_size_pt"])
    chars_per_line = int(len(_SAMPLE_PROSE) * column / sample) if sample > 0 else 100
    sections = [
        {"section": key, "lines": round(height / line_pt) if line_pt > 0 else 0}
        for key, height in section_heights_pt(
            data,
            font_size_pt=layout["font_size_pt"],
            margin_horizontal_in=layout["margin_horizontal_in"],
            line_spacing=layout["line_spacing"],
            section_order=section_order,
            hidden_sections=hidden_sections,
        )
    ]
    over_pages = max(0.0, pages - target)
    over_pt = over_pages * height_pt
    lines = math.ceil(over_pt / line_pt) if over_pt > 0 and line_pt > 0 else 0
    return {
        "fits": over_pages == 0.0,
        "pages_at_tightest": round(pages, 3),
        "budget_pages": int(ceiling),
        "over_pages": round(over_pages, 3),
        "lines_over": lines,
        "characters_over": lines * chars_per_line,
        "average_bullets_over": round(over_pt / bullet_pt, 1) if bullet_pt > 0 else 0.0,
        "characters_per_line": chars_per_line,
        "lines_per_page": int(height_pt / line_pt) if line_pt > 0 else 0,
        "section_lines": sections,
        "tightest_layout": layout,
    }


#: Under this fill the lint asks for more evidence rather than more layout.
#: Deliberately below `FIT_MIN_PAGE_FILL`: the fitter opens the page up first,
#: and only what remains under-filled after that is the writer's problem.
LINT_LENGTH_TOLERANCE = 0.75
