

from __future__ import annotations

from typing import Any

from app.services.resumes.tailoring.rendering import document
from app.services.resumes.tailoring.rendering.layout_fit import (
    CLASS_LARGE_PT,
    CLASS_XLARGE_PT,
    HELVETICA_EX_RATIO,
    LIST_LEFTMARGIN_EM,
    LIST_TOPSEP_PT,
    PAGE_HEIGHT_PT,
    PAGE_WIDTH_PT,
    PARSKIP_PT,
    _column_pt,
    _plan_for,
    entry_title_column_pt,
    text_width_pt,
    usable_height_pt,
    wrap_runs,
)
from app.services.resumes.tailoring.rendering.pdf_text import fold_resume, printable
from app.services.resumes.tailoring.rendering.pdf_writer import PdfDocument, Page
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
    clean_text,
)

#: Times-Roman's ascender, from the AFM (683/1000; Helvetica's was 718). A
#: line box is `font * 1.2 * spacing` tall and its baseline sits an ascender
#: below the box top — which is what puts the glyphs inside the space the
#: height model reserved for them.
ASCENDER_RATIO = 0.683

#: `\vspace{0.6ex}` before the title, `\vspace{0.3ex}` after it, `\vspace{0.75ex}`
#: under the rule — each resolved against `\large`'s ex, because that is the
#: size in force inside the heading group.
HEADING_SPACE_BEFORE_EX = 0.6
HEADING_SPACE_AFTER_TITLE_EX = 0.3
HEADING_SPACE_AFTER_RULE_EX = 0.75
HEADING_RULE_PT = 0.5


class _Cursor:

    def __init__(
        self,
        doc: PdfDocument,
        *,
        left_pt: float,
        top_pt: float,
        column_pt: float,
        usable_pt: float,
        right_margin_pt: float,
    ) -> None:
        self.doc = doc
        self.left = left_pt
        self.top = top_pt
        self.right_margin = right_margin_pt
        self.column = column_pt
        self.usable = usable_pt
        self.page: Page = doc.add_page()
        self.y = 0.0  # distance below physical top margin
        self.page_metrics: list[dict[str, Any]] = [self._new_page_metrics()]
        self.overflow: list[dict[str, Any]] = []
        self.unsupported_text: list[dict[str, Any]] = []

    @staticmethod
    def _new_page_metrics() -> dict[str, Any]:
        return {
            "used_height_pt": 0.0,
            "line_count": 0,
            "line_boxes": [],
            "min_x_pt": None,
            "max_x_pt": None,
            "min_ink_top_pt": None,
            "max_ink_bottom_pt": None,
        }

    @property
    def current_metrics(self) -> dict[str, Any]:
        return self.page_metrics[-1]

    @property
    def remaining(self) -> float:
        return self.usable - self.y

    def new_page(self) -> None:
        self.page = self.doc.add_page()
        self.page_metrics.append(self._new_page_metrics())
        self.y = 0.0

    def ensure(self, height: float) -> None:
        if self.y > 0 and height > self.remaining:
            self.new_page()

    def advance(self, height: float) -> None:
        self.y += height

    def _record_text(self, x: float, baseline_top_pt: float, text: str, size: float, *, bold: bool, italic: bool) -> None:
        width = text_width_pt(text, size, bold=bold, italic=italic)
        right = x + width
        current = self.current_metrics
        current["min_x_pt"] = x if current["min_x_pt"] is None else min(current["min_x_pt"], x)
        current["max_x_pt"] = right if current["max_x_pt"] is None else max(current["max_x_pt"], right)
        # Conservative Times AFM face bounds; line-box endpoints remain the
        # primary vertical occupancy oracle below.
        ink_top = baseline_top_pt - size * ASCENDER_RATIO
        ink_bottom = baseline_top_pt + size * 0.217
        current["min_ink_top_pt"] = ink_top if current["min_ink_top_pt"] is None else min(current["min_ink_top_pt"], ink_top)
        current["max_ink_bottom_pt"] = ink_bottom if current["max_ink_bottom_pt"] is None else max(current["max_ink_bottom_pt"], ink_bottom)
        index = len(self.page_metrics)
        if x < self.left - 0.01 or right > self.doc.width - self.right_margin + 0.01:
            self.overflow.append({
                "page_index": index, "axis": "horizontal", "text": text,
                "x_min_pt": x, "x_max_pt": right,
                "allowed_x_min_pt": self.left, "allowed_x_max_pt": self.doc.width - self.right_margin,
            })
        if ink_top < self.top - 0.01 or ink_bottom > self.doc.height - self.top + 0.01:
            self.overflow.append({
                "page_index": index, "axis": "vertical_glyph", "text": text,
                "top_pt": ink_top, "bottom_pt": ink_bottom,
                "allowed_top_pt": self.top, "allowed_bottom_pt": self.doc.height - self.top,
            })
        unsupported = sorted({ch for ch in text if not printable(ch)})
        if unsupported:
            self.unsupported_text.append({"page_index": index, "text": text, "characters": unsupported})

    def text(self, x: float, baseline_top_pt: float, text: str, size: float, *, bold: bool = False, italic: bool = False) -> None:
        self.page.text(x, baseline_top_pt, text, size, bold=bold, italic=italic)
        self._record_text(x, baseline_top_pt, text, size, bold=bold, italic=italic)

    def draw_line(
        self,
        pieces,
        font_pt: float,
        spacing: float,
        *,
        x: float | None = None,
        italic: bool = False,
    ) -> None:
        line_height = font_pt * 1.2 * spacing
        baseline = self.top + self.y + font_pt * ASCENDER_RATIO
        line_top = self.y
        line_bottom = self.y + line_height
        metrics = self.current_metrics
        metrics["line_count"] += 1
        metrics["used_height_pt"] = max(metrics["used_height_pt"], line_bottom)
        metrics["line_boxes"].append({
            "top_pt": line_top, "bottom_pt": line_bottom,
            "baseline_from_page_top_pt": baseline,
            "font_size_pt": font_pt, "line_spacing": spacing,
        })
        if line_top < -0.01 or line_bottom > self.usable + 0.01:
            self.overflow.append({
                "page_index": len(self.page_metrics), "axis": "vertical_line_box",
                "top_pt": line_top, "bottom_pt": line_bottom,
                "usable_height_pt": self.usable,
            })
        cursor_x = self.left if x is None else x
        for text, bold in pieces:
            if text:
                self.text(cursor_x, baseline, text, font_pt, bold=bold, italic=italic)
                # Times-Italic has its own advance widths.
                cursor_x += text_width_pt(text, font_pt, bold=bold, italic=italic)
        self.y += line_height


def _draw_runs(
    cursor: _Cursor,
    runs: list[dict[str, Any]],
    font_pt: float,
    spacing: float,
    *,
    indent: float = 0.0,
    first_prefix: tuple[str, bool] | None = None,
    italic: bool = False,
) -> None:

    column = max(1.0, cursor.column - indent)
    lines = wrap_runs(runs, column, font_pt)
    line_height = font_pt * 1.2 * spacing
    for index, line in enumerate(lines):
        cursor.ensure(line_height)
        if index == 0 and first_prefix is not None:
            baseline = cursor.top + cursor.y + font_pt * ASCENDER_RATIO
            cursor.text(
                cursor.left + indent - LIST_LEFTMARGIN_EM * font_pt * 0.65,
                baseline,
                first_prefix[0],
                font_pt,
                bold=first_prefix[1],
            )
        cursor.draw_line(line, font_pt, spacing, x=cursor.left + indent, italic=italic)


def _draw_block(cursor: _Cursor, block: dict[str, Any], font_pt: float, spacing: float) -> None:

    kind = block["kind"]

    if kind == "para":
        _draw_runs(cursor, block["runs"], font_pt, spacing)
        return

    if kind == "skill":
        label = block["label"]["text"]
        runs = ([{"text": f"{label}: ", "bold": True}] if label else []) + [
            {"text": block["items"]["text"], "bold": False}
        ]
        _draw_runs(cursor, runs, font_pt, spacing)
        return

    if kind == "entry":
        # Title bold on the left, dates pushed right by `\hfill`. The height
        # model treats the line as the title's, so the dates never add height —
        # they sit on the same baseline and are simply placed from the right
        # edge of the column.
        left = document.join_parts(block["parts"])
        # `right` is a ref-carrying field, not a string — the canvas edits it.
        right = str((block.get("right") or {}).get("text") or "")
        line_height = font_pt * 1.2 * spacing
        lines = wrap_runs(
            [{"text": left, "bold": True}],
            entry_title_column_pt(block, cursor.column, font_pt),
            font_pt,
        )
        for index, line in enumerate(lines):
            cursor.ensure(line_height)
            baseline = cursor.top + cursor.y + font_pt * ASCENDER_RATIO
            cursor.draw_line(line, font_pt, spacing)
            # THE DATES ARE DRAWN AFTER THE TITLE, AND THE ORDER IS THE POINT.
            # Both land on the same baseline at the same coordinates either way,
            # so the page is identical — but a PDF has no columns, only a
            # sequence of positioned strings, and every text extractor reads
            # them in the order they were written. Drawn first, the dates came
            # out ahead of the job: "2021 - PresentOperations Analyst". That is
            # the reading order a parser sees, and the resume tool's own parse
            # preview is what found it.
            if index == 0 and right:
                width = text_width_pt(right, font_pt)
                cursor.text(
                    cursor.left + cursor.column - width, baseline, right, font_pt
                )
        return

    if kind == "subtitle":
        # `\textit`, and oblique shares regular's advance widths — so this
        # wraps identically to the way `block_height_pt` measures it.
        left = document.join_parts(block["parts"])
        _draw_runs(cursor, [{"text": left, "bold": False}], font_pt, spacing, italic=True)
        return

    if kind == "bullets":
        live = document.printable_items(block)
        if not live:
            return
        indent = LIST_LEFTMARGIN_EM * font_pt
        cursor.advance(LIST_TOPSEP_PT)
        for item in live:
            _draw_runs(
                cursor, item["runs"], font_pt, spacing,
                indent=indent, first_prefix=("•", False),
            )
        cursor.advance(LIST_TOPSEP_PT)
        return

    # An unknown kind draws nothing, which is what `block_height_pt` measures
    # it as. The two must agree even about blocks neither understands.


def _draw_heading(cursor: _Cursor, title: str, spacing: float) -> None:

    ex = HELVETICA_EX_RATIO * CLASS_LARGE_PT
    title_height = CLASS_LARGE_PT * 1.2 * spacing
    total = (
        # ONE `\parskip` BEFORE THE HEADING, which `section_heights_pt` charges
        # to every section and this omitted. It cost a flat 18.0pt on a
        # six-section resume at every font, margin and spacing tried — a
        # constant offset is what a missing per-section term looks like, and it
        # is exactly the kind of drift that puts the page verdict and the page
        # itself one line apart.
        PARSKIP_PT
        + HEADING_SPACE_BEFORE_EX * ex
        + title_height
        + HEADING_SPACE_AFTER_TITLE_EX * ex
        + HEADING_RULE_PT
        + HEADING_SPACE_AFTER_RULE_EX * ex
    )
    cursor.ensure(total + title_height)

    cursor.advance(PARSKIP_PT + HEADING_SPACE_BEFORE_EX * ex)
    cursor.draw_line(
        [(clean_text(title).upper(), True)], CLASS_LARGE_PT, spacing
    )
    cursor.advance(HEADING_SPACE_AFTER_TITLE_EX * ex)
    cursor.page.rule(cursor.left, cursor.top + cursor.y, cursor.column, HEADING_RULE_PT)
    cursor.advance(HEADING_RULE_PT + HEADING_SPACE_AFTER_RULE_EX * ex)


def _draw_header(cursor: _Cursor, header: dict[str, Any], font_pt: float, spacing: float) -> None:

    if not header:
        return
    cursor.advance(LIST_TOPSEP_PT)

    name = header["name"]["text"]
    if name:
        width = text_width_pt(name, CLASS_XLARGE_PT, bold=True)
        x = cursor.left + max(0.0, (cursor.column - width) / 2)
        cursor.draw_line([(name, True)], CLASS_XLARGE_PT, spacing, x=x)

    # The headline, then contact: each its own centred paragraph, `\parskip`
    # apart, exactly as the LaTeX `center` block sets them.
    above = bool(name)
    for key in ("headline", "contact"):
        text = header[key]["text"]
        if not text:
            continue
        if above:
            cursor.advance(PARSKIP_PT)
        above = True
        for line in wrap_runs([{"text": text, "bold": False}], cursor.column, font_pt):
            width = sum(text_width_pt(t, font_pt, bold=b) for t, b in line)
            x = cursor.left + max(0.0, (cursor.column - width) / 2)
            cursor.draw_line(line, font_pt, spacing, x=x)

    cursor.advance(LIST_TOPSEP_PT)


def _render_resume_document(
    data: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    margin_vertical_in: float = DEFAULT_MARGIN_IN,
    margin_horizontal_in: float = DEFAULT_MARGIN_IN,
    font_size_pt: float = DEFAULT_FONT_SIZE_PT,
    line_spacing: float = DEFAULT_LINE_SPACING,
    title: str = "",
) -> tuple[PdfDocument, _Cursor]:
    font_pt = _clamp_layout_number(font_size_pt, DEFAULT_FONT_SIZE_PT, MIN_FONT_SIZE_PT, MAX_FONT_SIZE_PT)
    spacing = _clamp_layout_number(line_spacing, DEFAULT_LINE_SPACING, MIN_LINE_SPACING, MAX_LINE_SPACING)
    margin_h = _clamp_margin(margin_horizontal_in)
    margin_v = _clamp_margin(margin_vertical_in)
    # Folded here so the download and the measurement print the same text.
    plan = _plan_for(fold_resume(data), section_order, hidden_sections)
    column = _column_pt(margin_h)
    usable = usable_height_pt(margin_v)
    doc = PdfDocument(PAGE_WIDTH_PT, PAGE_HEIGHT_PT, title=title)
    cursor = _Cursor(
        doc,
        left_pt=margin_h * 72.0,
        top_pt=margin_v * 72.0,
        column_pt=column,
        usable_pt=usable,
        right_margin_pt=margin_h * 72.0,
    )
    _draw_header(cursor, plan["header"], font_pt, spacing)
    for section in document.visible_sections(plan):
        _draw_heading(cursor, section["title"], spacing)
        first = True
        for group in document.printable_groups(section):
            for block in document.printable_blocks(group):
                if not first:
                    cursor.advance(PARSKIP_PT)
                _draw_block(cursor, block, font_pt, spacing)
                first = False
    return doc, cursor


def render_resume_pdf(
    data: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    margin_vertical_in: float = DEFAULT_MARGIN_IN,
    margin_horizontal_in: float = DEFAULT_MARGIN_IN,
    font_size_pt: float = DEFAULT_FONT_SIZE_PT,
    line_spacing: float = DEFAULT_LINE_SPACING,
    title: str = "",
) -> bytes:
    doc, _ = _render_resume_document(
        data, section_order=section_order, hidden_sections=hidden_sections,
        margin_vertical_in=margin_vertical_in, margin_horizontal_in=margin_horizontal_in,
        font_size_pt=font_size_pt, line_spacing=line_spacing, title=title,
    )
    return doc.render()


def render_resume_metrics(
    data: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    margin_vertical_in: float = DEFAULT_MARGIN_IN,
    margin_horizontal_in: float = DEFAULT_MARGIN_IN,
    font_size_pt: float = DEFAULT_FONT_SIZE_PT,
    line_spacing: float = DEFAULT_LINE_SPACING,
) -> dict[str, Any]:
    """Render the exact native page plan and return per-page line-box geometry.

    Each page's used height is the maximum painted line-box endpoint measured
    from its physical top margin. Cursor advances after the final painted line
    (for example trailing list glue) do not inflate fill. This is the product
    renderer's geometry result; independent PDF parsing remains the validation
    oracle. Unsupported WinAnsi text makes `within_bounds` false rather than
    silently producing a successful measurement.
    """
    doc, cursor = _render_resume_document(
        data, section_order=section_order, hidden_sections=hidden_sections,
        margin_vertical_in=margin_vertical_in, margin_horizontal_in=margin_horizontal_in,
        font_size_pt=font_size_pt, line_spacing=line_spacing,
    )
    # Serialize through the same producer used by downloads; metrics don't rely
    # on the serialization's private object layout.
    pdf_bytes = doc.render()
    del pdf_bytes
    pages = []
    empty_pages = []
    overflow = list(cursor.overflow)
    for index, raw in enumerate(cursor.page_metrics, start=1):
        empty = raw["line_count"] == 0
        if empty:
            empty_pages.append(index)
        page = {
            "page_index": index,
            "used_height_pt": raw["used_height_pt"],
            "usable_height_pt": cursor.usable,
            "fill_ratio": raw["used_height_pt"] / cursor.usable if cursor.usable > 0 else 0.0,
            "line_count": raw["line_count"],
            "empty": empty,
            "line_boxes": raw["line_boxes"],
            "text_bounds_pt": {
                "x_min": raw["min_x_pt"], "x_max": raw["max_x_pt"],
                "ink_top": raw["min_ink_top_pt"], "ink_bottom": raw["max_ink_bottom_pt"],
            },
        }
        pages.append(page)
    measurement_supported = not cursor.unsupported_text
    page_boxes_ok = all(
        page["used_height_pt"] <= page["usable_height_pt"] + 0.01
        and (page["text_bounds_pt"]["x_min"] is None or page["text_bounds_pt"]["x_min"] >= _clamp_margin(margin_horizontal_in) * 72.0 - 0.01)
        and (page["text_bounds_pt"]["x_max"] is None or page["text_bounds_pt"]["x_max"] <= PAGE_WIDTH_PT - _clamp_margin(margin_horizontal_in) * 72.0 + 0.01)
        and (page["text_bounds_pt"]["ink_top"] is None or page["text_bounds_pt"]["ink_top"] >= _clamp_margin(margin_vertical_in) * 72.0 - 0.01)
        and (page["text_bounds_pt"]["ink_bottom"] is None or page["text_bounds_pt"]["ink_bottom"] <= PAGE_HEIGHT_PT - _clamp_margin(margin_vertical_in) * 72.0 + 0.01)
        for page in pages
    )
    within_bounds = page_boxes_ok and not overflow and not empty_pages and measurement_supported
    return {
        "page_count": len(doc.pages),
        "pages": pages,
        "overflow": overflow,
        "empty_pages": empty_pages,
        "within_bounds": within_bounds,
        "measurement_supported": measurement_supported,
        "unsupported_text": cursor.unsupported_text,
    }


def layout_space_budget(
    data: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    margin_vertical_in: float = DEFAULT_MARGIN_IN,
    margin_horizontal_in: float = DEFAULT_MARGIN_IN,
    font_size_pt: float = DEFAULT_FONT_SIZE_PT,
    line_spacing: float = DEFAULT_LINE_SPACING,
) -> dict[str, Any]:
    """Return non-additive headroom diagnostics for this complete document.

    Remaining points describe the current candidate only. They are not a section
    quota or a guarantee that an addition of that height will fit; candidates
    must be re-rendered because wrapping and page breaks are discontinuous.
    """
    metrics = render_resume_metrics(
        data, section_order=section_order, hidden_sections=hidden_sections,
        margin_vertical_in=margin_vertical_in, margin_horizontal_in=margin_horizontal_in,
        font_size_pt=font_size_pt, line_spacing=line_spacing,
    )
    pages = [
        {**page, "remaining_height_pt": page["usable_height_pt"] - page["used_height_pt"]}
        for page in metrics["pages"]
    ]
    last = pages[-1] if pages else None
    return {
        **metrics,
        "pages": pages,
        "remaining_height_pt": None if last is None else last["remaining_height_pt"],
        "last_page_fill_ratio": None if last is None else last["fill_ratio"],
        "non_additive": True,
        "advisory_only": True,
        "note": "Current-document headroom only; re-render each complete candidate after edits.",
    }


def rendered_page_count(
    data: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    margin_vertical_in: float = DEFAULT_MARGIN_IN,
    margin_horizontal_in: float = DEFAULT_MARGIN_IN,
    font_size_pt: float = DEFAULT_FONT_SIZE_PT,
    line_spacing: float = DEFAULT_LINE_SPACING,
) -> int:

    pdf = render_resume_pdf(
        data,
        section_order=section_order,
        hidden_sections=hidden_sections,
        margin_vertical_in=margin_vertical_in,
        margin_horizontal_in=margin_horizontal_in,
        font_size_pt=font_size_pt,
        line_spacing=line_spacing,
    )
    return pdf.count(b"/Type /Page\n") + pdf.count(b"/Type /Page ")
