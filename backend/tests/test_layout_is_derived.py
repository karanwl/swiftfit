

from __future__ import annotations

import ast
import copy
import json
import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

import pytest  # noqa: E402

from app.services.career_tools import hydrate_agent_result  # noqa: E402
from app.models.tables import AgentArtifact, AgentRun, Application, JobPosting, JobRecord, User, UserSettings  # noqa: E402
from app.services.resumes.tailoring.rendering import layout_policy
from app.services.resumes.tailoring.rendering.layout_fit import (  # noqa: E402
    DEAD_ZONE_TOP,
    estimate_pages,
    fit_layout,
    page_verdict,
)
from app.services.resumes.tailoring.rendering.pdf_render import rendered_page_count  # noqa: E402
from app.services.resumes.tailoring.rendering.rendering import available_sections, build_resume_latex, normalize_resume_for_latex  # noqa: E402
from app.services.resumes.tailoring.revision import relayout_resume, save_resume_content  # noqa: E402
from app.services.resumes.tailoring.stages import layout

APP = Path(__file__).resolve().parent.parent / "app"

#: The three functions that turn a document into a file a person reads.
RENDERERS = {"build_resume_latex", "render_resume_pdf", "render_resume_docx"}

#: WHO IS ALLOWED TO NAME PAGE METRICS AT A RENDERER, and why each one is here.
#:
#:   api/tools.py        the PUBLIC editor. No account, no stored run, no
#:                       document on this side to derive from — the browser
#:                       posts the layout with the resume, so there is nothing
#:                       for the policy to resolve.
#:   rendering/pdf_render.py  the renderer's own thin page-count wrapper,
#:                       forwarding the arguments it was handed.
#:
#: Everything else goes through `layout_policy.render_args`, which is the only
#: way to obtain these numbers.
ALLOWED = {"api/tools.py", "services/resumes/tailoring/rendering/pdf_render.py"}


#: A REAL TAILORED RESUME, not a toy. Page-length behaviour is the whole
#: subject here and a hand-written stub sets at 0.4 pages, where every one of
#: these questions has the same answer. This is the corpus fixture the layout
#: tests already use, resized by the length of its first role — measured, so
#: the sizes below are landmarks rather than guesses:
#:
#:     bullets   pages at the anchor (10pt / 0.50in / 1.00)
#:        0      0.991   fits, no tightening needed
#:        2      1.046   tightens to a 0.43in margin
#:        6      1.179   inside the dead zone
#:       13      1.379   past it: the second page is earned
_FIXTURE = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "tailored_resume_two_pages.json").read_text()
)


def _resume(bullets=0):

    resume = copy.deepcopy(_FIXTURE.get("resume", _FIXTURE))
    role = resume["experience"][0]
    pool = list(role["bullets"])
    role["bullets"] = [pool[index % len(pool)] for index in range(bullets)]
    resume["experience"] = resume["experience"][:1]
    return resume


def _bullets_where(predicate) -> int:
    """The smallest bullet count whose document satisfies `predicate`.

    The regimes these tests need — "sits at the anchor untouched", "has had
    its margins spent" — were reached by hardcoded counts measured in
    Helvetica. Times is narrower, so the same counts land somewhere else.
    """

    for count in range(0, 80):
        if predicate(_resume(bullets=count)):
            return count
    raise AssertionError("no bullet count in range satisfies the predicate")


#: Full enough that the relaxed fit no longer opens the leading — which is
#: what `fitted` reports, and what "the policy would have chosen" means.
def _at_the_anchor() -> int:
    return _bullets_where(lambda r: estimate_pages(r) >= 1.0)


#: Heavy enough that the free levers have already been spent on it.
def _margins_spent() -> int:
    from app.services.resumes.tailoring.rendering.layout_fit import MIN_MARGIN_IN

    return _bullets_where(
        lambda r: fit_layout(r, max_pages=1)["margin_vertical_in"] <= MIN_MARGIN_IN
    )


def _bullets_past(pages: float) -> int:
    """How many bullets this fixture needs to clear `pages` at the anchor.

    DERIVED, because the table above was measured in Helvetica and the
    document is set in Times — narrower, so the same thirteen bullets land at
    1.19 pages instead of 1.38. The REGIME is what these tests are about; the
    count that reaches it is not.
    """

    for count in range(0, 80):
        if estimate_pages(_resume(count)) > pages:
            return count
    raise AssertionError(f"the fixture cannot be grown past {pages} pages")


def _completed_run(session, user_id, *, run_id="r1", resume=None, layout=None):

    normalized = normalize_resume_for_latex(resume or _resume())
    stored = layout if layout is not None else {
        "section_order": available_sections(normalized), "hidden_sections": [], "pins": {},
    }
    session.add(JobPosting(
        id="p-j1", identity_key="url:j1", title="Data Analyst",
        company="Acme", url="https://ex.com/j1", source="manual",
    ))
    session.add(JobRecord(id="j1", user_id=user_id, posting_id="p-j1", status="tailored"))
    session.commit()
    session.add(AgentRun(
        id=run_id, user_id=user_id, kind="tailoring", status="completed",
        input={"base_resume": "x" * 100, "job_description": "y" * 100},
        result={"kind": "tailoring", "run_id": run_id, "layout": stored,
                "available_sections": stored.get("section_order") or []},
    ))
    session.commit()
    session.add(AgentArtifact(run_id=run_id, name="final_resume", kind="json", data=normalized))
    session.add(Application(
        id=f"app-{run_id}", user_id=user_id, job_id="j1", status="tailored",
        tailored_run_id=run_id, resume_latex=build_resume_latex(normalized),
    ))
    session.commit()


def _preamble_margin(latex: str) -> float:
    import re
    match = re.search(r"top=([0-9.]+)in", latex)
    assert match, latex[:200]
    return float(match.group(1))


# ── 1. Architecture: nothing renders numbers it did not derive ───────────────


def test_no_module_passes_page_metrics_to_a_renderer():

    offenders: list[str] = []
    for path in sorted(APP.rglob("*.py")):
        relative = str(path.relative_to(APP))
        if relative in ALLOWED:
            continue
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name not in RENDERERS:
                continue
            named = {kw.arg for kw in node.keywords if kw.arg in layout_policy.PINNABLE}
            if named:
                offenders.append(f"{relative}:{node.lineno} passes {sorted(named)}")
    assert not offenders, (
        "page metrics must come from layout_policy.render_args(), never from stored "
        "numbers a caller happens to hold:\n  " + "\n  ".join(offenders)
    )


def test_render_args_is_exactly_the_renderer_signature():

    resolved = layout_policy.for_document(_resume(), None, max_pages=1)
    assert set(layout_policy.render_args(resolved)) == {
        "section_order", "hidden_sections", *layout_policy.PINNABLE
    }
    build_resume_latex(normalize_resume_for_latex(_resume()), **layout_policy.render_args(resolved))


# ── 2. Behaviour: no door can freeze the layout ──────────────────────────────


def test_a_builder_edit_refits_the_page(db_sessions, register):

    _, user_id = register("derived@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id, resume=_resume(bullets=0))

    before = save_resume_content(session, user, "r1", _resume(bullets=0))["latex"]
    after = save_resume_content(session, user, "r1", _resume(bullets=6))["latex"]

    assert _preamble_margin(after) < _preamble_margin(before), (
        "a fourteen-bullet resume must not render at the two-bullet layout"
    )
    assert session.get(AgentRun, "r1").result["over_budget"] is False


def test_edit_fits_to_the_runs_frozen_budget_not_current_account_settings(db_sessions, register):
    from app.api.agent import _renderable_run
    from app.services.resumes import resume_shape

    _, user_id = register("frozen-edit@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    document = _resume(bullets=13)
    _completed_run(session, user_id, resume=document)
    run = session.get(AgentRun, "r1")
    frozen = resume_shape.default_shape()
    frozen["mode"] = "custom"
    frozen["max_pages"] = 2
    run.input = {**run.input, "resume_shape": frozen}
    # The account subsequently chooses one page, but this run was two pages.
    current = {**frozen, "max_pages": 1}
    session.add(UserSettings(user_id=user_id, llm_config={}, resume_shape=current))
    session.commit()

    saved = save_resume_content(session, user, "r1", document)
    structured, download_args, _ = _renderable_run("r1", user, session)
    assert saved["latex"] == build_resume_latex(structured, **download_args)
    assert session.get(AgentRun, "r1").result["page_budget"] == 2
    saved_layout = session.get(AgentRun, "r1").result["layout"]
    expected = layout_policy.for_document(structured, saved_layout, max_pages=2)
    wrong_budget = layout_policy.for_document(structured, saved_layout, max_pages=1)
    assert layout_policy.render_args(expected) != layout_policy.render_args(wrong_budget)
    assert download_args == layout_policy.render_args(expected)
    assert saved_layout["pins"] == {}


def test_a_section_reorder_does_not_pin_anything(db_sessions, register):

    _, user_id = register("derived@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id, resume=_resume(bullets=0))
    fitted = layout_policy.for_document(_resume(bullets=0), None, max_pages=1)

    result = relayout_resume(
        session, user, "r1",
        section_order=["experience", "summary", "skills"], hidden_sections=[],
        # A client that still sends the whole panel sends back what it was
        # shown. Echoing the resolved numbers is not a choice.
        margin_vertical_in=fitted["margin_vertical_in"],
        margin_horizontal_in=fitted["margin_horizontal_in"],
        font_size_pt=fitted["font_size_pt"],
        line_spacing=fitted["line_spacing"],
    )

    assert result["layout"]["pins"] == {}
    assert session.get(AgentRun, "r1").result["layout"]["section_order"][0] == "experience"

    grown = save_resume_content(session, user, "r1", _resume(bullets=6))["latex"]
    assert _preamble_margin(grown) < fitted["margin_vertical_in"], (
        "the reorder must not have frozen the page metrics"
    )


# ── 3. The reported bug: a fossil layout heals ───────────────────────────────


def test_a_layout_from_the_retired_fitter_is_rederived(db_sessions, register):

    _, user_id = register("derived@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    fossil = {
        "section_order": available_sections(normalize_resume_for_latex(_resume(bullets=2))),
        "hidden_sections": [],
        "margin_vertical_in": 1.0, "margin_horizontal_in": 1.0,
        "font_size_pt": 12.5, "line_spacing": 1.25,
        "source": "fitted",
    }
    _completed_run(session, user_id, resume=_resume(bullets=2), layout=fossil)

    assert estimate_pages(
        _resume(bullets=2), font_size_pt=12.5, margin_vertical_in=1.0,
        margin_horizontal_in=1.0, line_spacing=1.25,
    ) > 1.0, "the fixture has to reproduce the straddle, or it proves nothing"

    latex = save_resume_content(session, user, "r1", _resume(bullets=2))["latex"]

    assert _preamble_margin(latex) <= 0.5
    assert "12.50pt" not in latex
    run = session.get(AgentRun, "r1")
    assert run.result["estimated_page_count"] == 1
    assert run.result["over_budget"] is False
    assert "source" not in run.result["layout"], "the latch is gone, not merely unused"


def test_preferences_keeps_a_legacy_manual_choice():

    prefs = layout_policy.preferences({
        "section_order": ["summary"], "hidden_sections": [],
        "margin_vertical_in": 0.4, "font_size_pt": 11.0, "source": "manual",
    })
    assert prefs["pins"] == {"margin_vertical_in": 0.4, "font_size_pt": 11.0}

    assert layout_policy.preferences({"margin_vertical_in": 0.4, "source": "fitted"})["pins"] == {}
    assert layout_policy.preferences({"margin_vertical_in": 0.4})["pins"] == {}
    assert layout_policy.preferences(None)["pins"] == {}


def test_stored_layout_never_carries_a_derived_number():
    stored = layout_policy.stored_layout({
        "section_order": ["summary"], "hidden_sections": ["certifications"],
        "pins": {"font_size_pt": 11.0},
    })
    assert stored == {
        "section_order": ["summary"], "hidden_sections": ["certifications"],
        "pins": {"font_size_pt": 11.0},
    }


# ── 4. Pins: per-field, and they win ─────────────────────────────────────────


def test_a_pin_holds_while_everything_else_adapts():
    # LEADING, not type size: a pin the fitter can still work around at both
    # lengths. A pin it cannot (11pt on the six-bullet draft) takes the
    # "cannot be squeezed" branch, which opens back to the anchor by design —
    # a different contract, and the one below it.
    #
    # 1.15 -> 1.10, and _bullets_past(1.2) -> _bullets_past(1.05) (owner's
    # rule, 2026-09-21, MIN_FONT_SIZE_PT 8.0 -> 9.5): the font stage now only
    # gives up half a point, so a 1.15 pin alone was already enough to drive
    # `small` to the fully-escalated floor — leaving no room for `large` to
    # show MORE escalation than `small`, which is the property this test is
    # named for. 1.10 leaves `small` partially escalated (font 9.75, not the
    # 9.5 floor) so a heavier `large` still has somewhere further to go.
    prefs = {"section_order": [], "hidden_sections": [], "pins": {"line_spacing": 1.10}}
    small = layout_policy.resolve(_resume(bullets=_at_the_anchor()), prefs, max_pages=1)
    large = layout_policy.resolve(_resume(bullets=_bullets_past(1.05)), prefs, max_pages=1)

    assert small["line_spacing"] == large["line_spacing"] == 1.10, "a pin is not a suggestion"
    # MARGIN *AND* TYPE, because which of the free numbers moves depends on
    # where the pinned document lands. The pin alone is enough to drive the
    # margins of both documents to the floor in Times, so margin alone could
    # not show that the unpinned numbers are still being fitted.
    assert (large["margin_vertical_in"], large["font_size_pt"]) < (
        small["margin_vertical_in"], small["font_size_pt"]
    ), "the numbers the reader did NOT pin still have to move"
    assert small["fitted"]["line_spacing"] == 1.0, "`fitted` reports what the policy would have chosen"
    assert "line_spacing" in small["pins"]


def test_a_pin_does_not_take_the_other_three_out_of_the_fitters_hands():
    """One slider must not cost the page.

    The pinned number was honoured and the other three were then read off a
    fit of the document at the UNPINNED numbers — a layout for a document
    nobody was getting. On the fixture below that shipped 10.0pt/0.98 leading,
    both chosen at a 0.30in margin, beside a pinned 0.5in one: 1.083 pages,
    "2 pages", and the only way back was the button that drops the pin.
    """

    resume = _resume(bullets=_margins_spent())
    prefs = {"section_order": [], "hidden_sections": [], "pins": {"margin_vertical_in": 0.5}}
    resolved = layout_policy.resolve(resume, prefs, max_pages=1)

    assert resolved["margin_vertical_in"] == 0.5, "the pin is still the reader's"
    assert page_verdict(resume, resolved, max_pages=1)["over_budget"] is False, (
        "a layout holding this content at the pinned margin exists, so the fitter has to find it"
    )
    unpinned = layout_policy.resolve(resume, {**prefs, "pins": {}}, max_pages=1)
    # With margins capped at their default the cheapest free number is
    # leading, and that is what pays; type size is spent only after it.
    assert (resolved["line_spacing"], resolved["font_size_pt"]) < (unpinned["line_spacing"], unpinned["font_size_pt"]), (
        "the free numbers pay for the pin — they are fitted AROUND it, not beside it"
    )
    assert resolved["fitted"]["margin_vertical_in"] == unpinned["margin_vertical_in"], (
        "`fitted` is still the unpinned answer, which is what the panel's reset gives back"
    )


def test_an_edit_under_a_pin_still_refits(db_sessions, register):
    """The shape of the report: a resume that fits, edited, and still fitting.

    The content door resolves like every other one, so the pin survives the
    edit and the three numbers around it move to absorb it.
    """

    _, user_id = register("pinned-edit@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id, resume=_resume(bullets=0), layout={
        "section_order": [], "hidden_sections": [], "pins": {"margin_vertical_in": 0.5},
    })

    save_resume_content(session, user, "r1", _resume(bullets=6))
    run = session.get(AgentRun, "r1")

    assert run.result["over_budget"] is False, "an edit the fitter can absorb must not cost a page"
    assert run.result["layout"]["pins"] == {"margin_vertical_in": 0.5}, "the edit kept the pin"


def test_a_pin_that_breaks_the_budget_is_honoured_and_reported():
    # Margins are capped at their default now, so the pin that can break a
    # page is type size: 14pt is the ceiling and a six-bullet resume at 14pt
    # does not fit one page whatever the other three numbers do.
    resume = _resume(bullets=6)
    prefs = {"section_order": [], "hidden_sections": [], "pins": {"font_size_pt": 14.0}}
    resolved = layout_policy.resolve(resume, prefs, max_pages=1)

    assert resolved["font_size_pt"] == 14.0
    verdict = page_verdict(resume, resolved, max_pages=1)
    assert verdict["over_budget"] is True
    assert layout_policy.resolve(resume, {**prefs, "pins": {}}, max_pages=1)["font_size_pt"] < 14.0


def test_echoing_a_pin_keeps_it_and_dragging_back_gives_it_up():

    resume = _resume(bullets=2)
    pinned = layout_policy.resolve(
        resume, {"section_order": [], "hidden_sections": [], "pins": {"font_size_pt": 11.0}}, max_pages=1
    )

    echoed = layout_policy.pins_from_request(pinned, {"font_size_pt": 11.0})
    assert echoed == {"font_size_pt": 11.0}

    dropped = layout_policy.pins_from_request(pinned, {})
    assert dropped == {}

    # DRAGGING TO A VALUE THAT HAPPENS TO EQUAL THE FITTED ONE IS STILL A PIN.
    # The comparison is against what the panel was SHOWING (11.0), not against
    # what the fitter would have chosen — the reader moved the slider, and the
    # coincidence that they landed on 10.0 is not consent to have it moved
    # again later. Giving a pin up is explicit: omit the field, or press fit.
    moved_to_fitted = layout_policy.pins_from_request(
        pinned, {"font_size_pt": pinned["fitted"]["font_size_pt"]}
    )
    assert moved_to_fitted == {"font_size_pt": pinned["fitted"]["font_size_pt"]}


# ── 5. The dead zone, which was defined and never wired ──────────────────────


def test_the_dead_zone_is_reachable_from_fit_layout():

    straddle = _resume(bullets=6)
    anchor = estimate_pages(straddle)
    assert 1.0 < anchor <= DEAD_ZONE_TOP, f"fixture must straddle; it measures {anchor}"

    fitted = fit_layout(straddle, max_pages=2)
    assert fitted["estimated_pages"] <= 1.0, "a straddle must be pulled back onto one page"
    assert fitted["fits"] is True


def test_past_the_dead_zone_the_second_page_is_earned():
    long = _resume(bullets=_bullets_past(DEAD_ZONE_TOP))
    anchor = estimate_pages(long)
    assert anchor > DEAD_ZONE_TOP, f"fixture must clear the zone; it measures {anchor}"

    fitted = fit_layout(long, max_pages=2)
    assert fitted["estimated_pages"] > 1.0
    assert fitted["font_size_pt"] == 10.0, "nothing should have been spent to reach two pages"


def test_a_one_page_budget_is_untouched_by_the_dead_zone():
    for bullets in (0, 2, 6, 13):
        fitted = fit_layout(_resume(bullets=bullets), max_pages=1)
        assert fitted["estimated_pages"] <= 1.0


# ── The proof, in the only unit that ships: pages of an actual PDF ───────────


def test_the_fossil_layout_really_did_draw_two_pages_and_the_resolved_one_does_not():

    resume = normalize_resume_for_latex(_resume(bullets=2))
    fossil = {
        "section_order": [], "hidden_sections": [],
        "margin_vertical_in": 1.0, "margin_horizontal_in": 1.0,
        "font_size_pt": 12.5, "line_spacing": 1.25,
        "source": "fitted",
    }

    assert rendered_page_count(
        resume,
        margin_vertical_in=1.0, margin_horizontal_in=1.0,
        font_size_pt=12.5, line_spacing=1.25,
    ) > 1, "the reported layout has to actually spill, or this proves nothing"

    resolved = layout_policy.for_document(resume, fossil, max_pages=1)
    assert rendered_page_count(resume, **layout_policy.render_args(resolved)) == 1


# ── The read path: what the tailor page is actually handed ───────────────────


def test_the_api_boundary_serves_a_resolved_layout_and_a_fresh_verdict(db_sessions, register):

    _, user_id = register("derived@example.com")
    session = db_sessions()
    fossil = {
        "section_order": [], "hidden_sections": [],
        "margin_vertical_in": 1.0, "margin_horizontal_in": 1.0,
        "font_size_pt": 12.5, "line_spacing": 1.25,
        "source": "fitted",
    }
    _completed_run(session, user_id, resume=_resume(bullets=2), layout=fossil)

    served = hydrate_agent_result(session, user_id, dict(session.get(AgentRun, "r1").result))

    assert served["layout"]["margin_vertical_in"] <= 0.5
    assert served["layout"]["font_size_pt"] == 10.0
    assert served["layout"]["pins"] == {}
    assert served["estimated_page_count"] == 1
    assert served["over_budget"] is False
    # `fitted` travels with it so the panel can explain a pin instead of just
    # showing a number.
    assert served["layout"]["fitted"]["margin_vertical_in"] == served["layout"]["margin_vertical_in"]


def test_the_read_path_honours_a_pin(db_sessions, register):
    _, user_id = register("derived@example.com")
    session = db_sessions()
    _completed_run(
        session, user_id, resume=_resume(bullets=2),
        layout={"section_order": [], "hidden_sections": [], "pins": {"font_size_pt": 11.0}},
    )

    served = hydrate_agent_result(session, user_id, dict(session.get(AgentRun, "r1").result))

    assert served["layout"]["font_size_pt"] == 11.0
    assert served["layout"]["fitted"]["font_size_pt"] == 10.0, (
        "the alternative has to survive the trip, or the panel cannot offer it back"
    )
