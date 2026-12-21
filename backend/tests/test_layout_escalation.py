
from __future__ import annotations

import copy
import json
import pathlib

import pytest

from app.services.resumes.tailoring.rendering import layout_fit
from app.services.resumes.tailoring.rendering.layout_fit import (
    MAX_MARGIN_IN, MIN_FONT_SIZE_PT, MIN_LINE_SPACING, MIN_MARGIN_IN, layout_at,
)
from app.services.resumes.tailoring.stages import layout

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"

@pytest.fixture(scope="module")
def resume() -> dict:
    # GROWN TO ITS NAME — Times is narrower than the Helvetica these
    # thresholds were calibrated against, so the file measures 1.25 pages
    # where it measured 1.48. See `conftest.grown_past`.
    #
    # 1.5 -> 1.2 (owner's rule, 2026-09-21, MIN_FONT_SIZE_PT 8.0 -> 9.5): the
    # font stage now only has half a point to give (10.0 -> 9.5, not -> 8.0),
    # so the maximum a page can be squeezed by escalating every lever fell
    # from ~1.5x to ~1.29x. A fixture grown to 1.5x no longer fits at all;
    # 1.2x still needs every lever, including the font stage, and still fits.
    from conftest import grown_past

    return grown_past({"resume": json.loads(FIXTURE.read_text())["resume"]}, 1.2)["resume"]

@pytest.fixture(scope="module")
def heavier_not_maxed() -> dict:
    """Heavy enough to spend margin AND leading, but not so heavy it also
    exhausts the font stage — the window `test_a_heavier_resume_gives_up_
    margin_and_leading_first` needs to show type is spent LAST, not that it
    is spent COMPLETELY.

    A SEPARATE, LIGHTER BASE, not `resume` popped down: `resume` itself is
    grown to 1.2x specifically so every lever, including the font floor, gets
    exercised (see its own docstring) — there is no bullet count of it that
    needs margin and leading but not font. MIN_FONT_SIZE_PT rising from 8.0 to
    9.5 (owner's rule, 2026-09-21) narrowed the font stage to half a point, so
    reaching this window at all now needs a document closer to the anchor to
    begin with.

    RE-DERIVED WHEN MIN_LINE_SPACING ROSE TO 0.95 (owner's rule, 2026-09-22).
    That change gave the leading stage less to give, so the same 1.2x document
    now lands ON the font floor (9.5pt) and the test failed with "type is still
    the last lever spent: 9.5 > 9.5". 1.1x lands at 9.75pt with margin and
    leading both spent, which is the window this fixture exists to produce.
    """

    from conftest import grown_past

    base = copy.deepcopy(json.loads(FIXTURE.read_text())["resume"])
    for group in _groups(base):
        group["bullets"] = group["bullets"][:4]
    return grown_past({"resume": base}, 1.1)["resume"]

def _groups(data: dict) -> list:
    out = list(data.get("experience") or [])
    projects = data.get("projects")
    if isinstance(projects, dict):
        out += list(projects.get("items") or [])
    else:
        out += list(projects or [])
    return out

def _over_at(data: dict, tightness: float) -> bool:
    return layout_fit.estimate_pages(data, **{
        key: value
        for key, value in layout_at(tightness).items()
        if key in ("font_size_pt", "margin_horizontal_in", "margin_vertical_in", "line_spacing")
    }) > 1.0

@pytest.fixture(scope="module")
def marginally_over(resume) -> dict:
    """A resume the MARGIN alone can bring onto one page.

    DERIVED, NOT COUNTED. This used to pop a hard-coded eleven bullets, which
    made it a fixture calibrated against one vertical rhythm: the day the gap
    between two entries stopped being the same 2pt as the gap inside one, the
    document grew, eleven bullets was no longer "marginally" anything, and two
    tests about the ESCALATION ORDER failed for a reason that had nothing to
    do with escalation order. Pop until the property this fixture is named for
    actually holds.
    """

    data = copy.deepcopy(resume)
    for group in _groups(data):
        while len(group.get("bullets") or []) > 1:
            if _over_at(data, 0.5) and not _over_at(data, 0.7):
                return data
            group["bullets"].pop()
    assert _over_at(data, 0.5) and not _over_at(data, 0.7), "no margin-only window in this fixture"
    return data

# ── The trajectory ───────────────────────────────────────────────────────────

def test_the_midpoint_is_the_anchor_layout():

    layout = layout_at(0.5)
    assert layout["font_size_pt"] == 10.0
    assert layout["margin_horizontal_in"] == 0.5
    assert layout["line_spacing"] == 1.0

def test_margin_is_spent_before_type_is_touched():

    at_start = layout_at(0.5)
    at_margin_exhausted = layout_at(0.7)

    assert at_margin_exhausted["margin_horizontal_in"] == MIN_MARGIN_IN
    assert at_margin_exhausted["font_size_pt"] == at_start["font_size_pt"]
    assert at_margin_exhausted["line_spacing"] == at_start["line_spacing"]

def test_leading_is_spent_before_type_is_touched():
    at_leading_exhausted = layout_at(0.8)

    assert at_leading_exhausted["margin_horizontal_in"] == MIN_MARGIN_IN
    assert at_leading_exhausted["line_spacing"] == MIN_LINE_SPACING
    assert at_leading_exhausted["font_size_pt"] == 10.0, "type must still be untouched"

def test_type_only_shrinks_once_the_cheap_levers_are_gone():
    assert layout_at(0.9)["font_size_pt"] < 10.0
    assert layout_at(1.0)["font_size_pt"] == MIN_FONT_SIZE_PT
    # And the cheap levers stay spent — they are not given back to buy type.
    assert layout_at(1.0)["margin_horizontal_in"] == MIN_MARGIN_IN

@pytest.mark.parametrize("t", [i / 20 for i in range(21)])
def test_every_layout_offered_is_inside_the_schema_bounds(t):
    layout = layout_at(t)
    assert MIN_FONT_SIZE_PT <= layout["font_size_pt"] <= layout_fit.MAX_FONT_SIZE_PT
    assert MIN_MARGIN_IN <= layout["margin_horizontal_in"] <= MAX_MARGIN_IN
    assert layout_fit.MIN_LINE_SPACING <= layout["line_spacing"] <= layout_fit.MAX_LINE_SPACING

def test_height_never_rises_as_the_knob_tightens(resume):

    previous = None
    for index in range(201):
        pages = layout_fit.estimate_pages(resume, **layout_at(index / 200))
        if previous is not None:
            assert pages <= previous + 1e-9, f"height rose at t={index / 200}"
        previous = pages

# ── What the fitter does with it ─────────────────────────────────────────────

def test_a_resume_margin_alone_can_hold_keeps_full_size_type(marginally_over):

    assert layout_fit.estimate_pages(
        marginally_over, font_size_pt=10.0, margin_horizontal_in=0.5,
        margin_vertical_in=0.5, line_spacing=1.0,
    ) > 1.0

    fit = layout_fit.fit_layout(marginally_over)

    assert fit["fits"]
    assert fit["font_size_pt"] == 10.0, "type was spent before margin"
    assert fit["line_spacing"] == 1.0, "leading was spent before margin"
    assert fit["margin_horizontal_in"] < 0.5

def test_a_heavier_resume_gives_up_margin_and_leading_first(heavier_not_maxed):

    fit = layout_fit.fit_layout(heavier_not_maxed)

    assert fit["fits"]
    assert fit["margin_horizontal_in"] == MIN_MARGIN_IN
    assert fit["line_spacing"] == MIN_LINE_SPACING
    # THE ORDER, NOT A LANDING POINT. This asserted 9.0pt, then 8.5pt, then
    # failed again at 8.25 when the document's font changed — each time for a
    # reason that had nothing to do with the escalation order it is named for.
    # What "type last" means is that the two cheap levers are exhausted (above)
    # and type has not gone all the way to the floor.
    assert fit["font_size_pt"] > MIN_FONT_SIZE_PT, "type is still the last lever spent"

def test_a_short_resume_stays_at_the_anchor_when_nobody_asked_to_relax(resume):

    thin = {
        "name": "Sam Rivera",
        "contact": "samrivera.example · Toronto, ON",
        "summary": " ".join(["Operations professional building data tools for logistics."] * 2),
    }
    fit = layout_fit.fit_layout(thin)

    assert fit["margin_horizontal_in"] == layout_at(0.5)["margin_horizontal_in"]
    assert fit["line_spacing"] == layout_at(0.5)["line_spacing"]
    assert fit["font_size_pt"] == 10.0

def test_a_short_resume_opens_all_the_way_up_when_it_is_being_rendered(resume):

    thin = {
        "name": "Sam Rivera",
        "contact": "samrivera.example · Toronto, ON",
        "summary": " ".join(["Operations professional building data tools for logistics."] * 2),
    }
    fit = layout_fit.fit_layout(thin, relax=True)

    assert fit["margin_horizontal_in"] == layout_at(0.0)["margin_horizontal_in"]
    assert fit["line_spacing"] == layout_at(0.0)["line_spacing"]
    # AND THE TYPE DID NOT MOVE. This is the whole difference between this
    # policy and the one that was reverted for dressing white space up as a
    # document.
    assert fit["font_size_pt"] == 10.0

# ── The roomy half ───────────────────────────────────────────────────────────

def test_the_roomy_half_spends_leading_and_never_opens_the_margins():
    # Owner's rule: margins never exceed half an inch. A short page is opened
    # with line spacing or left honest, never with white space at the edges.
    for index in range(11):
        assert layout_at(index / 20)["margin_horizontal_in"] == 0.5
        assert layout_at(index / 20)["margin_vertical_in"] == 0.5
    assert layout_at(0.5)["line_spacing"] == 1.0
    assert 1.0 < layout_at(0.25)["line_spacing"] < layout_fit._ROOMY["line_spacing"]
    assert layout_at(0.0)["line_spacing"] == layout_fit._ROOMY["line_spacing"]

def test_the_roomy_half_never_touches_type():

    for index in range(11):
        assert layout_at(index / 20)["font_size_pt"] == 10.0, "type is not a filling lever"

def test_opening_the_layout_fills_a_sparse_page_without_changing_a_word(resume):

    thin = copy.deepcopy(resume)
    for group in _groups(thin):
        group["bullets"] = list(group.get("bullets") or [])[:1]

    anchor = layout_fit.fit_layout(thin)
    opened = layout_fit.fit_layout(thin, relax=True)

    assert opened["estimated_pages"] > anchor["estimated_pages"]
    assert opened["font_size_pt"] == anchor["font_size_pt"]

def test_a_page_the_roomy_half_cannot_fill_says_so(resume):

    almost_nothing = {
        "name": "Sam Rivera",
        "contact": "samrivera.example · Toronto, ON",
        "summary": "Operations professional.",
    }
    fit = layout_fit.fit_layout(almost_nothing, relax=True)

    assert fit["estimated_pages"] < layout_fit.UNDER_FILL_FLOOR
    assert "fills only" in fit["reason"]
    assert "leading at 1.15" in fit["reason"], "the reason must say the layout was already opened"

def test_relaxing_never_moves_a_page_that_already_fills_itself(resume):

    assert layout_fit.fit_layout(resume, relax=True) == layout_fit.fit_layout(resume)

def test_content_that_no_layout_can_hold_is_told_to_cut(resume):

    huge = copy.deepcopy(resume)
    for group in _groups(huge):
        group["bullets"] = list(group.get("bullets") or []) * 4

    fit = layout_fit.fit_layout(huge)

    assert fit["fits"] is False
    assert "trim content" in fit["reason"]
    # And it does NOT ship the tightest possible page: a resume at 8pt that
    # still spills is the worst of both.
    assert fit["font_size_pt"] > MIN_FONT_SIZE_PT

# ── The escalation is legible ────────────────────────────────────────────────

def test_a_fit_that_cost_nothing_cheap_says_nothing(marginally_over):

    assert "margins at" not in layout_fit.fit_layout(marginally_over)["reason"]

def test_a_fit_that_spent_the_cheap_levers_names_them(resume):
    reason = layout_fit.fit_layout(resume)["reason"]
    assert f"margins at {MIN_MARGIN_IN:g}in" in reason
    assert f"leading at {MIN_LINE_SPACING:g}" in reason

def test_asking_for_a_cut_first_shows_its_working(resume):

    huge = copy.deepcopy(resume)
    for group in _groups(huge):
        group["bullets"] = list(group.get("bullets") or []) * 4

    reason = layout_fit.fit_layout(huge)["reason"]

    assert f"margins at {MIN_MARGIN_IN:g}in" in reason
    assert f"leading at {MIN_LINE_SPACING:g}" in reason
    assert f"type at {MIN_FONT_SIZE_PT:g}pt" in reason
    assert "trim content" in reason

def test_levers_spent_reads_a_layout_not_a_tightness():

    assert layout_fit.levers_spent(layout_at(0.5)) == []
    assert layout_fit.levers_spent(layout_at(0.7)) == [f"margins at {MIN_MARGIN_IN:g}in"]
    assert layout_fit.levers_spent(layout_at(1.0)) == [
        f"margins at {MIN_MARGIN_IN:g}in", f"leading at {MIN_LINE_SPACING:g}", f"type at {MIN_FONT_SIZE_PT:g}pt",
    ]
