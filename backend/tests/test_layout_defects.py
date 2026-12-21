

from __future__ import annotations

import json
import pathlib

import pytest

from app.services.resumes.tailoring.rendering import layout_fit
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.stages import findings

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"

#: A repository URL pasted into a bullet, with one more path segment than the
#: real one: 577.9pt at 10pt — wider than the anchor's 542.0pt column, but
#: inside the 570.8pt the tightest layout gives an 8pt line.
LONG_URL = (
    "github.com/samrivera/smart-logistics-routing-and-delivery-management-platform"
    "/blob/main/README.md/blob/main/README.md"
)


@pytest.fixture(scope="module")
def resume() -> dict:
    # GROWN TO ITS NAME — Times is narrower than the Helvetica these
    # thresholds were calibrated against, so the file measures 1.25 pages
    # where it measured 1.48. See `conftest.grown_past`.
    from conftest import grown_past

    return grown_past({"resume": json.loads(FIXTURE.read_text())["resume"]}, 1.5)["resume"]


def _short_resume(bullet: str) -> dict:

    return {
        "name": "Sam Rivera",
        "contact": "samrivera.example · Toronto, ON",
        "summary": (
            "Operations professional building data tools for logistics, across "
            "supply chain and pricing work."
        ),
        "experience": [
            {
                "title": "Operations Coordinator",
                "company": "Northgate",
                "dates": "2024 - 2026",
                "bullets": [bullet],
            }
        ],
    }


# ── Overflow ─────────────────────────────────────────────────────────────────


def test_a_clean_resume_reports_nothing(resume):
    assert layout_fit.overflowing_tokens(resume, layout_fit.layout_at(0.5)) == []
    assert layout_fit.min_tightness_without_overflow(resume) == 0.0
    assert layout_fit.layout_findings(resume, layout_fit.layout_at(0.5)) == []


def test_the_anchor_layout_is_the_one_that_overflows():

    data = _short_resume(f"Documented the rollout at {LONG_URL}")

    assert layout_fit.overflowing_tokens(data, layout_fit.layout_at(0.0)) != []
    assert layout_fit.overflowing_tokens(data, layout_fit.layout_at(1.0)) == []


def test_the_fitter_will_not_choose_a_layout_that_overflows():

    data = _short_resume(f"Documented the rollout at {LONG_URL}")

    fit = layout_fit.fit_layout(data)

    assert layout_fit.overflowing_tokens(data, fit) == []
    # It gave up margin to do it, which is the move that was available all along.
    assert fit["margin_horizontal_in"] < layout_fit.layout_at(0.0)["margin_vertical_in"]


def test_the_fitter_says_when_the_floor_moved_it():
    data = _short_resume(f"Documented the rollout at {LONG_URL}")
    assert "unbreakable word" in layout_fit.fit_layout(data)["reason"]


def test_a_clean_short_resume_opens_all_the_way_up_when_rendered():

    data = _short_resume("Automated recurring reporting, saving 45 minutes a day.")

    fit = layout_fit.fit_layout(data, relax=True)

    assert fit["margin_horizontal_in"] == layout_fit.layout_at(0.0)["margin_horizontal_in"]
    assert "unbreakable word" not in fit["reason"]


def test_a_clean_short_resume_claims_no_overflow_it_did_not_have():

    # The clause means "a long token moved the floor". A short page measured
    # at the anchor has no floor of its own, and must not borrow that excuse.
    data = _short_resume("Automated recurring reporting, saving 45 minutes a day.")

    assert "unbreakable word" not in layout_fit.fit_layout(data)["reason"]


def test_a_token_no_layout_can_hold_is_named_as_content():

    data = _short_resume("See " + "x" * 200)

    assert layout_fit.min_tightness_without_overflow(data) == 1.0
    finding = layout_fit.layout_findings(data, layout_fit.fit_layout(data))[0]
    assert finding["kind"] == "overflow"
    assert finding["fixable_by_layout"] is False
    assert "shorten" in finding["detail"]


def test_a_fixable_overflow_names_the_margin():
    data = _short_resume(f"Documented the rollout at {LONG_URL}")
    finding = layout_fit.layout_findings(data, layout_fit.layout_at(0.0))[0]
    assert finding["kind"] == "overflow"
    assert finding["fixable_by_layout"] is True
    assert "margin" in finding["detail"]


def test_a_bullet_overflows_before_a_paragraph_does():

    # A token that fits the COLUMN but not the narrower window a list item
    # gets — the gap is `\leftmargin`, 12pt at this size. Sized from the
    # layout rather than typed out: it was 140 x's against a 567.9pt column,
    # and dropping the minimum margin to 0.2in widened the column past it, so
    # the token stopped overflowing anything and the test passed vacuously in
    # the wrong direction.
    layout = layout_fit.layout_at(1.0)
    font = layout["font_size_pt"]
    column = layout_fit._column_pt(layout["margin_horizontal_in"])
    inner = column - layout_fit.LIST_LEFTMARGIN_EM * font
    width = layout_fit.text_width_pt("x", font)
    token = "x" * int((column + inner) / 2 / width)
    assert layout_fit.text_width_pt(token, font) > inner
    assert layout_fit.text_width_pt(token, font) < column
    in_bullet = _short_resume(f"See {token}")
    in_summary = {**_short_resume("A normal bullet."), "summary": f"See {token}"}

    assert layout_fit.overflowing_tokens(in_bullet, layout) != []
    assert layout_fit.overflowing_tokens(in_summary, layout) == []


def test_a_long_name_is_measured_at_its_own_fixed_size(resume):

    data = {**resume, "name": "Wolfeschlegelsteinhausenbergerdorff" * 3}
    assert layout_fit.overflowing_tokens(data, layout_fit.layout_at(1.0)) != []


# ── The summary ──────────────────────────────────────────────────────────────


def test_a_one_line_summary_is_reported(resume):
    data = {**resume, "summary": "Operations professional with eight years in supply chain."}

    assert layout_fit.summary_lines(data, layout_fit.layout_at(0.5)) == 1
    finding = layout_fit.layout_findings(data, layout_fit.layout_at(0.5))[0]
    assert finding["kind"] == "summary_too_short"
    assert finding["lines"] == 1


def test_a_one_line_summary_is_never_blamed_on_the_layout(resume):

    data = {**resume, "summary": "Operations professional with eight years in supply chain."}
    finding = layout_fit.layout_findings(data, layout_fit.layout_at(0.5))[0]

    assert finding["fixable_by_layout"] is False
    assert "Write it out" in finding["detail"]


def test_a_two_line_summary_passes(resume):
    assert layout_fit.summary_lines(resume, layout_fit.layout_at(0.5)) >= 2
    assert not [
        f for f in layout_fit.layout_findings(resume, layout_fit.layout_at(0.5))
        if f["kind"] == "summary_too_short"
    ]


def test_no_summary_at_all_is_not_a_defect(resume):

    data = {**resume, "summary": ""}

    assert layout_fit.summary_lines(data, layout_fit.layout_at(0.5)) == 0
    assert not [
        f for f in layout_fit.layout_findings(data, layout_fit.layout_at(0.5))
        if f["kind"] == "summary_too_short"
    ]


def test_a_summary_can_be_one_line_only_because_of_tightness(resume):

    # DERIVED, NOT WRITTEN OUT. A fixed sentence is two lines in one font and
    # one in the next; this test is about TIGHTNESS deciding the line count,
    # so it builds the shortest summary that takes two lines at the roomiest
    # layout and then checks the tightest one folds it to a single line.
    words = "Operations professional in supply chain and pricing building data tools".split()
    summary = ""
    for count in range(len(words), 200):
        summary = " ".join((words * 20)[:count])
        if layout_fit.summary_lines({**resume, "summary": summary}, layout_fit.layout_at(0.0)) >= 2:
            break
    data = {**resume, "summary": summary}

    assert layout_fit.summary_lines(data, layout_fit.layout_at(0.0)) >= 2
    assert layout_fit.summary_lines(data, layout_fit.layout_at(1.0)) == 1


# ── The verdict carries them ─────────────────────────────────────────────────


def test_page_verdict_carries_findings(resume):
    data = {**resume, "summary": "Operations professional with eight years in supply chain."}

    verdict = layout_fit.page_verdict(data, layout_fit.layout_at(0.5))

    assert [f["kind"] for f in verdict["findings"]] == ["summary_too_short"]


def test_page_verdict_on_a_clean_resume_has_no_findings(resume):
    verdict = layout_fit.page_verdict(resume, layout_fit.layout_at(0.5))
    assert verdict["findings"] == []


# ── The polish pass is told ──────────────────────────────────────────────────


def test_a_defect_is_reported_even_when_a_length_finding_fires(resume):

    from app.services.resumes.tailoring.pipeline import _length_findings

    # Heavy enough that a length finding genuinely fires. The plain fixture no
    # longer does: since the fitter spends margin and leading before type, it
    # now holds at a comfortable 9.0pt and the length chain says nothing.
    data = {**resume, "summary": "Operations professional with eight years in supply chain."}
    data["experience"] = [
        {**role, "bullets": list(role.get("bullets") or []) * 2}
        for role in data.get("experience") or []
    ]
    findings = _length_findings(data)

    assert any("single line" in f for f in findings)
    assert len(findings) > 1, "the length finding should still be there too"


def test_the_polish_pass_is_told_to_shorten_an_unfixable_token(resume):
    from app.services.resumes.tailoring.pipeline import _length_findings

    data = {**resume, "summary": resume["summary"] + " See " + "x" * 200}
    findings = _length_findings(data)

    assert any("unbreakable word" in f and "Shorten it" in f for f in findings)


def test_an_overflow_the_fitter_can_absorb_is_not_sent_to_the_writer(resume):

    from app.services.resumes.tailoring.pipeline import _length_findings

    data = {**resume, "summary": resume["summary"] + " See " + LONG_URL}

    assert layout_fit.min_tightness_without_overflow(data) < 1.0
    assert not any("unbreakable word" in f for f in _length_findings(data))


# ── The detector agrees with the renderer ────────────────────────────────────


def test_overflow_prediction_matches_what_is_actually_drawn():

    from app.services.resumes.tailoring.rendering import document

    for token, expect_overflow in ((LONG_URL, True), ("github.com/samrivera", False)):
        data = _short_resume(f"Documented the rollout at {token}")
        layout = layout_fit.layout_at(0.0)
        column = layout_fit._column_pt(layout["margin_horizontal_in"])
        font = layout["font_size_pt"]
        indented = column - layout_fit.LIST_LEFTMARGIN_EM * font

        plan = layout_fit._plan_for(data, None, None)
        drawn_over = False
        for section in document.visible_sections(plan):
            for group in document.printable_groups(section):
                for block in document.printable_blocks(group):
                    if block["kind"] != "bullets":
                        continue
                    for item in document.printable_items(block):
                        for line in layout_fit.wrap_runs(item["runs"], indented, font):
                            width = sum(
                                layout_fit.text_width_pt(t, font, bold=b)
                                for t, b in line
                                if t.strip()
                            )
                            drawn_over = drawn_over or width > indented + 0.01

        predicted = bool(layout_fit.overflowing_tokens(data, layout))
        assert predicted == expect_overflow, token
        assert drawn_over == expect_overflow, f"drawn disagrees with prediction for {token}"


# ── HTML emphasis never reaches a rendered page ──────────────────────────────

def test_html_bold_becomes_real_bold_rather_than_printed_tags():
    """Reported from a live run 2026-09-14.

    The rulebook asks for a bold span; `_BOLD_MARKER_RE` is the only markup the
    page understands. A model that reached for `<b>` instead put the tags on
    the resume - LaTeX escaped them to `$<$b$>$` and the PDF showed the angle
    brackets to the recruiter.
    """

    from app.services.resumes.tailoring.rendering.document import rich_runs
    from app.services.resumes.tailoring.rendering.rendering import escape_latex_rich

    text = ("Built and deployed planning and routing tools that automated manual dispatch "
            "decisions and contributed to a <b>25.6% reduction in fleet travel distance</b>.")

    assert [run for run in rich_runs(text) if run["bold"]] == [
        {"text": "25.6% reduction in fleet travel distance", "bold": True}
    ]
    latex = escape_latex_rich(text)
    assert "\\textbf{25.6\\% reduction in fleet travel distance}" in latex
    assert "<b>" not in latex and "$<$b$>$" not in latex


def test_emphasis_the_page_cannot_render_is_dropped_not_printed():
    from app.services.resumes.tailoring.rendering.rendering import escape_latex_rich

    for markup in ("<i>", "</i>", "<em>", "</em>", "<u>", "</u>", "<span>", "</span>"):
        assert markup not in escape_latex_rich(f"Owned the {markup}migration{markup} end to end")


def test_real_resume_text_that_looks_like_a_tag_survives():
    """NARROW ON PURPOSE. "<10ms" and "C++ <-> Python" are things people write."""

    from app.services.resumes.tailoring.rendering.rendering import escape_latex_rich

    latex = escape_latex_rich("Cut p99 latency to <10ms across C++ <-> Python bridges")
    assert "10ms" in latex and "C++" in latex
    assert "\\textbf" not in latex


def test_the_rulebook_names_the_marker_it_expects():
    """The fix for the CAUSE. The renderer fold is the fix for the class; a
    rulebook that says "bold" without saying how is what produced the tags."""

    from app.services.resumes.tailoring.prompts.prompts import CORE_TAILORING_RULES as rules

    assert "**double asterisks**" in rules
    assert "HTML tags such as <b> are NOT markup here" in rules
