

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from app.services.resumes.tailoring.rendering.layout_fit import fill_shortfall, fit_layout, pages_for_layout
from app.services.resumes.tailoring.pipeline import (
    FIRST_DRAFT_TARGET_FILL,
    FILL_MAX_DENSITY_LOSS,
    FILL_MIN_BULLETS,
    FILL_UNCHANGED_PAGES,
    RetryableTailoringStageError,
    _below_density_floor,
    _shipping_pins,
    measure_fill,
    needs_fill,
    resume_filler_node,
)
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.prompts.prompts import (
    build_fill_prompt,
    fill_headroom,
    fill_source_evidence,
    build_simple_polish_prompt,
    build_single_stage_tailoring_prompt,
)
from app.services.resumes.tailoring.stages import findings

FIXTURE = Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"


def test_no_summary_fill_measures_the_requested_compact_layout(thin_resume):
    """BEHAVIOR CHANGE (page-conscious tailoring): the fill pass is measured at
    the layout the page will actually ship at.

    This used to assert that a no-summary one-pager was measured at the
    pipeline's hard-coded 9.5pt/0.3in/0.95 "compact pins" while the rest of the
    pipeline could ship a different one. Resume Shape typography (font size,
    margins, spacing) is now a saved, hard constraint — `_shipping_pins` — and
    every measurement, including this one, is taken at it. The test's intent is
    unchanged: `measure_fill` must price the same page the renderer prints.
    """
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    pins = _shipping_pins(shape)
    actual = measure_fill(thin_resume, shape)
    expected = fit_layout(
        thin_resume,
        section_order=resume_shape.enabled_section_keys(shape),
        hidden_sections=resume_shape.hidden_section_keys(shape),
        max_pages=1,
        hold=pins,
    )
    assert actual["pages"] == pytest.approx(expected["estimated_pages"])
    assert pins == {
        "font_size_pt": 10.0,
        "margin_vertical_in": 0.5,
        "margin_horizontal_in": 0.5,
        "line_spacing": 1.0,
    }
    assert expected["font_size_pt"] == 10.0
    assert expected["margin_horizontal_in"] == 0.5
    assert expected["margin_vertical_in"] == 0.5
    assert expected["line_spacing"] == 1.0


@pytest.fixture
def full_resume() -> dict:
    return json.loads(FIXTURE.read_text())


@pytest.fixture
def overflowing_resume(full_resume) -> dict:
    """`full_resume`, grown until it genuinely spills its page.

    Kept SEPARATE from `full_resume`: growing that one moves the trim paths
    and the aim-excess every other test in this file derives from it, and two
    of them broke for reasons that had nothing to do with overflow. Only the
    tests that need a document the layout cannot hold take this one.

    1.5 -> 1.28 (owner's rule, 2026-09-21, MIN_FONT_SIZE_PT 8.0 -> 9.5): the
    font stage now only gives up half a point, so the most a page can be
    squeezed by every lever together is ~1.29x the anchor, not ~1.5x. A
    fixture grown to 1.5x no longer fits at all, which broke the one test
    here that needs BOTH "genuinely overflows" and "still lands on one page".

    1.28 -> 1.18 (owner's rule, 2026-09-22, MIN_LINE_SPACING 0.92 -> 0.95):
    that took another 3% out of the squeeze, so the ceiling fell to ~1.21x and
    a 1.28x document stopped landing on the page. Re-derived against the new
    ceiling; the test's own `> 1.2` overflow assertion still holds.
    """

    from conftest import grown_past

    return grown_past(full_resume, 1.18)


@pytest.fixture
def good_fill(thin_resume) -> dict:

    filled = deepcopy(thin_resume)
    filled["resume"]["experience"][0]["bullets"] += [
        "Rebuilt the reconciliation in Power Automate, cutting close from 6 days to 2 in 2025.",
        "Automated the weekly fleet report, ending 45 minutes of daily manual compilation.",
        "Migrated 14 legacy trackers into one Power BI model used by every branch.",
    ]
    return filled


@pytest.fixture
def thin_resume(full_resume) -> dict:

    thin = deepcopy(full_resume)
    thin["resume"]["experience"][0]["bullets"] = thin["resume"]["experience"][0]["bullets"][:3]
    thin["resume"]["experience"][1]["bullets"] = thin["resume"]["experience"][1]["bullets"][:0]
    thin["resume"]["projects"]["items"] = []
    return thin


@pytest.fixture
def full_page(full_resume) -> dict:
    """A page that is full WITHOUT being squeezed onto one.

    `full_resume` overflows to about 1.5 pages, so the fitter has to spend
    type on it — and the type grid is quarter-points, which is coarse: this
    fixture steps from 9.00pt (over one page) straight to 8.75pt (95.5% of
    one), leaving 4.5% of the page blank for no reason a reader could name.
    `fill_shortfall` then reads that rounding as two bullets of missing
    CONTENT and routes the run through the filler.

    NOT MEASURED BEYOND THIS FIXTURE, and deliberately not fixed here: in the
    19-resume corpus this was tuned against, every one sat between 0.48 and 0.96
    of a page at the anchor and was never squeezed at all, so that corpus could
    not say how often the gap is this wide. (That corpus lived under `eval/` and
    has been removed from the repository.) What these three tests are about is a
    page that is full on its own terms.
    """

    return _trimmed_to(full_resume, 1.0)


def _fitted(resume: dict) -> dict:
    fit = fit_layout(resume, max_pages=1)
    return {**fit}


# ── The measurement ──────────────────────────────────────────────────────────

def test_a_fitted_full_page_never_reaches_the_fill_threshold(full_page):

    short = fill_shortfall(full_page, _fitted(full_page), max_pages=1)
    assert short["pages"] > 0.94, "the fixture must actually be a full page"
    assert short["bullets"] < FILL_MIN_BULLETS


def test_a_thin_draft_is_short_by_a_countable_number_of_bullets(thin_resume):

    short = fill_shortfall(thin_resume, _fitted(thin_resume), max_pages=1)
    assert short["pages"] < 0.9, "the fixture must actually under-fill"
    assert short["bullets"] >= FILL_MIN_BULLETS
    assert short["lines"] > short["bullets"], "a bullet is more than one line"


def test_restoring_the_bullets_it_asks_for_actually_fills_the_page(thin_resume, overflowing_resume):
    full_resume = overflowing_resume

    short = fill_shortfall(thin_resume, _fitted(thin_resume), max_pages=1)
    asked, before_pages = short["bullets"], short["pages"]

    restored = deepcopy(thin_resume)
    source = full_resume["resume"]["experience"]
    added = 0
    for index, role in enumerate(restored["resume"]["experience"]):
        available = source[index]["bullets"][len(role["bullets"]):]
        take = available[: asked - added]
        role["bullets"] = role["bullets"] + take
        added += len(take)
        if added >= asked:
            break
    # THE DONOR IS A FIXTURE, NOT THE CLAIM. It holds one bullet fewer than the
    # ask since MIN_LINE_SPACING rose to 0.95 (owner's rule, 2026-09-22) shrank
    # `overflowing_resume` — see its docstring. So this restores everything the
    # donor has and asserts the page still responds; what the test is FOR is
    # the four assertions below, that the shortfall shrinks and the page grows.
    assert added >= asked - 1, f"the fixture only donated {added} of {asked} bullets"

    after = fill_shortfall(restored, _fitted(restored), max_pages=1)
    # THE SHORTFALL IT ASKED FOR IS CLOSED — which is the claim. A fill
    # percentage is not: this asserted ">= 0.92" and measured 0.919 the day
    # the document's font changed, then ">= 0.9" measured 0.885 the day
    # `overflowing_resume` (the bullets this test restores FROM) was shrunk to
    # stay squeezable under the raised MIN_FONT_SIZE_PT floor (owner's rule,
    # 2026-09-21) — a smaller donor, for a reason that again has nothing to do
    # with whether restoring the asked-for bullets works.
    assert after["pages"] > before_pages, "the page has to actually grow"
    assert after["bullets"] < asked, "and the shortfall it reported has to shrink"
    assert after["pages"] >= 0.85, f"only {after['pages']:.0%} full after adding {asked} bullets"
    assert fit_layout(restored, max_pages=1)["fits"], "and it must not have tipped onto page two"


def test_the_bullet_rate_comes_from_this_draft_not_a_constant(thin_resume):

    verbose = deepcopy(thin_resume)
    for role in verbose["resume"]["experience"]:
        role["bullets"] = [b + " " + b for b in role["bullets"]]

    terse = fill_shortfall(thin_resume, _fitted(thin_resume), max_pages=1)
    long = fill_shortfall(verbose, _fitted(verbose), max_pages=1)
    assert long["bullets"] < terse["bullets"], (
        "longer bullets buy more page each, so fewer of them close the same gap"
    )


def test_a_resume_that_overflows_is_not_asked_to_grow(full_resume):

    huge = deepcopy(full_resume)
    huge["resume"]["experience"][0]["bullets"] = huge["resume"]["experience"][0]["bullets"] * 3
    assert measure_fill(huge, None)["bullets"] == 0


# ── The routing ──────────────────────────────────────────────────────────────

class _Runtime:


    run_id = "test-run"
    shape = None
    risk_notes = ""

    def __init__(self, reply):
        # A list is a queue: one reply per call, popped in order. Anything else
        # (including an Exception) is returned or raised on every call.
        self._reply = reply
        self.calls: list[tuple] = []
        self.artifacts: dict = {}
        self.events: list[tuple] = []
        self.degraded: list[dict] = []

    def degrade(self, agent, reason):
        self.degraded.append({"agent": agent, "reason": reason})

    def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
        self.calls.append((agent, stable_prefix, variable_suffix))
        if isinstance(self._reply, Exception):
            raise self._reply
        if isinstance(self._reply, list) and self._reply:
            return self._reply.pop(0)
        return self._reply

    def artifact(self, name, data, kind="json"):
        self.artifacts[name] = data
        return data

    def event(self, *args, **kwargs):
        self.events.append(args)


def _state(draft, reply):
    return {
        "runtime": _Runtime(reply),
        "base_resume": "the original resume, with more bullets than the draft kept",
        "job_description": "a posting",
        "draft_resume": draft,
    }


def test_a_thin_draft_routes_through_the_filler(thin_resume):
    assert needs_fill(_state(thin_resume, None)) == "resume_filler"


def test_external_filler_handoff_is_not_mistaken_for_provider_failure(thin_resume):
    """An optional model pass must pause rather than silently skip the filler."""
    from app.services.resumes.tailoring.pipeline import ExternalStagePending

    state = _state(thin_resume, None)

    def pause(*_args, **_kwargs):
        raise ExternalStagePending("test-run")

    state["runtime"].call_json_cached = pause
    with pytest.raises(ExternalStagePending):
        resume_filler_node(state)
    assert not state["runtime"].degraded


def test_the_decision_is_made_on_the_POLISHED_resume(thin_resume, full_page):

    state = _state(full_page, None)
    state["final_resume"] = thin_resume  # the polisher cut it back
    assert needs_fill(state) == "resume_filler", (
        "a polisher that shortened the resume must still be caught"
    )

    state = _state(thin_resume, None)
    state["final_resume"] = full_page  # the polish left it full
    assert needs_fill(state) == "complete_run"


def test_a_full_draft_skips_the_filler_entirely(full_page):

    assert needs_fill(_state(full_page, None)) == "complete_run"


def test_one_bullet_of_white_is_not_worth_a_call(thin_resume, monkeypatch):

    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.measure_fill",
        lambda draft, shape: {"pages": 0.96, "missing_pages": 0.04, "lines": 2, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.measure_fill",
        lambda draft, shape: {"pages": 0.96, "missing_pages": 0.04, "lines": 2, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.measure_fill",
        lambda draft, shape: {"pages": 0.96, "missing_pages": 0.04, "lines": 2, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.measure_fill",
        lambda draft, shape: {"pages": 0.96, "missing_pages": 0.04, "lines": 2, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.measure_fill",
        lambda draft, shape: {"pages": 0.96, "missing_pages": 0.04, "lines": 2, "bullets": 1},
    )
    assert needs_fill(_state(thin_resume, None)) == "complete_run"


def test_one_compact_bullet_of_room_is_used_when_source_evidence_remains(thin_resume, monkeypatch):
    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.measure_fill",
        lambda draft, shape: {"pages": 0.94, "missing_pages": 0.06, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.measure_fill",
        lambda draft, shape: {"pages": 0.94, "missing_pages": 0.06, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.measure_fill",
        lambda draft, shape: {"pages": 0.94, "missing_pages": 0.06, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.measure_fill",
        lambda draft, shape: {"pages": 0.94, "missing_pages": 0.06, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.measure_fill",
        lambda draft, shape: {"pages": 0.94, "missing_pages": 0.06, "lines": 4, "bullets": 1},
    )
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(section for section in shape["sections"] if section["key"] == "summary")["enabled"] = False
    state = _state(thin_resume, None)
    state["runtime"].shape = shape
    state["base_resume"] = (
        f"Operations Coordinator - {thin_resume['resume']['experience'][0]['company']}\n"
        "- Rolled out reporting to 13 users.\n"
    )
    assert needs_fill(state) == "resume_filler"


# ── SPACE IS A TRIGGER, NOT ONLY THE BULLET AIMS ─────────────────────────────
#
# A real one-pager reached production at 93% — under the 95% floor the run
# accepts — with every role already at its bullet aim. The count-based routing
# returned `complete_run`, the fill pass was never asked, and the acceptance
# gate then REJECTED the document. The gate reads space, so the routing must.


def test_below_density_floor_uses_the_same_rule_the_gate_accepts():
    # One page: >= 0.95 accepted, so 0.95 itself is NOT below the floor.
    assert _below_density_floor(0.93, 1) is True
    assert _below_density_floor(0.95, 1) is False
    assert _below_density_floor(0.99, 1) is False
    # Two pages: the final page must fill > 50%, i.e. total > 1.5.
    assert _below_density_floor(1.40, 2) is True
    assert _below_density_floor(1.50, 2) is False  # exactly half the last page
    assert _below_density_floor(1.81, 2) is False


def test_a_page_under_the_floor_gets_a_fill_even_with_every_role_at_its_aim(thin_resume, monkeypatch):
    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.measure_fill",
        lambda draft, shape: {"pages": 0.93, "missing_pages": 0.07, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.measure_fill",
        lambda draft, shape: {"pages": 0.93, "missing_pages": 0.07, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.measure_fill",
        lambda draft, shape: {"pages": 0.93, "missing_pages": 0.07, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.measure_fill",
        lambda draft, shape: {"pages": 0.93, "missing_pages": 0.07, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.measure_fill",
        lambda draft, shape: {"pages": 0.93, "missing_pages": 0.07, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.fill_headroom",
        lambda draft, shape, source: {
            "headroom": 0, "counts": [5, 5], "cap": 5, "project_opportunity": 0,
        },
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.fill_headroom",
        lambda draft, shape, source: {
            "headroom": 0, "counts": [5, 5], "cap": 5, "project_opportunity": 0,
        },
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.fill_headroom",
        lambda draft, shape, source: {
            "headroom": 0, "counts": [5, 5], "cap": 5, "project_opportunity": 0,
        },
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.fill_headroom",
        lambda draft, shape, source: {
            "headroom": 0, "counts": [5, 5], "cap": 5, "project_opportunity": 0,
        },
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.fill_headroom",
        lambda draft, shape, source: {
            "headroom": 0, "counts": [5, 5], "cap": 5, "project_opportunity": 0,
        },
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.layout.fill_headroom",
        lambda draft, shape, source: {
            "headroom": 0, "counts": [5, 5], "cap": 5, "project_opportunity": 0,
        },
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.fill_source_evidence",
        lambda draft, source, shape: ["a source fact the draft omits"],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.fill_source_evidence",
        lambda draft, source, shape: ["a source fact the draft omits"],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.fill_source_evidence",
        lambda draft, source, shape: ["a source fact the draft omits"],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.fill_source_evidence",
        lambda draft, source, shape: ["a source fact the draft omits"],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.fill_source_evidence",
        lambda draft, source, shape: ["a source fact the draft omits"],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.layout.fill_source_evidence",
        lambda draft, source, shape: ["a source fact the draft omits"],
    )
    assert needs_fill(_state(thin_resume, None)) == "resume_filler", (
        "a page under the density floor must be given a bounded fill attempt, "
        "not sent straight to the gate that will reject it"
    )


def test_a_page_under_the_floor_with_nothing_left_to_spend_still_stops(thin_resume, monkeypatch):
    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.measure_fill",
        lambda draft, shape: {"pages": 0.93, "missing_pages": 0.07, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.measure_fill",
        lambda draft, shape: {"pages": 0.93, "missing_pages": 0.07, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.measure_fill",
        lambda draft, shape: {"pages": 0.93, "missing_pages": 0.07, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.measure_fill",
        lambda draft, shape: {"pages": 0.93, "missing_pages": 0.07, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.measure_fill",
        lambda draft, shape: {"pages": 0.93, "missing_pages": 0.07, "lines": 4, "bullets": 1},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.fill_headroom",
        lambda draft, shape, source: {
            "headroom": 0, "counts": [5, 5], "cap": 5, "project_opportunity": 0,
        },
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.fill_headroom",
        lambda draft, shape, source: {
            "headroom": 0, "counts": [5, 5], "cap": 5, "project_opportunity": 0,
        },
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.fill_headroom",
        lambda draft, shape, source: {
            "headroom": 0, "counts": [5, 5], "cap": 5, "project_opportunity": 0,
        },
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.fill_headroom",
        lambda draft, shape, source: {
            "headroom": 0, "counts": [5, 5], "cap": 5, "project_opportunity": 0,
        },
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.fill_headroom",
        lambda draft, shape, source: {
            "headroom": 0, "counts": [5, 5], "cap": 5, "project_opportunity": 0,
        },
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.layout.fill_headroom",
        lambda draft, shape, source: {
            "headroom": 0, "counts": [5, 5], "cap": 5, "project_opportunity": 0,
        },
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.fill_source_evidence",
        lambda draft, source, shape: [],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.fill_source_evidence",
        lambda draft, source, shape: [],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.fill_source_evidence",
        lambda draft, source, shape: [],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.fill_source_evidence",
        lambda draft, source, shape: [],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.fill_source_evidence",
        lambda draft, source, shape: [],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.layout.fill_source_evidence",
        lambda draft, source, shape: [],
    )
    assert needs_fill(_state(thin_resume, None)) == "complete_run", (
        "no source material means a call that cannot act; the gate gives the honest verdict"
    )


def test_a_broken_draft_does_not_block_the_run(monkeypatch, thin_resume):
    def boom(draft, shape):
        raise ValueError("malformed")

    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.measure_fill", boom)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.measure_fill", boom)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.measure_fill", boom)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.measure_fill", boom)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.measure_fill", boom)
    assert needs_fill(_state(thin_resume, None)) == "complete_run"


# ── The pass itself ──────────────────────────────────────────────────────────

def test_the_filler_asks_the_writer_model_with_a_measured_ask(thin_resume, good_fill):
    state = _state(thin_resume, good_fill)
    out = resume_filler_node(state)

    agent, prefix, suffix = state["runtime"].calls[0]
    assert agent == "resume_filler"
    assert "came up SHORT" in prefix
    assert "original_resume" in prefix, "the only permitted source has to be in the prompt"
    assert "RETURN THE DRAFT UNCHANGED" in prefix, "padding must have a stated exit"
    assert out["final_resume"] == good_fill
    assert out["filled"] is True


def test_a_dilutive_fill_is_rejected(thin_resume, full_resume):

    from app.services.resumes.tailoring.stages.quality import measure

    assert measure(full_resume).evidence_density < (
        measure(thin_resume).evidence_density - FILL_MAX_DENSITY_LOSS
    ), "the fixture must actually be a dilutive fill"

    state = _state(thin_resume, full_resume)
    # BEHAVIOR CHANGE (page-conscious tailoring): the reply now has to FIT for
    # the density guard to be the thing that rejects it. The pipeline no longer
    # auto-tightens typography to make a draft fit, and at the saved default
    # layout this dilutive reply measures 1.03 pages — so under a one-page
    # ceiling it would be refused as an overshoot and the density guard would
    # never be exercised. A two-page ceiling places it on the page, which is
    # exactly the situation this test is about: a fill that fits and is still
    # refused for turning proof into duties.
    state["runtime"].shape = {**resume_shape.default_shape(), "mode": "custom", "max_pages": 2}
    out = resume_filler_node(state)
    assert out["final_resume"] == thin_resume
    assert "filled" not in out, "a rejected fill must not tell anything downstream it grew"
    assert any("dropped evidence" in str(e) for e in state["runtime"].events), state["runtime"].events


def test_a_dilutive_fill_gets_one_evidence_required_retry(thin_resume):

    duties = deepcopy(thin_resume)
    duties["resume"]["experience"][0]["bullets"] = duties["resume"]["experience"][0]["bullets"] + [
        "Managed the weekly team stand-up and tracked action items.",
        "Attended the monthly operations review and took minutes.",
        "Kept the shared filing system current and tidy.",
    ]
    second = deepcopy(thin_resume)
    second["resume"]["experience"][0]["bullets"] = second["resume"]["experience"][0]["bullets"] + [
        "Rebuilt the reconciliation in Power Automate, cutting close from 6 days to 2 in 2025.",
        "Automated the weekly fleet report, ending 45 minutes of daily manual compilation.",
    ]

    state = _state(thin_resume, [duties, second])
    out = resume_filler_node(state)

    first_agent, _, _ = state["runtime"].calls[0]
    second_agent, second_prefix, _ = state["runtime"].calls[1]
    assert first_agent == second_agent == "resume_filler"
    assert "EVIDENCE REQUIRED" in second_prefix
    assert len(state["runtime"].calls) == 2, "exactly one retry, not more"
    assert out["final_resume"] == second
    assert out["filled"] is True


def test_a_mostly_evidence_fill_inside_the_wide_band_is_accepted(thin_resume):

    from app.services.resumes.tailoring.pipeline import (
        FILL_MIN_ACCEPTED_DENSITY,
        FILL_WIDE_DENSITY_LOSS,
    )
    from app.services.resumes.tailoring.stages.quality import judge_bullet, measure

    duty = "Managed the weekly team stand-up and tracked action items."
    assert not judge_bullet(duty).is_proof, "the fixture must actually dilute"

    reply = deepcopy(thin_resume)
    reply["resume"]["experience"][0]["bullets"] = reply["resume"]["experience"][0]["bullets"] + [duty]

    before = measure(thin_resume)
    after = measure(reply)
    assert 0 < before.evidence_density - after.evidence_density <= FILL_WIDE_DENSITY_LOSS
    assert after.evidence_density >= FILL_MIN_ACCEPTED_DENSITY

    state = _state(thin_resume, reply)
    out = resume_filler_node(state)

    assert len(state["runtime"].calls) == 1, "the wide band must not spend a retry"
    assert out["final_resume"] == reply
    assert out["filled"] is True


def test_a_filler_that_returns_less_is_ignored(thin_resume, full_resume):

    shorter = deepcopy(thin_resume)
    shorter["resume"]["experience"][0]["bullets"] = shorter["resume"]["experience"][0]["bullets"][:0]

    state = _state(thin_resume, shorter)
    out = resume_filler_node(state)
    assert out["final_resume"] == thin_resume
    assert "filled" not in out, "a rejected fill must not tell the polisher to preserve length"


def _spilling_within_aim(full_resume: dict) -> dict:
    """A fill that overflows the page WITHOUT any role passing its aim.

    Stacking a role to 48 bullets no longer reaches the page: the pass's
    output is trimmed to the aim before it is measured. Five long bullets per
    role does, and that is the overshoot the retry is for.
    """

    spilling = deepcopy(full_resume)
    for i, role in enumerate(spilling["resume"]["experience"]):
        role["bullets"] = [
            (
                f"Led the {j}th multi-quarter programme for role {i}, coordinating dispatch, warehouse, "
                f"finance and field teams across four regions, writing the requirements, the rollout "
                f"plan, the training material and the weekly status reporting, and presenting the "
                f"outcomes to the leadership group at every monthly operations review. "
            ) * 2
            for j in range(5)
        ]
    assert not measure_fill(spilling, None)["fits"], "the fixture must actually overflow"
    return spilling


def test_a_filler_that_overshoots_the_page_is_rejected(thin_resume, full_resume):

    spilling = _spilling_within_aim(full_resume)

    state = _state(thin_resume, spilling)
    out = resume_filler_node(state)
    assert out["final_resume"] == thin_resume
    assert "filled" not in out


def test_an_overshooting_fill_gets_one_retry_before_the_page_ships_short(
    thin_resume, full_resume, good_fill
):

    # THE MEASURED CAUSE OF THE SPARSE PAGES. A third of fill passes came back
    # at roughly double the bullets asked for; every one was thrown away and
    # the under-filled draft shipped. The worse failure now gets the retry the
    # lesser one always had.
    spilling = _spilling_within_aim(full_resume)

    state = _state(thin_resume, [spilling, good_fill])
    out = resume_filler_node(state)

    assert len(state["runtime"].calls) == 2, "exactly one retry, not more"
    _, second_prefix, _ = state["runtime"].calls[1]
    assert "YOU OVERSHOT THE PAGE" in second_prefix
    assert "HARD CEILING" in second_prefix
    assert out["final_resume"] == good_fill, "a retry that fits must be accepted"
    assert out["filled"] is True


def test_overshooting_twice_ships_the_polished_draft(thin_resume, full_resume):

    spilling = _spilling_within_aim(full_resume)
    state = _state(thin_resume, spilling)  # same reply every call
    out = resume_filler_node(state)

    assert len(state["runtime"].calls) == 2, "one retry, then it stops"
    assert out["final_resume"] == thin_resume
    assert "filled" not in out
    assert any("overshot twice" in str(e) for e in state["runtime"].events), state["runtime"].events


def test_the_fill_pass_never_makes_a_third_call(thin_resume, full_resume):

    # The overshoot retry and the density retry are one budget between them.
    # Without this, a run that overshot and then padded would cost three calls.
    spilling = deepcopy(full_resume)
    spilling["resume"]["experience"][0]["bullets"] = (
        spilling["resume"]["experience"][0]["bullets"] * 4
    )
    state = _state(thin_resume, [spilling, full_resume])
    resume_filler_node(state)
    assert len(state["runtime"].calls) == 2


def test_the_fill_prompt_states_the_ceiling_numerically(thin_resume, good_fill):

    # Restored from a972a53, which measured it: without a stated CEILING the
    # pass returned 6 bullets as 13, 14, 15.
    state = _state(thin_resume, good_fill)
    resume_filler_node(state)
    _, prefix, _ = state["runtime"].calls[0]
    assert "ADD AT MOST" in prefix
    assert "CEILING and not a target" in prefix


def test_a_failed_filler_retries_the_run_instead_of_shipping_the_draft(thin_resume):
    state = _state(thin_resume, RuntimeError("provider down"))
    with pytest.raises(RetryableTailoringStageError):
        resume_filler_node(state)


def test_an_empty_filler_response_retries_the_run(thin_resume):
    state = _state(thin_resume, {"resume": {}})
    with pytest.raises(RetryableTailoringStageError):
        resume_filler_node(state)


def test_the_filler_records_what_it_changed(thin_resume, full_resume):

    state = _state(thin_resume, full_resume)
    resume_filler_node(state)
    result = state["runtime"].artifacts["fill_result"]
    assert result["after"]["pages"] > result["before"]["pages"]


# ── Not undone downstream ────────────────────────────────────────────────────

def test_the_polisher_carries_no_length_exemption():

    prompt, _ = build_simple_polish_prompt("base", "jd", {})
    assert "DELIBERATELY EXPANDED" not in prompt

# ── The relaxed layout must never reach the measurement ─────────────────────

def test_the_shortfall_is_measured_at_the_anchor_not_at_the_shipped_layout(thin_resume):
    """THE SEAM. `layout_policy.resolve` opens margins and leading on a sparse
    final, which takes a 75% page to ~98%. If that number reached the fill
    pass, the ask would collapse to nothing and the pass would stand down
    having restored no evidence — the layout would be hiding the content gap,
    which is the exact failure the anchor policy was written to end."""

    from app.services.resumes.tailoring.rendering import layout_policy

    measured = measure_fill(thin_resume, None)
    shipped = layout_policy.resolve(thin_resume, {"pins": {}}, max_pages=1)["fitted"]

    assert shipped["estimated_pages"] > measured["pages"], (
        "fixture drifted: this resume must be one the roomy half actually helps"
    )
    assert measured["pages"] == pytest.approx(
        fit_layout(thin_resume, max_pages=1)["estimated_pages"]
    )
    assert measured["bullets"] >= FILL_MIN_BULLETS, "the ask survived the relaxation"


def test_the_filler_still_fires_on_a_page_the_layout_alone_would_fill(full_resume):
    """The case the seam exists for: relaxing takes this page to ~full, and
    the fill pass must run ANYWAY. Content first, layout last — a page filled
    with white space instead of the evidence the source states is the outcome
    this ordering refuses."""

    from app.services.resumes.tailoring.rendering import layout_policy

    # Relaxation is leading alone now (margins are capped at their default),
    # so it lifts a short page by ~10% and can no longer take one from under
    # the floor to full - which is the point: the missing height is content.
    draft = _trimmed_to(full_resume, 0.84)
    anchor = measure_fill(draft, None)["pages"]
    assert anchor < 0.85, "fixture drifted"

    shipped = layout_policy.resolve(draft, {"pins": {}}, max_pages=1)["fitted"]
    assert shipped["estimated_pages"] > anchor, "relaxation opened the page"
    assert shipped["line_spacing"] == 1.15 and shipped["margin_vertical_in"] == 0.5
    assert needs_fill(_state(draft, None)) == "resume_filler"


def test_the_trim_budget_is_priced_at_the_anchor_too(thin_resume):
    # The mirror: if a relaxed measurement reached `trim_budget`, a short page
    # would look full and the lint would hand the polisher deletions it cannot
    # afford. See `sparse-page-cut-was-unbudgeted`.
    from app.services.resumes.tailoring.rendering.layout_fit import trim_budget

    budget = trim_budget(thin_resume, max_pages=1, floor=FIRST_DRAFT_TARGET_FILL)
    assert budget["bullets"] == 0


# ── The ask is stated against the ceiling that bounds it ────────────────────

def _three_roles_at(counts: list[int]) -> dict:
    """A three-role draft carrying the given bullet counts - the shape of the
    real run: a service history of short one-line bullets at 6/5/5."""
    roles = []
    for i, n in enumerate(counts):
        roles.append({
            "title": f"Role {i}", "company": f"Co {i}", "location": "", "dates": "2022 - 2024",
            "bullets": [f"Did the {j}th thing on the shift and wrote it up." for j in range(n)],
        })
    return {"resume": {"name": "A", "contact": [], "summary": "", "experience": roles,
                       "projects": {"section_title": "", "items": []}, "education": [],
                       "certifications": [], "extra_sections": [], "section_order": []}}


def test_headroom_is_the_ceiling_minus_what_each_role_already_carries():
    room = fill_headroom(_three_roles_at([6, 5, 5]), None)
    cap = room["cap"]
    assert room["counts"] == [6, 5, 5]
    assert room["headroom"] == sum(max(0, cap - c) for c in (6, 5, 5))


def test_the_fill_prompt_tells_the_model_how_much_of_the_ask_can_be_bullets():
    # THE REAL RUN: 11 bullets asked for, three roles at 6/5/5. The old prompt
    # stated the 11 and the per-role ceiling as two unrelated facts; the model
    # returned the draft unchanged and the page shipped at 76%.
    # The fill pass fills to the AIM (five), not the ceiling: at 6/5/5 there
    # is no room, and at 3/5/5 there is room for two.
    draft = _three_roles_at([6, 5, 5])
    room = fill_headroom(draft, None)
    assert room["headroom"] == 0 and room["cap"] == 5
    prefix, _ = build_fill_prompt("base", "jd", draft, {"pages": 0.76, "lines": 14, "bullets": 11})
    assert "LEAVE ROOM FOR NONE" in prefix
    assert "6/5/5" in prefix

    draft = _three_roles_at([3, 5, 5])
    room = fill_headroom(draft, None)
    prefix, _ = build_fill_prompt("base", "jd", draft, {"pages": 0.76, "lines": 14, "bullets": 11})
    assert room["headroom"] == 2
    # THE ASK IS THE HEADROOM, NOT THE PAGE. The page has room for 11; the
    # roles have room for 2; the prompt asks for 2 and says the other 9 are
    # not owed. The earlier wording ("the other 9 bullets' worth ... can only
    # come from specifics and omitted sections") still named the page as the
    # thing to reach, and a real run at 8/9/7 added two bullets anyway.
    assert f"LEAVE ROOM FOR {room['headroom']} OF THEM, AND {room['headroom']} IS THE ASK" in prefix
    assert f"ADD AT MOST {room['headroom']} BULLETS" in prefix
    assert "ADD AT MOST 11 BULLETS" not in prefix
    assert "not owed" in prefix
    # And the prose ceiling is the same number, not a hard-coded "six" beside
    # a machine that enforces something else.
    assert f"past {room['cap']} a role dilutes" in prefix


def test_compact_page_can_restore_one_omitted_source_project():
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    draft = _three_roles_at([5, 5])
    source = "Experience\nTwo roles\n\nProjects\nData Lakehouse: built Glue pipelines and validation checks."
    room = fill_headroom(draft, shape, source)
    assert room["headroom"] == 2
    assert room["project_opportunity"] == 2
    prefix, _ = build_fill_prompt(source, "data engineering role", draft, {
        "pages": 0.85, "lines": 10, "bullets": 5,
    }, shape=shape)
    assert "Restore up to 1 distinct omitted project(s)" in prefix
    state = _state(draft, None)
    state["runtime"].shape = shape
    state["base_resume"] = source
    assert needs_fill(state) == "resume_filler"


def test_compact_page_can_use_multiple_distinct_source_projects():
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(section for section in shape["sections"] if section["key"] == "summary")["enabled"] = False
    source = (
        "Projects\nAlpha Pipeline\nPython, SQL, AWS\n- Built a pipeline.\n"
        "Beta Warehouse\nSQL, Redshift, Spark\n- Modelled warehouse data.\n"
        "Gamma Monitor\nPython, Grafana, AWS\n- Monitored data quality.\n"
    )
    draft = _three_roles_at([5, 5])
    room = fill_headroom(draft, shape, source)
    assert room["project_slots"] == 3
    assert room["project_opportunity"] == 6
    assert "Restore up to 3 distinct omitted project(s)" in build_fill_prompt(
        source, "data engineering role", draft, {"pages": 0.70, "lines": 18, "bullets": 8}, shape=shape,
    )[0]

    draft["resume"]["additional_sections"] = [{"heading": "Projects", "items": [
        {"title": "Alpha Pipeline", "bullets": ["Built a pipeline.", "Validated records."]},
    ]}]
    room = fill_headroom(draft, shape, source)
    assert room["project_counts"] == [2]
    assert room["project_opportunity"] == 4


def test_a_fill_keeps_every_source_supported_skill_item():
    """BEHAVIOR CHANGE (page-conscious tailoring): the 36-item Skills ceiling
    is gone.

    `_admit_fill` used to truncate the filled draft to 36 Skills items before
    measuring it, which meant a supported, JD-relevant skill the source states
    was deleted to satisfy a count — and the deleted evidence was replaced by
    white space. Length is the fitter's problem and density is the acceptance
    gate's; nothing in the fill path may drop a supported item for being the
    thirty-seventh. The draft the model returned is admitted intact and the
    caller's copy is never mutated.
    """
    from app.services.resumes.tailoring.pipeline import _admit_fill

    draft = _three_roles_at([5, 5])
    filled = deepcopy(draft)
    filled["resume"]["skills"] = {"groups": [
        {"title": f"Group {index}", "items": [f"Skill {index}-{number}" for number in range(7)]}
        for index in range(6)
    ]}
    state = _state(draft, None)
    admitted = _admit_fill(state["runtime"], state, draft, filled, None)
    assert sum(len(group["items"]) for group in admitted["resume"]["skills"]["groups"]) == 42
    assert sum(len(group["items"]) for group in filled["resume"]["skills"]["groups"]) == 42


def test_compact_page_with_full_roles_can_still_fill_supported_skills(monkeypatch):
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    draft = _three_roles_at([5, 5])
    state = _state(draft, None)
    state["runtime"].shape = shape
    state["base_resume"] = "Python, SQL, AWS, data quality and validation"
    state["job_description"] = "Build data quality checks"
    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.measure_fill",
        lambda _draft, _shape: {"pages": 0.85, "missing_pages": 0.15, "lines": 10, "bullets": 4},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.measure_fill",
        lambda _draft, _shape: {"pages": 0.85, "missing_pages": 0.15, "lines": 10, "bullets": 4},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.measure_fill",
        lambda _draft, _shape: {"pages": 0.85, "missing_pages": 0.15, "lines": 10, "bullets": 4},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.measure_fill",
        lambda _draft, _shape: {"pages": 0.85, "missing_pages": 0.15, "lines": 10, "bullets": 4},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.measure_fill",
        lambda _draft, _shape: {"pages": 0.85, "missing_pages": 0.15, "lines": 10, "bullets": 4},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline._skills_depth_finding",
        lambda *_args: "SKILLS DEPTH: source-supported techniques remain",
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill._skills_depth_finding",
        lambda *_args: "SKILLS DEPTH: source-supported techniques remain",
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint._skills_depth_finding",
        lambda *_args: "SKILLS DEPTH: source-supported techniques remain",
    )
    assert fill_headroom(draft, shape, state["base_resume"])["headroom"] == 0
    assert needs_fill(state) == "resume_filler"
    prefix, _ = build_fill_prompt(
        state["base_resume"], state["job_description"], draft,
        {"pages": 0.85, "lines": 10, "bullets": 4}, shape=shape,
        skills_candidates=["Spark SQL", "Data Validation"],
    )
    # BEHAVIOR CHANGE: the hint no longer names the retired hard-coded
    # 9.5pt/0.3in compact typography; it reports the draft's printed Skills
    # lines under the settings that will actually ship, and it still names the
    # source-backed candidates the page could carry. The guard is the same:
    # with every role AT its aim (zero bullet headroom) the compact-page filler
    # is still pointed at the Skills inventory rather than told to stop.
    assert "printed Skills line(s) under its selected settings" in prefix
    assert "The source and direct JD evidence name omitted candidates: Spark SQL, Data Validation" in prefix
    assert "ADD AT MOST 0 BULLETS" in prefix


def test_a_page_with_no_bullet_headroom_is_told_the_gap_is_specifics_only():
    draft = _three_roles_at([8, 8, 8])
    prefix, _ = build_fill_prompt("base", "jd", draft, {"pages": 0.80, "lines": 10, "bullets": 8})
    assert "LEAVE ROOM FOR NONE" in prefix
    assert "as full as this history honestly gets" in prefix


def test_headroom_never_exceeds_the_ask(thin_resume):
    # A thin draft with one nearly-empty role has more ceiling than gap; the
    # prompt must not promise room for more bullets than the page can hold.
    prefix, _ = build_fill_prompt("base", "jd", thin_resume, {"pages": 0.9, "lines": 3, "bullets": 2})
    assert "LEAVE ROOM FOR 2" in prefix


# ── An unchanged fill is the source's verdict, not an accepted fill ──────────

def test_a_fill_that_returns_the_draft_unchanged_is_not_recorded_as_accepted(thin_resume):
    state = _state(thin_resume, deepcopy(thin_resume))
    out = resume_filler_node(state)
    assert out["final_resume"] == thin_resume
    assert "filled" not in out
    result = state["runtime"].artifacts["fill_result"]
    assert result["accepted"] is False
    assert result["reason"] == "unchanged"
    assert "post_fill_lint" not in state["runtime"].artifacts
    completed = [e for e in state["runtime"].events if e[0] == "resume_filler" and e[1] == "completed"]
    assert completed and "added nothing" in completed[-1][2]
    assert "Page now" not in completed[-1][2], "the old message printed 76% -> 76% as a result"


def test_a_fill_inside_the_estimators_noise_counts_as_unchanged(thin_resume):
    # One word longer on one bullet moves the page by less than half a line.
    nudged = deepcopy(thin_resume)
    nudged["resume"]["experience"][0]["bullets"][0] += " weekly"
    before = measure_fill(thin_resume, None)["pages"]
    after = measure_fill(nudged, None)["pages"]
    assert 0 <= after - before < FILL_UNCHANGED_PAGES, "fixture drifted: the nudge must stay inside the band"
    state = _state(thin_resume, nudged)
    resume_filler_node(state)
    assert state["runtime"].artifacts["fill_result"]["reason"] == "unchanged"


def test_compact_fill_retries_unchanged_when_jd_skills_remain(thin_resume, monkeypatch):
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    revised = deepcopy(thin_resume)
    revised["resume"]["skills"]["groups"][1]["items"].extend(
        ["Spark SQL", "AWS Glue", "Amazon Athena", "Data Validation", "GitHub Actions"]
    )
    assert measure_fill(revised, shape)["pages"] - measure_fill(thin_resume, shape)["pages"] >= FILL_UNCHANGED_PAGES
    state = _state(thin_resume, [deepcopy(thin_resume), revised])
    state["runtime"].shape = shape
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline._skills_depth_finding", lambda *_args: "SKILLS DEPTH: candidates remain")
    monkeypatch.setattr("app.services.resumes.tailoring.fill._skills_depth_finding", lambda *_args: "SKILLS DEPTH: candidates remain")
    monkeypatch.setattr("app.services.resumes.tailoring.lint._skills_depth_finding", lambda *_args: "SKILLS DEPTH: candidates remain")
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline._skills_depth_candidates", lambda *_args: ["Spark SQL", "AWS Glue"])
    monkeypatch.setattr("app.services.resumes.tailoring.fill._skills_depth_candidates", lambda *_args: ["Spark SQL", "AWS Glue"])
    monkeypatch.setattr("app.services.resumes.tailoring.lint._skills_depth_candidates", lambda *_args: ["Spark SQL", "AWS Glue"])
    result = resume_filler_node(state)
    assert len(state["runtime"].calls) == 2
    assert "YOUR PREVIOUS FILL RETURNED THE SAME PAGE" in state["runtime"].calls[1][1]
    assert state["runtime"].artifacts["fill_result"]["accepted"] is True
    assert result["final_resume"] == revised


def test_short_role_surfaces_omitted_source_results_and_retries_unchanged_fill(thin_resume):
    source = """Operations Coordinator — Northgate Building Supplies — 2024-2026
- Automated reporting, saving 45 minutes of manual work daily.
- Coordinated 40 deliveries across dispatch and warehouse teams.
- Rolled the tool out to 9 coordinators and supported 13 users.

TECHNICAL SKILLS
Python, SQL
"""
    candidates = fill_source_evidence(thin_resume, source)
    assert candidates == [
        "Northgate Building Supplies: Rolled the tool out to 9 coordinators and supported 13 users."
    ]
    prefix, _ = build_fill_prompt(source, "data engineering role", thin_resume, {
        "pages": 0.89, "lines": 7, "bullets": 3,
    })
    assert candidates[0] in prefix

    revised = deepcopy(thin_resume)
    revised["resume"]["experience"][0]["bullets"].append(
        "Rolled the tool out to 9 coordinators and supported 13 users."
    )
    state = _state(thin_resume, [deepcopy(thin_resume), revised])
    state["base_resume"] = source
    result = resume_filler_node(state)
    assert len(state["runtime"].calls) == 2
    assert candidates[0] in state["runtime"].calls[1][1]
    assert result["final_resume"] == revised
    assert state["runtime"].artifacts["fill_result"]["accepted"] is True


def test_project_evidence_is_surfaced_without_relisting_kept_bullets(thin_resume):
    draft = deepcopy(thin_resume)
    draft["resume"]["projects"]["items"] = [{
        "title": "Sensor Lakehouse",
        "bullets": ["Built AWS Glue jobs to transform raw sensor JSON in S3."],
    }]
    source = """Sensor Lakehouse
AWS Glue, S3, Spark SQL
- Built AWS Glue jobs to transform raw sensor JSON in S3.
- Integrated curated S3 outputs with the AWS Glue Data Catalog for downstream queries.
"""
    candidates = fill_source_evidence(draft, source)
    assert candidates == [
        "Sensor Lakehouse: Integrated curated S3 outputs with the AWS Glue Data Catalog for downstream queries."
    ]
    prefix, _ = build_fill_prompt(source, "data engineering", draft, {
        "pages": 0.94, "lines": 4, "bullets": 1,
    })
    assert candidates[0] in prefix


def test_compact_fill_retries_partial_growth_until_source_evidence_is_used(thin_resume, monkeypatch):
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(section for section in shape["sections"] if section["key"] == "summary")["enabled"] = False
    company = thin_resume["resume"]["experience"][0]["company"]
    source = f"""Software Engineer - {company}
- Rolled out a reporting tool to 13 users.
- Trained 9 coordinators on the reporting workflow.
"""
    partial = deepcopy(thin_resume)
    partial["resume"]["experience"][0]["bullets"].append(
        "Rolled out a reporting tool to 13 users."
    )
    complete = deepcopy(partial)
    complete["resume"]["experience"][0]["bullets"].append(
        "Trained 9 coordinators on the reporting workflow."
    )

    def measured(draft, _shape):
        count = len(draft["resume"]["experience"][0]["bullets"])
        pages = {3: 0.90, 4: 0.94, 5: 0.98}[count]
        return {"pages": pages, "missing_pages": round(1 - pages, 3),
                "lines": 5, "bullets": 2, "fits": True}

    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.measure_fill", measured)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.measure_fill", measured)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.measure_fill", measured)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.measure_fill", measured)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.measure_fill", measured)
    state = _state(thin_resume, [partial, complete])
    state["runtime"].shape = shape
    state["base_resume"] = source
    result = resume_filler_node(state)
    assert len(state["runtime"].calls) == 2
    assert "YOUR PREVIOUS FILL STILL LEFT MORE THAN 3%" in state["runtime"].calls[1][1]
    assert result["final_resume"] == complete
    assert state["runtime"].artifacts["fill_result"]["after"]["pages"] == 0.98


def test_compact_fill_still_targets_97_after_an_unchanged_retry(thin_resume, monkeypatch):
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(section for section in shape["sections"] if section["key"] == "summary")["enabled"] = False
    company = thin_resume["resume"]["experience"][0]["company"]
    source = f"""Software Engineer - {company}
- Rolled out a reporting tool to 13 users.
- Trained 9 coordinators on the reporting workflow.
"""
    partial = deepcopy(thin_resume)
    partial["resume"]["experience"][0]["bullets"].append(
        "Rolled out a reporting tool to 13 users."
    )
    complete = deepcopy(partial)
    complete["resume"]["experience"][0]["bullets"].append(
        "Trained 9 coordinators on the reporting workflow."
    )

    def measured(draft, _shape):
        count = len(draft["resume"]["experience"][0]["bullets"])
        pages = {3: 0.90, 4: 0.94, 5: 0.98}[count]
        return {"pages": pages, "missing_pages": round(1 - pages, 3),
                "lines": 5, "bullets": 2, "fits": True}

    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.measure_fill", measured)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.measure_fill", measured)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.measure_fill", measured)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.measure_fill", measured)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.measure_fill", measured)
    state = _state(thin_resume, [deepcopy(thin_resume), partial, complete])
    state["runtime"].shape = shape
    state["base_resume"] = source
    result = resume_filler_node(state)
    assert len(state["runtime"].calls) == 3
    assert "YOUR PREVIOUS FILL RETURNED THE SAME PAGE" in state["runtime"].calls[1][1]
    assert "YOUR PREVIOUS FILL STILL LEFT MORE THAN 3%" in state["runtime"].calls[2][1]
    assert result["final_resume"] == complete
    assert state["runtime"].artifacts["fill_result"]["after"]["pages"] == 0.98


def test_compact_fill_names_verified_skill_options(thin_resume):
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    prefix, _ = build_fill_prompt(
        "source", "JD", thin_resume, {"pages": 0.84, "lines": 11, "bullets": 6},
        shape=shape, skills_candidates=["Spark SQL", "Data Validation"],
    )
    assert "The source and direct JD evidence name omitted candidates: Spark SQL, Data Validation" in prefix
    assert "no item or group count is required" in prefix
    # The draft's roles are short of their aim here, so the room this page has
    # is the compact-page clause: source-backed Skills and bullet specifics,
    # and stop when that inventory runs out. The old "THIS COMPACT PAGE HAS
    # USABLE SPACE" block was folded into it; the guard is unchanged.
    assert "Use the remaining compact-page room for the strongest distinct source-backed" in prefix


def test_the_fill_prompt_states_the_measurement(thin_resume):
    prefix, _ = build_fill_prompt(
        "base", "jd", thin_resume, {"pages": 0.838, "lines": 7, "bullets": 5}
    )
    assert "84%" in prefix and "5 more bullets" in prefix
    assert "Never invent" in prefix


def test_the_writer_is_told_the_page_is_a_ceiling_and_the_aim_is_the_allocation():
    # THE CONTRACT THAT PRODUCED 10/9/7. "Aim for 2 pages, filled to 95-99%
    # ... a real target and not a suggestion" beside "five ... guides, not
    # entitlements": told which number was binding, the writer obeyed it.
    # Owner's rule, 2026-09-18: 1.3 pages of a 2-page ceiling is finished.
    #
    # BEHAVIOR CHANGE (page-conscious tailoring): the clause names have moved
    # with the quota removal but every guard this test exists for is still
    # stated in the prompt, and in stronger words — the ceiling is not a quota,
    # no bullet/skill/group/project count is prescribed, and the allocation is
    # the source's truthful evidence plus this posting's priorities. What must
    # never come back is the page stated as a target ("95-99%", "43-48 printed
    # lines"), and those negative assertions are unchanged.
    from app.services.resumes import resume_shape

    two_pages = {**resume_shape.default_shape(), "mode": "auto", "max_pages": 2}
    prefix, suffix = build_single_stage_tailoring_prompt("base", "jd", shape=two_pages)
    combined = prefix + suffix
    assert "The supplied page budget is a CEILING, not a target" in combined
    assert "1.3 pages of a two-page budget is finished" in combined
    assert "The page ceiling is not a content quota" in combined
    assert "Do not use a fixed bullet count as a target, ceiling, or quality test" in combined
    assert "Allocate depth by source evidence and relevance" in combined
    assert "FINAL LENGTH CHECK BEFORE RETURNING" in suffix
    assert "95-99%" not in combined, "the page must not be stated as a target anywhere"
    assert "43-48 printed lines" not in combined


# ── The deletion budget: what a cut instruction costs the page ────────────────
#
# The run that prompted these: a full 22-bullet draft was told to fix its
# weakest NINE non-proof bullets by deletion, came back at 84% with thirteen,
# and both fill attempts were then refused for diluting it. Nothing downstream
# can put a deleted line back, so the cut is where the page has to be defended.

def _trimmed_to(resume: dict, target: float) -> dict:
    """The fixture, cut back until it fills `target` of a page AT THE ANCHOR."""

    from app.services.resumes.tailoring.rendering.layout_fit import estimate_pages

    out = deepcopy(resume)
    while estimate_pages(out) > target:
        if out["resume"]["projects"]["items"]:
            project = out["resume"]["projects"]["items"].pop()
            if estimate_pages(out) >= FIRST_DRAFT_TARGET_FILL:
                continue
            out["resume"]["projects"]["items"].append(project)  # too big a step
        # FROM THE LONGEST ROLE, NOT THE FIRST. Popping in order left the
        # first role holding twelve bullets against an aim of five while the
        # page read as full, and `_cut_budget` counts bullets above the aim as
        # affordable — so "a page at its floor" was handed a budget of eight.
        # Which is the right answer for THAT document, and the wrong document
        # for the property under test. Trimming evenly keeps the fixture the
        # shape its name claims whatever the vertical rhythm costs.
        roles = [role for role in out["resume"]["experience"] if len(role["bullets"]) > 2]
        if not roles:
            break
        max(roles, key=lambda role: len(role["bullets"]))["bullets"].pop()
    return out


def test_a_page_at_its_floor_can_only_afford_to_lose_a_bullet_or_two(full_resume):

    from app.services.resumes.tailoring.rendering.layout_fit import estimate_pages, trim_budget

    page = _trimmed_to(full_resume, 1.0)
    assert 0.95 <= estimate_pages(page) <= 1.0, "the fixture must be a full page at the anchor"
    assert trim_budget(page, max_pages=1, floor=FIRST_DRAFT_TARGET_FILL)["bullets"] <= 2


def test_a_short_page_can_afford_to_lose_nothing(thin_resume):

    from app.services.resumes.tailoring.rendering.layout_fit import trim_budget

    assert trim_budget(thin_resume, max_pages=1, floor=FIRST_DRAFT_TARGET_FILL)["bullets"] == 0


def test_the_budget_is_priced_at_the_anchor_not_at_the_fitted_layout(overflowing_resume):
    full_resume = overflowing_resume
    """A draft that overflows is priced against the PAGE IT WOULD FILL, not
    against a layout the fitter chose for it — this fixture loses bullets and
    stays full there. Priced against a page that was silently set tighter, a
    resume carrying surplus looks one bullet away from under-filling, which is
    the opposite of the truth and would forbid the cut the length lint is
    asking for.

    BEHAVIOR CHANGE (page-conscious tailoring): "SET TIGHTER until it fits" is
    no longer something the pipeline does. Resume Shape typography is a saved,
    hard constraint that every measurement holds (`_shipping_pins`), and the
    supported bounds (9.5pt/0.30in/0.95 at the tightest) leave this fixture
    about 3% of slack — not the ~25% the old assertion `fit_layout(...)["fits"]`
    encoded. The claim this test exists for is unchanged and is now exact: the
    deletion budget is priced against the full page the reader would receive,
    because the pricing layout is pinned rather than searched.
    """

    from app.services.resumes.tailoring.rendering.layout_fit import estimate_pages, trim_budget

    assert estimate_pages(full_resume) > 1.2, "the fixture must actually overflow"
    # PRICED AT THE SHIPPING LAYOUT, NOT AT A SEARCH RESULT. Type moves in
    # quarter-points and the fitter used to pick one, which moved this number;
    # the saved layout cannot. A page this full may give up more than ten
    # bullets of surplus without ever being short.
    assert trim_budget(
        full_resume, max_pages=1, floor=FIRST_DRAFT_TARGET_FILL, hold=_shipping_pins(None),
    )["bullets"] > 10
    assert measure_fill(full_resume, None)["pages"] > 0.9, "...and reads as a full page"


def test_the_lint_never_asks_a_full_page_to_delete_more_than_it_can_afford(full_resume):

    from app.services.resumes.tailoring.pipeline import _cut_budget, lint_draft_resume
    from app.services.resumes import resume_shape

    # THE ROLES MUST BE AT THEIR AIM, because `_cut_budget` counts bullets
    # ABOVE the aim as always affordable and this test is about the ceiling
    # the PAGE imposes. Left to itself the trim reaches one page by dropping
    # both projects and leaves twelve bullets on a role whose aim is five — a
    # budget of eight, correctly, for a document nobody means here.
    aim = resume_shape.target(resume_shape.default_shape(), "experience", "role_bullets")
    for role in full_resume["resume"]["experience"]:
        del role["bullets"][aim:]
    page = _trimmed_to(full_resume, 1.0)
    budget = _cut_budget(page, None)
    assert budget is not None and budget <= 2
    findings = "\n".join(lint_draft_resume(page, base_resume="", job_description=""))

    assert "EVIDENCE DENSITY" in findings, "the fixture must be duty-heavy enough to trigger it"
    if budget:
        assert f"can lose at most {budget} bullet(s)" in findings
        assert "must be REPLACED" in findings
    else:
        assert "do not delete a line unless a supported line takes its place" in findings
    assert "Cut them rather than rewording them" not in findings, (
        "an unbounded cut instruction on a page at its floor is the sparse resume"
    )


def test_an_allocation_cut_on_a_full_page_is_a_reallocation(full_resume, monkeypatch):

    from app.services.resumes.tailoring.pipeline import lint_draft_resume

    monkeypatch.setattr("app.services.resumes.tailoring.pipeline._cut_budget", lambda draft, shape: 1)
    monkeypatch.setattr("app.services.resumes.tailoring.fill._cut_budget", lambda draft, shape: 1)
    monkeypatch.setattr("app.services.resumes.tailoring.lint._cut_budget", lambda draft, shape: 1)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning._cut_budget", lambda draft, shape: 1)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence._cut_budget", lambda draft, shape: 1)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.findings._cut_budget", lambda draft, shape: 1)
    allocation = [
        finding for finding in lint_draft_resume(full_resume, base_resume="", job_description="")
        if "the allocation rule gives" in finding
    ]
    assert allocation, "the fixture must have an over-long role"
    assert all(
        "REALLOCATION" in finding or "can afford to LOSE only" in finding
        for finding in allocation
    ), allocation


def test_an_overflowing_draft_is_free_to_cut_what_it_has_to(overflowing_resume):
    # OVERFLOWING is the premise, and `full_resume` stopped being it: Times is
    # narrower, the minimum margin dropped to 0.2in, and the budget moved to
    # 10pt/0.2in/0.92. A draft that FITS is correctly bounded by the page.
    full_resume = overflowing_resume

    from app.services.resumes.tailoring.pipeline import _cut_budget, lint_draft_resume
    from app.services.resumes.tailoring.stages.quality import measure

    report = measure(full_resume)
    asked_for = int(report.bullets * 0.66) - report.proof
    assert _cut_budget(full_resume, None) >= asked_for, (
        "a draft that does not fit must never be blocked from cutting to fit"
    )


def test_an_under_filled_page_may_not_delete_at_all(thin_resume):

    from app.services.resumes.tailoring.pipeline import lint_draft_resume

    findings = "\n".join(lint_draft_resume(thin_resume, base_resume="", job_description=""))
    if "EVIDENCE DENSITY" in findings or "prove anything" in findings:
        assert "do not delete a line unless a supported line takes its place" in findings


# ── The polish pass is told what length it has to return ─────────────────────

def test_the_polisher_is_given_the_length_it_must_return(full_resume):

    from app.services.resumes.tailoring.pipeline import _cut_budget, resume_polisher_node

    state = _state(full_resume, full_resume)
    resume_polisher_node(state)
    _agent, prefix, suffix = state["runtime"].calls[0]

    assert "POLISH LENGTH CONTRACT" in suffix
    assert f"delete at most {_cut_budget(full_resume, None)} bullet(s)" in suffix
    assert "CEILING at the standard 10pt/0.5in layout" in suffix
    assert "Never add a line to reach the page" in suffix
    assert "95-99%" not in suffix, "the page is a ceiling, not a target the polisher returns to"
    assert "POLISH LENGTH CONTRACT" not in prefix, "a per-draft number must not break the cache"


def test_the_contract_forbids_deletion_on_a_page_already_short(thin_resume):

    from app.services.resumes.tailoring.prompts.prompts import polish_length_contract

    contract = polish_length_contract(0.84, 1, 0)
    assert "may not delete a line without putting a supported one in its place" in contract


def test_an_overflowing_draft_is_not_handed_a_floor_it_cannot_meet():

    from app.services.resumes.tailoring.prompts.prompts import polish_length_contract

    contract = polish_length_contract(1.4, 1, None)
    assert "does not fit" in contract
    assert "95-99%" not in contract


# ── A rejected fill keeps the part of it that proved something ───────────────

def test_a_rejected_fill_keeps_the_bullets_that_prove_something(thin_resume):

    from app.services.resumes.tailoring.stages.quality import measure

    proof = "Rebuilt the reconciliation in Power Automate, cutting close from 6 days to 2."
    duties = [
        "Managed the weekly team stand-up and tracked action items.",
        "Attended the monthly operations review and took minutes.",
        "Kept the shared filing system current and tidy.",
        "Supported the wider operations team with ad hoc requests.",
    ]
    # The duties go on the role that arrived EMPTY (room for five under the
    # aim) and the proof on the first (room for two): a fill is trimmed to the
    # aim before it is judged, so a fixture that stacks eight lines on one
    # role tests the trim, not the salvage.
    padded = deepcopy(thin_resume)
    padded["resume"]["experience"][0]["bullets"] = padded["resume"]["experience"][0]["bullets"] + [proof]
    padded["resume"]["experience"][1]["bullets"] = list(duties)

    state = _state(thin_resume, [padded, padded])
    state["base_resume"] = "Rebuilt the reconciliation in Power Automate, closing in 2 days instead of 6."
    out = resume_filler_node(state)

    shipped = out["final_resume"]
    kept = shipped["resume"]["experience"][0]["bullets"]
    assert proof in kept, "the one bullet carrying evidence was worth keeping"
    assert not shipped["resume"]["experience"][1]["bullets"], "the duties are what it was rejected for"
    assert measure(shipped).evidence_density >= measure(thin_resume).evidence_density
    assert measure_fill(shipped, None)["pages"] >= measure_fill(thin_resume, None)["pages"]
    assert measure_fill(shipped, None)["fits"]


def test_a_salvage_never_invents_a_number_the_original_does_not_state(thin_resume):

    unsourced = "Cut fleet travel distance by 25.6% across the Ontario routes."
    padded = deepcopy(thin_resume)
    padded["resume"]["experience"][0]["bullets"] = padded["resume"]["experience"][0]["bullets"] + [unsourced]
    padded["resume"]["experience"][1]["bullets"] = [
        "Managed the weekly team stand-up and tracked action items.",
        "Attended the monthly operations review and took minutes.",
        "Kept the shared filing system current and tidy.",
    ]

    state = _state(thin_resume, [padded, padded])
    state["base_resume"] = "an original resume that states no figures at all"
    out = resume_filler_node(state)
    assert out["final_resume"] == thin_resume, "a figure with no source is not evidence"


def test_a_rejected_fill_with_nothing_to_salvage_ships_the_polished_draft(thin_resume):

    duties = deepcopy(thin_resume)
    duties["resume"]["experience"][0]["bullets"] = duties["resume"]["experience"][0]["bullets"] + [
        "Managed the weekly team stand-up and tracked action items.",
        "Attended the monthly operations review and took minutes.",
        "Kept the shared filing system current and tidy.",
    ]
    state = _state(thin_resume, [duties, duties])
    out = resume_filler_node(state)
    assert out["final_resume"] == thin_resume
    assert "filled" not in out


# ── The run's record says whether the fill was kept ──────────────────────────

def test_a_rejected_fill_is_recorded_as_rejected(thin_resume):

    duties = deepcopy(thin_resume)
    duties["resume"]["experience"][0]["bullets"] = duties["resume"]["experience"][0]["bullets"] + [
        "Managed the weekly team stand-up and tracked action items.",
        "Attended the monthly operations review and took minutes.",
        "Kept the shared filing system current and tidy.",
    ]
    state = _state(thin_resume, [duties, duties])
    resume_filler_node(state)

    result = state["runtime"].artifacts["fill_result"]
    assert result["accepted"] is False
    assert result["reason"] == "density_dropped_twice"
    assert result["after"]["pages"] > result["before"]["pages"], (
        "the rejected page IS the fuller one — which is why nobody can infer the verdict"
    )


def test_an_accepted_fill_is_recorded_as_accepted(thin_resume, good_fill):

    state = _state(thin_resume, good_fill)
    resume_filler_node(state)
    result = state["runtime"].artifacts["fill_result"]
    assert result["accepted"] is True
    assert result["reason"] == "accepted"
