"""The page is the acceptance surface, driven end to end on real PDFs.

WHY THIS FILE EXISTS. `complete_run_node` used to decide a run had finished and
then compute a density verdict *into* the result it saved beside
`status="completed"`. A document the renderer measured at 24% of its final page
therefore shipped as a success, downloaded as a PDF, and carried its own
refutation in its metadata — nothing ever read the measurement. The pipeline
could also reach the page by tightening the typography, so the document the
reader configured in Resume Shape was never the document they received.

What this file holds, on generated PDFs rather than on estimates:

* a document that fills its page is completed, and its verdict is measured;
* a document that misses the floor is OPENED UP, not discarded: line spacing
  first, then type, then margins — every one of them capped at the limits the
  reader's own sliders permit — until the page reaches the fill target or no
  permitted setting can fill it any further, and the best fill actually
  reachable is what ships with the density warning attached;
* nothing that spills onto a second page or prints outside its margins is ever
  chosen, including as the "best available" fallback;
* under-fill is never a failed run and never a reason to run the pipeline
  again: there is no refusal message to show and no second pass to pay for;
* an under-filled page that still has source material gets exactly one final
  fill attempt first, and never an over-budget, out-of-margin or unmeasurable
  one;
* the three failure diagnoses (source scarcity / nonconvergence / renderer) do
  not share a message;
* hidden sections are neither counted nor drawn;
* a repair pass that cannot move the page does not loop and does not spend a
  call it cannot act on;
* the strict density boundaries (one page >= 0.95, a multi-page final page
  > 0.50) hold exactly.

The boundary cases are driven through a stub metrics function because a real
document's fill moves in line-height quanta (about 2% of a page) and can never
be placed on 0.950000 by content alone; every other case in this file renders
the real page plan and, where a page count matters, reads the serialized PDF
with `pypdf`.
"""
from __future__ import annotations

import io
import os
from copy import deepcopy

import pytest
from pypdf import PdfReader

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring.rendering import pdf_render
from app.services.resumes.tailoring.rendering.layout_fit import page_verdict  # noqa: E402
from app.services.resumes.tailoring.pipeline import (  # noqa: E402
    _final_fill_applies,
    _shipping_pins,
    complete_run_node,
    measure_fill,
    needs_fill,
    resume_filler_node,
)
from app.services.resumes.tailoring.prompts.prompts import fill_headroom, fill_source_evidence  # noqa: E402
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring.stages import planning
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill


# ── Fixtures ────────────────────────────────────────────────────────────────
#
# The evidence is what a real one-page resume carries: quantified outcomes, in
# roles and projects, with no repetition inside a document. The sizes are
# derived from the density rules rather than guessed — see each builder.

_OUTCOMES = [
    "Built 12 Power BI dashboards over a 4.2M row warehouse, cutting weekly reporting from 6 hours to 20 minutes.",
    "Wrote 380 SQL transformations that eliminated 9 recurring reconciliation defects per month.",
    "Migrated 14 legacy trackers into one governed model used by 6 branch teams.",
    "Automated the monthly close pack, saving 45 minutes of manual work every day.",
    "Documented 22 data contracts that cut downstream schema incidents by 31%.",
    "Trained 9 coordinators on the new reporting workflow across 3 branches.",
    "Cut monthly stock discrepancies from 88 to 11 by adding barcode validation.",
]

_LEAD_ROLE = {
    "title": "Software Engineer", "company": "SwiftFit.app", "location": "Toronto, ON",
    "dates": "April 2026 - Present",
    "bullets": [
        "Cut cold search time from 32-47 seconds to 2-4 seconds by rebuilding the ranking path.",
        "Automated the weekly reconciliation that previously took 45 minutes of manual work.",
        "Built ingestion across 14 applicant tracking systems with 2.5M job postings.",
        "Migrated the stack to Linux with PostgreSQL 18, Docker and systemd services.",
        "Diagnosed 2-3 API and data validation issues per week through root-cause analysis.",
    ],
}

_MORE_ROLES = [
    {"title": title, "company": company, "location": "Toronto, ON",
     "dates": dates, "bullets": deepcopy(_OUTCOMES[:count])}
    for title, company, dates, count in (
        ("Data Analyst", "Northwind Analytics", "March 2023 - December 2023", 7),
        ("Operations Coordinator", "Northgate Building Supplies", "June 2021 - February 2023", 7),
        ("Business Systems Analyst", "Keystone Guard", "January 2020 - May 2021", 7),
        ("Support Engineer", "Harbour Systems", "May 2018 - December 2019", 6),
    )
]

_MORE_PROJECTS = [
    {"name": "Revenue Forecasting Service", "bullets": deepcopy(_OUTCOMES[:3])},
    {"name": "Fleet Reporting Pipeline", "bullets": deepcopy(_OUTCOMES[2:5])},
    {"name": "Warehouse Migration Toolkit", "bullets": deepcopy(_OUTCOMES[4:7])},
    {"name": "Support Triage Dashboard", "bullets": deepcopy(_OUTCOMES[1:4])},
]

_BASE_PROJECT = {"name": "AWS Data Lakehouse", "bullets": [
    "Designed AWS Glue ETL pipelines with PySpark and Spark SQL over Amazon S3.",
    "Built multi-source data integration with data validation across customer data.",
]}


def _document(*, roles: int = 4, projects: int = 4, skills: bool = True) -> dict:
    """A finished resume. `roles`/`projects` are the number of EXTRA entries.

    Four extra roles and three projects is a page that has to be cut to fit one
    (measured 99.4% after cutting); the fourth project moves the document onto
    two pages, which is what the multi-page cases need.
    """

    return {"resume": {
        "name": "Sam Rivera", "contact": ["a@example.com"],
        "summary": "Data engineer building ingestion and warehousing.",
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Languages & Data", "items": ["Python", "SQL", "PySpark", "Spark SQL"]},
            {"title": "Data Engineering", "items": ["ETL", "Data Pipelines", "Data Modeling"]},
            {"title": "Cloud & Platforms", "items": ["AWS", "AWS Glue", "Amazon S3", "PostgreSQL"]},
            {"title": "Engineering Practice", "items": ["Git", "Code Review", "Debugging"]},
        ]} if skills else {"section_title": "Skills", "groups": []},
        "experience": [deepcopy(_LEAD_ROLE)] + deepcopy(_MORE_ROLES[:roles]),
        "projects": {"section_title": "Projects", "items":
                     [deepcopy(_BASE_PROJECT)] + deepcopy(_MORE_PROJECTS[:projects])},
        "education": [{"degree": "BCA", "school": "Westbrook University", "location": "", "dates": "2018-2021"}],
        "certifications": ["Udacity - Data Engineering with AWS"],
        "extra_sections": [],
        "section_order": ["skills", "experience", "projects", "education", "certifications"],
    }}


def _scarce_document() -> dict:
    """Every entry at its aim and no source bullet left to restore."""

    document = _document(roles=0, projects=0)
    document["resume"]["experience"][0]["bullets"] = deepcopy(_OUTCOMES[:5])
    document["resume"]["projects"]["items"] = [
        {"name": "Warehouse Migration Toolkit", "bullets": deepcopy(_OUTCOMES[2:7])},
    ]
    return document


def _overshooting_document() -> dict:
    """Eight roles at their aim, no projects: nothing left to cut."""

    document = _document(roles=0, projects=0)
    document["resume"]["projects"]["items"] = []
    document["resume"]["experience"] = [
        {**deepcopy(_LEAD_ROLE), "company": "Employer 0"},
        *[
            {"title": f"Role {index}", "company": f"Employer {index}", "location": "Toronto, ON",
             "dates": f"20{10 + index}-20{15 + index}", "bullets": deepcopy(_OUTCOMES[:5])}
            for index in range(1, 11)
        ],
    ]
    return document


def _shape(*, pages: int = 1, hidden: tuple[str, ...] = ()) -> dict:
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    shape["max_pages"] = pages
    for section in shape["sections"]:
        if section["key"] in hidden:
            section["enabled"] = False
    return shape


class _Runtime:
    """Enough of WorkflowRuntime for these nodes, recording what they did."""

    run_id = "page-aware-test"
    risk_notes = ""
    degraded: list = []

    def __init__(self, reply=None):
        self._reply = reply
        self.calls: list[tuple] = []
        self.events: list[tuple] = []
        self.artifacts: dict = {}
        self.saved: dict = {}
        self.latex = ""
        self.shape = resume_shape.default_shape()

    def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
        self.calls.append((agent, stable_prefix, variable_suffix))
        return self._reply

    def event(self, *args, **kwargs):
        self.events.append(args)

    def artifact(self, name, data, kind="json"):
        self.artifacts[name] = data
        return data

    def save_resume_latex(self, latex):
        self.latex = latex

    def update_run(self, **kwargs):
        self.saved.update(kwargs)

    def said(self) -> str:
        return " | ".join(str(event) for event in self.events)


def _state(document: dict, *, shape: dict | None = None) -> dict:
    runtime = _Runtime()
    runtime.shape = shape or _shape()
    return {
        "runtime": runtime,
        "base_resume": (
            "Technical Skills: Python, SQL, PySpark, Spark SQL, ETL, Data Pipelines, Data Modeling, "
            "AWS, AWS Glue, Amazon S3, PostgreSQL, Git, Code Review, Debugging, Data Validation."
        ),
        "job_description": "Data engineering role: SQL, Python, ETL, data modeling, AWS, data quality.",
        "draft_resume": document,
        "job_analysis": {"role_title": "Data Engineer"},
        "job_intent": {"primary_function": "build data pipelines"},
        "positioning_plan": {"term_map": [
            {"term": "SQL", "support": "direct", "print_as": "SQL", "placement": "both"},
            {"term": "data pipelines", "support": "direct", "print_as": "data pipelines", "placement": "bullet"},
        ]},
        "positioning_audit": {"pass": True},
    }


def _filler_calls(state: dict) -> list:
    """The calls made to the filler. `_polish_bold_emphasis` also spends a call
    (`resume_polisher`) on every run, so "no fill was attempted" has to name the
    agent rather than count the list."""

    return [call for call in state["runtime"].calls if call[0] == "resume_filler"]


def _pdf_text(document: dict, shape: dict) -> tuple[str, int]:
    """Render the real PDF at the saved layout and read it back."""

    pins = _shipping_pins(shape)
    pdf = pdf_render.render_resume_pdf(
        document,
        section_order=resume_shape.enabled_section_keys(shape) or None,
        hidden_sections=resume_shape.hidden_section_keys(shape) or None,
        **pins,
    )
    reader = PdfReader(io.BytesIO(pdf))
    return "\n".join(page.extract_text() for page in reader.pages), len(reader.pages)


# ── The gate accepts a page that is actually full ───────────────────────────


def test_completed_nested_resume_carries_the_posting_title_into_the_pdf():
    from app.services.resumes.tailoring.rendering import document
    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    state = _state(_document(roles=4, projects=3))
    # THE TITLE THE DATABASE ACTUALLY HOLDS, verbatim: a bracketed location, an
    # en dash, and the work arrangement after it. The header is the candidate's,
    # so it prints the role.
    state["role_title"] = "Operations Analyst (Toronto-based) \u2013 Remote"
    result = complete_run_node(state)
    saved = state["runtime"].artifacts["final_resume"]
    assert saved["target_title"] == "Operations Analyst"
    normalized = normalize_resume_for_latex(result["final_resume"])
    assert normalized["target_title"] == "Operations Analyst"
    header = document.resume_plan(normalized)["header"]
    assert header["headline"]["text"] == "Operations Analyst"
    assert header["contact"]["text"] == "a@example.com"
    text, _pages = _pdf_text(result["final_resume"], _shape())
    assert text.index("Operations Analyst") < text.index("a@example.com")
    assert "Toronto Based" not in text


@pytest.mark.parametrize("headline_mode,custom_headline,expected", [
    ("custom", "Operations and reporting specialist", "Operations and reporting specialist"),
    ("none", "", ""),
])
def test_saved_headline_choice_reaches_rendered_pdf(headline_mode, custom_headline, expected):
    from app.services.resumes.tailoring.rendering import document
    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    shape = resume_shape.normalize({**_shape(), "headline_mode": headline_mode,
                                    "custom_headline": custom_headline})
    state = _state(_document(roles=4, projects=3), shape=shape)
    result = complete_run_node(state)
    saved = state["runtime"].artifacts["final_resume"]
    assert saved["target_title"] == expected
    normalized = normalize_resume_for_latex(result["final_resume"])
    assert normalized["target_title"] == expected
    header = document.resume_plan(normalized)["header"]
    assert header["headline"]["text"] == expected
    assert header["contact"]["text"] == "a@example.com"
    text, _pages = _pdf_text(result["final_resume"], shape)
    if expected:
        assert expected in text and text.index(expected) < text.index("a@example.com")
    else:
        assert "Operations Analyst" not in text.split("EXPERIENCE")[0]


def test_skills_only_headline_reaches_rendered_pdf_without_the_role():
    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    shape = resume_shape.normalize({**_shape(), "headline_mode": "skills_only"})
    state = _state(_document(roles=1, projects=0), shape=shape)
    runtime = state["runtime"]

    def reply(agent, stable_prefix, variable_suffix, max_tokens=30000):
        runtime.calls.append((agent, stable_prefix, variable_suffix))
        if agent == "resume_headliner":
            return {"name_skills": ["Python", "AWS"], "entries": []}
        return None

    runtime.call_json_cached = reply
    result = complete_run_node(state)
    final = normalize_resume_for_latex(result["final_resume"])
    assert final["target_title"] == "Python · AWS"
    text, _pages = _pdf_text(result["final_resume"], shape)
    header = text.split("a@example.com")[0]
    assert "Python · AWS" in header
    assert "Data Engineer" not in header


def test_llm_uses_posted_occupation_without_internal_grade_suffix():
    from app.services.resumes.tailoring.rendering import document
    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    state = _state(_document(roles=4, projects=3))
    state["role_title"] = "Data Engineer II"
    # This is the analyst's title extraction, not a post-processing rewrite.
    state["job_intent"]["header_title"] = "Data Engineer"
    result = complete_run_node(state)
    saved = state["runtime"].artifacts["final_resume"]
    assert saved["target_title"] == "Data Engineer"
    normalized = normalize_resume_for_latex(result["final_resume"])
    assert normalized["target_title"] == "Data Engineer"
    assert document.resume_plan(normalized)["header"]["headline"]["text"] == "Data Engineer"


def test_a_full_one_page_resume_completes_with_a_measured_verdict():
    state = _state(_document(roles=4, projects=3))
    result = complete_run_node(state)
    verdict = state["runtime"].saved["result"]
    assert state["runtime"].saved.get("status") == "completed"
    assert verdict["measurement"] == "rendered"
    assert verdict["measured_page_count"] == 1
    assert verdict["last_page_fill_ratio"] >= 0.95
    assert verdict["density_satisfied"] is True
    # The claim is measured on the same page the reader downloads: the PDF at
    # the saved layout is one page, and the verdict's ratios are its geometry.
    text, pages = _pdf_text(result["final_resume"], _shape())
    assert pages == verdict["measured_page_count"]
    assert "EXPERIENCE" in text


def test_a_two_page_resume_whose_final_page_is_over_half_completes():
    state = _state(_document(roles=4, projects=4), shape=_shape(pages=2))
    result = complete_run_node(state)
    verdict = state["runtime"].saved["result"]
    assert state["runtime"].saved.get("status") == "completed"
    assert verdict["measured_page_count"] == 2
    assert verdict["last_page_fill_ratio"] > 0.50
    assert verdict["density_satisfied"] is True
    # The serialized PDF really is the two pages the verdict counted.
    _, pages = _pdf_text(result["final_resume"], _shape(pages=2))
    assert pages == 2


# ── The gate warns about the three ways a document can miss ─────────────────


def test_a_one_page_resume_under_the_floor_is_opened_up_to_the_target():
    """0.8953 of a page measured on the real renderer.

    It is not a fake success and not a thrown-away run: the layout is opened up
    — leading first, then type — until the page reaches the fill target, and the
    result says what was spent to get there.
    """

    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    state = _state(_document(roles=2, projects=0))
    result = complete_run_node(state)
    runtime = state["runtime"]
    assert runtime.saved.get("status") == "completed"
    verdict = runtime.saved["result"]
    assert verdict["density_satisfied"] is True
    assert verdict["measured_page_count"] == 1
    assert verdict["warnings"] == []
    adjustment = runtime.artifacts["typography_adjustment"]
    assert adjustment["before_fill"] == pytest.approx(0.8953, abs=0.01)
    assert adjustment["after_fill"] >= pipeline.ONE_PAGE_FILL_TARGET
    assert adjustment["reached_target"] is True
    assert "typography" in runtime.said() or "opened the layout up" in runtime.said()
    assert state["runtime"].latex, "the measured document must still ship as LaTeX"
    assert "final_resume" in state["runtime"].artifacts, "the reader gets the structure too"
    assert result["final_resume"]
    # NOTHING IN THE SOURCE IS LEFT TO PLACE, so the final fill has nothing it
    # could act on and must not spend a call.
    assert _filler_calls(state) == []


def test_a_two_page_resume_with_a_small_tail_is_opened_up():
    """A 0.44 final page is white space, and the tail is filled like any other.

    The under-fill rule is not a one-page rule: a last page that is mostly empty
    is the same defect, and the same typography search closes it. Nothing that
    would push the document onto a third page is ever chosen, which the page
    count in the verdict proves.
    """

    state = _state(_document(roles=4, projects=3), shape=_shape(pages=2))
    complete_run_node(state)
    runtime = state["runtime"]
    verdict = runtime.saved["result"]
    assert runtime.saved.get("status") == "completed"
    assert runtime.latex
    assert "final_resume" in runtime.artifacts
    report = runtime.artifacts["typography_adjustment"]
    assert report["before_fill"] < 0.50, "the fixture's tail starts mostly empty"
    assert report["after_fill"] > report["before_fill"], "the tail was opened up"
    assert verdict["density_satisfied"] is True
    assert verdict["measured_page_count"] == 2, "filling the tail must not add a page"
    assert len(_filler_calls(state)) <= 1, "at most one bounded final fill attempt"


def test_content_that_cannot_be_trimmed_into_the_ceiling_still_ships_with_a_warning():
    """Overshoot: every remaining line carries evidence, so the gate warns."""

    state = _state(_overshooting_document())
    complete_run_node(state)
    verdict = state["runtime"].saved["result"]
    assert state["runtime"].saved.get("status") == "completed"
    assert verdict["density_satisfied"] is False
    assert verdict["over_budget"] is True
    recorded = state["runtime"].artifacts["page_density_verdict"]
    assert recorded["measured_page_count"] > 1
    assert "still runs" in verdict["warnings"][0]
    # AN OVER-BUDGET DOCUMENT IS NOT A LENGTH SHORTFALL: a fill can only make it
    # longer, so the fallback must not run at all.
    assert _filler_calls(state) == []


def test_an_exhausted_source_asks_for_material_while_still_shipping(stub_metrics):
    """The user's move is to add a fact, and the message has to say so.

    DRIVEN THROUGH A STUB THAT CANNOT BE MOVED: every layout measures the same
    0.88, so the typography search is exercised and still cannot reach the
    target. The distinction this test owns is the SENTENCE: an exhausted source
    gets the "does not state enough material" diagnosis rather than the
    nonconvergence or renderer one, and it still ships.
    """

    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    stub_metrics(0.88)
    state = _state(_scarce_document())
    complete_run_node(state)
    verdict = state["runtime"].saved["result"]
    message = verdict["warnings"][0]
    assert "does not state enough material" in message
    assert "Add concrete results" in message
    assert verdict["last_page_fill_ratio"] < pipeline.ONE_PAGE_DENSITY_FLOOR
    assert state["runtime"].saved.get("status") == "completed"
    assert state["runtime"].latex
    assert "final_resume" in state["runtime"].artifacts
    warning = [event for event in state["runtime"].events if event[1] == "warning"]
    assert warning and warning[-1][0] == "complete_run"
    assert warning[-1][3]["kind"] == "source", "an exhausted source is the user's to close"
    assert _filler_calls(state) == [], "there is no material a fill call could place"


def test_an_exhausted_source_under_the_floor_is_expanded_and_shipped():
    """THE OWNER'S CASE, INVERTED: 62% fill, nothing left in the source, SHIPPED.

    This used to refuse the run after the retry. A finished document is not
    thrown away for having white space: the layout is opened up as far as the
    reader's own limits allow — 10pt/1.00 at 0.5in margins becomes 14pt/1.15 at
    the same margins — and the best fill actually reachable ships.
    """

    state = _state(_scarce_document())  # 0.6231 measured at the saved layout
    complete_run_node(state)
    runtime = state["runtime"]
    assert runtime.saved.get("status") == "completed", "an under-filled page is never a failed run"
    assert runtime.latex, "the document ships"
    assert "final_resume" in runtime.artifacts
    result = runtime.saved["result"]
    report = runtime.artifacts["typography_adjustment"]
    assert report["before_fill"] == pytest.approx(0.62, abs=0.01)
    assert report["after_fill"] > report["before_fill"]
    assert report["reached_target"] is False, "14pt at 1.15 still cannot fill this page"
    assert report["after"]["font_size_pt"] == 14.0, "every permitted point of type was spent"
    assert report["after"]["line_spacing"] == 1.15, "and every permitted point of leading"
    assert report["after"]["margin_vertical_in"] == 0.5, "margins were already at the maximum"
    assert result["density_satisfied"] is False
    assert "base resume may not" not in result["warnings"][0]
    # THE EXPANDED LAYOUT IS WHAT SHIPS, stored as pins so the download and the
    # Layout panel reproduce the same page.
    assert result["layout"]["pins"] == report["after"]


def test_a_renderer_failure_is_its_own_diagnosis(monkeypatch):
    """The page could not be measured: not the user's source, not convergence."""

    def boom(*_args, **_kwargs):
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(pdf_render, "render_resume_metrics", boom)
    state = _state(_document(roles=4, projects=3))
    complete_run_node(state)
    verdict = state["runtime"].saved["result"]
    assert state["runtime"].saved.get("status") == "completed"
    assert state["runtime"].latex
    assert "final_resume" in state["runtime"].artifacts
    warning = verdict["warnings"][0]
    assert "renderer failed while measuring" in warning
    assert "Retry the run" not in warning
    assert verdict["density_satisfied"] is False
    assert state["runtime"].artifacts["page_density_verdict"]["measurement"] == "failed"
    # AN UNMEASURED PAGE IS NOT A LENGTH PROBLEM, so no fill call is spent.
    assert _filler_calls(state) == []


def test_an_unprintable_character_is_named_not_blamed_on_the_renderer(monkeypatch):
    """The page rendered but holds a glyph the PDF font lacks: say which one."""

    monkeypatch.setattr(
        pdf_render, "render_resume_metrics",
        lambda *_args, **_kwargs: {
            **_metrics(0.97, within_bounds=False, supported=False),
            "unsupported_text": [{"page_index": 1, "text": "Shipped \u2713 releases", "characters": ["\u2713"]}],
        },
    )
    state = _state(_document(roles=2, projects=0))
    complete_run_node(state)
    verdict = state["runtime"].saved["result"]
    warning = verdict["warnings"][0]
    assert "'\u2713'" in warning and "Shipped" in warning
    assert "renderer" not in warning
    artifact = state["runtime"].artifacts["page_density_verdict"]
    assert artifact["unsupported_characters"] == ["\u2713"]


def test_an_out_of_margin_page_ships_with_its_own_warning(stub_metrics):
    """A margin overflow is not a length shortfall and gets its own sentence."""

    stub_metrics(0.99, within_bounds=False)
    state = _state(_document(roles=2, projects=0))
    complete_run_node(state)
    verdict = state["runtime"].saved["result"]
    assert state["runtime"].saved.get("status") == "completed"
    assert verdict["density_satisfied"] is False
    assert verdict["within_bounds"] is False
    assert "still prints outside" in verdict["warnings"][0]
    assert state["runtime"].latex
    assert "final_resume" in state["runtime"].artifacts
    assert _filler_calls(state) == [], "a margin overflow is not a length shortfall"


# ── Hidden sections are neither counted nor drawn ───────────────────────────


def test_a_hidden_section_is_not_counted_toward_the_page():
    """The verdict measures the visible document, not the stored one."""

    document = _document(roles=4, projects=4)
    visible = _shape(pages=2)
    hidden = _shape(pages=2, hidden=("projects",))

    def measured(shape):
        return page_verdict(document, {
            **_shipping_pins(shape),
            "section_order": resume_shape.enabled_section_keys(shape) or None,
            "hidden_sections": resume_shape.hidden_section_keys(shape) or None,
        }, max_pages=2)

    shown, without = measured(visible), measured(hidden)
    assert shown["measured_page_count"] == 2
    assert without["last_page_fill_ratio"] < shown["last_page_fill_ratio"], (
        "hiding the project section must remove its height from the measurement"
    )

    state = _state(document, shape=hidden)
    complete_run_node(state)
    verdict = state["runtime"].saved["result"]
    assert state["runtime"].saved["status"] == "completed"
    # The measured document is the hidden-section one: the same page count the
    # direct measurement produced, with the project height gone.
    assert verdict["measured_page_count"] == without["measured_page_count"]
    assert verdict["page_count_uncertain"] is False
    text, _ = _pdf_text(document, hidden)
    assert "PROJECTS" not in text, "a hidden section was drawn anyway"
    assert "EXPERIENCE" in text


# ── Repair that cannot move the page is bounded and is not a call ───────────


def test_a_repair_that_cannot_grow_the_page_spends_no_call_and_still_ships():
    document = _scarce_document()
    state = _state(document)
    room = fill_headroom(document, state["runtime"].shape, state["base_resume"])
    assert room["headroom"] == 0, "the fixture must have nothing left to restore"
    assert needs_fill(state) == "complete_run", (
        "with every entry at its aim there is nothing a fill pass may add"
    )
    complete_run_node(state)
    assert _filler_calls(state) == [], "the fallback only runs with material left to place"
    assert state["runtime"].saved.get("status") == "completed"
    assert state["runtime"].saved["result"]["density_satisfied"] is False


def test_an_unchanged_repair_is_rejected_without_looping():
    document = _scarce_document()
    state = _state(document)
    state["runtime"] = _Runtime(deepcopy(document))
    state["runtime"].shape = resume_shape.default_shape()
    out = resume_filler_node(state)
    assert len(state["runtime"].calls) == 1, "an unchanged reply must not be retried forever"
    assert out["final_resume"] == document
    assert "filled" not in out
    result = state["runtime"].artifacts["fill_result"]
    assert result["accepted"] is False and result["reason"] == "unchanged"
    assert measure_fill(document, state["runtime"].shape)["fits"] is True


# ── The strict density boundaries ───────────────────────────────────────────


def _metrics(*fills: float, within_bounds: bool = True, supported: bool = True) -> dict:
    return {
        "page_count": len(fills),
        "pages": [{"fill_ratio": fill, "empty": fill <= 0.0} for fill in fills],
        "within_bounds": within_bounds,
        "measurement_supported": supported,
    }


@pytest.fixture
def stub_metrics(monkeypatch):
    """Drive `page_verdict` with exact ratios.

    A real document's fill moves in line-height quanta (about 2% of a one-page
    document), so 0.950000 is not reachable by content. The threshold itself is
    still a strict comparison and has to be proven at the boundary; the rest of
    this file proves the measurement that feeds it.
    """

    def install(*fills, **kwargs):
        monkeypatch.setattr(
            pdf_render, "render_resume_metrics",
            lambda *_args, **_call_kwargs: _metrics(*fills, **kwargs),
        )

    return install


def test_exactly_95_percent_of_one_page_is_accepted(stub_metrics):
    stub_metrics(0.95)
    verdict = page_verdict({"resume": {}}, _shipping_pins(None), max_pages=1)
    assert verdict["density_satisfied"] is True


def test_just_under_95_percent_of_one_page_is_rejected(stub_metrics):
    stub_metrics(0.9499)
    verdict = page_verdict({"resume": {}}, _shipping_pins(None), max_pages=1)
    assert verdict["density_satisfied"] is False
    assert verdict["under_filled"] is True


def test_exactly_half_of_a_final_page_is_rejected(stub_metrics):
    stub_metrics(0.99, 0.50)
    verdict = page_verdict({"resume": {}}, _shipping_pins(None), max_pages=2)
    assert verdict["measured_page_count"] == 2
    assert verdict["density_satisfied"] is False


def test_just_over_half_of_a_final_page_is_accepted(stub_metrics):
    stub_metrics(0.99, 0.5001)
    verdict = page_verdict({"resume": {}}, _shipping_pins(None), max_pages=2)
    assert verdict["density_satisfied"] is True


def test_a_missing_or_unsupported_measurement_fails_closed(stub_metrics, monkeypatch):
    stub_metrics(0.99, supported=False)
    assert page_verdict({"resume": {}}, _shipping_pins(None), max_pages=1)["density_satisfied"] is False

    stub_metrics(0.99, within_bounds=False)
    assert page_verdict({"resume": {}}, _shipping_pins(None), max_pages=1)["density_satisfied"] is False

    stub_metrics(0.99, pages=[])
    empty = page_verdict({"resume": {}}, _shipping_pins(None), max_pages=1)
    assert empty["density_satisfied"] is False

    def boom(*_args, **_kwargs):
        raise RuntimeError("no renderer")

    monkeypatch.setattr(pdf_render, "render_resume_metrics", boom)
    verdict = page_verdict({"resume": {}}, _shipping_pins(None), max_pages=1)
    assert verdict["density_satisfied"] is False
    assert verdict["measurement"] == "failed"


# ── Retry semantics change: a shortfall is a completed, warned run ──────────


def test_a_density_shortfall_completes_terminally_with_a_warning():
    """The worker's release must not requeue a finished document.

    `work_queue.release` treats `completed` as terminal, so a shipped page with
    a density warning is final rather than an infinite retry; the queue's own
    test covers the release logic (`tests/test_work_queue.py`).
    """

    from app.services.runs import work_queue

    state = _state(_scarce_document())
    complete_run_node(state)
    assert state["runtime"].saved["status"] == "completed"
    assert state["runtime"].saved["status"] in work_queue.TERMINAL_STATUSES
    assert state["runtime"].saved["result"]["warnings"]


# ── The final fill fallback: one call, only for an under-filled page ────────


#: The one line the fixture below leaves in the source and out of the page.
_UNPLACED_SOURCE_LINE = "Automated 42 nightly ingestion checks that cut pipeline failures by 60%."


def _source_backed_short_page() -> tuple[dict, dict]:
    """An under-filled one-pager whose source still holds a project's evidence.

    The page carries two project bullets — two is the floor, because one bullet
    is a fragment and `drop_fragment_projects` removes it — while the original
    resume states a third, so `fill_source_evidence` has material the passes did
    not place. That is the only shape the fallback is allowed to spend a call on.
    """

    document = _document(roles=2, projects=0)
    document["resume"]["projects"]["items"] = [
        {"name": "AWS Data Lakehouse", "bullets": [
            "Designed AWS Glue ETL pipelines with PySpark and Spark SQL over Amazon S3.",
            "Built multi-source data integration with data validation across customer data.",
        ]},
    ]
    return document, {
        "base_resume": (
            "AWS Data Lakehouse\n"
            "- Designed AWS Glue ETL pipelines with PySpark and Spark SQL over Amazon S3.\n"
            "- Built multi-source data integration with data validation across customer data.\n"
            f"- {_UNPLACED_SOURCE_LINE}\n"
        ),
        "job_description": "Data engineering role: SQL, Python, ETL, data modeling, AWS, data quality.",
    }


def test_an_under_filled_page_with_source_material_gets_exactly_one_fill():
    document, extra = _source_backed_short_page()
    state = _state(document)
    state["base_resume"] = extra["base_resume"]
    state["job_description"] = extra["job_description"]
    assert fill_source_evidence(document, state["base_resume"], state["runtime"].shape), (
        "the fixture must leave source evidence for the fill to place"
    )
    # The reply has nothing usable in it, so the measured document ships and the
    # typography search closes what it can — but the fill attempt happened, once.
    complete_run_node(state)
    assert len(_filler_calls(state)) == 1, "exactly one bounded final fill attempt"
    assert state["runtime"].saved.get("status") == "completed"
    verdict = state["runtime"].saved["result"]
    # The page the fill could not close was closed by the layout instead, which
    # is the whole point of not refusing an under-filled run.
    assert "typography_adjustment" in state["runtime"].artifacts
    assert state["runtime"].latex, "a failed fallback must not cost the reader the resume"


def test_the_final_fill_is_skipped_when_the_source_has_nothing_left():
    document = _document(roles=2, projects=0)
    document["resume"]["projects"]["items"] = []
    state = _state(document)
    # A source that states no role or project the document could restore from:
    # nothing for a fill call to place, whatever the page measures.
    state["base_resume"] = "Technical Skills: Python, SQL."
    shape = state["runtime"].shape
    room = fill_headroom(document, shape, state["base_resume"])
    assert room["project_opportunity"] == 0
    assert fill_source_evidence(document, state["base_resume"], shape) == []
    # THE PAGE REALLY IS SHORT, so the skip is about the source and not about a
    # document that happened to be full.
    measured = page_verdict(document, {
        **_shipping_pins(shape),
        "section_order": resume_shape.enabled_section_keys(shape) or None,
        "hidden_sections": resume_shape.hidden_section_keys(shape) or None,
    }, max_pages=1)
    assert measured["density_satisfied"] is False, (
        "the fixture must still be a density shortfall for the skip to mean anything"
    )
    complete_run_node(state)
    assert _filler_calls(state) == []
    assert state["runtime"].saved.get("status") == "completed"
    # With no call to spend, the only lever left is the layout, and it is used.
    report = state["runtime"].artifacts["typography_adjustment"]
    assert report["after_fill"] > report["before_fill"]


def test_the_final_fill_is_never_spent_on_an_over_budget_or_unmeasured_page():
    """The predicate the node gates the fallback on, at its boundaries."""

    rendered = {
        "measurement": "rendered", "measurement_supported": True,
        "under_filled": True, "over_budget": False, "within_bounds": True,
    }
    assert _final_fill_applies(rendered) is True
    assert _final_fill_applies({**rendered, "over_budget": True}) is False
    assert _final_fill_applies({**rendered, "within_bounds": False}) is False
    assert _final_fill_applies({**rendered, "measurement": "failed"}) is False
    assert _final_fill_applies({**rendered, "measurement_supported": False}) is False
    assert _final_fill_applies({**rendered, "under_filled": False}) is False
    assert _final_fill_applies({}) is False
    # A verdict that says "short" and names no counter-case is still an
    # under-filled page; only the documented counter-cases refuse the fill.
    assert _final_fill_applies({"density_satisfied": False, "under_filled": True}) is True


def test_the_final_fill_ships_the_enlarged_document_when_it_passes(monkeypatch):
    """If the fill closes the gap, the document that ships is the filled one."""

    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    document, extra = _source_backed_short_page()
    state = _state(document)
    state["base_resume"] = extra["base_resume"]
    state["job_description"] = extra["job_description"]

    enlarged = deepcopy(document)
    enlarged["resume"]["projects"]["items"] = [
        {"name": "AWS Data Lakehouse", "bullets": [
            "Designed AWS Glue ETL pipelines with PySpark and Spark SQL over Amazon S3.",
            "Built multi-source data integration with data validation across customer data.",
            _UNPLACED_SOURCE_LINE,
        ]},
    ]
    def reply(agent, stable_prefix, variable_suffix, max_tokens=30000):
        state["runtime"].calls.append((agent, stable_prefix, variable_suffix))
        return enlarged

    state["runtime"].call_json_cached = reply

    real = pipeline.page_verdict

    def gate(candidate, layout, *, max_pages=1):
        verdict = real(candidate, layout, max_pages=max_pages)
        # The real page is not full enough to be accepted one bullet later, so
        # the gate is driven for this one case; the measurement itself is still
        # the renderer's. Everything else in the node is exercised for real.
        if any(
            _UNPLACED_SOURCE_LINE in bullet
            for item in (candidate.get("resume", {}).get("projects", {}).get("items") or [])
            for bullet in item.get("bullets") or []
        ):
            return {**verdict, "density_satisfied": True}
        return verdict

    monkeypatch.setattr(pipeline, "page_verdict", gate)
    monkeypatch.setattr(fill, "page_verdict", gate)
    monkeypatch.setattr(lint, "page_verdict", gate)
    monkeypatch.setattr(planning, "page_verdict", gate)
    monkeypatch.setattr(evidence, "page_verdict", gate)
    monkeypatch.setattr(layout, "page_verdict", gate)
    shipped = complete_run_node(state)["final_resume"]
    verdict = state["runtime"].saved["result"]
    assert verdict["density_satisfied"] is True
    assert verdict["warnings"] == [], "a page that passes carries no density warning"
    assert any(
        _UNPLACED_SOURCE_LINE in bullet
        for item in shipped["resume"]["projects"]["items"]
        for bullet in item["bullets"]
    ), "the fill that passed the gate was thrown away"
    assert state["runtime"].latex
    # The re-measurement uses the resolved layout of the document that ships.
    assert _filler_calls(state), "the accepted fill came from the filler"


# ── The run writes against the shape its work order froze ───────────────────


class _FakeRun:
    id = "page-aware-run"
    user_id = 7
    status = "queued"


class _FakeSession:
    def __init__(self, run):
        self._run = run

    def get(self, _model, _key):
        return self._run

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _capture_run_shape(monkeypatch, payload_shape, account_shape):
    """Run the workflow entry with the graph stubbed; return (runtime, loaded)."""

    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app.schemas import AgentRunCreate

    captured: dict = {}
    loaded: list[int] = []

    class _Graph:
        def invoke(self, state):
            captured["runtime"] = state["runtime"]
            return state

    monkeypatch.setattr(pipeline, "SessionLocal", lambda: _FakeSession(_FakeRun()))
    monkeypatch.setattr(layout, "SessionLocal", lambda: _FakeSession(_FakeRun()))
    monkeypatch.setattr(pipeline, "resolve_tailoring_prompt", lambda *_a: "")
    monkeypatch.setattr(pipeline, "resolve_risk_notes", lambda *_a: "")

    def account_load(_session, user_id):
        loaded.append(user_id)
        return resume_shape.normalize(account_shape)

    monkeypatch.setattr(pipeline.resume_shape, "load", account_load)
    monkeypatch.setattr(pipeline, "resume_tailoring_graph", _Graph())

    payload = AgentRunCreate(
        base_resume="a base resume", job_description="a posting",
        resume_shape=payload_shape,
    )
    pipeline.run_agentic_resume_workflow("page-aware-run", payload)
    return captured["runtime"], loaded


def test_the_run_uses_the_shape_its_work_order_froze(monkeypatch):
    """Saved typography and the page ceiling come from the queued row.

    A run can be retried hours after the user moved a slider, and reading the
    account's current settings here rewrote the request mid-flight: a
    "one page, 12pt" work order could complete as "two pages, 10pt". The
    snapshot travels on `AgentRun.input`, so it is the same value every attempt
    already agreed on and the account is not consulted at all.
    """

    frozen = {
        "mode": "custom", "max_pages": 2,
        "layout": {"font_size_pt": 12.0, "margin_vertical_in": 0.4},
        "sections": resume_shape.default_shape()["sections"],
    }
    runtime, loaded = _capture_run_shape(
        monkeypatch, frozen,
        {"mode": "custom", "max_pages": 1, "layout": {"font_size_pt": 9.5}},
    )
    assert loaded == [], "the account's current settings must not be read"
    assert runtime.shape["max_pages"] == 2
    assert resume_shape.selected_layout(runtime.shape)["font_size_pt"] == 12.0
    assert resume_shape.selected_layout(runtime.shape)["margin_vertical_in"] == 0.4


def test_a_legacy_work_order_with_no_snapshot_falls_back_to_the_account(monkeypatch):
    """Rows queued before the snapshot field existed have nothing to honour."""

    account = {
        "mode": "custom", "max_pages": 1,
        "layout": {"font_size_pt": 9.75},
        "sections": resume_shape.default_shape()["sections"],
    }
    runtime, loaded = _capture_run_shape(monkeypatch, {}, account)
    assert loaded == [7]
    assert runtime.shape["max_pages"] == 1
    assert resume_shape.selected_layout(runtime.shape)["font_size_pt"] == 9.75


# ── The final fill: an under-filled page is opened up, never refused ────────


def test_a_page_between_90_and_95_percent_is_filled_with_typography():
    state = _state(_document(roles=2, projects=0))  # 0.8953 measured
    complete_run_node(state)
    runtime = state["runtime"]
    adjustment = runtime.artifacts["typography_adjustment"]
    assert 0.89 <= adjustment["before_fill"] < 0.95, "the fixture must sit under the floor"
    assert adjustment["after_fill"] >= 0.95
    assert adjustment["reached_target"] is True
    result = runtime.saved["result"]
    assert runtime.saved["status"] == "completed"
    assert result["density_satisfied"] is True
    assert result["measured_page_count"] == 1
    assert result["warnings"] == []
    # What ships is the adjusted layout, stored as pins so every later render
    # (PDF download, the Layout panel) reproduces the same page.
    pins = result["layout"]["pins"]
    assert pins == adjustment["after"]
    assert pins["line_spacing"] > 1.0 or pins["font_size_pt"] > 10.0
    # The change is the SMALLEST one that reaches the target: no more type than
    # the page needed.
    assert pins["font_size_pt"] <= 10.5, "the search stops at the first setting that works"


def test_typography_spends_leading_before_type_and_raises_type_when_leading_runs_out(monkeypatch):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    seen: list[tuple[float, float]] = []

    def gate(_document, layout, *, max_pages=1):
        font, leading = float(layout["font_size_pt"]), float(layout["line_spacing"])
        seen.append((font, leading))
        # Leading alone tops out at 0.94, deliberately short of the target; each
        # quarter point of type is worth 2.5%, so 10pt and 10.25pt both miss the
        # 0.98 target and 10.5pt is the SMALLEST size that clears it.
        fill = 0.94 + (font - 10.0) * 0.10
        return {
            "measurement": "rendered", "measurement_supported": True, "within_bounds": True,
            "over_budget": False, "measured_page_count": 1,
            "last_page_fill_ratio": fill, "density_satisfied": fill >= 0.95,
        }

    monkeypatch.setattr(pipeline, "page_verdict", gate)
    monkeypatch.setattr(fill, "page_verdict", gate)
    monkeypatch.setattr(lint, "page_verdict", gate)
    monkeypatch.setattr(planning, "page_verdict", gate)
    monkeypatch.setattr(evidence, "page_verdict", gate)
    monkeypatch.setattr(layout, "page_verdict", gate)
    resolved = {"font_size_pt": 10.0, "line_spacing": 1.0, "margin_vertical_in": 0.5, "margin_horizontal_in": 0.5}
    layout, verdict = pipeline._adjust_typography_to_floor({"resume": {}}, resolved, budget=1)
    assert verdict["last_page_fill_ratio"] >= pipeline.ONE_PAGE_FILL_TARGET
    # 10pt cannot reach the target at any permitted leading, so type rises by
    # the smallest step that can, and leading is then loosened only as far as
    # that size needs.
    assert layout["font_size_pt"] == 10.5
    assert 1.0 <= layout["line_spacing"] <= 1.15
    # LEADING IS SPENT BEFORE TYPE: every permitted leading was measured at 10pt
    # before a single larger size was tried.
    permitted = pipeline._steps(1.0, 1.15, pipeline.TYPOGRAPHY_SPACING_STEP)
    assert [font for font, _ in seen].index(10.5) >= len(permitted)


def test_typography_keeps_the_saved_layout_when_every_growth_spills(monkeypatch):
    """Opening the page up may not push the document onto a second page.

    When the first looser setting already overflows, there is nothing to choose
    but the layout that was measured, so the caller keeps it and warns.
    """

    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    def gate(_document, layout, *, max_pages=1):
        grown = float(layout["line_spacing"]) > 1.0 or float(layout["font_size_pt"]) > 10.0
        return {
            "measurement": "rendered", "measurement_supported": True, "within_bounds": True,
            "over_budget": grown, "measured_page_count": 2 if grown else 1,
            "last_page_fill_ratio": 0.2 if grown else 0.93, "density_satisfied": False,
        }

    monkeypatch.setattr(pipeline, "page_verdict", gate)
    monkeypatch.setattr(fill, "page_verdict", gate)
    monkeypatch.setattr(lint, "page_verdict", gate)
    monkeypatch.setattr(planning, "page_verdict", gate)
    monkeypatch.setattr(evidence, "page_verdict", gate)
    monkeypatch.setattr(layout, "page_verdict", gate)
    resolved = {"font_size_pt": 10.0, "line_spacing": 1.0, "margin_vertical_in": 0.5, "margin_horizontal_in": 0.5}
    chosen = pipeline._adjust_typography_to_floor({"resume": {}}, resolved, budget=1)
    assert chosen is not None, "the measured layout is always a candidate"
    kept, verdict = chosen
    assert kept["font_size_pt"] == 10.0 and kept["line_spacing"] == 1.0
    assert kept["margin_vertical_in"] == 0.5 and kept["margin_horizontal_in"] == 0.5
    # `_last_adjustment` is recorded by `layout`, which now owns the search.
    assert layout._last_adjustment["reached_target"] is False
    assert verdict["measured_page_count"] == 1, "nothing that spilled is ever chosen"


def test_margins_are_the_last_resort_and_only_widen(monkeypatch):
    """Type and leading first; a wider margin only when they cannot fill it."""

    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    def gate(_document, layout, *, max_pages=1):
        vmar = float(layout["margin_vertical_in"])
        # TYPE AND LEADING ARE DELIBERATELY USELESS HERE, so the only axis that
        # can close the gap is the margin. The target is reachable exactly at
        # the 0.5in permitted maximum and nowhere below it.
        fill = 0.90 if vmar < 0.5 else 0.99
        return {
            "measurement": "rendered", "measurement_supported": True, "within_bounds": True,
            "over_budget": False, "measured_page_count": 1,
            "last_page_fill_ratio": fill, "density_satisfied": fill >= 0.95,
        }

    monkeypatch.setattr(pipeline, "page_verdict", gate)
    monkeypatch.setattr(fill, "page_verdict", gate)
    monkeypatch.setattr(lint, "page_verdict", gate)
    monkeypatch.setattr(planning, "page_verdict", gate)
    monkeypatch.setattr(evidence, "page_verdict", gate)
    monkeypatch.setattr(layout, "page_verdict", gate)
    resolved = {"font_size_pt": 10.0, "line_spacing": 1.0, "margin_vertical_in": 0.3, "margin_horizontal_in": 0.3}
    chosen = pipeline._adjust_typography_to_floor({"resume": {}}, resolved, budget=1)
    layout, verdict = chosen
    assert verdict["last_page_fill_ratio"] >= pipeline.ONE_PAGE_FILL_TARGET
    assert layout["margin_vertical_in"] == 0.5, "the margin is what closed the gap"
    assert layout["margin_vertical_in"] > 0.3, "a margin is never narrowed"


def test_an_underfilled_page_is_expanded_and_never_reruns_the_pipeline():
    """The line-height case, end to end: no rerun, no refusal, the page ships."""

    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    state = _state(_document(roles=2, projects=0))  # 0.8953 measured
    complete_run_node(state)
    runtime = state["runtime"]
    assert runtime.saved.get("status") == "completed"
    assert runtime.latex, "the document is saved, not discarded"
    assert not [event for event in runtime.events if event[1] == "retrying"], (
        "under-fill is no longer a reason to re-run the whole pipeline"
    )
    assert "typography_adjustment" in runtime.artifacts
    assert runtime.saved["result"]["density_satisfied"] is True
    assert not hasattr(pipeline, "UnderfilledRunError")
    assert not hasattr(pipeline, "UnderfilledResumeError")


def test_an_underfilled_page_never_spends_a_second_pipeline_run(monkeypatch):
    """The under-fill retry is gone at the loop that used to enforce it.

    It used to run the whole pipeline twice — every model pass, every call —
    when the first attempt finished short, and fail the run when the second
    attempt was still short. Neither happens now: the graph is invoked exactly
    once and the layout closes the gap, so checkpoints are never cleared for a
    replay that no longer exists.
    """

    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app.schemas import AgentRunCreate

    attempts: list[int] = []
    cleared: list[str] = []

    class _Graph:
        def invoke(self, state):
            attempts.append(1)
            assert "run_attempts" not in state, "there is no retry budget to pass down"
            return state

    monkeypatch.setattr(pipeline, "SessionLocal", lambda: _FakeSession(_FakeRun()))
    monkeypatch.setattr(layout, "SessionLocal", lambda: _FakeSession(_FakeRun()))
    monkeypatch.setattr(pipeline, "resolve_tailoring_prompt", lambda *_a: "")
    monkeypatch.setattr(pipeline, "resolve_risk_notes", lambda *_a: "")
    monkeypatch.setattr(pipeline, "resume_tailoring_graph", _Graph())
    monkeypatch.setattr(pipeline.run_checkpoint, "clear", lambda run_id: cleared.append(run_id) or 0)

    payload = AgentRunCreate(
        base_resume="a base resume", job_description="a posting",
        resume_shape=resume_shape.default_shape(),
    )
    pipeline.run_agentic_resume_workflow("page-aware-run", payload)
    assert attempts == [1], "one pass, never a rerun"
    assert cleared == [], "nothing to replay, so no checkpoint is dropped"


def test_an_underfilled_page_is_never_reported_to_the_reader_as_a_failure(stub_metrics):
    """The user-facing refusal message is gone with the refusal.

    The tailor page renders `run.error` on a failed run, so the absence of a
    failure here IS the display: a document this short now ships with its
    density warning instead of a sentence telling the reader their resume is
    the problem.
    """

    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    stub_metrics(0.55)
    state = _state(_document(roles=2, projects=0))
    complete_run_node(state)
    runtime = state["runtime"]
    assert runtime.saved["status"] == "completed"
    assert "error" not in runtime.saved
    assert runtime.latex, "a short page still produces a document"
    assert not [event for event in runtime.events if event[1] == "failed"]
    assert not hasattr(pipeline, "UNDERFILL_REJECTION_MESSAGE")
    # The layout was still opened up as far as it could go, even though a stub
    # that cannot be moved is the only reason the target was missed.
    report = runtime.artifacts["typography_adjustment"]
    assert report["before_fill"] == pytest.approx(0.55, abs=0.01)
    assert report["after_fill"] is not None
    assert report["reached_target"] is False
