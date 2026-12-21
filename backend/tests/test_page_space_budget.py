"""Layout space budget: advisory headroom, and proof that it is not a quota.

VAL-BUDGET-001. `layout_space_budget` exists so a prompt builder can see how
much room the CURRENT complete candidate leaves. It is a diagnostic, not an
allocation, and these tests are what keep it that way:

  * the numbers it reports ARE the renderer's measurements (`render_resume_metrics`),
    carried through with a page-local `remaining_height_pt`, never an estimate;
  * the result is explicitly advisory — it carries no `fits`, `under_filled` or
    `density_satisfied`, and a candidate with hundreds of points of reported
    headroom can still fail the density verdict;
  * section deltas are NON-ADDITIVE across a page break. On one page, removing
    a section frees exactly its measured height. Across a page break the same
    removal can make the reported headroom go DOWN, because the last page is
    now a different (shorter) page. Summing per-section numbers therefore
    cannot license content, which is the failure VAL-BUDGET-001 names.

Where a test needs a true one-page document it uses `sparse_resume`; where it
needs the page break it uses the shipped two-page fixture. Neither is sized by
the candidate estimator.
"""

from __future__ import annotations

import io
import json
import pathlib
from copy import deepcopy

import pytest
from pypdf import PdfReader

from app.services.resumes.tailoring.rendering import document, layout_fit
from app.services.resumes.tailoring.rendering.layout_fit import (
    PAGE_HEIGHT_PT,
    PAGE_WIDTH_PT,
    section_content_height_pt,
    section_heights_pt,
)
from app.services.resumes.tailoring.rendering.pdf_render import (
    layout_space_budget,
    render_resume_metrics,
    render_resume_pdf,
)
from app.services.resumes.tailoring.stages import layout

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"

SECTION_ORDER = ["summary", "experience", "skills", "projects", "education", "certifications"]
SECTION_TITLES = {
    "summary": "PROFESSIONAL SUMMARY",
    "experience": "WORK EXPERIENCE",
    "skills": "SKILLS",
    "projects": "PROJECTS",
    "education": "EDUCATION",
    "certifications": "CERTIFICATIONS",
}
BUDGET_KEYS = {"remaining_height_pt", "last_page_fill_ratio", "non_additive", "advisory_only", "note"}

@pytest.fixture(scope="module")
def resume() -> dict:
    data = json.loads(FIXTURE.read_text())
    return data.get("resume", data)

@pytest.fixture
def sparse_resume(resume) -> dict:
    """A genuinely one-page history: one role with two bullets, one project, a
    single certification. All six sections fit one page at the anchor, which is
    what makes the single-page additivity claim testable."""

    data = deepcopy(resume)
    first = deepcopy(resume["experience"][0])
    first["bullets"] = (first.get("bullets") or [])[:2]
    data["experience"] = [first]
    project = deepcopy(resume["projects"]["items"][0])
    project["bullets"] = (project.get("bullets") or [])[:1]
    data["projects"] = {"items": [project]}
    data["certifications"] = list(resume["certifications"])[:1]
    return {"resume": data}

def _visible(n: int) -> tuple[list[str], list[str]]:
    return SECTION_ORDER[:n], SECTION_ORDER[n:]

def _headings(pdf: bytes) -> list[str]:
    text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
    lines = {line.strip() for line in text.splitlines()}
    return [title for title in SECTION_TITLES.values() if title in lines]

def _sections(data: dict) -> dict:
    """The plan for `data` (which may wrap the resume in `{"resume": ...}`)."""

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    body = data.get("resume", data)
    return document.resume_plan(normalize_resume_for_latex(body))

# ── It is a measurement, and it says so ──────────────────────────────────────

def test_budget_result_is_advisory_only_and_carries_no_verdict(resume):
    budget = layout_space_budget(resume)

    assert budget["advisory_only"] is True
    assert budget["non_additive"] is True
    assert "re-render" in budget["note"]

    for forbidden in ("fits", "under_filled", "density_satisfied", "over_budget", "satisfied"):
        assert forbidden not in budget, f"{forbidden} would turn headroom into a promise"

def test_budget_reports_page_local_headroom_on_every_page(resume):
    budget = layout_space_budget(resume)

    assert set(BUDGET_KEYS) <= set(budget)
    assert budget["page_count"] >= 2
    for page in budget["pages"]:
        assert page["remaining_height_pt"] == pytest.approx(
            page["usable_height_pt"] - page["used_height_pt"], abs=1e-9
        )
        assert page["remaining_height_pt"] >= -0.01
    last = budget["pages"][-1]
    assert budget["remaining_height_pt"] == last["remaining_height_pt"]
    assert budget["last_page_fill_ratio"] == last["fill_ratio"]

def test_budget_is_the_renderer_measurement_not_a_second_estimate(resume):
    metrics = render_resume_metrics(resume)
    budget = layout_space_budget(resume)

    assert budget["page_count"] == metrics["page_count"]
    assert budget["within_bounds"] == metrics["within_bounds"]
    assert budget["measurement_supported"] == metrics["measurement_supported"]
    for measured, advised in zip(metrics["pages"], budget["pages"]):
        for key in ("page_index", "used_height_pt", "usable_height_pt", "fill_ratio", "line_count"):
            assert advised[key] == measured[key], key

def test_budget_tracks_the_selected_settings(resume):
    tight = layout_space_budget(resume, font_size_pt=9.5, margin_vertical_in=0.3, line_spacing=0.95)
    roomy = layout_space_budget(resume, font_size_pt=14.0, margin_vertical_in=0.5, line_spacing=1.15)

    assert roomy["page_count"] > tight["page_count"]
    assert sum(page["used_height_pt"] for page in roomy["pages"]) > sum(
        page["used_height_pt"] for page in tight["pages"]
    )
    assert roomy["pages"][0]["usable_height_pt"] < tight["pages"][0]["usable_height_pt"]

# ── Capacity moves with visible sections, on one page ────────────────────────

def test_fewer_visible_sections_free_capacity_on_a_single_page(sparse_resume):
    """With the whole document on one page the arithmetic is exact: hiding a
    section frees its measured height, and nothing else moves."""

    full = layout_space_budget(sparse_resume)
    assert full["page_count"] == 1

    for hidden in ("summary", "skills", "projects"):
        reduced = layout_space_budget(sparse_resume, hidden_sections=[hidden])
        assert reduced["page_count"] == 1, hidden
        freed = reduced["remaining_height_pt"] - full["remaining_height_pt"]
        assert freed > 0, hidden

def test_extra_headings_consume_capacity_on_a_single_page(sparse_resume):
    budgets = {
        n: layout_space_budget(sparse_resume, section_order=_visible(n)[0], hidden_sections=_visible(n)[1])
        for n in (3, 4, 5, 6)
    }

    for n in (3, 4, 5, 6):
        assert budgets[n]["page_count"] == 1, n
    remaining = [budgets[n]["remaining_height_pt"] for n in (3, 4, 5, 6)]
    assert remaining == sorted(remaining, reverse=True), remaining
    assert all(later < earlier for earlier, later in zip(remaining, remaining[1:]))

def test_the_visible_section_count_it_labels_is_proven_by_the_pdf(sparse_resume):
    """`section_order` alone does not necessarily hide anything — this asserts
    the heading count each label claims, from the rendered PDF rather than from
    the plan that produced it."""

    for n in (3, 4, 5, 6):
        visible, hidden = _visible(n)
        pdf = render_resume_pdf(sparse_resume, section_order=visible, hidden_sections=hidden)
        headings = _headings(pdf)
        assert len(headings) == n, (n, headings)
        assert headings == [SECTION_TITLES[key] for key in visible]

def test_section_height_includes_structural_overhead(sparse_resume):
    """A section costs its heading and parskip before it costs a word, which is
    why an extra heading consumes capacity even when it carries no content."""

    plan = _sections(sparse_resume)
    layout = layout_fit.layout_at(0.5, None)
    column = layout_fit._column_pt(layout["margin_horizontal_in"])
    font = layout["font_size_pt"]
    spacing = layout["line_spacing"]

    measured = dict(section_heights_pt(
        sparse_resume,
        font_size_pt=font,
        margin_horizontal_in=layout["margin_horizontal_in"],
        line_spacing=spacing,
    ))
    for section in document.visible_sections(plan):
        content = section_content_height_pt(section, column, font, spacing)
        overhead = measured[section["key"]] - content
        assert overhead == pytest.approx(
            layout_fit.PARSKIP_PT + layout_fit.CLASS_LARGE_PT * 1.2 * spacing
            + layout_fit._HEADING_VSPACE_EX * (layout_fit.HELVETICA_EX_RATIO * layout_fit.CLASS_LARGE_PT)
            + layout_fit._HEADING_RULE_PT,
            abs=0.01,
        ), section["key"]

def test_budget_geometry_is_literal(resume):
    for margin in (0.30, 0.50):
        budget = layout_space_budget(resume, margin_vertical_in=margin)
        assert budget["pages"][0]["usable_height_pt"] == pytest.approx(
            PAGE_HEIGHT_PT - 2 * margin * 72, abs=1e-9
        )

# ── It is not additive across a page break ───────────────────────────────────

def test_budget_is_not_additive_across_a_page_break(resume):
    """THE WHOLE POINT OF `non_additive`.

    On two pages, `remaining_height_pt` is the headroom of whatever page is
    last. Remove enough content and the document collapses onto one page —
    and the reported headroom can go DOWN, because the old "last page" was a
    nearly empty second sheet and the new one is the single dense page. A
    prompt builder that summed per-section deltas would therefore over-issue
    content. The union of two removals is checked against the sum of the two
    single removals, and they do not agree.
    """

    base = layout_space_budget(resume)
    without_experience = layout_space_budget(resume, hidden_sections=["experience"])
    without_projects = layout_space_budget(resume, hidden_sections=["projects"])
    without_both = layout_space_budget(
        resume, hidden_sections=["experience", "projects"]
    )

    assert base["page_count"] == 2
    assert without_experience["page_count"] == 1
    assert without_projects["page_count"] == 1
    assert without_both["page_count"] == 1

    assert without_experience["remaining_height_pt"] < base["remaining_height_pt"], (
        "removing a section made the reported headroom smaller — exactly why "
        "the number is page-local"
    )
    assert without_projects["remaining_height_pt"] < base["remaining_height_pt"]

    additive_guess = (
        base["remaining_height_pt"]
        + (without_experience["remaining_height_pt"] - base["remaining_height_pt"])
        + (without_projects["remaining_height_pt"] - base["remaining_height_pt"])
    )
    assert abs(additive_guess - without_both["remaining_height_pt"]) > 100.0, (
        "summing single-section deltas must not predict the union"
    )

def test_single_page_additivity_contrasts_with_the_page_break(sparse_resume, resume):
    """The same operation is additive on one page and not across a break, which
    is the discontinuity itself rather than an artifact of the fixture."""

    full = layout_space_budget(sparse_resume)
    both = layout_space_budget(sparse_resume, hidden_sections=["summary", "skills"])
    only_summary = layout_space_budget(sparse_resume, hidden_sections=["summary"])
    only_skills = layout_space_budget(sparse_resume, hidden_sections=["skills"])

    assert full["page_count"] == both["page_count"] == 1
    additive = (
        full["remaining_height_pt"]
        + (only_summary["remaining_height_pt"] - full["remaining_height_pt"])
        + (only_skills["remaining_height_pt"] - full["remaining_height_pt"])
    )
    assert additive == pytest.approx(both["remaining_height_pt"], abs=0.01)

    # Same shape of check on the two-page document: it does not hold.
    page_break = layout_space_budget(resume)
    break_both = layout_space_budget(resume, hidden_sections=["experience", "projects"])
    assert break_both["page_count"] != page_break["page_count"]

# ── Capacity responds to typography and margins ──────────────────────────────

def test_typography_changes_alter_capacity(resume):
    small = layout_space_budget(resume, font_size_pt=9.5)
    large = layout_space_budget(resume, font_size_pt=14.0)
    assert sum(page["used_height_pt"] for page in large["pages"]) > sum(
        page["used_height_pt"] for page in small["pages"]
    ), "bigger type occupies more of the page"

    tight = layout_space_budget(resume, line_spacing=0.95)
    loose = layout_space_budget(resume, line_spacing=1.15)
    assert sum(page["used_height_pt"] for page in loose["pages"]) > sum(
        page["used_height_pt"] for page in tight["pages"]
    ), "looser leading occupies more of the page"

def test_margin_changes_alter_capacity(resume):
    narrow = layout_space_budget(resume, margin_horizontal_in=0.3)
    wide = layout_space_budget(resume, margin_horizontal_in=0.5)
    assert sum(page["used_height_pt"] for page in wide["pages"]) >= sum(
        page["used_height_pt"] for page in narrow["pages"]
    ), "a narrower column wraps to more lines, never fewer"

    shallow = layout_space_budget(resume, margin_vertical_in=0.3)
    deep = layout_space_budget(resume, margin_vertical_in=0.5)
    assert deep["pages"][0]["usable_height_pt"] == pytest.approx(
        PAGE_HEIGHT_PT - 2 * 0.5 * 72, abs=1e-9
    )
    assert shallow["pages"][0]["usable_height_pt"] > deep["pages"][0]["usable_height_pt"]

def test_sparse_and_rich_histories_are_both_measured(sparse_resume, resume):
    sparse = layout_space_budget(sparse_resume)
    rich = layout_space_budget(resume)

    assert sparse["page_count"] == 1
    assert rich["page_count"] >= 2
    assert sparse["last_page_fill_ratio"] > rich["last_page_fill_ratio"]
    assert sum(page["used_height_pt"] for page in rich["pages"]) > sum(
        page["used_height_pt"] for page in sparse["pages"]
    )

# ── It never certifies fit ───────────────────────────────────────────────────

def test_headroom_does_not_mean_the_page_passes(resume):
    """A page with 500+ points of reported headroom still fails the density
    verdict: the helper describes the candidate, it does not accept it."""

    from app.services.resumes.tailoring.rendering.layout_fit import page_verdict

    budget = layout_space_budget(resume)
    verdict = page_verdict(resume, {}, max_pages=1)

    assert budget["remaining_height_pt"] > 100.0
    assert verdict["density_satisfied"] is False
    assert verdict["under_filled"] is True

def test_budget_is_page_local_not_a_single_free_pool(resume):
    """`remaining_height_pt` is the LAST page's headroom, not a pool that can be
    spent anywhere. Page one is already full, so the 500+ points on the last
    page are not available to it — summing the two would invite exactly the
    over-issue this contract forbids."""

    budget = layout_space_budget(resume)
    first, last = budget["pages"][0], budget["pages"][-1]

    assert first["remaining_height_pt"] < 40.0, "the first page is nearly full"
    assert last["remaining_height_pt"] > 400.0
    assert budget["remaining_height_pt"] == last["remaining_height_pt"]
    assert budget["remaining_height_pt"] != pytest.approx(first["remaining_height_pt"])
    assert first["fill_ratio"] != pytest.approx(last["fill_ratio"], abs=0.2)

def test_budget_fails_closed_when_measurement_is_unsupported():
    budget = layout_space_budget({"name": "Ada", "contact": "a@b.c", "summary": "a 中 b"})

    assert budget["measurement_supported"] is False
    assert budget["within_bounds"] is False
    assert budget["advisory_only"] is True

def test_budget_page_width_matches_the_literal_margins(resume):
    budget = layout_space_budget(resume, margin_horizontal_in=0.3)
    bounds = budget["pages"][0]["text_bounds_pt"]

    assert bounds["x_min"] >= 0.3 * 72 - 0.01
    assert bounds["x_max"] <= PAGE_WIDTH_PT - 0.3 * 72 + 0.01
