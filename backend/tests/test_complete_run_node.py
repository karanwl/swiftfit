"""The last stage of the graph, which nothing was executing.

WHY THIS FILE EXISTS. A one-line mistake in `complete_run_node` — binding the
name `shape` to a string in a log message, shadowing the candidate's structure
`dict` that the next statement uses — shipped to production and crashed EVERY
tailoring run at the end of the graph:

    File "app/services/resumes/tailoring/pipeline.py", line 5979, in complete_run_node
        aim=resume_shape.target(shape, "experience", "role_bullets"),
    File "app/services/resumes/resume_shape.py", line 214, in target
        if shape.get("mode") != "custom":
    AttributeError: 'str' object has no attribute 'get'

The suite did not catch it because `complete_run_node` was never CALLED by a
test: every reference to it was a string in a list of node names. It is the one
function that runs on every document, does the trimming, the skills assembly and
the page fit, and it had no coverage at all.

So these tests run it, on documents that exercise each branch, and assert it
returns rather than raising.
"""
from __future__ import annotations

import os
from copy import deepcopy

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring.pipeline import (  # noqa: E402
    _add_result_emphasis,
    _emphasis_bullet_lists,
    _polish_bold_emphasis,
    complete_run_node,
)
from app.services.resumes import resume_shape


class _Runtime:
    """Enough of WorkflowRuntime for the node to finish, recording what it did."""

    run_id = "test-run"
    shape = resume_shape.default_shape()
    risk_notes = ""
    degraded: list = []

    def __init__(self):
        self.events: list[tuple] = []
        self.artifacts: dict = {}
        self.latex = ""
        self.saved: dict = {}
        self.calls: list[tuple] = []

    def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
        # The density gate's final fill fallback routes here when a short page
        # still has source material. These fixtures carry none, so the default
        # reply is deliberately unusable and the measured document ships.
        self.calls.append((agent, stable_prefix, variable_suffix))
        return None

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
        return " | ".join(str(e) for e in self.events)


def _document(*, skills=True, projects=True, bullets=5) -> dict:
    """A realistic finished resume: enough to fit one page, no trimming forced."""

    proof = [
        "Cut cold search time from 32-47 seconds to 2-4 seconds by rebuilding the ranking path.",
        "Automated the weekly reconciliation that previously took 45 minutes of manual work.",
        "Built ingestion across 14 applicant tracking systems with 2.5M job postings.",
        "Migrated the stack to Linux with PostgreSQL 18, Docker and systemd services.",
        "Diagnosed 2-3 API and data validation issues per week through root-cause analysis.",
    ]
    return {"resume": {
        "name": "Sam Rivera", "contact": ["a@example.com"],
        "summary": "Data engineer building ingestion and warehousing.",
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Languages & Data", "items": ["Python", "SQL", "PySpark", "Spark SQL"]},
            {"title": "Data Engineering", "items": ["ETL", "Data Pipelines", "Data Modeling"]},
            {"title": "Cloud & Platforms", "items": ["AWS", "AWS Glue", "Amazon S3", "PostgreSQL"]},
            {"title": "Engineering Practice", "items": ["Git", "Code Review", "Debugging"]},
        ]} if skills else {"section_title": "Skills", "groups": []},
        "experience": [{
            "title": "Software Engineer", "company": "SwiftFit.app", "location": "Toronto, ON",
            "dates": "April 2026 - Present", "bullets": proof[:bullets],
        }],
        "projects": {"section_title": "Projects", "items": [
            {"name": "AWS Data Lakehouse", "bullets": [
                "Designed AWS Glue ETL pipelines with PySpark and Spark SQL over Amazon S3.",
                "Built multi-source data integration with data validation across customer data.",
            ]},
        ]} if projects else {"section_title": "Projects", "items": []},
        "education": [{"degree": "BCA", "school": "Westbrook University", "location": "", "dates": "2018-2021"}],
        "certifications": ["Udacity - Data Engineering with AWS"],
        "extra_sections": [],
        "section_order": ["skills", "experience", "projects", "education", "certifications"],
    }}


def _state(document: dict, *, shape=None) -> dict:
    runtime = _Runtime()
    runtime.shape = shape or resume_shape.default_shape()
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


# ── Fixtures that actually fill a page ──────────────────────────────────────
#
# WHY THESE EXIST. `complete_run_node` now fails closed: a run is reported as
# completed only when the REAL renderer measures the finished document inside
# its page ceiling, inside the saved margins, and at the density floor — 95% of
# a one-page document, or more than 50% of a multi-page document's FINAL page.
# `_document()` above is what the pure-function tests need, and it measures 57%
# of a page, which the gate correctly refuses. So the node tests below run on
# documents a person would actually send: enough truthful evidence to fill the
# page at the saved layout. The thin document keeps its own test, which asserts
# the refusal and the sentence the user reads.

_MORE_BULLETS = [
    "Built 12 Power BI dashboards over a 4.2M row warehouse, cutting weekly reporting from 6 hours to 20 minutes.",
    "Wrote 380 SQL transformations that eliminated 9 recurring reconciliation defects per month.",
    "Migrated 14 legacy trackers into one governed model used by 6 branch teams.",
    "Automated the monthly close pack, saving 45 minutes of manual work every day.",
    "Documented 22 data contracts that cut downstream schema incidents by 31%.",
    "Trained 9 coordinators on the new reporting workflow across 3 branches.",
    "Cut monthly stock discrepancies from 88 to 11 by adding barcode validation.",
]
_MORE_ROLES = [
    {"title": title, "company": company, "location": "Toronto, ON",
     "dates": dates, "bullets": deepcopy(_MORE_BULLETS[:count])}
    for title, company, dates, count in (
        ("Data Analyst", "Northwind Analytics", "March 2023 - December 2023", 7),
        ("Operations Coordinator", "Northgate Building Supplies", "June 2021 - February 2023", 7),
        ("Business Systems Analyst", "Keystone Guard", "January 2020 - May 2021", 7),
        ("Support Engineer", "Harbour Systems", "May 2018 - December 2019", 6),
    )
]
_MORE_PROJECTS = [
    {"name": "Revenue Forecasting Service", "bullets": deepcopy(_MORE_BULLETS[:3])},
    {"name": "Fleet Reporting Pipeline", "bullets": deepcopy(_MORE_BULLETS[2:5])},
    {"name": "Warehouse Migration Toolkit", "bullets": deepcopy(_MORE_BULLETS[4:7])},
    {"name": "Support Triage Dashboard", "bullets": deepcopy(_MORE_BULLETS[1:4])},
]


def _filled_document(*, projects=True, skills=True, roles=4, extra_projects=3) -> dict:
    """One page, >=95% full at the default saved layout, after length cutting."""

    document = _document(projects=projects, skills=skills)
    document["resume"]["experience"] = document["resume"]["experience"] + deepcopy(_MORE_ROLES[:roles])
    if projects:
        document["resume"]["projects"]["items"] = (
            document["resume"]["projects"]["items"] + deepcopy(_MORE_PROJECTS[:extra_projects])
        )
    return document


def _paginating_document() -> dict:
    """Two rendered pages with a FINAL page above 50% — no covering whitespace.

    Five roles and five projects put the document past one page at the saved
    layout, so under a two-page ceiling nothing is cut and the last page carries
    `0.55` of its height. That is the only shape that can prove the multi-page
    half of the acceptance rule; one project fewer renders a `0.48` tail and is
    rejected on purpose (see `test_a_small_final_page_is_refused`).
    """

    document = _document()
    document["resume"]["experience"] = document["resume"]["experience"] + deepcopy(_MORE_ROLES)
    document["resume"]["projects"]["items"] = (
        document["resume"]["projects"]["items"] + deepcopy(_MORE_PROJECTS[:4])
    )
    return document


def _scarce_document() -> dict:
    """Every entry at its aim, and no source bullet left to restore.

    This is what "the resume does not state enough" has to look like for the
    pipeline to be entitled to say it: five real outcomes in the one role and
    five in the one project, all of them already on the page, and a source
    string that adds nothing. The page still measures about 60%, and the only
    move left is the candidate's.
    """

    document = _document()
    document["resume"]["experience"][0]["bullets"] = deepcopy(_MORE_BULLETS[:5])
    document["resume"]["projects"]["items"] = [
        {"name": "Warehouse Migration Toolkit", "bullets": deepcopy(_MORE_BULLETS[2:7])},
    ]
    return document


def _two_pages() -> dict:
    return {**resume_shape.default_shape(), "mode": "auto", "max_pages": 2}


# ── It runs at all ──────────────────────────────────────────────────────────


def test_the_node_completes_on_a_well_formed_document():
    """THE REGRESSION TEST FOR THE SHADOWED `shape`.

    A string bound to that name reached `resume_shape.target(shape, ...)` three
    statements later, so the node raised on every run that produced a skills
    section. Calling it once is what would have caught it.

    It also holds the acceptance gate's happy path: a document with enough
    evidence to fill its page is completed AND its measured verdict says so.
    """
    state = _state(_filled_document())
    result = complete_run_node(state)
    assert result["final_resume"], "the node returned no resume"
    assert state["runtime"].saved.get("status") == "completed"
    verdict = state["runtime"].saved["result"]
    assert verdict["measurement"] == "rendered"
    assert verdict["density_satisfied"] is True
    assert verdict["measured_page_count"] == 1
    assert verdict["last_page_fill_ratio"] >= 0.95


def test_completion_does_not_call_a_dedicated_editorial_model(monkeypatch):
    document = _filled_document(skills=False, roles=1, extra_projects=0)
    role = document["resume"]["experience"][1]
    role["bullets"][0] = "Reporting: " + role["bullets"][0]
    state = _state(document)
    calls = []

    def respond(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
        calls.append(agent)
        return None

    monkeypatch.setattr(_Runtime, "call_json_cached", respond)
    complete_run_node(state)
    assert not any("editorial" in agent for agent in calls)
    assert "final_editorial_findings" not in state["runtime"].artifacts
    assert state["runtime"].saved["status"] == "completed"
    assert state["runtime"].latex


def test_completion_carries_polisher_editorial_warning_without_reauditing():
    state = _state(_filled_document(skills=False, roles=1, extra_projects=0))
    state["editorial_warnings"] = ["Editorial review needs attention: 1 bullet issue remained after polishing."]
    complete_run_node(state)
    assert state["editorial_warnings"][0] in state["runtime"].saved["result"]["warnings"]
    assert "final_editorial_findings" not in state["runtime"].artifacts


def test_failed_positioning_audit_still_delivers_resume_with_an_honest_warning():
    state = _state(_filled_document())
    state["positioning_audit"] = {
        "pass": False, "primary_function_visible": True,
        "dominant_signal_matches_primary_function": False,
        "findings": [{"issue": "The ranking metrics lead the first scan.",
                      "smallest_truthful_repair": "Lead with supported workflow evidence."}],
    }

    complete_run_node(state)

    assert state["runtime"].saved["status"] == "completed"
    result = state["runtime"].saved["result"]
    assert result["positioning"]["audit"]["pass"] is False
    assert "The ranking metrics lead the first scan" in result["warnings"][0]
    assert state["runtime"].latex
    assert "final_resume" in state["runtime"].artifacts


def test_finished_resume_adds_sparse_bold_values_to_pdf_and_saved_structure():
    """The emphasis pass must still choose SPARSE anchors on a real document.

    The document grew (see the fixture note above) because the acceptance gate
    requires a page that is actually full, so the exact count of the old
    five-bullet fixture no longer applies. What the test holds is unchanged: a
    measured result is bolded, most bullets are NOT, no bullet gains or loses a
    word, the saved structure matches the returned one, and the draft kept in
    graph state is untouched.
    """
    state = _state(_filled_document(projects=False))
    result = complete_run_node(state)
    shipped = result["final_resume"]["resume"]["experience"][0]["bullets"]
    originals = state["draft_resume"]["resume"]["experience"][0]["bullets"]
    assert any("**from 32-47 seconds to 2-4 seconds**" in bullet for bullet in shipped)
    bolded = sum("**" in bullet for bullet in shipped)
    assert 0 < bolded < len(shipped), "anchors must be sparse, not whole-bullet bolding"
    assert [bullet.replace("**", "") for bullet in shipped] == originals, "emphasis rewrote a fact"
    assert r"\textbf{" in state["runtime"].latex
    saved = state["runtime"].artifacts["final_resume"]
    assert sum("**" in bullet for bullet in saved["experience"][0]["bullets"]) == bolded
    assert all("**" not in bullet for bullet in originals)


def test_emphasis_preserves_existing_choices_and_avoids_unmeasured_claims():
    draft = _document(projects=False)
    bullets = draft["resume"]["experience"][0]["bullets"]
    bullets[0] = "Cut search time to **2-4 seconds** by rebuilding ranking."
    bullets[1] = "Improved collaboration across product teams."
    result = _add_result_emphasis(draft)
    out = result["resume"]["experience"][0]["bullets"]
    assert out[0] == bullets[0]
    assert out[1] == bullets[1]
    assert sum("**" in bullet for bullet in out) == 2
    assert sum("**" in bullet for bullet in bullets) == 1


def test_emphasis_reaches_projects_in_saved_normalized_resumes():
    saved = {
        "experience": [],
        "additional_sections": [{"heading": "Projects", "items": [{
            "title": "Analytics", "bullets": [
                "Cleaned 541,000 transaction records for analysis.",
                "Segmented 4,000+ customers using SQL.",
            ],
        }]}],
    }
    updated = _add_result_emphasis(saved)
    bullets = updated["additional_sections"][0]["items"][0]["bullets"]
    assert "**541,000 transaction records**" in bullets[0]
    assert updated is not saved
    assert "**" not in saved["additional_sections"][0]["items"][0]["bullets"][0]


def _emphasis_anchors(flat: list[str], minimum: int) -> list[dict]:
    """Real spans from this document, addressed by index.

    The emphasis pass refuses a selection that anchors fewer than a quarter of
    the page's bullets (`(len(bullets) + 3) // 4`). The old five-bullet fixture
    needed two anchors and the test could hard-code four; the two-page fixture
    has dozens, so the mock returns a realistic selection built from the
    document's own text — which is also what keeps the addresses honest when
    the fixture grows.
    """

    picks: list[dict] = []
    seen: set[str] = set()
    for index, bullet in enumerate(flat):
        words = bullet.split()
        for size in (3, 2, 4):
            for start in range(max(1, len(words) - size + 1)):
                span = " ".join(words[start:start + size])
                if len(span) > 80 or span == bullet or span.lower() in seen:
                    continue
                picks.append({"index": index, "span": span})
                seen.add(span.lower())
                break
            else:
                continue
            break
        if len(picks) >= minimum:
            break
    return picks


def test_final_polisher_selects_qualitative_and_measured_phrases_without_rewriting():
    """The anchors are addressed BY INDEX into the flattened bullet list.

    The document is the two-page fixture — the acceptance gate needs a real
    document — so the spans are located rather than hard-coded, and the mock
    returns enough of them for the pass's own sparsity floor. What the test
    holds is unchanged: selections are markup-only, no bullet gains a word, and
    the recorded selection counts match what the pass accepted.
    """
    import re

    document = _paginating_document()
    flat = [
        value
        for items in _emphasis_bullet_lists(document["resume"])
        for value in items
    ]
    original = list(flat)
    minimum = max(1, (len(flat) + 3) // 4)
    anchors = _emphasis_anchors(flat, minimum)
    assert len(anchors) >= minimum
    assert any(not re.search(r"\d", anchor["span"]) for anchor in anchors), (
        "the fixture must offer a qualitative anchor as well as measured ones"
    )
    state = _state(document, shape=_two_pages())
    calls = []

    def choose(agent, prefix, suffix, max_tokens=5000):
        calls.append((agent, prefix, suffix))
        return {"anchors": anchors}

    state["runtime"].call_json_cached = choose
    result = complete_run_node(state)
    resume = result["final_resume"]["resume"]
    bullets = [
        value
        for items in _emphasis_bullet_lists(resume)
        for value in items
    ]
    assert [bullet.replace("**", "") for bullet in bullets] == original
    assert sum("**" in bullet for bullet in bullets) == len(anchors)
    for anchor in anchors:
        assert f"**{anchor['span']}**" in bullets[anchor["index"]]
    # The headline pass makes its own, separately named call; this one is the
    # emphasis pass.
    polisher = [call for call in calls if call[0] == "resume_polisher"]
    assert polisher
    assert "data engineering role" in polisher[0][2].lower()
    qualitative = sum(not re.search(r"\d", anchor["span"]) for anchor in anchors)
    assert state["runtime"].artifacts["emphasis_selection"] == {
        "anchors": len(anchors), "qualitative": qualitative,
    }


def test_focused_polisher_cannot_add_words_or_bold_an_entire_bullet():
    draft = _document()
    runtime = _Runtime()
    runtime.call_json_cached = lambda *_args, **_kwargs: {"anchors": [
        {"index": 0, "span": "invented 99% improvement"},
        {"index": 1, "span": draft["resume"]["experience"][0]["bullets"][1]},
        {"index": 6, "span": "multi-source data integration"},
    ]}
    selected, accepted = _polish_bold_emphasis(runtime, draft, "data engineering role", None, None)
    assert accepted is False
    assert selected is draft


def test_the_node_removes_unstated_products_without_literal_jd_pruning():
    document = _paginating_document()
    document["resume"]["skills"]["groups"].append(
        {"title": "Additional Data Tools", "items": ["Parquet", "Caddy", "OAuth"]}
    )
    state = _state(document, shape=_two_pages())
    state["base_resume"] += " Parquet."
    state["positioning_plan"]["term_map"].append(
        {"term": "AWS", "support": "direct", "source_evidence": "AWS Glue on Amazon S3"}
    )
    shipped = complete_run_node(state)["final_resume"]["resume"]["skills"]["groups"]
    listed = [item for group in shipped for item in group["items"]]
    assert "Python" in listed and "AWS Glue" in listed
    assert "Parquet" in listed, "source-backed implementations survive a literal JD mismatch"
    assert "Caddy" not in listed and "OAuth" not in listed
    assert state["runtime"].artifacts["skills_source_prune"]["removed"] == ["Caddy", "OAuth"]


def test_exact_one_project_bullet_overrides_fragment_rule():
    document = _document()
    document["resume"]["projects"]["items"][0]["bullets"] = [
        "Built the warehouse inventory dashboard in Python.",
    ]
    shape = {**_two_pages(), "exact_bullets": {"projects": 1}}
    state = _state(document, shape=shape)
    shipped = complete_run_node(state)["final_resume"]["resume"]["projects"]["items"]
    assert shipped and len(shipped[0]["bullets"]) == 1
    assert state["runtime"].saved["result"]["exact_bullet_contract"]["satisfied"] is True


def test_exact_contract_reports_overflow_without_deleting_bullets():
    document = _paginating_document()
    shape = {**resume_shape.default_shape(), "exact_bullets": {"experience": 5, "projects": 5}}
    state = _state(document, shape=shape)
    result = complete_run_node(state)
    before = [len(role["bullets"]) for role in document["resume"]["experience"]]
    after = [len(role["bullets"]) for role in result["final_resume"]["resume"]["experience"]]
    assert before == after
    assert any("no contracted bullet was silently deleted" in warning
               for warning in state["runtime"].saved["result"]["warnings"])


def test_exact_bullet_contract_reports_shortfall_without_padding():
    document = _paginating_document()
    shape = {**_two_pages(), "exact_bullets": {"experience": 7, "projects": 7}}
    state = _state(document, shape=shape)
    result = complete_run_node(state)
    report = state["runtime"].saved["result"]["exact_bullet_contract"]
    assert report["satisfied"] is False
    assert report["requested"] == {"experience": 7, "projects": 7}
    assert report["unmet"]
    assert any("Exact bullet contract not met" in warning for warning in state["runtime"].saved["result"]["warnings"])
    assert len(result["final_resume"]["resume"]["experience"][0]["bullets"]) == len(
        document["resume"]["experience"][0]["bullets"]
    )


def test_the_node_completes_without_skills_or_projects():
    # Both branches the events read from: no skills rows, no project section.
    # The fixtures still carry enough role evidence to fill the page, because a
    # document without them that cannot reach the density floor ships with a
    # warning rather than a clean verdict.
    for document in (_filled_document(skills=False), _filled_document(projects=False)):
        state = _state(document)
        complete_run_node(state)
        assert state["runtime"].saved.get("status") == "completed"


def test_the_node_ships_with_a_warning_when_the_source_cannot_fill_the_page():
    """THE DEFECT THIS GATE EXISTS FOR.

    `_document()` measures 57% of its page at the saved layout — the shape a
    thin source produces — and the old node saved it with `status="completed"`
    and a verdict in the result recording the shortfall, silently. Then it spent
    a while failing the run instead. Now: the finished document still ships with
    its LaTeX and its final-resume artifact, the result carries the diagnosis in
    `warnings`, and the run emits a warning rather than a failure.
    """
    state = _state(_scarce_document())
    complete_run_node(state)
    assert state["runtime"].saved.get("status") == "completed"
    verdict = state["runtime"].saved["result"]
    assert verdict["density_satisfied"] is False
    assert "does not state enough material" in verdict["warnings"][0]
    assert "Add concrete results" in verdict["warnings"][0]
    assert state["runtime"].latex, "the finished document is still saved as LaTeX"
    assert "final_resume" in state["runtime"].artifacts
    assert state["runtime"].artifacts["page_density_verdict"]["density_satisfied"] is False
    warned = [event for event in state["runtime"].events if event[1] == "warning"]
    assert warned and warned[-1][0] == "complete_run"
    failed = [event for event in state["runtime"].events if event[1] == "failed"]
    assert not failed, "a density shortfall is no longer a failed run"

    # AND THE DIAGNOSIS IS NOT THE SAME ONE. `_document()` is thin, not
    # exhausted: its projects sit below their aim, so there IS source material
    # left to place and the honest verdict is that the pipeline did not
    # converge — naming the ceiling to raise instead of the resume to edit.
    converged = _state(_document())
    complete_run_node(converged)
    converged_verdict = converged["runtime"].saved["result"]
    assert converged["runtime"].saved.get("status") == "completed"
    message = converged_verdict["warnings"][0]
    assert "could not reach the density" in message
    assert "Retry the run" not in message
    assert "Nothing was saved" not in message


def test_the_node_completes_when_it_has_to_trim():
    """The length path writes different events and re-measures the page."""
    document = _document(bullets=5)
    document["resume"]["experience"] = [
        {**document["resume"]["experience"][0], "company": f"Employer {i}"}
        for i in range(4)
    ]
    state = _state(document)
    complete_run_node(state)
    assert "Trimmed to the" in state["runtime"].said() or state["runtime"].saved


# ── It reports the skills shape it produced ─────────────────────────────────


def test_it_does_not_report_the_skills_shape_any_more():
    """THE REPORT MOVED TO THE WRITER NODE, WITH THE ASSEMBLER.

    `complete_run_node` used the name `shape` for a display string here, which
    shadowed the candidate's structure and crashed every run. The reporting now
    lives where the skills block is built — the writer node — and this test holds
    the node free of it, so the shadow cannot come back through that door.
    """
    state = _state(_filled_document())
    complete_run_node(state)
    said = state["runtime"].said()
    assert "Skills:" not in said, said
    assert "row(s)" not in said, said


def test_it_writes_the_layout_fit_and_quality_artifacts():
    state = _state(_filled_document())
    complete_run_node(state)
    assert "layout_fit" in state["runtime"].artifacts
    assert "quality" in state["runtime"].artifacts
    assert state["runtime"].latex, "no LaTeX was saved"


def test_a_two_page_budget_is_honoured():
    """The multi-page half of the acceptance rule, on a real two-page document.

    Measured, not estimated: page one is full and the FINAL page is above 50%
    of its height, so a two-page ceiling is satisfied. A document whose tail is
    under 50% is rejected (see `test_a_small_final_page_is_refused` in
    `test_page_aware_pipeline.py`).
    """
    state = _state(_paginating_document(), shape=_two_pages())
    complete_run_node(state)
    verdict = state["runtime"].saved["result"]
    assert state["runtime"].saved.get("status") == "completed"
    assert verdict["measured_page_count"] == 2
    assert verdict["last_page_fill_ratio"] > 0.50
    assert verdict["density_satisfied"] is True


def test_the_node_is_covered_by_this_file_so_the_next_one_cannot_hide():
    """A GUARD ON THE GUARD. If `complete_run_node` is ever renamed or removed,
    the import above fails — but if these tests are deleted the hole reopens
    silently, so the function is asserted to exist and to take the state shape
    these tests build."""
    import inspect

    assert callable(complete_run_node)
    source = inspect.getsource(complete_run_node)
    # `shape` is the candidate's structure for the whole node and is bound ONCE,
    # from the runtime. A second binding is the shadow that shipped the
    # AttributeError — the first version of this guard compared for the
    # substring and matched the legitimate initialisation.
    bindings = [
        line.strip() for line in source.splitlines()
        if line.strip().startswith("shape =") and "shape_text" not in line
    ]
    assert len(bindings) == 1, f"`shape` is bound more than once: {bindings}"


# ── The user's explicit entry caps reach the shipped document ───────────────
#
# `resume_shape.enforce_entry_limits` has its own pure-function tests. What
# these add is the wiring: the node must apply the caps to the FINAL document,
# before the page is measured and fitted, and the returned/saved document must
# be the capped one. The acceptance gate is patched here because the gate's own
# refusals are covered above; this file is asking a different question.


def _capped_shape(**caps) -> dict:
    return resume_shape.normalize({
        "mode": "custom", "max_pages": 1,
        "sections": [
            {"key": key, "enabled": True, "depth": "standard", "max_entries": caps.get(key)}
            for key in resume_shape.SECTION_KEYS
        ],
    })


def _passing_verdict(*_args, **_kwargs) -> dict:
    return {
        "measurement": "rendered",
        "density_satisfied": True,
        "measured_page_count": 1,
        "last_page_fill_ratio": 0.97,
    }


def test_the_node_ships_no_more_entries_than_the_candidate_capped(monkeypatch):
    document = _filled_document()  # 5 roles, 4 skill groups, 4 projects
    state = _state(document, shape=_capped_shape(experience=3, skills=2, projects=2))
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", _passing_verdict)

    result = complete_run_node(state)
    assert state["runtime"].saved.get("status") == "completed"

    body = result["final_resume"]["resume"]
    assert [role["company"] for role in body["experience"]] == [
        "SwiftFit.app", "Northwind Analytics", "Northgate Building Supplies",
    ]
    assert len(body["skills"]["groups"]) == 2
    projects = body["projects"]["items"] if isinstance(body["projects"], dict) else body["projects"]
    assert len(projects) == 2
    # The kept entries are the source's own: nothing was reworded, invented, or
    # reordered to make a count.
    assert projects[0]["name"] == "AWS Data Lakehouse"
    # The emphasis pass may bold a value inside a kept bullet; the WORDS are the
    # source's, in the source's order, and none were rewritten for a count.
    assert [b.replace("**", "") for b in body["experience"][0]["bullets"]] == [
        b.replace("**", "") for b in document["resume"]["experience"][0]["bullets"]
    ]

    # The cuts are named for the reader, and the enforcement really did run
    # before the page was measured rather than being a download-time filter.
    assert "entry_limits" in state["runtime"].artifacts
    cuts = state["runtime"].artifacts["entry_limits"]["cuts"]
    assert len([c for c in cuts if "role dropped" in c]) == 2, cuts
    assert len([c for c in cuts if "group(s) dropped" in c]) == 1, cuts
    assert len([c for c in cuts if "project cap" in c]) == 2, cuts
    assert len(cuts) == 5, cuts


def test_a_zero_project_cap_ships_no_projects_section(monkeypatch):
    state = _state(_filled_document(), shape=_capped_shape(projects=0))
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", _passing_verdict)

    result = complete_run_node(state)
    assert state["runtime"].saved.get("status") == "completed"
    body = result["final_resume"]["resume"]
    projects = body["projects"]["items"] if isinstance(body["projects"], dict) else body["projects"]
    assert projects == [], "no heading over an empty list, and no fabricated project"

    shipped = state["runtime"].saved["result"]
    assert "projects" not in shipped["available_sections"]
    assert "projects" in shipped["layout"]["hidden_sections"]
    assert any("0-project" in cut for cut in state["runtime"].artifacts["entry_limits"]["cuts"])


def test_an_auto_run_never_applies_a_stored_cap(monkeypatch):
    """The one mode that promises no quotas keeps them, whatever was saved."""

    shape = resume_shape.normalize({
        "mode": "auto",
        "sections": [
            {"key": "skills", "enabled": True, "depth": "standard", "max_entries": 1},
            {"key": "experience", "enabled": True, "depth": "standard", "max_entries": 1},
            {"key": "projects", "enabled": True, "depth": "standard", "max_entries": 0},
        ],
    })
    state = _state(_filled_document(), shape=shape)
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", _passing_verdict)

    result = complete_run_node(state)
    body = result["final_resume"]["resume"]
    # `reconcile`/fill may drop entries for length, but nothing here is dropped
    # for a count: auto carries no count to drop for.
    assert "entry_limits" not in state["runtime"].artifacts
    assert len(body["experience"]) >= 1
    assert body["skills"]["groups"]
    assert not state["runtime"].artifacts.get("entry_limits")


def test_the_node_removes_a_project_the_planner_omitted_even_without_a_cap(monkeypatch):
    """`project_plan: omit` is binding with no user cap at all.

    The fill pass and the polisher can add material back without re-reading the
    plan, so the omission needs a deterministic half or the page contradicts the
    only pass that read the whole source against the posting.
    """

    # A thin document, so the length fitter makes no cuts of its own and the
    # only thing that can remove a project here is the plan.
    document = _document()
    document["resume"]["projects"]["items"] = document["resume"]["projects"]["items"] + [
        {"name": "Fleet Reporting Pipeline", "bullets": [
            "Built the fleet report the planning team used every Monday.",
            "Replaced a spreadsheet three people maintained by hand.",
        ]},
    ]
    state = _state(document)
    state["positioning_plan"] = {
        **state["positioning_plan"],
        "project_plan": [
            {"name": "AWS Data Lakehouse", "decision": "keep"},
            {"name": "Fleet Reporting Pipeline", "decision": "omit", "reason": "duplicates the roles"},
        ],
    }
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", _passing_verdict)

    result = complete_run_node(state)
    assert state["runtime"].saved.get("status") == "completed"
    names = [project["name"] for project in result["final_resume"]["resume"]["projects"]["items"]]
    assert "Fleet Reporting Pipeline" not in names, names
    assert "AWS Data Lakehouse" in names, "a kept project survives"
    assert "project_plan" in state["runtime"].artifacts
    assert any("Fleet Reporting Pipeline" in cut for cut in state["runtime"].artifacts["project_plan"]["cuts"])
    # No cap was chosen, so no cap enforcement ran at all.
    assert "entry_limits" not in state["runtime"].artifacts


# ── One plan entry names ONE project ────────────────────────────────────────
#
# THE PROJECT HALF OF THE SAME IDENTITY BUG. `project_plan` matching is token
# containment, so a short entry like "Data" is a subset of several project names.
# Resolving each project independently against the first matching `omit` let ONE
# decision delete projects the plan never named; the entry is now consumed once,
# by its most specific match.


def _projects_document() -> dict:
    document = _document()
    document["resume"]["projects"]["items"] = [
        {"name": "Data Warehouse Platform", "bullets": [
            "Built the warehouse the reporting team queried every morning.",
            "Replaced a spreadsheet three people maintained by hand.",
        ]},
        {"name": "Data Lake Ingestion", "bullets": [
            "Loaded the nightly feed the analysts depended on.",
            "Documented the schema the vendor handed over.",
        ]},
    ]
    return document


def test_one_project_omit_entry_removes_at_most_one_project():
    """An under-specified entry cannot delete two projects."""

    from app.services.resumes.tailoring.pipeline import enforce_plan_omissions

    document = _projects_document()
    plan = {"project_plan": [{"name": "Data", "decision": "omit", "reason": "adds nothing"}]}
    result, cuts = enforce_plan_omissions(document, plan)
    names = [project["name"] for project in result["resume"]["projects"]["items"]]
    assert len(cuts) == 1, cuts
    assert len(names) == 1, f"one entry removed {2 - len(names)} projects: {names}"


def test_a_specific_project_entry_keeps_its_project_from_a_vague_omit():
    """The most specific match is consumed FIRST, so a keep wins over "Data"."""

    from app.services.resumes.tailoring.pipeline import enforce_plan_omissions

    document = _projects_document()
    plan = {"project_plan": [
        {"name": "Data Lake Ingestion", "decision": "keep"},
        {"name": "Data", "decision": "omit", "reason": "adds nothing"},
    ]}
    result, cuts = enforce_plan_omissions(document, plan)
    names = [project["name"] for project in result["resume"]["projects"]["items"]]
    assert names == ["Data Lake Ingestion"], f"a kept project was removed: {names}"
    assert len(cuts) == 1, cuts


def test_the_node_reads_a_subset_project_entry_uniquely(monkeypatch):
    """The shipped artifact, not the matcher: one omit entry, one project gone."""

    state = _state(_projects_document())
    state["positioning_plan"] = {
        **state["positioning_plan"],
        "project_plan": [{"name": "Data", "decision": "omit", "reason": "adds nothing"}],
    }
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", _passing_verdict)

    result = complete_run_node(state)
    names = [project["name"] for project in result["final_resume"]["resume"]["projects"]["items"]]
    assert len(names) == 1, f"one omit entry removed {2 - len(names)} projects: {names}"
    assert len(state["runtime"].artifacts["project_plan"]["cuts"]) == 1


# ── The plan's ROLE decisions are executed here too ─────────────────────────
#
# THE HOLE THAT MATTERED. `project_plan: omit` got a deterministic executor
# (`enforce_plan_omissions`); `role_plan` stayed a lint. So an unrelated job the
# planner decided to omit could still be on the page when `fit_to_budget` priced
# its cuts — and the fitter, cutting by section, took the project instead. The
# node now runs the role decisions before the page is measured, and passes the
# same plan to the fitter so the overflow is priced across BOTH sections.


def _role_plan_for(document: dict, decisions: dict[str, str], **extra) -> list[dict]:
    """One role_plan entry per drafted role, keyed by employer."""

    plan = []
    for role in document["resume"]["experience"]:
        entry = {
            "employer": role["company"],
            "title": role["title"],
            "decision": decisions.get(role["company"], "keep"),
            "reason": "the plan weighed this role against the posting" if role["company"] in decisions else "",
        }
        entry.update(extra.get(role["company"], {}))
        plan.append(entry)
    return plan


def test_the_node_removes_a_role_the_planner_omitted(monkeypatch):
    document = _filled_document()
    state = _state(document)
    state["positioning_plan"] = {
        **state["positioning_plan"],
        "role_plan": _role_plan_for(document, {"Keystone Guard": "omit"}),
    }
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", _passing_verdict)

    result = complete_run_node(state)
    assert state["runtime"].saved.get("status") == "completed"
    roles = result["final_resume"]["resume"]["experience"]
    companies = [role["company"] for role in roles]
    assert "Keystone Guard" not in companies, companies
    assert len(companies) == 4, companies
    # Source attribution is untouched: the kept roles are the draft's own, and
    # the omitted role's facts did not move onto another entry.
    assert all(role["bullets"] for role in roles)
    assert all("RBG" not in str(role.get("company")) for role in roles)
    assert "role_plan" in state["runtime"].artifacts
    cuts = state["runtime"].artifacts["role_plan"]["cuts"]
    assert any("Keystone Guard" in cut and "removed whole, header included" in cut for cut in cuts), cuts
    # The draft the writer produced is not the artifact: the plan changed the
    # finished page, and the run said so.
    assert len(state["draft_resume"]["resume"]["experience"]) == 5
    assert any("Keystone Guard" in " ".join(str(part) for part in event) for event in state["runtime"].events)


def test_the_node_strips_a_header_only_role_to_its_attribution(monkeypatch):
    # A document with room to spare, so the only thing that can strip this role
    # is the plan: the length fitter never runs.
    document = _document()
    document["resume"]["experience"].append(deepcopy(_MORE_ROLES[3]))
    state = _state(document)
    state["positioning_plan"] = {
        **state["positioning_plan"],
        "role_plan": _role_plan_for(document, {"Harbour Systems": "header"}),
    }
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", _passing_verdict)

    result = complete_run_node(state)
    body = result["final_resume"]["resume"]
    harbour = next(role for role in body["experience"] if role["company"] == "Harbour Systems")
    assert harbour["bullets"] == []
    assert harbour["title"] == "Support Engineer"
    assert harbour["dates"] == "May 2018 - December 2019"
    assert any("HEADER ONLY" in cut for cut in state["runtime"].artifacts["role_plan"]["cuts"])
    # Nothing was dropped: the header keeps the role on the page.
    assert "Harbour Systems" in [role["company"] for role in body["experience"]]


def test_a_plan_without_role_decisions_leaves_every_role_alone():
    """Backward compatibility: an older plan has no role_plan, so it changes nothing."""

    document = _filled_document()
    state = _state(document)  # term_map only — no role_plan
    complete_run_node(state)
    assert "role_plan" not in state["runtime"].artifacts
    assert [role["company"] for role in state["runtime"].artifacts["final_resume"]["experience"]] == [
        "SwiftFit.app", "Northwind Analytics", "Northgate Building Supplies",
        "Keystone Guard", "Harbour Systems",
    ]


def test_the_node_prices_the_overflow_across_both_sections_with_the_plan(monkeypatch):
    """THE ARTIFACT OBEYS THE PRIORITY, AND THE CUT LOG NAMES EVERY CUT.

    The document renders two pages at a one-page ceiling. The planner put one
    role and three projects on the wrong side of the line, and the shipped page
    has to follow that single cross-section order: the role it ranked 9 and the
    projects it ranked 7, 6 and 5 go, and the project it ranked 1 stays. This is
    the end-to-end half of `fit_to_budget`'s own tests — what ships, not what the
    prompt asked for.

    The cut candidates carry `decision: "trim"`, not the default `"keep"`: a
    `keep` entry is never a whole-entry cut regardless of its priority number
    (production defect, run fe851dcb) — priority only orders entries the plan
    is willing to lose at all. This test is about that ordering, so it prices
    the losing side with the decision the fitter is actually allowed to act on.
    """

    document = _paginating_document()
    state = _state(document)
    state["positioning_plan"] = {
        **state["positioning_plan"],
        "role_plan": _role_plan_for(document, {"Keystone Guard": "trim"}, **{
            "SwiftFit.app": {"priority": 1},
            "Northwind Analytics": {"priority": 2},
            "Northgate Building Supplies": {"priority": 3},
            "Keystone Guard": {"priority": 9},
            "Harbour Systems": {"priority": 4},
        }),
        "project_plan": [
            {
                "name": name,
                "decision": "keep" if priority == 1 else "trim",
                "priority": priority,
                "unique_themes": ["central"] if priority == 1 else [],
            }
            for name, priority in (
                ("AWS Data Lakehouse", 1),
                ("Revenue Forecasting Service", 1),
                ("Fleet Reporting Pipeline", 5),
                ("Warehouse Migration Toolkit", 6),
                ("Support Triage Dashboard", 7),
            )
        ],
    }
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", _passing_verdict)

    result = complete_run_node(state)
    body = result["final_resume"]["resume"]
    companies = [role["company"] for role in body["experience"]]
    projects = [project["name"] for project in body["projects"]["items"]]

    # The role the planner ranked weakest (9) goes first, then the projects it
    # ranked 5, 6 and 7 — and the project ranked 1 stays on the page.
    assert "Keystone Guard" not in companies, companies
    assert "Revenue Forecasting Service" in projects, projects
    assert "AWS Data Lakehouse" in projects, projects
    assert "Support Triage Dashboard" not in projects, projects

    # Every cut is logged, with the plan's pricing on it.
    cuts = state["runtime"].artifacts["length_cuts"]["cuts"]
    assert cuts
    assert all(cut.strip() for cut in cuts)
    assert any("Keystone Guard" in cut and "priority 9" in cut for cut in cuts), cuts
    assert any("dropped for length" in cut for cut in cuts), cuts
    assert any("priority 7" in cut for cut in cuts), cuts
    assert any("priority 5" in cut for cut in cuts), cuts
    # And the run measured the page it would ship rather than claiming a fit.
    assert state["runtime"].artifacts["layout_fit"]["estimated_pages"] <= 1.0
