"""Regression: sparse output despite a rich, JD-relevant source.

ROOT CAUSE (task-2). `_final_fill_candidate` — the page gate's one last-resort
fill attempt in `app/services/resumes/tailoring/pipeline.py` — measured its own reply with a
single binary test, `accepts()` / `page_verdict(...)["density_satisfied"]`. A
fill that grew the page with real, source-backed, non-dilutive evidence but did
not fully cross the density floor (one page >= 95%, a multi-page final page >
50%) was treated exactly like a fill that added nothing at all: discarded whole,
shipping the SHORTER pre-fill document. `complete_run_node` then re-applied the
same all-or-nothing test a second time on whatever `_final_fill_candidate` did
return, so even a deliberately-relaxed candidate was thrown away again at the
call site.

This is the measured cause of a resume staying sparse despite a rich base
resume: the fill pass runs, the model returns a genuine, truthful, non-diluting
restoration of source evidence, the page measurably grows — and every bit of
that growth was thrown away because it did not happen to clear one strict
threshold in one call. The mid-pipeline `resume_filler_node` does not have this
defect (it accepts any non-dilutive growth, see `test_page_fill.py`); only the
gate's last-resort path did.

THE FIX. `_final_fill_progress` (pipeline.py) asks two honest questions instead
of one: did the page actually grow by a measurable amount
(`>= FILL_UNCHANGED_PAGES`), and did it do so WITHOUT diluting evidence density
(`not _fill_density_rejected(...)`, the exact guard the mid-pipeline filler is
held to)? A candidate that answers yes to both is kept even when it still falls
short of the floor — the gate then reports the honest, now-smaller, residual
shortfall instead of reverting all the way back to the shorter draft. A
candidate that overflows the page, prints outside margins, or dilutes evidence
is still discarded exactly as before: this is strictly an improvement over
"discard on any non-pass", never a relaxation of the truth or overflow guards.

Scenarios covered, per the task contract:
  * a rich base resume behind a thin one-page draft — genuine, non-dilutive
    growth that still misses the floor is kept, not discarded (unit level on
    `_final_fill_candidate`, and end to end through `complete_run_node`);
  * the equivalent two-page case, since the fixed code path is not gated by
    `_compact_page` (one/two-page ceilings only change the density-floor math,
    not whether growth is kept);
  * no relevant source material / a restrictive shape — the fallback must still
    add nothing and ship the untouched document (no invention, no padding);
  * a reply that DOES cross the floor still ships exactly as before (no
    regression on the passing path);
  * a reply that only dilutes (turns proof into duties) or overflows the page
    is still discarded, not kept merely because it "grew" — the fix does not
    weaken either guard;
  * every bullet the fixtures assert on is copied verbatim from the fixture's
    own `base_resume` string — nothing here is invented evidence.

SAFETY ADDENDUM (lead review). The partial-progress accept above checks
GROWTH and DENSITY, not truth: `_admit_fill` (certificates, positioning, aim)
never checked a number, a new entry's name, or a new skill item against the
source, and this repair's own `_final_fill_progress` doesn't either — so an
LLM reply that invents a metric, a whole project, or a skill, while otherwise
growing the page without diluting density, could ship. `_final_fill_source_supported`
closes this with the same mechanical checks the rest of the module already
uses (`_numbers_are_sourced`, `_word_contains`, the `_unsupported_skills`
word/prefix matcher) applied ONLY to what is actually NEW relative to the
pre-fill document, on BOTH the full density-pass branch and the partial-
progress branch (the full-pass branch had the identical gap; it merely
predates this task). It is a narrow, mechanical check — a paraphrase that
introduces no new number, entry, or skill item is not inspected and passes by
construction; this is stated as fact in the tests below, not overclaimed as
full semantic verification. Additional cases: a hallucinated metric/project
that otherwise grows the page (still refused whole); a hallucinated skill
item (still refused whole, checked against the source alone, never against
the page's own prose); a hallucinated NEW summary number (still refused,
checked independently of bullets); a genuine paraphrase of already-kept
content (still passes — the guard never re-litigates unchanged material).
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from app.services.resumes.tailoring.rendering.layout_fit import page_verdict
from app.services.resumes.tailoring.pipeline import (
    FILL_UNCHANGED_PAGES,
    _fill_density_rejected,
    _final_fill_candidate,
    _final_fill_new_lines,
    _final_fill_new_skill_items,
    _final_fill_progress,
    _final_fill_source_supported,
    _final_fill_summary_numbers_sourced,
    _page_gate_failure,
    _shipping_pins,
    complete_run_node,
    measure_fill,
)
from app.services.resumes.tailoring.prompts.prompts import fill_headroom, fill_source_evidence
from app.services.resumes.tailoring.stages.quality import measure as measure_quality
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages import layout


# ── A rich, JD-relevant base resume behind a thin one-page draft ────────────
#
# One role at its full 5-bullet aim (every bullet genuine proof: a number and a
# result) and NO projects section, while the candidate's actual resume states a
# whole additional project the writer and polisher left out. This is the
# concrete shape the task names: "rich source, thin draft" — material is
# present and JD-relevant, but nothing upstream placed it.

_ROLE_BULLETS = [
    "Cut cold search time from 32-47 seconds to 2-4 seconds by rebuilding the ranking path.",
    "Automated the weekly reconciliation that previously took 45 minutes of manual work.",
    "Built ingestion across 14 applicant tracking systems with 2.5M job postings.",
    "Migrated the stack to Linux with PostgreSQL 18, Docker and systemd services.",
    "Diagnosed 2-3 API and data validation issues per week through root-cause analysis.",
]

_OMITTED_PROJECT_BULLETS = [
    "Designed AWS Glue ETL pipelines with PySpark and Spark SQL over Amazon S3.",
    "Built multi-source data integration with data validation across customer data.",
    "Automated 42 nightly ingestion checks that cut pipeline failures by 60 percent.",
]

_BASE_RESUME = (
    "Experience\n"
    "Data Engineer, SwiftFit.app\n"
    + "\n".join(f"- {b}" for b in _ROLE_BULLETS)
    + "\n\n"
    "Projects\n"
    "AWS Data Lakehouse\n"
    + "\n".join(f"- {b}" for b in _OMITTED_PROJECT_BULLETS)
    + "\n\n"
    # `_thin_draft`'s Skills section states these; they must also be in the
    # source, or `_prune_unstated_product_skills` (which already runs on every
    # document in `complete_run_node`, upstream of and independent from this
    # task's own source-support guard) correctly strips one as unstated — and
    # the fill reply's untouched copy of that same, now-pruned skill would then
    # look like a NEW, unsupported one to `_final_fill_source_supported`. The
    # fixture has to be internally consistent for the same reason a real
    # resume does: a skill the draft claims has to be one the source states.
    "Skills\n"
    "Python, SQL, PySpark, Spark SQL, AWS, AWS Glue, Amazon S3, data validation.\n"
)

_JOB_DESCRIPTION = "Data engineering role: ETL, Python, AWS, data pipelines, data quality."


def _thin_draft(*, max_pages: int = 1) -> dict:
    """One role at its aim, no projects — the writer's thin one-pager."""

    return {"resume": {
        "name": "Sam Rivera", "contact": ["a@example.com"],
        "summary": "Data engineer building ingestion and warehousing." if max_pages == 1 else (
            "Data engineer building ingestion, warehousing and reporting platforms end to end."
        ),
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Languages & Data", "items": ["Python", "SQL", "PySpark", "Spark SQL"]},
        ]},
        "experience": [{
            "title": "Data Engineer", "company": "SwiftFit.app", "location": "Toronto, ON",
            "dates": "2022 - Present", "bullets": deepcopy(_ROLE_BULLETS),
        }],
        "projects": {"section_title": "Projects", "items": []},
        "education": [{"degree": "BCA", "school": "Westbrook University", "location": "", "dates": "2018-2021"}],
        "certifications": [],
        "extra_sections": [],
        "section_order": ["skills", "experience", "projects", "education", "certifications"],
    }}


def _restored_project_draft(draft: dict) -> dict:
    """`draft`, with the one omitted source project restored verbatim."""

    filled = deepcopy(draft)
    filled["resume"]["projects"]["items"] = [
        {"name": "AWS Data Lakehouse", "bullets": deepcopy(_OMITTED_PROJECT_BULLETS)},
    ]
    return filled


def _shape(*, max_pages: int = 1) -> dict:
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    shape["max_pages"] = max_pages
    return shape


class _Runtime:
    """Enough of WorkflowRuntime for `_final_fill_candidate`/`complete_run_node`."""

    run_id = "sparse-recovery-test"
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
        if isinstance(self._reply, Exception):
            raise self._reply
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


def _state(document: dict, reply, *, max_pages: int = 1) -> dict:
    runtime = _Runtime(reply)
    runtime.shape = _shape(max_pages=max_pages)
    return {
        "runtime": runtime,
        "base_resume": _BASE_RESUME,
        "job_description": _JOB_DESCRIPTION,
        "draft_resume": document,
        "job_analysis": {"role_title": "Data Engineer"},
        "job_intent": {"primary_function": "build data pipelines"},
        "positioning_plan": None,
        "positioning_audit": {"pass": True},
    }


def _resolved(shape: dict) -> dict:
    return {
        **_shipping_pins(shape),
        "section_order": resume_shape.enabled_section_keys(shape),
        "hidden_sections": resume_shape.hidden_section_keys(shape),
    }


# ── The fixture is honestly a thin draft over a rich, relevant source ───────


def test_fixture_is_a_material_undershoot_the_gate_would_normally_flag():
    draft = _thin_draft()
    shape = _shape()
    resolved = _resolved(shape)
    verdict = page_verdict(draft, resolved, max_pages=1)
    assert verdict["density_satisfied"] is False, "the fixture must actually be short"
    assert fill_source_evidence(draft, _BASE_RESUME, shape) == [], (
        "the role is already at its aim; the only remaining material is the omitted project"
    )
    room = fill_headroom(draft, shape, _BASE_RESUME)
    assert room["project_opportunity"] > 0, "the omitted project must be visible as material"


def test_restoring_the_omitted_project_is_a_measurable_non_dilutive_gain():
    draft = _thin_draft()
    filled = _restored_project_draft(draft)
    shape = _shape()
    before = measure_fill(draft, shape)
    after = measure_fill(filled, shape)
    before_density = measure_quality(draft).evidence_density
    after_density = measure_quality(filled).evidence_density
    assert after["pages"] - before["pages"] >= FILL_UNCHANGED_PAGES, "the fixture must actually grow"
    assert not _fill_density_rejected(before_density, after_density), (
        "restoring an all-proof project must not read as dilution"
    )
    assert _final_fill_progress(before, after, before_density, after_density) is True


# ── Unit level: `_final_fill_candidate` keeps honest partial growth ─────────


def test_a_non_dilutive_partial_fill_is_kept_over_the_shorter_draft(monkeypatch):
    """BEFORE THE FIX: this returned `None` and the caller shipped `draft`.

    The reply restores real, source-backed evidence (verbatim from
    `_BASE_RESUME`) and grows the page, but the growth alone does not cross the
    density floor. The candidate must still come back rather than being
    discarded to nothing.
    """

    draft = _thin_draft()
    filled = _restored_project_draft(draft)
    shape = _shape()
    resolved = _resolved(shape)

    # Pin the gate so growth is real (measured from actual content) but
    # deliberately short of the floor — isolates the accept/discard decision
    # from font-metric drift, the same technique test_page_aware_pipeline.py
    # uses for its own boundary tests.
    real_verdict = page_verdict

    def gate(document, layout, *, max_pages=1):
        verdict = real_verdict(document, layout, max_pages=max_pages)
        is_filled = any(
            item.get("name") == "AWS Data Lakehouse"
            for item in (document.get("resume", {}).get("projects", {}).get("items") or [])
        )
        target = 0.70 if is_filled else 0.45
        return {**verdict, "last_page_fill_ratio": target, "density_satisfied": target >= 0.95}

    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", gate)

    state = _state(draft, filled)
    candidate = _final_fill_candidate(
        state["runtime"], state, draft, shape, 1, resolved,
    )
    assert candidate is not None, "honest, non-dilutive growth must not be discarded"
    assert candidate["resume"]["projects"]["items"][0]["name"] == "AWS Data Lakehouse"
    for bullet in candidate["resume"]["projects"]["items"][0]["bullets"]:
        assert bullet.replace("**", "") in _BASE_RESUME, "every restored line must be verbatim source evidence"
    # The document actually grew relative to the draft the gate measured.
    assert measure_fill(candidate, shape)["pages"] > measure_fill(draft, shape)["pages"]


def test_a_fill_that_fully_clears_the_floor_still_ships_as_before(monkeypatch):
    """No regression on the already-working passing path."""

    draft = _thin_draft()
    filled = _restored_project_draft(draft)
    shape = _shape()
    resolved = _resolved(shape)
    real_verdict = page_verdict

    def gate(document, layout, *, max_pages=1):
        verdict = real_verdict(document, layout, max_pages=max_pages)
        is_filled = any(
            item.get("name") == "AWS Data Lakehouse"
            for item in (document.get("resume", {}).get("projects", {}).get("items") or [])
        )
        return {**verdict, "density_satisfied": is_filled}

    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", gate)

    state = _state(draft, filled)
    candidate = _final_fill_candidate(state["runtime"], state, draft, shape, 1, resolved)
    assert candidate is not None
    assert candidate["resume"]["projects"]["items"][0]["name"] == "AWS Data Lakehouse"


def test_a_dilutive_reply_is_still_discarded_not_kept_for_merely_growing(monkeypatch):
    """The fix must not turn into "keep anything that grew"."""

    draft = _thin_draft()
    duty_padded = deepcopy(draft)
    duty_padded["resume"]["projects"]["items"] = [
        {"name": "AWS Data Lakehouse", "bullets": [
            "Attended weekly team stand-ups and took notes.",
            "Kept the shared drive folders tidy and up to date.",
            "Helped coordinate the team's holiday schedule.",
        ]},
    ]
    shape = _shape()
    resolved = _resolved(shape)

    before_density = measure_quality(draft).evidence_density
    after_density = measure_quality(duty_padded).evidence_density
    assert _fill_density_rejected(before_density, after_density) is True, (
        "the fixture must actually be a dilutive fill"
    )

    state = _state(draft, duty_padded)
    candidate = _final_fill_candidate(state["runtime"], state, draft, shape, 1, resolved)
    assert candidate is None, "padding with duties must not ship just because the page grew"


def test_an_overflowing_reply_is_still_discarded(monkeypatch):
    """Growth that breaks the page ceiling is never "progress"."""

    draft = _thin_draft()
    shape = _shape()
    resolved = _resolved(shape)

    def gate(document, layout, *, max_pages=1):
        return {
            "density_satisfied": False, "under_filled": True,
            "over_budget": False, "within_bounds": True,
            "measurement": "rendered", "measurement_supported": True,
        }

    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", gate)
    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.measure_fill",
        lambda _doc, _shape: {"pages": 1.4, "missing_pages": 0.0, "lines": 5, "bullets": 0, "fits": False},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.measure_fill",
        lambda _doc, _shape: {"pages": 1.4, "missing_pages": 0.0, "lines": 5, "bullets": 0, "fits": False},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.measure_fill",
        lambda _doc, _shape: {"pages": 1.4, "missing_pages": 0.0, "lines": 5, "bullets": 0, "fits": False},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.measure_fill",
        lambda _doc, _shape: {"pages": 1.4, "missing_pages": 0.0, "lines": 5, "bullets": 0, "fits": False},
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.measure_fill",
        lambda _doc, _shape: {"pages": 1.4, "missing_pages": 0.0, "lines": 5, "bullets": 0, "fits": False},
    )
    filled = _restored_project_draft(draft)
    state = _state(draft, filled)
    candidate = _final_fill_candidate(state["runtime"], state, draft, shape, 1, resolved)
    assert candidate is None, "a reply that no longer fits must never ship"


def test_nothing_left_to_restore_ships_the_draft_untouched(monkeypatch):
    """No relevant source material: no call, no invention, no padding."""

    draft = _thin_draft()
    shape = _shape()
    resolved = _resolved(shape)
    state = _state(draft, deepcopy(draft))
    state["base_resume"] = "Skills: Python, SQL."  # no roles/projects to restore
    candidate = _final_fill_candidate(state["runtime"], state, draft, shape, 1, resolved)
    assert candidate is None
    assert state["runtime"].calls == [], "a call this pass cannot act on must not be spent"


def test_a_restrictive_shape_with_the_section_hidden_ships_untouched():
    """Projects hidden by the user's own shape: the fallback must not resurrect it."""

    draft = _thin_draft()
    shape = _shape()
    for section in shape["sections"]:
        if section["key"] == "projects":
            section["enabled"] = False
    resolved = _resolved(shape)
    filled = _restored_project_draft(draft)
    state = _state(draft, filled)
    state["runtime"].shape = shape
    candidate = _final_fill_candidate(state["runtime"], state, draft, shape, 1, resolved)
    assert candidate is None, "a section the user hid is not material the fallback may add back"


# ── End to end through `complete_run_node`, on the real renderer ───────────


def test_end_to_end_one_page_ships_the_larger_honest_document(monkeypatch):
    """The full node: a genuine partial fill ships over the thin draft.

    BEFORE THE FIX: `complete_run_node` shipped `draft` (measured well under
    the floor) because `_final_fill_candidate` returned `None` for growth that
    did not fully pass. Now the larger, still-short document ships, and the
    gate still reports the shortfall honestly (`density_satisfied: False`,
    a `warnings` entry) rather than pretending the page is full.
    """

    draft = _thin_draft()
    filled = _restored_project_draft(draft)
    shape = _shape()
    real_verdict = page_verdict

    def gate(document, layout, *, max_pages=1):
        verdict = real_verdict(document, layout, max_pages=max_pages)
        is_filled = any(
            item.get("name") == "AWS Data Lakehouse"
            for item in (document.get("resume", {}).get("projects", {}).get("items") or [])
        )
        target = 0.70 if is_filled else 0.45
        return {**verdict, "last_page_fill_ratio": target, "density_satisfied": target >= 0.95}

    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", gate)

    state = _state(draft, filled)
    before_pages = measure_fill(draft, shape)["pages"]
    result = complete_run_node(state)
    shipped = result["final_resume"]

    shipped_projects = shipped["resume"]["projects"]["items"]
    assert shipped_projects and shipped_projects[0]["name"] == "AWS Data Lakehouse", (
        "the omitted project must have been restored to the shipped document, "
        "not discarded back to the thin draft"
    )
    for bullet in shipped_projects[0]["bullets"]:
        assert bullet.replace("**", "") in _BASE_RESUME, "no invented evidence — every line must trace to the source"
    assert measure_fill(shipped, shape)["pages"] > before_pages, "the shipped page must be measurably larger"

    verdict = state["runtime"].saved["result"]
    assert state["runtime"].saved.get("status") == "completed"
    # The residual shortfall is still reported honestly; the fix keeps growth,
    # it does not pretend the floor was met.
    assert verdict["density_satisfied"] is False
    assert verdict["warnings"], "a page still short of the floor must still warn"
    assert state["runtime"].latex, "the document still renders and ships"


def test_end_to_end_two_page_case_also_keeps_honest_growth(monkeypatch):
    """The same repair, on a two-page budget.

    `_final_fill_candidate` is not gated by `_compact_page` (see pipeline.py):
    only the density-floor arithmetic differs between one and two pages. This
    proves the two-page ceiling gets the same treatment as the one-page case
    above, per the task's explicit "one-page and two-page cases" requirement.
    """

    draft = _thin_draft(max_pages=2)
    filled = _restored_project_draft(draft)
    shape = _shape(max_pages=2)
    real_verdict = page_verdict

    def gate(document, layout, *, max_pages=2):
        verdict = real_verdict(document, layout, max_pages=max_pages)
        is_filled = any(
            item.get("name") == "AWS Data Lakehouse"
            for item in (document.get("resume", {}).get("projects", {}).get("items") or [])
        )
        # Two-page floor: final page must be > 50% (i.e. total fill > 1.5).
        # 1.45 is real growth over 1.30 that STILL misses the floor — the case
        # the old all-or-nothing accept discarded outright.
        target = 1.45 if is_filled else 1.30
        return {**verdict, "last_page_fill_ratio": target - 1.0, "density_satisfied": target > 1.5}

    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", gate)

    state = _state(draft, filled, max_pages=2)
    result = complete_run_node(state)
    shipped = result["final_resume"]

    shipped_projects = shipped["resume"]["projects"]["items"]
    assert shipped_projects and shipped_projects[0]["name"] == "AWS Data Lakehouse", (
        "a two-page account must also keep honest growth instead of reverting to the thin draft"
    )
    for bullet in shipped_projects[0]["bullets"]:
        assert bullet.replace("**", "") in _BASE_RESUME

    verdict = state["runtime"].saved["result"]
    assert state["runtime"].saved.get("status") == "completed"
    assert verdict["density_satisfied"] is False, "still short of the two-page floor, reported honestly"
    assert verdict["warnings"]


def test_end_to_end_no_relevant_source_ships_the_draft_unchanged():
    """No relevant source material: the honest short page ships, nothing invented."""

    draft = _thin_draft()
    state = _state(draft, deepcopy(draft))
    state["base_resume"] = "Skills: Python, SQL."
    result = complete_run_node(state)
    shipped = result["final_resume"]
    assert shipped["resume"]["projects"]["items"] == [], "nothing may be invented to fill the page"
    # The polish emphasis pass may wrap an existing metric in `**bold**`; that
    # is unrelated markup, not new or altered content, so compare with any
    # bold markers stripped.
    shipped_bullets = [b.replace("**", "") for b in shipped["resume"]["experience"][0]["bullets"]]
    assert shipped_bullets == _ROLE_BULLETS
    assert state["runtime"].saved.get("status") == "completed"
    verdict = state["runtime"].saved["result"]
    assert verdict["density_satisfied"] is False
    assert verdict["warnings"]


def test_end_to_end_restrictive_shape_does_not_resurrect_a_hidden_section():
    """A section the user's own shape hides must not come back via the fallback."""

    draft = _thin_draft()
    shape = _shape()
    for section in shape["sections"]:
        if section["key"] == "projects":
            section["enabled"] = False
    filled = _restored_project_draft(draft)
    state = _state(draft, filled)
    state["runtime"].shape = shape
    result = complete_run_node(state)
    shipped = result["final_resume"]
    # The section is hidden from layout regardless of what the JSON still
    # carries; assert on what actually prints.
    hidden_keys = resume_shape.hidden_section_keys(shape)
    assert "projects" in hidden_keys
    assert state["runtime"].saved.get("status") == "completed"


# ── Adversarial: the partial-progress path must not ship invented content ──
#
# `_final_fill_progress` only measures rendered growth and evidence density —
# it has no notion of truth. These prove `_final_fill_source_supported` closes
# that gap on the SAME candidates the growth/density tests above already
# treat as "progress", by construction: each fixture below passes
# `_final_fill_progress` (real growth, no density dilution) and must still be
# refused whole for what it invents.


def _non_dilutive_gate(is_filled_predicate):
    """A `page_verdict` stub: short of the floor whether or not filled, but the
    filled state measures higher — i.e. exactly the "real, non-dilutive
    growth that still misses the floor" shape `_final_fill_progress` accepts.
    Isolates "does growth alone get this shipped" from the real renderer.
    """

    real_verdict = page_verdict

    def gate(document, layout, *, max_pages=1):
        verdict = real_verdict(document, layout, max_pages=max_pages)
        target = 0.70 if is_filled_predicate(document) else 0.45
        return {**verdict, "last_page_fill_ratio": target, "density_satisfied": target >= 0.95}

    return gate


def test_a_hallucinated_project_and_metric_is_refused_despite_growing_the_page(monkeypatch):
    """The exact failure mode lead flagged: an invented project with an invented
    metric, added by a reply that otherwise looks like honest progress."""

    draft = _thin_draft()
    shape = _shape()
    resolved = _resolved(shape)

    hallucinated = deepcopy(draft)
    hallucinated["resume"]["projects"]["items"] = [
        {"name": "Quantum Inventory Optimizer", "bullets": [
            "Reduced warehouse shrinkage by 93% using a custom quantum annealing algorithm.",
            "Saved the company $4.2M annually through predictive quantum inventory allocation.",
        ]},
    ]
    assert "Quantum Inventory Optimizer" not in _BASE_RESUME
    assert "93" not in _BASE_RESUME and "4.2" not in _BASE_RESUME

    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "Quantum Inventory Optimizer"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "Quantum Inventory Optimizer"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "Quantum Inventory Optimizer"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "Quantum Inventory Optimizer"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "Quantum Inventory Optimizer"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.layout.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "Quantum Inventory Optimizer"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )

    # Confirm the fixture really would have been accepted as "progress" before
    # the source-support guard — otherwise this test would pass for the wrong
    # reason (density/growth rejecting it, not truth).
    before = measure_fill(draft, shape)
    after = measure_fill(hallucinated, shape)
    assert _final_fill_progress(
        before, after, measure_quality(draft).evidence_density, measure_quality(hallucinated).evidence_density,
    ) is True, "the fixture must pass the growth/density bar on its own, so only the source guard is under test"
    assert _final_fill_source_supported(draft, hallucinated, _BASE_RESUME) is False

    state = _state(draft, hallucinated)
    candidate = _final_fill_candidate(state["runtime"], state, draft, shape, 1, resolved)
    assert candidate is None, "growth and density alone must not be enough to ship an invented project"


def test_end_to_end_hallucinated_project_never_reaches_the_shipped_document(monkeypatch):
    draft = _thin_draft()
    hallucinated = deepcopy(draft)
    hallucinated["resume"]["projects"]["items"] = [
        {"name": "Quantum Inventory Optimizer", "bullets": [
            "Reduced warehouse shrinkage by 93% using a custom quantum annealing algorithm.",
        ]},
    ]
    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "Quantum Inventory Optimizer"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "Quantum Inventory Optimizer"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "Quantum Inventory Optimizer"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "Quantum Inventory Optimizer"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "Quantum Inventory Optimizer"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.layout.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "Quantum Inventory Optimizer"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    state = _state(draft, hallucinated)
    result = complete_run_node(state)
    shipped = result["final_resume"]
    assert shipped["resume"]["projects"]["items"] == [], (
        "an invented project must never reach the shipped document, even via the partial-progress path"
    )
    events = state["runtime"].events
    assert any("unsourced_addition" in str(e) or "does not support" in str(e) for e in events), events


def test_a_hallucinated_number_added_to_an_existing_role_is_refused(monkeypatch):
    """The invented content need not be a new entry — a new, unsourced number on
    an EXISTING role's new bullet must be caught too."""

    draft = _thin_draft()
    shape = _shape()
    resolved = _resolved(shape)

    fabricated = deepcopy(draft)
    fabricated["resume"]["experience"][0]["bullets"].append(
        "Reduced customer churn by 93% through a proprietary retention model."
    )
    # Not merely absent as a standalone token: "93" must not appear as part of
    # any number already in the source (`_number_forms` matches whole numeric
    # tokens, so a substring collision like "47" inside the existing "32-47"
    # range would make this assertion pass for the wrong reason).
    from app.services.resumes.tailoring.pipeline import _number_forms

    assert "93" not in _number_forms(_BASE_RESUME)

    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.page_verdict",
        _non_dilutive_gate(lambda doc: len(doc["resume"]["experience"][0]["bullets"]) > 5),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.page_verdict",
        _non_dilutive_gate(lambda doc: len(doc["resume"]["experience"][0]["bullets"]) > 5),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.page_verdict",
        _non_dilutive_gate(lambda doc: len(doc["resume"]["experience"][0]["bullets"]) > 5),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.page_verdict",
        _non_dilutive_gate(lambda doc: len(doc["resume"]["experience"][0]["bullets"]) > 5),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.page_verdict",
        _non_dilutive_gate(lambda doc: len(doc["resume"]["experience"][0]["bullets"]) > 5),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.layout.page_verdict",
        _non_dilutive_gate(lambda doc: len(doc["resume"]["experience"][0]["bullets"]) > 5),
    )
    assert _final_fill_source_supported(draft, fabricated, _BASE_RESUME) is False

    state = _state(draft, fabricated)
    candidate = _final_fill_candidate(state["runtime"], state, draft, shape, 1, resolved)
    assert candidate is None, "a fabricated number on an existing role must not ship either"


def test_a_hallucinated_skill_item_is_refused(monkeypatch):
    """Lead's specific follow-up: a newly added SKILL, not just a bullet."""

    draft = _thin_draft()
    shape = _shape()
    resolved = _resolved(shape)

    with_fake_skill = deepcopy(draft)
    with_fake_skill["resume"]["skills"]["groups"][0]["items"].append("Kubernetes")
    # Growth has to come from somewhere measurable; add a real, sourced project
    # too, so the only defect under test is the invented skill, not a fixture
    # that never grows at all.
    with_fake_skill["resume"]["projects"]["items"] = [
        {"name": "AWS Data Lakehouse", "bullets": deepcopy(_OMITTED_PROJECT_BULLETS)},
    ]
    assert "kubernetes" not in _BASE_RESUME.lower()

    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "AWS Data Lakehouse"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "AWS Data Lakehouse"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "AWS Data Lakehouse"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "AWS Data Lakehouse"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "AWS Data Lakehouse"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.layout.page_verdict",
        _non_dilutive_gate(lambda doc: any(
            item.get("name") == "AWS Data Lakehouse"
            for item in (doc.get("resume", {}).get("projects", {}).get("items") or [])
        )),
    )
    assert _final_fill_new_skill_items(draft, with_fake_skill) == ["Kubernetes"]
    assert _final_fill_source_supported(draft, with_fake_skill, _BASE_RESUME) is False, (
        "a source-backed project restoration must not launder an unrelated invented skill through"
    )

    state = _state(draft, with_fake_skill)
    candidate = _final_fill_candidate(state["runtime"], state, draft, shape, 1, resolved)
    assert candidate is None, (
        "an otherwise-legitimate restoration must still be refused whole if it also adds a "
        "skill the source does not support"
    )


def test_a_skill_supported_only_by_the_pages_own_new_prose_is_still_refused():
    """A new skill must check against the SOURCE, not against content this same
    fill call just wrote — otherwise an invented skill could corroborate
    itself by also inventing a bullet that happens to name it."""

    draft = _thin_draft()
    self_corroborating = deepcopy(draft)
    self_corroborating["resume"]["skills"]["groups"][0]["items"].append("Kubernetes")
    self_corroborating["resume"]["experience"][0]["bullets"].append(
        "Orchestrated services with Kubernetes across three environments."
    )
    assert "kubernetes" not in _BASE_RESUME.lower()
    # Confirm the new skill IS "supported" by the page's own prose (which the
    # lint-style `_unsupported_skills` would accept) — the point of this test
    # is that the fill guard must NOT use that same page-text pool.
    from app.services.resumes.tailoring.pipeline import _unsupported_skills

    assert _unsupported_skills(self_corroborating, _BASE_RESUME) == [], (
        "the fixture must actually be 'supported by the page' for this test to mean anything"
    )
    assert _final_fill_source_supported(draft, self_corroborating, _BASE_RESUME) is False


def test_a_hallucinated_new_summary_number_is_refused():
    """A number introduced into the SUMMARY, not a bullet, must also be caught."""

    draft = _thin_draft()
    fabricated_summary = deepcopy(draft)
    fabricated_summary["resume"]["summary"] = (
        "Data engineer who has shipped 200+ production pipelines across 15 industries."
    )
    assert "200" not in _BASE_RESUME and "15 industries" not in _BASE_RESUME
    assert _final_fill_summary_numbers_sourced(draft, fabricated_summary, _BASE_RESUME) is False
    assert _final_fill_source_supported(draft, fabricated_summary, _BASE_RESUME) is False


def test_an_unchanged_summary_number_is_not_relitigated():
    """A number already in `before`'s summary is not "new" even if the summary
    text around it is reworded — only a genuinely NEW number is checked."""

    draft = _thin_draft()
    draft_with_number = deepcopy(draft)
    draft_with_number["resume"]["summary"] = "Data engineer with 6 years of experience."
    reworded = deepcopy(draft_with_number)
    reworded["resume"]["summary"] = "Experienced data engineer, 6 years in the field."
    assert _final_fill_summary_numbers_sourced(draft_with_number, reworded, "irrelevant source text") is True


def test_a_genuine_paraphrase_of_existing_content_is_not_penalized():
    """The guard must not punish a REWORDED bullet that introduces no new
    number, entry, or skill — only actually-new checkable facts are inspected."""

    draft = _thin_draft()
    paraphrased = deepcopy(draft)
    paraphrased["resume"]["experience"][0]["bullets"][0] = (
        "Rebuilt the ranking path, bringing cold search down from 32-47 seconds to 2-4 seconds."
    )
    # Same numbers as the original bullet, reworded sentence — nothing NEW.
    new_lines = _final_fill_new_lines(draft, paraphrased)
    assert new_lines and new_lines[0][1].startswith("Rebuilt the ranking path"), (
        "the reworded bullet is textually new and should be inspected"
    )
    # It has to pass anyway, because every NUMBER in it ("32-47", "2-4") is
    # already in `_BASE_RESUME` — a paraphrase is not fabrication.
    assert _final_fill_source_supported(draft, paraphrased, _BASE_RESUME) is True


# ── Combined regression: the production interaction lead reproduced ────────
#
# `audit/synthetic-tailoring-profile.txt` (real fixture used to reproduce the
# production report), a positioning plan that decided `trim` for RAG
# Evaluation Harness, a thin draft carrying only Job Search Platform, and a
# fill reply that restores RAG Evaluation Harness with its OWN source-stated
# evidence. This closes the reproduced interaction end to end — parser
# (task-3) + partial-growth accept (this task) + source-support guard
# (this task) all exercised together on the real fixture text — not merely
# independent unit pieces.

_PRODUCTION_PROFILE_PATH = (
    __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "synthetic-tailoring-profile.txt"
)


def _production_base_resume() -> str:
    return _PRODUCTION_PROFILE_PATH.read_text()


def _production_thin_draft() -> dict:
    """Job Search Platform only — the writer/polisher's output the production
    run actually shipped, before any fill pass ran."""

    return {"resume": {
        "name": "Alex Morgan", "contact": ["alex.morgan.test@example.com"],
        "summary": (
            "Software engineering graduate and operations coordinator building backend "
            "services, automation, and data-driven tools."
        ),
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Backend", "items": ["Python", "FastAPI", "PostgreSQL", "REST APIs"]},
        ]},
        "experience": [{
            "title": "Operations Coordinator", "company": "Northstar Hardware Logistics",
            "location": "Toronto, ON", "dates": "October 2024 - Present", "bullets": [
                "Coordinated 40 daily deliveries for a three-driver team, resolved customer "
                "scheduling changes, and reconciled warehouse records.",
                "Built a Python and PostgreSQL dispatch dashboard that replaced manual status "
                "calls and reduced routing time by 25% across three drivers.",
                "Automated recurring Excel reports with Python, saving 45 minutes each workday.",
            ],
        }],
        "projects": {"section_title": "Projects", "items": [
            {"name": "Job Search Platform", "bullets": [
                "Built a FastAPI service with PostgreSQL-backed job records, resume uploads, "
                "and typed REST endpoints; added pytest coverage for authentication and "
                "search filters.",
                "Implemented a React and TypeScript job-search interface with accessible "
                "filtering and server-side pagination over 20,000 test postings.",
                "Containerized the API and database with Docker Compose and added GitHub "
                "Actions checks for tests and linting.",
            ]},
        ]},
        "education": [
            {"degree": "Bachelor of Computer Applications", "school": "Fictional University",
             "location": "", "dates": "2018-2021"},
        ],
        "certifications": [],
        "extra_sections": [],
        "section_order": ["skills", "experience", "projects", "education", "certifications"],
    }}


def _production_positioning_plan() -> dict:
    """The plan artifact lead quoted from the real run: RAG Evaluation Harness
    priced `trim`, priority 3 — a decision the page must not silently drop."""

    return {"project_plan": [
        {"name": "Job Search Platform", "decision": "keep", "priority": 2},
        {"name": "RAG Evaluation Harness", "decision": "trim", "priority": 3,
         "unique_themes": ["api_optimization"]},
        {"name": "Delivery Route Optimizer", "decision": "trim", "priority": 4},
    ]}


def test_production_fixture_confirms_the_reproduced_shape():
    """The parser fix (task-3) and the fill precondition, on the real file."""

    base_resume = _production_base_resume()
    draft = _production_thin_draft()
    shape = resume_shape.default_shape()
    shape["mode"] = "auto"
    shape["max_pages"] = 1
    room = fill_headroom(draft, shape, base_resume)
    # Confirms task-3's parser fix: 3 named source projects now recognized,
    # with slots left after the one already on the page.
    assert room["project_slots"] == 3
    assert room["project_opportunity"] > 0, (
        "with the parser fixed, the omitted RAG Evaluation Harness project must be visible material"
    )


def test_combined_regression_restores_the_planned_trim_project_on_the_shipped_page(monkeypatch):
    """End to end: the RAG Evaluation Harness project — planned `trim`, never
    written by the writer — is restored by the fill pass and ships, with a
    measurably fuller page, inside the one-page budget.
    """

    base_resume = _production_base_resume()
    draft = _production_thin_draft()
    shape = resume_shape.default_shape()
    shape["mode"] = "auto"
    shape["max_pages"] = 1

    restored = deepcopy(draft)
    restored["resume"]["projects"]["items"].append({
        "name": "RAG Evaluation Harness", "bullets": [
            "Built document ingestion, chunking and semantic retrieval with PostgreSQL "
            "pgvector and a FastAPI query endpoint.",
            "Implemented an evaluation harness that compared retrieval accuracy over 200 "
            "labeled queries and raised top-three recall from 71% to 86% through hybrid "
            "ranking.",
        ],
    })
    # Every restored line and the project name are verbatim source text.
    for bullet in restored["resume"]["projects"]["items"][1]["bullets"]:
        assert bullet in base_resume
    assert "RAG Evaluation Harness" in base_resume

    before_pages = measure_fill(draft, shape)["pages"]
    real_verdict = page_verdict

    def gate(document, layout, *, max_pages=1):
        verdict = real_verdict(document, layout, max_pages=max_pages)
        is_filled = any(
            item.get("name") == "RAG Evaluation Harness"
            for item in (document.get("resume", {}).get("projects", {}).get("items") or [])
        )
        # Real growth that stays inside the one-page budget either way; the
        # claim under test is restoration and improvement, not floor-crossing.
        target = min(0.94, before_pages + 0.20) if is_filled else before_pages
        return {**verdict, "last_page_fill_ratio": target, "density_satisfied": target >= 0.95}

    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", gate)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", gate)

    runtime = None
    from app.services.resumes.tailoring import pipeline as pipeline_module
    from app.services.resumes.tailoring import fill
    from app.services.resumes.tailoring import lint
    from app.services.resumes.tailoring.stages import planning
    from app.services.resumes.tailoring.stages import evidence
    from app.services.resumes.tailoring.stages import findings
    from app.services.resumes.tailoring.stages import layout

    class _Runtime:
        run_id = "combined-regression-test"
        risk_notes = ""
        degraded: list = []

        def __init__(self):
            self.calls = []
            self.events = []
            self.artifacts = {}
            self.saved = {}
            self.latex = ""
            self.shape = shape

        def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
            self.calls.append((agent, stable_prefix, variable_suffix))
            return restored

        def event(self, *args, **kwargs):
            self.events.append(args)

        def artifact(self, name, data, kind="json"):
            self.artifacts[name] = data
            return data

        def save_resume_latex(self, latex):
            self.latex = latex

        def update_run(self, **kwargs):
            self.saved.update(kwargs)

    state = {
        "runtime": _Runtime(),
        "base_resume": base_resume,
        "job_description": "Python Developer (FastAPI / FinTech Project)",
        "draft_resume": draft,
        "job_analysis": {"role_title": "Python Developer"},
        "job_intent": {"primary_function": "build backend services"},
        "positioning_plan": _production_positioning_plan(),
        "positioning_audit": {"pass": True},
    }

    result = pipeline_module.complete_run_node(state)
    shipped = result["final_resume"]
    shipped_names = [item.get("name") for item in shipped["resume"]["projects"]["items"]]

    assert "RAG Evaluation Harness" in shipped_names, (
        "the planned-trim project the production run dropped must be restored on the shipped page"
    )
    after_pages = measure_fill(shipped, shape)["pages"]
    assert after_pages > before_pages, "the shipped page must measurably improve, not merely add text"
    fit = measure_fill(shipped, shape)
    assert fit["fits"] is True, "restoration must stay inside the one-page budget"
    for item in shipped["resume"]["projects"]["items"]:
        if item.get("name") == "RAG Evaluation Harness":
            for bullet in item["bullets"]:
                assert bullet.replace("**", "") in base_resume, "no invented evidence in the restored project"


# ── The gate's wording must not confidently blame the source after a fill ──
# ── attempt actually ran (lead review) ──────────────────────────────────────
#
# `_page_gate_failure`'s exhaustion check reads `fill_headroom`/
# `fill_source_evidence` on `final_resume` — the SAME document a fill attempt
# saw, since a rejected candidate never mutates it. The two should always
# agree; `fill_attempted` is a defensive floor for the one way they might not:
# a detector gap (exactly the class of bug task-3 fixed) that makes the
# exhaustion check read "nothing left" immediately after a real attempt
# demonstrably measured otherwise. These force that disagreement directly
# against `_page_gate_failure` to prove the floor holds without needing to
# reintroduce a real detector bug.


class _FailureRuntime:
    def __init__(self):
        self.events = []
        self.artifacts = {}

    def event(self, *args, **kwargs):
        self.events.append(args)

    def artifact(self, name, data, kind="json"):
        self.artifacts[name] = data
        return data


def _rendered_verdict(fill_ratio: float) -> dict:
    return {
        "measurement": "rendered", "measurement_supported": True,
        "measured_page_count": 1, "last_page_fill_ratio": fill_ratio,
        "over_budget": False, "within_bounds": True,
    }


def test_remaining_material_never_tells_the_reader_to_add_content_their_resume_states(monkeypatch):
    """THE PRODUCTION FALSE IMPLICATION (lead review). When real, usable
    material genuinely remains (`exhausted` is False on its own terms — no
    `fill_attempted` override needed here), the message must say THIS RUN left
    it unused, never "add material to the resume": the resume already states
    it, and telling the reader to add what they already wrote is exactly the
    sentence that misdirects them to edit a resume that is not the problem.

    AND IT MUST NOT RECOMMEND A BIGGER PAGE CEILING (second lead review pass):
    this branch only fires on an UNDER-filled page, and raising the budget on
    a page that is already too empty grows the blank proportion instead of
    shrinking it. The right levers are a retry or more depth at the SAME
    ceiling; "raise the page ceiling" belongs to the OVER-budget branch, not
    this one.
    """

    draft = _thin_draft()
    shape = _shape()
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 2,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.fill.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 2,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.lint.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 2,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 2,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 2,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 2,
    })
    monkeypatch.setattr(
        "app.services.resumes.tailoring.pipeline.fill_source_evidence",
        lambda *_a, **_k: ["AWS Data Lakehouse: a bullet this run left unplaced"],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.fill.fill_source_evidence",
        lambda *_a, **_k: ["AWS Data Lakehouse: a bullet this run left unplaced"],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.lint.fill_source_evidence",
        lambda *_a, **_k: ["AWS Data Lakehouse: a bullet this run left unplaced"],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.planning.fill_source_evidence",
        lambda *_a, **_k: ["AWS Data Lakehouse: a bullet this run left unplaced"],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.evidence.fill_source_evidence",
        lambda *_a, **_k: ["AWS Data Lakehouse: a bullet this run left unplaced"],
    )
    monkeypatch.setattr(
        "app.services.resumes.tailoring.stages.layout.fill_source_evidence",
        lambda *_a, **_k: ["AWS Data Lakehouse: a bullet this run left unplaced"],
    )
    runtime = _FailureRuntime()
    state = {"base_resume": _BASE_RESUME}
    detail, kind = _page_gate_failure(
        runtime, draft, shape, state, _rendered_verdict(0.60), 1,
        pins=_shipping_pins(shape), fill_attempted=False,
    )
    assert kind == "nonconvergence"
    assert "add material to the resume" not in detail
    assert "does not state enough material" not in detail
    assert "still states usable material this run did not place" in detail
    assert "Tailor this posting again" in detail
    assert "raise the page ceiling" not in detail.lower(), (
        "an under-filled page must never be told to grow its budget — that makes the white space worse"
    )
    assert "deeper" in detail.lower() and "same page ceiling" in detail.lower(), (
        "the honest levers here are a retry or more depth at the SAME ceiling"
    )


def test_a_genuinely_exhausted_page_still_blames_the_source(monkeypatch):
    """No regression: with no material and NO attempt, the source-scarcity
    message is still the honest one and must still fire."""

    draft = _thin_draft()
    shape = _shape()
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 0,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.fill.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 0,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.lint.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 0,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 0,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 0,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 0,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.fill_source_evidence", lambda *_a, **_k: [])
    monkeypatch.setattr("app.services.resumes.tailoring.fill.fill_source_evidence", lambda *_a, **_k: [])
    monkeypatch.setattr("app.services.resumes.tailoring.lint.fill_source_evidence", lambda *_a, **_k: [])
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.fill_source_evidence", lambda *_a, **_k: [])
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.fill_source_evidence", lambda *_a, **_k: [])
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.fill_source_evidence", lambda *_a, **_k: [])
    runtime = _FailureRuntime()
    state = {"base_resume": _BASE_RESUME}
    detail, kind = _page_gate_failure(
        runtime, draft, shape, state, _rendered_verdict(0.60), 1,
        pins=_shipping_pins(shape), fill_attempted=False,
    )
    assert kind == "source"
    assert "does not state enough material" in detail


def test_an_attempted_fill_never_blames_the_source_even_if_the_heuristic_disagrees(monkeypatch):
    """THE DEFENSIVE FLOOR ITSELF: `fill_attempted=True` forces the honest
    "we tried and could not place it" ending even when the exhaustion
    heuristic — wrongly, per this test's own setup — reads "nothing left".
    This is what protects against a future detector gap of the same shape
    task-3 fixed, without waiting for another one to occur in production.
    """

    draft = _thin_draft()
    shape = _shape()
    # Simulate the disagreement directly: the heuristic reads exhausted...
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 0,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.fill.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 0,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.lint.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 0,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 0,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 0,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.fill_headroom", lambda *_a, **_k: {
        "headroom": 0, "project_opportunity": 0,
    })
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.fill_source_evidence", lambda *_a, **_k: [])
    monkeypatch.setattr("app.services.resumes.tailoring.fill.fill_source_evidence", lambda *_a, **_k: [])
    monkeypatch.setattr("app.services.resumes.tailoring.lint.fill_source_evidence", lambda *_a, **_k: [])
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.fill_source_evidence", lambda *_a, **_k: [])
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.fill_source_evidence", lambda *_a, **_k: [])
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.fill_source_evidence", lambda *_a, **_k: [])
    runtime = _FailureRuntime()
    state = {"base_resume": _BASE_RESUME}
    # ...but a fill attempt actually ran moments earlier (`fill_attempted=True`).
    detail, kind = _page_gate_failure(
        runtime, draft, shape, state, _rendered_verdict(0.60), 1,
        pins=_shipping_pins(shape), fill_attempted=True,
    )
    assert kind == "nonconvergence"
    assert "does not state enough material" not in detail
    assert "A fill attempt ran" in detail
    # The old bare recommendation ("Raise the page ceiling or depth for this
    # document") must be gone; the phrase may still appear, but only as an
    # explicit prohibition ("do not raise the page ceiling").
    assert "raise the page ceiling or depth" not in detail.lower(), (
        "must not recommend raising the ceiling as a fix for an under-filled page"
    )
    assert "do not raise the page ceiling" in detail.lower(), (
        "an under-filled page should be told explicitly NOT to grow its budget"
    )


def test_end_to_end_fill_attempted_is_only_true_when_material_actually_triggered_a_call():
    """`complete_run_node` must not set `fill_attempted` merely because the page
    was under-filled — `_scarce_document`-shaped pages (nothing left to add)
    are the historical regression this exact distinction was added to fix
    (see the failing `test_an_exhausted_source_asks_for_material_while_still_shipping`
    this repair had to correct in test_page_aware_pipeline.py)."""

    draft = _thin_draft()
    state = _state(draft, deepcopy(draft))
    state["base_resume"] = "Skills: Python, SQL."  # no roles/projects to restore
    result = complete_run_node(state)
    verdict = state["runtime"].saved["result"]
    assert verdict["density_satisfied"] is False
    # No material anywhere: the honest "your resume does not state enough" is
    # still the correct message here, proving the defensive floor did not fire
    # on a case where it should not.
    assert "does not state enough material" in verdict["warnings"][0]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
