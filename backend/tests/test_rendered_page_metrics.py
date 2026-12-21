"""Rendered page metrics: the measurement the page verdict is allowed to trust.

VAL-GEOMETRY-001. The product renderer draws the native PDF; this module proves
the geometry it reports about that PDF is page-local, literal and honest.

What is being defended here, and why each test exists:

  * `fill_ratio` is PAGE-LOCAL (`used / usable` for that page), never cumulative
    and never compared against a TeX textheight. `_GEOMETRY_HEIGHT_SLACK_PT` is
    0.0 because the renderer draws the selected margin literally.
  * `used_height_pt` is the last PAINTED line-box endpoint, so trailing list
    glue after the final line cannot inflate the number the verdict reads.
  * The one-page threshold is `>= 0.95` and the multi-page final-page threshold
    is STRICTLY `> 0.50`; both are tested exactly, at the boundary, with
    synthetic metrics, and then re-checked against real renders so the boundary
    unit test cannot drift away from the renderer.
  * Anything that makes the measurement untrustworthy — ink past a margin, a
    page with nothing on it, characters WinAnsi cannot represent, a renderer
    exception — makes the verdict fail CLOSED. No path may turn a broken
    measurement into a successful page.

The oracle for the physical page was not this module: a benchmark script that
re-derived page count and glyph bounds from raw PDF bytes with pypdf and Poppler,
audited separately. That script has been removed from the repository; these
tests pin the renderer's own contract.
"""

from __future__ import annotations

import io
import json
import pathlib
import shutil
import subprocess
import tempfile

import pytest
from pypdf import PdfReader

from app.services.resumes.tailoring.rendering import document, layout_fit
from app.services.resumes.tailoring.rendering import pdf_render
from app.services.resumes.tailoring.rendering.layout_fit import PAGE_HEIGHT_PT, PAGE_WIDTH_PT, page_verdict
from app.services.resumes.tailoring.rendering.pdf_render import (
    layout_space_budget,
    render_resume_metrics,
    render_resume_pdf,
)
from app.services.resumes.tailoring.rendering.pdf_render import _Cursor, _render_resume_document
from app.services.resumes.tailoring.rendering.pdf_writer import PdfDocument
from app.services.resumes.tailoring.rendering.rendering import (
    DEFAULT_FONT_SIZE_PT,
    DEFAULT_MARGIN_IN,
    normalize_resume_for_latex,
)
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring import fill

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"

#: The canonical metric surface. These names are the interface the pipeline and
#: the UI read; `test_metric_key_names_are_canonical` is the guard against a
#: silent rename that would leave a caller reading a stale key as `None`.
PAGE_METRIC_KEYS = {
    "page_index",
    "used_height_pt",
    "usable_height_pt",
    "fill_ratio",
    "line_count",
    "empty",
    "line_boxes",
    "text_bounds_pt",
}
TEXT_BOUNDS_KEYS = {"x_min", "x_max", "ink_top", "ink_bottom"}
LINE_BOX_KEYS = {"top_pt", "bottom_pt", "baseline_from_page_top_pt", "font_size_pt", "line_spacing"}
RESULT_KEYS = {
    "page_count",
    "pages",
    "overflow",
    "empty_pages",
    "within_bounds",
    "measurement_supported",
    "unsupported_text",
}

ENTRY = {
    "name": "Ada Lovelace",
    "contact": "ada@example.com",
    "experience": [
        {
            "title": "Analyst",
            "company": "Acme",
            "dates": "January 2020 - Present",
            "location": "",
            "subtitle": "",
            "bullets": ["Did the analysis"],
        }
    ],
}


@pytest.fixture(scope="module")
def resume() -> dict:
    data = json.loads(FIXTURE.read_text())
    return data.get("resume", data)


def _fake_metrics(page_count: int, fills, *, within_bounds: bool = True, supported: bool = True) -> dict:
    """A metrics dict with exactly the page-local geometry under test.

    Used only for the exact-boundary assertions, where no real document can be
    made to land on 0.950000 without sizing the fixture from the candidate
    estimator — the thing the contract forbids.
    """

    pages = []
    for index, fill in enumerate(fills, start=1):
        pages.append(
            {
                "page_index": index,
                "used_height_pt": fill * 720.0,
                "usable_height_pt": 720.0,
                "fill_ratio": fill,
                "line_count": 3,
                "empty": False,
                "line_boxes": [],
                "text_bounds_pt": {"x_min": 36.0, "x_max": 576.0, "ink_top": 36.0, "ink_bottom": 40.0},
            }
        )
    assert len(pages) == page_count
    return {
        "page_count": page_count,
        "pages": pages,
        "overflow": [],
        "empty_pages": [],
        "within_bounds": within_bounds,
        "measurement_supported": supported,
        "unsupported_text": [],
    }


def _pdf_text(pdf: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)


# ── The metric surface itself ────────────────────────────────────────────────


def test_metric_key_names_are_canonical(resume):
    metrics = render_resume_metrics(resume)

    assert set(metrics) == RESULT_KEYS
    assert metrics["pages"], "a rendered resume always has at least one page"
    for page in metrics["pages"]:
        assert set(page) == PAGE_METRIC_KEYS
        assert set(page["text_bounds_pt"]) == TEXT_BOUNDS_KEYS
        for box in page["line_boxes"]:
            assert set(box) == LINE_BOX_KEYS


def test_usable_height_is_the_literal_page_minus_literal_margins(resume):
    for margin in (0.30, 0.40, 0.50):
        metrics = render_resume_metrics(resume, margin_vertical_in=margin)
        expected = PAGE_HEIGHT_PT - 2 * margin * 72
        for page in metrics["pages"]:
            assert page["usable_height_pt"] == pytest.approx(expected, abs=1e-9)

    # Above MAX_MARGIN_IN the renderer clamps, and the reported box clamps with
    # it: the metric may never describe a box the renderer did not draw.
    clamped = render_resume_metrics(resume, margin_vertical_in=0.90)
    assert clamped["pages"][0]["usable_height_pt"] == pytest.approx(
        PAGE_HEIGHT_PT - 2 * layout_fit.MAX_MARGIN_IN * 72, abs=1e-9
    )


# ── fill_ratio is page-local ─────────────────────────────────────────────────


def test_fill_ratio_is_page_local_not_cumulative(resume):
    metrics = render_resume_metrics(resume)
    assert metrics["page_count"] >= 2, "fixture must span a page break for this to bite"

    for page in metrics["pages"]:
        assert page["fill_ratio"] == pytest.approx(
            page["used_height_pt"] / page["usable_height_pt"], abs=1e-12
        ), page["page_index"]

    first, second = metrics["pages"][0], metrics["pages"][1]
    cumulative = (first["used_height_pt"] + second["used_height_pt"]) / second["usable_height_pt"]
    assert second["fill_ratio"] != pytest.approx(cumulative, abs=0.05), (
        "the last page's fill must be measured on its own paper, not on the sum"
    )
    assert first["fill_ratio"] > 0.9 and second["fill_ratio"] < 0.5


def test_used_height_is_the_last_painted_line_box(resume):
    metrics = render_resume_metrics(resume)

    for page in metrics["pages"]:
        boxes = page["line_boxes"]
        assert boxes, page["page_index"]
        assert page["used_height_pt"] == pytest.approx(
            max(box["bottom_pt"] for box in boxes), abs=1e-9
        )
        assert page["line_count"] == len(boxes)
        # Line boxes march down the page; none may start above its predecessor.
        tops = [box["top_pt"] for box in boxes]
        assert tops == sorted(tops)


def test_trailing_glue_after_the_last_painted_line_does_not_inflate_fill():
    """A bullet list advances `LIST_TOPSEP_PT` after its final item. That
    advance is glue below the last line, not occupied height, and the verdict
    must not be able to spend it."""

    data = {
        "name": "Ada Lovelace",
        "contact": "ada@example.com",
        "experience": [
            {"title": "Analyst", "company": "Acme", "dates": "2020", "bullets": ["Only bullet"]}
        ],
    }
    _, cursor = _render_resume_document(data)
    painted = cursor.current_metrics["used_height_pt"]
    assert cursor.y > painted, "the trailing list glue is present in the cursor"
    assert painted == pytest.approx(
        max(box["bottom_pt"] for box in cursor.current_metrics["line_boxes"]), abs=1e-9
    )
    assert render_resume_metrics(data)["pages"][0]["used_height_pt"] == pytest.approx(painted)


def test_every_page_is_measured_from_its_own_top_margin(resume):
    metrics = render_resume_metrics(resume)
    top = layout_fit.DEFAULT_MARGIN_IN * 72
    for page in metrics["pages"]:
        boxes = page["line_boxes"]
        assert min(box["top_pt"] for box in boxes) >= -0.01, page["page_index"]
        # The metrics' own top coordinate is the physical margin, so the first
        # ink of every page (header topsep, or a heading's parskip) sits at or
        # below it, never above.
        assert page["text_bounds_pt"]["ink_top"] >= top - 0.01, page["page_index"]
        assert page["used_height_pt"] <= page["usable_height_pt"] + 0.01
        assert max(box["bottom_pt"] for box in boxes) <= page["usable_height_pt"] + 0.01


# ── The exact thresholds ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("fill", "expected_satisfied"),
    [
        (0.9499, False),
        (0.9500, True),
        (0.9501, True),
        (0.9949, True),
        (0.9000, False),
    ],
)
def test_one_page_threshold_is_exactly_95_percent(
    resume, monkeypatch, fill, expected_satisfied
):
    monkeypatch.setattr(
        pdf_render, "render_resume_metrics", lambda *a, **k: _fake_metrics(1, [fill])
    )

    verdict = page_verdict(resume, {}, max_pages=1)

    assert verdict["measured_page_count"] == 1
    assert verdict["last_page_fill_ratio"] == pytest.approx(fill, abs=1e-12)
    assert verdict["density_satisfied"] is expected_satisfied
    assert verdict["under_filled"] is (not expected_satisfied)


@pytest.mark.parametrize(
    ("fill", "expected_satisfied"),
    [
        (0.4999, False),
        (0.5000, False),
        (0.5001, True),
        (0.7500, True),
    ],
)
def test_multi_page_final_page_threshold_is_strictly_above_50_percent(
    resume, monkeypatch, fill, expected_satisfied
):
    monkeypatch.setattr(
        pdf_render, "render_resume_metrics", lambda *a, **k: _fake_metrics(2, [0.99, fill])
    )

    verdict = page_verdict(resume, {}, max_pages=2)

    assert verdict["measured_page_count"] == 2
    assert verdict["last_page_fill_ratio"] == pytest.approx(fill, abs=1e-12)
    assert verdict["density_satisfied"] is expected_satisfied
    assert verdict["under_filled"] is (not expected_satisfied)


def test_the_threshold_used_is_the_actual_page_count_not_the_budget(resume, monkeypatch):
    """>50% is for a document that really draws two pages, not for one that
    draws one under a two-page ceiling (which must satisfy >=95%)."""

    monkeypatch.setattr(
        pdf_render, "render_resume_metrics", lambda *a, **k: _fake_metrics(1, [0.80])
    )
    assert page_verdict(resume, {}, max_pages=1)["density_satisfied"] is False
    assert page_verdict(resume, {}, max_pages=2)["density_satisfied"] is False

    monkeypatch.setattr(
        pdf_render, "render_resume_metrics", lambda *a, **k: _fake_metrics(1, [0.96])
    )
    assert page_verdict(resume, {}, max_pages=2)["density_satisfied"] is True


def test_a_measured_one_pager_just_above_the_floor_is_accepted(resume):
    """The synthetic boundary above, re-anchored to a real render: 9.5pt on
    0.30in horizontal / 0.50in vertical margins at 0.95 leading puts five
    sections on one page at 0.9586 of it."""

    render_kwargs = {
        "font_size_pt": 9.5,
        "margin_vertical_in": 0.50,
        "margin_horizontal_in": 0.30,
        "line_spacing": 0.95,
    }
    layout = {
        **render_kwargs,
        "section_order": ["summary", "experience", "skills", "projects", "education"],
        "hidden_sections": ["certifications"],
    }
    metrics = render_resume_metrics(
        resume,
        section_order=layout["section_order"],
        hidden_sections=layout["hidden_sections"],
        **render_kwargs,
    )
    assert metrics["page_count"] == 1
    assert 0.95 <= metrics["pages"][0]["fill_ratio"] < 1.0
    assert metrics["within_bounds"] is True

    verdict = page_verdict(resume, layout, max_pages=1)
    assert verdict["measured_page_count"] == 1
    assert verdict["density_satisfied"] is True
    assert verdict["measurement"] == "rendered"


def test_page_verdict_agrees_with_the_rule_on_real_renders(resume):
    """The rule is re-derived from the raw metrics for every case, so a drift
    between `page_verdict` and the renderer's own numbers shows up as a
    disagreement rather than as a suspiciously convenient pass."""

    cases = [
        {"font_size_pt": 10.0, "margin_vertical_in": 0.5, "margin_horizontal_in": 0.5, "line_spacing": 1.0},
        {"font_size_pt": 9.5, "margin_vertical_in": 0.5, "margin_horizontal_in": 0.3, "line_spacing": 0.95},
        {"font_size_pt": 14.0, "margin_vertical_in": 0.3, "margin_horizontal_in": 0.3, "line_spacing": 1.0,
         "section_order": ["summary", "experience", "skills", "projects"], "hidden_sections": ["education", "certifications"]},
        {"font_size_pt": 14.0, "margin_vertical_in": 0.5, "margin_horizontal_in": 0.5, "line_spacing": 1.15},
    ]
    for layout in cases:
        metrics = render_resume_metrics(resume, **layout)
        count = metrics["page_count"]
        last = metrics["pages"][-1]["fill_ratio"]
        expected_density = (last >= 0.95) if count == 1 else (last > 0.50)
        expected = (
            expected_density
            and count <= 1
            and metrics["within_bounds"]
            and metrics["measurement_supported"]
        )

        verdict = page_verdict(resume, layout, max_pages=1)

        assert verdict["measured_page_count"] == count, layout
        assert verdict["last_page_fill_ratio"] == pytest.approx(round(last, 4)), layout
        assert verdict["density_satisfied"] is expected, layout
        assert verdict["over_budget"] is (count > 1), layout


def test_over_budget_fails_even_when_the_final_page_is_full(resume, monkeypatch):
    monkeypatch.setattr(
        pdf_render, "render_resume_metrics", lambda *a, **k: _fake_metrics(3, [0.99, 0.99, 0.90])
    )

    verdict = page_verdict(resume, {}, max_pages=2)

    assert verdict["density_satisfied"] is False
    assert verdict["over_budget"] is True


# ── Anything untrustworthy fails closed ──────────────────────────────────────


def test_measurement_exception_fails_closed(resume, monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(pdf_render, "render_resume_metrics", boom)

    verdict = page_verdict(resume, {}, max_pages=1)

    assert verdict["measurement"] == "failed"
    assert verdict["density_satisfied"] is False
    assert verdict["under_filled"] is None
    assert verdict["over_budget"] is None
    assert verdict["estimated_page_count"] is None
    assert verdict["page_count_uncertain"] is True


def test_ink_outside_a_margin_fails_the_verdict_even_at_full_fill(resume, monkeypatch):
    monkeypatch.setattr(
        pdf_render,
        "render_resume_metrics",
        lambda *a, **k: _fake_metrics(1, [0.99], within_bounds=False),
    )

    verdict = page_verdict(resume, {}, max_pages=1)

    assert verdict["within_bounds"] is False
    assert verdict["density_satisfied"] is False


def test_unsupported_text_fails_the_verdict_even_at_full_fill(resume, monkeypatch):
    monkeypatch.setattr(
        pdf_render,
        "render_resume_metrics",
        lambda *a, **k: _fake_metrics(1, [0.99], supported=False),
    )

    verdict = page_verdict(resume, {}, max_pages=1)

    assert verdict["measurement_supported"] is False
    assert verdict["density_satisfied"] is False


def test_unsupported_characters_are_reported_as_unsupported(resume):
    """`_escape` drops what WinAnsi cannot carry — correctly — but a page whose
    text was altered on the way out is not a page that may pass a density
    verdict unchallenged."""

    metrics = render_resume_metrics({"name": "Ada", "contact": "a@b.c", "summary": "a 中 b"})

    assert metrics["measurement_supported"] is False
    assert metrics["within_bounds"] is False
    assert metrics["unsupported_text"], "the character must be named, not swallowed"
    assert any("中" in entry["characters"] for entry in metrics["unsupported_text"])
    text = _pdf_text(render_resume_pdf({"name": "Ada", "contact": "a@b.c", "summary": "a 中 b"}))
    assert "中" not in text

    # And WinAnsi has plenty of room: bullets and accents are supported.
    supported = render_resume_metrics({"name": "Ada", "contact": "a@b.c", "summary": "café • résumé"})
    assert supported["measurement_supported"] is True
    assert supported["unsupported_text"] == []


def test_an_empty_document_reports_an_empty_page_and_no_success():
    metrics = render_resume_metrics({})

    assert metrics["page_count"] == 1
    assert metrics["empty_pages"] == [1]
    assert metrics["pages"][0]["empty"] is True
    assert metrics["pages"][0]["line_count"] == 0
    assert metrics["pages"][0]["fill_ratio"] == 0.0
    assert metrics["within_bounds"] is False, "an empty page is not a layout success"

    verdict = page_verdict({}, {}, max_pages=1)
    assert verdict["under_filled"] is True
    assert verdict["density_satisfied"] is False


def test_empty_pages_are_listed_only_when_they_exist(resume):
    metrics = render_resume_metrics(resume)

    assert metrics["page_count"] >= 2
    assert metrics["empty_pages"] == []
    assert all(page["empty"] is False for page in metrics["pages"])


# ── Margins, wrapping, bold/italic/date/long-token content ───────────────────


def test_right_aligned_dates_stop_at_the_literal_right_margin():
    """The dates are placed from the column's right edge, and that edge IS the
    physical margin now that `_GEOMETRY_WIDTH_SLACK_PT` is 0.0. Before, the
    column ran 2pt past it and a flush-right date printed past the margin."""

    right_edge = PAGE_WIDTH_PT - DEFAULT_MARGIN_IN * 72
    column = layout_fit._column_pt(DEFAULT_MARGIN_IN)
    assert column == pytest.approx(PAGE_WIDTH_PT - 2 * DEFAULT_MARGIN_IN * 72, abs=1e-9)
    assert DEFAULT_MARGIN_IN * 72 + column == pytest.approx(right_edge, abs=1e-9)

    date = "January 2020 - Present"
    width = layout_fit.text_width_pt(date, DEFAULT_FONT_SIZE_PT)
    x = DEFAULT_MARGIN_IN * 72 + column - width
    assert x + width == pytest.approx(right_edge, abs=1e-9), "date ends on the margin"

    metrics = render_resume_metrics(ENTRY)
    assert metrics["within_bounds"] is True
    assert metrics["overflow"] == []
    assert metrics["pages"][0]["text_bounds_pt"]["x_max"] == pytest.approx(right_edge, abs=0.01)


def test_a_date_wider_than_the_column_is_reported_not_silently_printed():
    wide = {
        "name": "Ada",
        "contact": "a@b.c",
        "experience": [
            {
                "title": "Analyst",
                "company": "Acme",
                "dates": "January 2020 - Present " * 10,
                "bullets": ["Did it"],
            }
        ],
    }
    metrics = render_resume_metrics(wide)

    assert metrics["within_bounds"] is False
    assert any(entry["axis"] == "horizontal" for entry in metrics["overflow"])
    assert page_verdict(wide, {}, max_pages=1)["density_satisfied"] is False


def test_title_and_dates_share_a_line_without_colliding():
    """A long title wraps into the title column; the dates keep their own
    points to the right of it. This is the geometry the zeroed width slack
    made literal: the title column ends exactly where the dates begin."""

    data = {
        "name": "Ada Lovelace",
        "contact": "a@b.c",
        "experience": [
            {
                "title": "Mathematics Teacher",
                "company": "Whetstone High School, Columbus City Schools",
                "dates": "August 2016 - June 2025",
                "bullets": ["Taught algebra"],
            }
        ],
    }
    plan = document.resume_plan(normalize_resume_for_latex(data))
    entry = next(block for section in document.visible_sections(plan)
                 for group in document.printable_groups(section)
                 for block in document.printable_blocks(group) if block["kind"] == "entry")

    column = layout_fit._column_pt(layout_fit.DEFAULT_MARGIN_IN)
    font = layout_fit.DEFAULT_FONT_SIZE_PT
    left = document.join_parts(entry["parts"])
    right = entry["right"]["text"]
    title_column = layout_fit.entry_title_column_pt(entry, column, font)
    lines = layout_fit.wrap_runs([{"text": left, "bold": True}], title_column, font)
    widest = max(
        sum(layout_fit.text_width_pt(chunk, font, bold=bold) for chunk, bold in line)
        for line in lines
    )
    date_x = layout_fit.DEFAULT_MARGIN_IN * 72 + column - layout_fit.text_width_pt(right, font)

    assert widest <= title_column + 0.01
    assert layout_fit.DEFAULT_MARGIN_IN * 72 + title_column <= date_x, (
        "the wrapped title must not reach into the dates' points"
    )

    metrics = render_resume_metrics(data)
    assert metrics["within_bounds"] is True
    assert metrics["overflow"] == []
    assert metrics["pages"][0]["text_bounds_pt"]["x_max"] == pytest.approx(
        PAGE_WIDTH_PT - layout_fit.DEFAULT_MARGIN_IN * 72, abs=0.01
    )


def test_bold_and_italic_lines_stay_inside_the_column():
    body = (
        "Led a team of **seven analysts** across supply-chain, pricing and forecasting; "
        "the platform served 900 requests/second at peak and cut close from 6 days to 2."
    )
    data = {
        "name": "Ada Lovelace",
        "contact": "a@b.c",
        "experience": [
            {
                "title": "Senior Analyst",
                "company": "Acme",
                "dates": "2021 - Present",
                "subtitle": "Promoted from Analyst II to Senior Analyst on the pricing platform team",
                "bullets": [body, body],
            }
        ],
    }
    metrics = render_resume_metrics(data)

    assert metrics["within_bounds"] is True
    assert metrics["overflow"] == []
    assert metrics["pages"][0]["text_bounds_pt"]["x_max"] <= PAGE_WIDTH_PT - layout_fit.DEFAULT_MARGIN_IN * 72 + 0.01

    # Every word survives wrapping, in order, including the anchored ones.
    for line in layout_fit.wrap_runs(document.rich_runs(body), layout_fit._column_pt(0.5), 10.0):
        width = sum(layout_fit.text_width_pt(chunk, 10.0, bold=bold) for chunk, bold in line)
        assert width <= layout_fit._column_pt(0.5) + 0.01


def test_a_long_unbreakable_token_is_reported_as_horizontal_overflow():
    token = "x" * 200
    metrics = render_resume_metrics({"name": "Ada", "contact": "a@b.c", "summary": token})

    assert metrics["within_bounds"] is False
    horizontal = [entry for entry in metrics["overflow"] if entry["axis"] == "horizontal"]
    assert horizontal
    assert horizontal[0]["x_max_pt"] > horizontal[0]["allowed_x_max_pt"]
    assert metrics["pages"][0]["text_bounds_pt"]["x_max"] > PAGE_WIDTH_PT - layout_fit.DEFAULT_MARGIN_IN * 72


def test_a_token_that_fits_is_not_flagged():
    token = "x" * 100
    metrics = render_resume_metrics({"name": "Ada", "contact": "a@b.c", "summary": token})

    assert metrics["within_bounds"] is True
    assert metrics["overflow"] == []


def test_dates_are_read_after_their_title_in_the_pdf_text():
    # Poppler is an independent cross-check, not a product dependency: the VPS
    # test gate runs without it, so the assertion is skipped rather than failing
    # the whole deploy over a binary that never ships.
    if shutil.which("pdftotext") is None:
        pytest.skip("pdftotext (Poppler) is not installed")
    pdf = render_resume_pdf(ENTRY)
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as handle:
        handle.write(pdf)
        path = handle.name

    listing = subprocess.run(
        ["pdftotext", "-layout", path, "-"], capture_output=True, text=True, check=True
    ).stdout
    line = next(line for line in listing.splitlines() if "Analyst" in line and "January 2020" in line)
    assert line.index("Analyst") < line.index("January 2020")


# ── Independent page-tree agreement and determinism ──────────────────────────


def test_page_count_matches_the_independent_parser(resume):
    pdf = render_resume_pdf(resume)
    reader = PdfReader(io.BytesIO(pdf))
    metrics = render_resume_metrics(resume)

    assert metrics["page_count"] == len(reader.pages)
    assert pdf_render.rendered_page_count(resume) == len(reader.pages)
    for page in reader.pages:
        assert float(page.mediabox.width) == pytest.approx(PAGE_WIDTH_PT)
        assert float(page.mediabox.height) == pytest.approx(PAGE_HEIGHT_PT)


def test_repeated_unchanged_runs_are_identical(resume):
    """Geometry is deterministic. Three unchanged runs must agree on bytes,
    page count and every page-local number; a spread here would mean the
    thresholds were being compared against noise."""

    metrics = [render_resume_metrics(resume) for _ in range(3)]
    pdfs = [render_resume_pdf(resume) for _ in range(3)]

    assert pdfs[0] == pdfs[1] == pdfs[2]
    assert len({m["page_count"] for m in metrics}) == 1
    assert len({tuple(page["fill_ratio"] for page in m["pages"]) for m in metrics}) == 1
    assert len({tuple(page["used_height_pt"] for page in m["pages"]) for m in metrics}) == 1
    assert max(m["pages"][-1]["fill_ratio"] for m in metrics) - min(
        m["pages"][-1]["fill_ratio"] for m in metrics
    ) == 0.0


# ── The budget helper reads the same measurement ─────────────────────────────


def test_layout_space_budget_carries_the_measured_pages_through(resume):
    metrics = render_resume_metrics(resume)
    budget = layout_space_budget(resume)

    for measured, advised in zip(metrics["pages"], budget["pages"]):
        assert advised["page_index"] == measured["page_index"]
        assert advised["used_height_pt"] == measured["used_height_pt"]
        assert advised["usable_height_pt"] == measured["usable_height_pt"]
        assert advised["fill_ratio"] == measured["fill_ratio"]
        assert advised["remaining_height_pt"] == pytest.approx(
            measured["usable_height_pt"] - measured["used_height_pt"], abs=1e-9
        )
    assert budget["last_page_fill_ratio"] == metrics["pages"][-1]["fill_ratio"]


def test_cursor_is_still_constructible_with_the_literal_right_edge():
    """The `_Cursor` right-margin argument is what makes a right-aligned date
    measured against the real page edge instead of an implicit one."""

    cursor = _Cursor(
        PdfDocument(PAGE_WIDTH_PT, PAGE_HEIGHT_PT),
        left_pt=36.0,
        top_pt=36.0,
        column_pt=PAGE_WIDTH_PT - 72,
        usable_pt=PAGE_HEIGHT_PT - 72,
        right_margin_pt=36.0,
    )

    assert cursor.doc.width == PAGE_WIDTH_PT
    assert cursor.right_margin == 36.0
    assert cursor.remaining == pytest.approx(PAGE_HEIGHT_PT - 72)
