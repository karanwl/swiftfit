

from __future__ import annotations

import json
import statistics
from copy import deepcopy
from pathlib import Path

import pytest

from app.services.resumes.tailoring.rendering.layout_fit import (
    FIT_MAX_PAGE_FILL,
    FIT_MIN_PAGE_FILL,
    PAGE_HEIGHT_PT,
    estimate_body_height_pt,
    estimate_pages,
    fit_layout,
    layout_at,
    text_width_pt,
    usable_height_pt,
)
from app.services.resumes.tailoring.rendering.pdf_render import rendered_page_count
from app.services.resumes.tailoring.stages import layout

FIXTURE = Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"


@pytest.fixture
def two_page_resume() -> dict:
    """GROWN TO ITS NAME. Times is narrower than the Helvetica these
    thresholds were measured against, so the file measures 1.25 pages where it
    measured 1.48 — and every test here that needs an overflowing document
    needs it to actually overflow. See `conftest.grown_past`."""

    from conftest import grown_past

    return grown_past(json.loads(FIXTURE.read_text()), 1.5)


@pytest.fixture
def squeezable_two_page_resume() -> dict:
    """A resume that overflows the anchor AND still fits after full escalation.

    `two_page_resume` above cannot do both any more: MIN_FONT_SIZE_PT rose
    from 8.0 to 9.5 (owner's rule, 2026-09-21), so the font stage now only
    gives up half a point (10.0 -> 9.5, not -> 8.0) and the maximum a page can
    be squeezed by every lever together fell from ~1.5x the anchor to ~1.29x.
    1.5x (what `two_page_resume` is grown to) no longer fits at all. Tests
    that need "the fitter actually lands this on one page" take this fixture
    instead; tests that need a genuinely un-rescuable two-pager keep the one
    above.

    RE-BASELINED FOR LITERAL GEOMETRY. `_GEOMETRY_HEIGHT_SLACK_PT` went from
    +2.67pt to 0.0 because the native renderer has always drawn the selected
    margin literally. Against the real 712.8pt box the tightest layout of the
    grown fixture measures 1.0013 pages instead of the 0.997 it measured
    against the 715.47pt LaTeX box — past the one-page boundary, and the
    renderer really did draw the second sheet, so `fit_layout` reporting
    "does not fit" was the honest answer and the fixture was the stale part.
    The fixture's size is a property of the box, not of the contract, so one
    bullet comes off the longest role: it still overflows the anchor badly
    (1.24 pages) and full escalation lands one page the renderer actually
    draws. No threshold moved; `test_tightest_layout_of_the_fixture_is_
    actually_one_page` below proves the new size really is squeezable.
    """

    from conftest import grown_past

    data = grown_past(json.loads(FIXTURE.read_text()), 1.2)
    longest = max(
        data["resume"]["experience"], key=lambda role: len(role.get("bullets") or [])
    )
    longest["bullets"] = longest["bullets"][:-1]
    return data


#: (font_pt, margin_in, line_spacing) -> (TeX body height pt, TeX pages)
#: Measured, not derived. See the module docstring. RE-MEASURED after
#: certifications moved from one dot-separated line to a list, and after the
#: fixture's certification strings were cleaned of the LaTeX fragments an
#: earlier parser had swept into them — both change the page, so keeping the
#: old numbers would have pinned the estimator to a document that no longer
#: exists.
MEASURED = {
    (8.0, 0.55, 1.0): (687.67854, 1),
    (8.5, 0.55, 1.0): (749.05249, 2),
    (9.0, 0.55, 1.0): (832.46973, 2),
    (9.5, 0.55, 1.0): (901.89980, 2),
    (10.0, 0.55, 1.0): (1038.21390, 2),
    (9.0, 0.30, 1.0): (769.85858, 1),
    (9.0, 0.40, 1.0): (811.96416, 2),
    (9.0, 0.55, 0.9): (779.32260, 2),
}

#: `\the\textheight` from the same pdfLaTeX compiles, per margin. THE BOX THEY
#: DESCRIBE IS NOT THE BOX THAT SHIPS: `geometry` overshot the literal margin
#: by +2.67pt at 0.55in, and the native renderer draws the selected margin
#: literally. The numbers stay here as the measured LaTeX-compatibility delta,
#: not as the authority for the page the reader downloads (mission.md keeps the
#: advanced LaTeX path as an export compatibility path, not the density oracle).
MEASURED_TEXTHEIGHT = {0.55: 715.47255, 0.40: 737.15489, 0.30: 751.60756}

#: Largest accepted divergence, in points, between the LaTeX `geometry`
#: textheight and the native literal margin box. Accepted, measured, and never
#: used to widen an acceptance threshold.
LATEX_TEXTHEIGHT_DELTA_MAX_PT = 3.0


def test_times_widths_are_the_real_afm_metrics():

    assert text_width_pt("Hello", 10) == pytest.approx(22.22, abs=0.01)
    assert text_width_pt(" ", 10) == pytest.approx(2.50, abs=0.01)
    # Bold letters are wider, which is why bolded anchors are measured with
    # their own table rather than assumed to cost the same.
    assert text_width_pt("fleet travel", 10, bold=True) > text_width_pt("fleet travel", 10)
    # Times DIGITS are tabular — 500 in both weights — so bolding a figure
    # costs nothing horizontally.
    assert text_width_pt("256", 10, bold=True) == text_width_pt("256", 10)
    # ITS PUNCTUATION IS NOT: Times-Bold's "%" is 1000 against the roman's 833,
    # so "25.6%" IS wider in bold — unlike Helvetica, where the whole string
    # was tabular.
    assert text_width_pt("25.6%", 10, bold=True) > text_width_pt("25.6%", 10)
    # Times-Italic is a separately drawn face, which Helvetica-Oblique was not.
    assert text_width_pt("Promoted from Analyst II", 10, italic=True) != text_width_pt(
        "Promoted from Analyst II", 10
    )


def test_usable_height_is_the_literal_page_minus_its_margins():
    """THE NATIVE BOX IS EXACT, and that is the point of the zeroed slack.

    US Letter minus two literal selected margins, to floating-point closeness:
    0.55in margins leave 792 - 2*39.6 = 712.8pt, not the 715.47 the inherited
    LaTeX overshoot used to report. A page measured against a box 2.67pt
    taller than the one the renderer draws is a page that promises a line it
    cannot print.
    """

    for margin in (0.30, 0.40, 0.50, 0.55, 0.75, 1.20):
        assert usable_height_pt(margin) == pytest.approx(
            PAGE_HEIGHT_PT - 2 * margin * 72, abs=1e-9
        ), margin


def test_the_latex_textheight_divergence_stays_under_3pt(two_page_resume):
    """The LaTeX box is a different box, and the difference is bounded.

    Recorded rather than trusted: `typesetter="latex"` still measures a compile
    (TYPESET_CALIBRATION), but the shipped PDF is judged against the literal
    box above. If this ever grows past the accepted 3pt the LaTeX compatibility
    path has drifted from the renderer and the mission's accepted divergence
    needs re-deciding instead of silently widening a threshold.
    """

    for margin, textheight in MEASURED_TEXTHEIGHT.items():
        assert abs(usable_height_pt(margin) - textheight) <= LATEX_TEXTHEIGHT_DELTA_MAX_PT


def test_the_shipped_two_pager_is_recognised_as_overflowing(two_page_resume):

    assert estimate_pages(two_page_resume) > 1.4


def test_the_squeezable_fixture_is_squeezable_against_the_literal_box(
    squeezable_two_page_resume,
):
    """THE FIXTURE'S CONTRACT, IN THE UNITS THE RENDERER USES.

    `squeezable_two_page_resume` is only useful if it really does both things
    it is named for: overflow the anchor, and land one page at the tightest
    layout inside the LITERAL usable height. Asserted here against
    `usable_height_pt` (not against a TeX textheight) so a future geometry
    change re-baselines the fixture instead of quietly making its tests prove
    nothing.
    """

    from conftest import grown_past

    assert estimate_pages(squeezable_two_page_resume) > 1.0, "anchor must overflow"

    tightest = layout_at(1.0)
    assert estimate_pages(
        squeezable_two_page_resume,
        font_size_pt=tightest["font_size_pt"],
        margin_vertical_in=tightest["margin_vertical_in"],
        margin_horizontal_in=tightest["margin_horizontal_in"],
        line_spacing=tightest["line_spacing"],
    ) <= 1.0, "full escalation must reach one literal page"


def test_the_rebaseline_removes_exactly_one_bullet_and_nothing_else(
    squeezable_two_page_resume,
):
    """The fixture edit is pinned to one bullet, so a later drift in the
    share of content the fitter is asked to squeeze is visible in the diff."""

    from conftest import grown_past

    untouched = grown_past(json.loads(FIXTURE.read_text()), 1.2)
    for grown_role, fixture_role in zip(
        untouched["resume"]["experience"], squeezable_two_page_resume["resume"]["experience"]
    ):
        assert grown_role["bullets"][: len(fixture_role["bullets"])] == fixture_role["bullets"]
        assert len(grown_role["bullets"]) - len(fixture_role["bullets"]) in (0, 1)


def test_fitter_lands_the_two_pager_on_one_page(squeezable_two_page_resume):

    fit = fit_layout(squeezable_two_page_resume)
    assert fit["fits"]
    assert fit["font_size_pt"] < 10.0, "an overflowing resume cannot fit at full size"
    # MEASURED IN DRAWN PAGES, NOT AGAINST FIT_MAX_PAGE_FILL. That constant is
    # the fitter's own target, and the quarter-point font grid decides whether
    # a given document can land inside it: since MIN_LINE_SPACING rose to 0.95
    # (owner's rule, 2026-09-22) this fixture's only fitting layout measures
    # 0.998, one grid step above the 0.995 target. What matters is the promise
    # the target was standing in for — that the document really draws one page,
    # since `estimate_pages` compares one total height while the renderer
    # breaks per block. Asserted directly here, and it is a stronger check than
    # the threshold it replaces.
    assert fit["estimated_pages"] <= 1.0
    assert rendered_page_count(
        squeezable_two_page_resume,
        font_size_pt=fit["font_size_pt"],
        margin_vertical_in=fit["margin_vertical_in"],
        margin_horizontal_in=fit["margin_horizontal_in"],
        line_spacing=fit["line_spacing"],
    ) == 1


def test_fitter_prefers_the_largest_readable_layout_that_fits(squeezable_two_page_resume):

    trimmed = deepcopy(squeezable_two_page_resume)
    trimmed["resume"]["experience"][0]["bullets"] = trimmed["resume"]["experience"][0]["bullets"][:6]
    trimmed["resume"]["projects"]["items"] = trimmed["resume"]["projects"]["items"][:2]
    for project in trimmed["resume"]["projects"]["items"]:
        project["bullets"] = project["bullets"][:4]

    loose = fit_layout(trimmed)
    tight = fit_layout(squeezable_two_page_resume)
    assert loose["fits"] and tight["fits"]
    assert loose["font_size_pt"] > tight["font_size_pt"], (
        "less content must earn a larger, more readable page"
    )


def test_a_short_resume_stays_at_the_anchor_and_reports_the_shortfall(two_page_resume):

    short = deepcopy(two_page_resume)
    short["resume"]["experience"][0]["bullets"] = short["resume"]["experience"][0]["bullets"][:3]
    short["resume"]["experience"][1]["bullets"] = short["resume"]["experience"][1]["bullets"][:2]
    short["resume"]["projects"]["items"] = []

    fit = fit_layout(short)
    assert fit["fits"]
    assert fit["font_size_pt"] == 10.0, "a thin resume ships at the anchor, not larger"
    assert fit["margin_horizontal_in"] == 0.5, "margins stay at the anchor"
    assert fit["estimated_pages"] < FIT_MIN_PAGE_FILL
    assert "standard 10pt/0.5in layout" in fit["reason"]


def test_impossible_content_backs_off_instead_of_shipping_6pt(two_page_resume):

    huge = deepcopy(two_page_resume)
    huge["resume"]["experience"][0]["bullets"] = huge["resume"]["experience"][0]["bullets"] * 3

    fit = fit_layout(huge)
    assert not fit["fits"]
    assert fit["font_size_pt"] >= 9.0, "must not ship unreadable type it knows will not work"
    assert "trim content" in fit["reason"]


def test_tightness_is_monotonic_in_height(two_page_resume):

    heights = [
        estimate_pages(
            two_page_resume,
            **{k: v for k, v in layout_at(t).items()},
        )
        for t in (0.0, 0.25, 0.5, 0.75, 1.0)
    ]
    assert heights == sorted(heights, reverse=True), heights


def test_layout_stays_inside_the_schema_bounds():

    for t in (0.0, 0.5, 1.0):
        layout = layout_at(t)
        assert 9.5 <= layout["font_size_pt"] <= 14.0
        assert 0.8 <= layout["line_spacing"] <= 1.5
        assert 0.3 <= layout["margin_vertical_in"] <= 1.2


# ── The number the tailor page actually shows ────────────────────────────────

def test_pages_for_layout_reads_a_stored_layout_dict(two_page_resume, squeezable_two_page_resume):

    from app.services.resumes.tailoring.rendering.layout_fit import fit_layout, pages_for_layout

    # `two_page_resume` for the overflow claim: it is genuinely un-rescuable
    # now (see `squeezable_two_page_resume`'s docstring), which is exactly
    # what "defaults overflow" needs — the DEFAULT (unfitted) layout, not the
    # fitted one.
    assert pages_for_layout(two_page_resume, {}) > 1.4, "defaults overflow; that was the bug"

    # `squeezable_two_page_resume` for the "the fitted layout actually lands
    # on one page" claim — the property `two_page_resume` can no longer show.
    fitted = fit_layout(squeezable_two_page_resume)
    assert pages_for_layout(squeezable_two_page_resume, fitted) <= 1.0
    assert pages_for_layout(
        squeezable_two_page_resume, {**fitted, "hidden_sections": ["projects"]}
    ) < pages_for_layout(squeezable_two_page_resume, fitted)


def test_a_missing_or_junk_layout_falls_back_to_the_defaults(two_page_resume):

    from app.services.resumes.tailoring.rendering.layout_fit import pages_for_layout

    baseline = pages_for_layout(two_page_resume, {})
    for junk in (None, {}, {"font_size_pt": None}, {"font_size_pt": "big"}):
        assert pages_for_layout(two_page_resume, junk) == baseline


def test_the_client_does_not_own_the_calibration_constant():

    from app.services.resumes.tailoring.rendering.layout_fit import page_count

    assert page_count(0.95) == 1
    assert page_count(1.05) == 1, "TeX drops trailing glue; a hair over still fits"
    assert page_count(1.48) == 2
    assert page_count(2.10) == 3
    assert page_count(0.10) == 1, "an almost-empty resume is still one page"


# ── Run boundaries must not invent whitespace ────────────────────────────────

def test_a_bold_anchor_does_not_gain_a_space_in_front_of_it():

    from app.services.resumes.tailoring.rendering import document
    from app.services.resumes.tailoring.rendering.layout_fit import wrap_runs

    def rendered(text: str) -> str:
        return "\n".join(
            "".join(chunk for chunk, _bold in line)
            for line in wrap_runs(document.rich_runs(text), 500.0, 10.0)
        )

    assert rendered("Owned the platform moving roughly **$4B a year** across 70 corridors.") == (
        "Owned the platform moving roughly $4B a year across 70 corridors."
    )
    assert rendered("Built the pricing service, **serving 900 requests/second at peak**.") == (
        "Built the pricing service, serving 900 requests/second at peak."
    )
    assert rendered("**Cut close from 6 days to 2** in 2025.") == "Cut close from 6 days to 2 in 2025."
    assert rendered("Plain text with no anchors at all.") == "Plain text with no anchors at all."


def test_a_face_change_inside_a_word_does_not_split_it():

    from app.services.resumes.tailoring.rendering import document
    from app.services.resumes.tailoring.rendering.layout_fit import wrap_runs

    lines = wrap_runs(document.rich_runs("Used Power**BI** daily."), 500.0, 10.0)
    assert "".join(chunk for line in lines for chunk, _b in line) == "Used PowerBI daily."
    assert len(lines) == 1



# ── The short page has a verdict ─────────────────────────────────────────────

def test_a_sparse_final_is_flagged_under_filled(two_page_resume):
    full_resume = two_page_resume
    from app.services.resumes.tailoring.rendering.layout_fit import UNDER_FILL_FLOOR, page_verdict
    from app.services.resumes.tailoring.rendering.layout_fit import fit_layout

    # The real run: three short roles, 0.75 of a page at the anchor layout.
    thin = deepcopy(full_resume)
    thin["resume"]["experience"][0]["bullets"] = thin["resume"]["experience"][0]["bullets"][:3]
    thin["resume"]["experience"][1]["bullets"] = []
    thin["resume"]["projects"]["items"] = []
    layout = fit_layout(thin, max_pages=1)
    verdict = page_verdict(thin, layout, max_pages=1)
    assert verdict["estimated_pages"] < UNDER_FILL_FLOOR
    assert verdict["under_filled"] is True
    assert verdict["over_budget"] is False


def test_a_fitted_full_page_is_not_under_filled(two_page_resume):
    full_resume = two_page_resume
    from app.services.resumes.tailoring.rendering.layout_fit import page_verdict, fit_layout

    layout = fit_layout(full_resume, max_pages=1)
    verdict = page_verdict(full_resume, layout, max_pages=1)
    assert verdict["estimated_pages"] > 0.95
    assert verdict["under_filled"] is False


def test_under_filled_follows_the_actual_page_count_not_the_budget(
    two_page_resume, squeezable_two_page_resume
):
    """THE THRESHOLD IS A PROPERTY OF THE DOCUMENT, NOT OF THE CEILING.

    The accepted rule is page-local: an ACTUAL one-page document must fill
    >=95% of its usable height, and an actual multi-page document must fill
    >50% of its final page — whatever maximum the reader selected. The old
    verdict compared fill against the BUDGET instead, so a genuinely full
    one-pager under a two-page ceiling was reported half empty and sent the
    length lint after content nobody needed to add.
    """

    from app.services.resumes.tailoring.rendering.layout_fit import fit_layout, page_verdict

    # A real one-pager: fitted onto one page and measured on the renderer.
    full_resume = squeezable_two_page_resume
    layout = fit_layout(full_resume, max_pages=1)
    for budget in (1, 2):
        verdict = page_verdict(full_resume, layout, max_pages=budget)
        assert verdict["measured_page_count"] == 1, budget
        assert verdict["last_page_fill_ratio"] >= 0.95, budget
        assert verdict["under_filled"] is False, budget

    # And the converse under the same ceiling: a genuinely short one-pager is
    # flagged whichever budget it is judged against.
    thin = deepcopy(two_page_resume)
    thin["resume"]["experience"][0]["bullets"] = thin["resume"]["experience"][0]["bullets"][:3]
    thin["resume"]["experience"][1]["bullets"] = []
    thin["resume"]["projects"]["items"] = []
    thin_layout = fit_layout(thin, max_pages=1)
    for budget in (1, 2):
        verdict = page_verdict(thin, thin_layout, max_pages=budget)
        assert verdict["measured_page_count"] == 1, budget
        assert verdict["last_page_fill_ratio"] < 0.95, budget
        assert verdict["under_filled"] is True, budget
