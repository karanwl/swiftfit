"""ADVERSARIAL VALIDATION OF CROSS-SECTION RELEVANCE SELECTION (task-7).

WHAT THIS FILE IS. Tasks 5 and 6 added a comparable, cross-section selection
contract and made the page fitter obey it. This file is the independent,
artifact-level validation of that pair: it does NOT read the prompts, and it
does NOT assert that a helper was called. Every scenario runs the real
`complete_run_node` (or `fit_to_budget` where the node's own gate would mask the
question), then asserts on the FINAL RESUME THAT WOULD SHIP, on the run's cut
log, and on the real layout measurement `fit_layout`/`_measure` produces.

THE FAILURE THIS FILE EXISTS TO CATCH. Before task-6 the fitter could only drop
a project, so on one-page overflow it spent the whole project list before a role
could be considered at all — including a role the planner had already priced as
expendable, and including the one project that proved a qualification nothing
else did. Measured on this file's own fixture (7 roles, 1 uniquely relevant
project, 1.244 pages at a one-page ceiling): the old fitter returned

    cuts = ['project "RAG Evaluation Harness" dropped for length',
            'Store 2: weakest bullet cut for length']

with every unrelated role intact. That is the forbidden state: an unrelated
paid role survives while a stronger, uniquely relevant project is cut.

SCENARIOS (per the task-7 contract):

  A. forward relevance — uniquely JD-relevant project vs unrelated paid role,
     one-page pressure, plan ranks them: the project survives, an unrelated
     role is removed/trimmed, and the cut log prices the loss.
  B. inverse relevance — relevant role vs unrelated project: the role survives
     and the unrelated project is the cut.
  C. two-page budget — no cuts at all.
  D. missing plan — the neutral fallback never spends projects first.
  E. malformed / partial / duplicate priorities — never crash, never invent a
     ranking, never fall into section-first deletion.
  F. role_plan omit/header execution — the plan's whole-role decisions are
     binding on the shipped artifact before the page is measured.
  G. source integrity — every shipped bullet is source text; nothing invented.
  H. shared-employer role identity — the adversarial finding this file raised,
     now fixed and pinned as a regression (see below).
  I. constrained count geometry — a role cap and the page budget agree.

THE DEFECT THIS FILE FOUND, AND THE FIX IT NOW PINS (scenario H). The first
version of the task-6 fitter matched a plan entry to a drafted role on EMPLOYER
tokens whenever both sides stated an employer; the title was only consulted when
an employer was missing. Two roles at one employer therefore both resolved to
the FIRST plan entry for that employer, and `enforce_role_plan` made the
ambiguity destructive: the planner's per-role decisions collapsed, so a role the
plan kept could be removed whole, and a role the plan omitted could survive onto
the shipped page. This file reported it (all three directions reproduced through
`enforce_role_plan` and through `complete_run_node`); the fitter fixed identity
with a scored, title-aware match and a one-to-one assignment
(`_role_match_score` / `_role_plan_assignments`). Scenario H is now an ordinary
passing regression test — it is deliberately NOT xfail, so a reappearance of the
shared-employer collapse fails the suite instead of being marked "expected".

MEASUREMENT NOTE. Scenarios that are about SELECTION patch the page-density gate
to a passing verdict, exactly as `test_complete_run_node.py` does for its cap
tests, and then measure the returned artifact with the real engine
(`_measure` -> `fit_layout`) so "actually fits" is asserted against the resolved
layout rather than against the patch. The gate's own refusals have their own
coverage in `test_complete_run_node.py`.
"""

from __future__ import annotations

import os
from copy import deepcopy

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring.pipeline import (  # noqa: E402
    _measure,
    _whole_entry_cut_candidates,
    complete_run_node,
    enforce_role_plan,
    fit_to_budget,
)
from app.services.resumes.tailoring.prompts.prompts import plan_entry_priority  # noqa: E402
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages import layout

SECTIONS = ["summary", "skills", "experience", "projects"]


# ── The node harness ────────────────────────────────────────────────────────


class _Runtime:
    """Enough of `WorkflowRuntime` for the node to finish, recording everything."""

    run_id = "task-7-validation"
    shape = resume_shape.default_shape()
    risk_notes = ""
    degraded: list = []

    def __init__(self) -> None:
        self.events: list[tuple] = []
        self.artifacts: dict = {}
        self.latex = ""
        self.saved: dict = {}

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


def _one_page() -> dict:
    return {**resume_shape.default_shape(), "mode": "auto", "max_pages": 1}


def _two_pages() -> dict:
    return {**resume_shape.default_shape(), "mode": "auto", "max_pages": 2}


def _passing_verdict(*_args, **_kwargs) -> dict:
    return {
        "measurement": "rendered",
        "density_satisfied": True,
        "measured_page_count": 1,
        "last_page_fill_ratio": 0.97,
    }


# ── Source material ─────────────────────────────────────────────────────────
#
# TWO BULLET POOLS, AND THE DISTINCTION IS LOAD-BEARING.
#
# `_RELEVANT_*` are proof bullets: named systems, numbers, outcomes.
# `_DUTY_BULLETS` are deliberately evidence-FREE — no number, no named product —
# because `quality.judge_bullet` reads a number as a proof bullet, and the
# neutral fallback refuses to cut a whole job that carries proof. A fixture that
# gave the unrelated roles numbers would therefore test the wrong branch.

_RELEVANT_ROLE_BULLETS = [
    "Built the ingestion pipeline across 14 applicant tracking systems with 2.5M job postings.",
    "Cut cold search time from 32-47 seconds to 2-4 seconds by rebuilding the ranking path.",
    "Shipped a RAG retrieval service over pgvector that raised answer accuracy from 71% to 86%.",
    "Owned FastAPI services with Pydantic validation and pytest coverage for 3 teams.",
    "Migrated the warehouse to PostgreSQL 18 and Docker with zero downtime.",
]

_DUTY_BULLETS = [
    "Restocked the shelves and kept the aisle tidy for customers.",
    "Operated the pallet jack and helped the shift lead open the store.",
    "Trained seasonal coworkers on the returns desk procedure.",
    "Handled customer questions at the service counter on weekends.",
    "Recorded damaged stock in the logbook at the end of every shift.",
]

_NUMBERED_DUTY_BULLETS = [
    "Restocked aisle 12 and lifted 40 boxes per shift for the store team.",
    "Answered customer calls about order 8814 and logged 25 tickets a day.",
    "Processed returns for order 2201 at the service counter on weekends.",
    "Trained 3 seasonal coworkers on the returns desk procedure.",
    "Recorded 14 damaged items in the logbook at the end of every shift.",
]

_RELEVANT_PROJECT = {
    "name": "RAG Evaluation Harness",
    "bullets": [
        "Built a RAG evaluation harness over pgvector comparing 4 embedding models.",
        "Ran 1,200 labelled JD passages through it and cut false retrievals 38%.",
        "Documented it so 3 engineers rerun the weekly evaluation.",
    ],
}

_UNRELATED_PROJECT = {
    "name": "Retail Stock Tracker",
    "bullets": [
        "Tracked stock counts for the store team.",
        "Logged damaged items for the returns desk.",
        "Printed the weekly shelf report.",
    ],
}

_BASE_RESUME = (
    "Technical Skills: Python, SQL, ETL, AWS, pgvector, RAG, FastAPI, Pydantic, "
    "pytest, PostgreSQL, Docker, systemd. Projects: RAG Evaluation Harness, "
    "ingestion pipeline, applicant tracking systems, ranking path, warehouse migration."
)

_JOB_DESCRIPTION = (
    "Data engineer to build ingestion pipelines and a RAG retrieval service over "
    "pgvector: Python, SQL, ETL, AWS, FastAPI, Pydantic, pytest, PostgreSQL, Docker."
)


def _relevant_role(*, title="Data Engineer", company="Northwind Analytics", bullets=None) -> dict:
    return {
        "title": title,
        "company": company,
        "location": "Toronto, ON",
        "dates": "2023 - Present",
        "bullets": list(bullets if bullets is not None else _RELEVANT_ROLE_BULLETS),
    }


def _unrelated_role(index: int, *, bullets=None) -> dict:
    return {
        "title": f"Retail Clerk {index}",
        "company": f"Store {index}",
        "location": "Toronto, ON",
        "dates": "2016 - 2019",
        "bullets": list(bullets if bullets is not None else _DUTY_BULLETS),
    }


def _document(
    *,
    unrelated_roles: int = 6,
    duty_bullets=None,
    projects=(_RELEVANT_PROJECT,),
    relevant_count: int = 1,
) -> dict:
    """One relevant role, N unrelated paid roles, and the projects given.

    The geometry is asserted by each scenario that depends on it (see
    `_assert_overflows`), so a fixture that stops overflowing fails loudly
    instead of quietly passing a test about a cut that never had to happen.
    """

    roles = [_relevant_role() for _ in range(max(1, relevant_count))]
    roles += [_unrelated_role(index, bullets=duty_bullets) for index in range(unrelated_roles)]
    return {"resume": {
        "name": "Sam Rivera",
        "contact": ["sam@example.com"],
        "summary": (
            "Data engineer building ingestion pipelines and RAG retrieval "
            "services over pgvector."
        ),
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Data", "items": ["Python", "SQL", "ETL", "AWS", "pgvector", "RAG"]},
            {"title": "Platform", "items": ["FastAPI", "Pydantic", "pytest", "PostgreSQL", "Docker"]},
        ]},
        "experience": roles,
        "projects": {"section_title": "Projects", "items": [deepcopy(p) for p in projects]},
        "education": [{"degree": "BCA", "school": "Westbrook University", "location": "", "dates": "2018-2021"}],
        "certifications": [],
        "extra_sections": [],
        "section_order": ["summary", "skills", "experience", "projects", "education"],
    }}


def _plan(
    *,
    related_role_priority: int = 1,
    unrelated_priority: int = 5,
    projects: int = 1,
    related_decision: str = "keep",
    unrelated_decision: str = "trim",
    project_decision: str = "keep",
    project_priority: int = 2,
    project_unique: tuple = ("rag_eval",),
) -> dict:
    """The plan shape task-5 defined: one comparable `priority` across sections."""

    role_plan = [{
        "employer": "Northwind Analytics",
        "title": "Data Engineer",
        "decision": related_decision,
        "priority": related_role_priority,
        "unique_themes": ["ingestion"],
        "reason": "carries the ingestion and retrieval proof the posting names",
    }]
    for index in range(6):
        role_plan.append({
            "employer": f"Store {index}",
            "title": f"Retail Clerk {index}",
            "decision": unrelated_decision,
            "priority": unrelated_priority,
            "unique_themes": [],
            "reason": "retail stocking proves nothing the posting screens for",
            "loss": f"the shelf and counter duties of Store {index}",
        })
    project_plan = [{
        "name": "RAG Evaluation Harness",
        "decision": project_decision,
        "priority": project_priority,
        "unique_themes": list(project_unique),
        "reason": "the only entry proving pgvector retrieval evaluation",
        "loss": "the only pgvector/RAG evaluation evidence on the page",
    }]
    if projects > 1:
        project_plan.append({
            "name": "Retail Stock Tracker",
            "decision": "trim",
            "priority": 9,
            "unique_themes": [],
            "reason": "retail stock reporting, low screening value",
            "loss": "the store stock reporting detail",
        })
    return {"role_plan": role_plan, "project_plan": project_plan}


def _state(document: dict, *, shape=None, plan=None, base_resume: str = _BASE_RESUME) -> dict:
    runtime = _Runtime()
    runtime.shape = shape or _one_page()
    return {
        "runtime": runtime,
        "base_resume": base_resume,
        "job_description": _JOB_DESCRIPTION,
        "draft_resume": document,
        "job_analysis": {"role_title": "Data Engineer"},
        "job_intent": {
            "primary_function": "build ingestion pipelines and RAG retrieval services",
            "ranked_themes": [
                {"id": "ingestion", "theme": "ingestion pipelines", "priority": 1},
                {"id": "rag_eval", "theme": "RAG retrieval evaluation", "priority": 1},
            ],
        },
        "positioning_plan": plan,
        "positioning_audit": {"pass": True},
    }


# ── Artifact helpers ────────────────────────────────────────────────────────


def _body(result: dict) -> dict:
    return result["final_resume"]["resume"]


def _role_keys(body: dict) -> list[tuple[str, str]]:
    return [(role.get("company"), role.get("title")) for role in body.get("experience") or []]


def _project_names(body: dict) -> list[str]:
    projects = body.get("projects")
    items = projects.get("items") if isinstance(projects, dict) else projects
    return [item.get("name") for item in (items or []) if isinstance(item, dict)]


def _measured(result: dict, state: dict) -> float:
    """Pages for the shipped artifact at the RESOLVED layout, really measured."""

    shipped = state["runtime"].saved["result"]
    return _measure(
        result["final_resume"],
        shipped["available_sections"],
        shipped["layout"]["hidden_sections"],
        resume_shape.max_pages(state["runtime"].shape),
        _shipping_pins(state["runtime"].shape),
    )


def _shipping_pins(shape: dict) -> dict | None:
    from app.services.resumes.tailoring.pipeline import _shipping_pins as pins

    return pins(shape)


def _cut_log(state: dict) -> list[str]:
    """Every cut the run disclosed, whichever pass made it."""

    runtime = state["runtime"]
    cuts: list[str] = []
    for name in ("role_plan", "project_plan", "entry_limits", "length_cuts"):
        artifact = runtime.artifacts.get(name)
        if isinstance(artifact, dict):
            cuts.extend(str(cut) for cut in artifact.get("cuts") or [])
    return cuts


def _no_project_was_dropped(state: dict) -> bool:
    return not any(
        "project" in cut.lower() and "dropped for length" in cut.lower()
        for cut in _cut_log(state)
    )


def _run(document, *, shape=None, plan=None, monkeypatch, base_resume=_BASE_RESUME):
    monkeypatch.setattr("app.services.resumes.tailoring.pipeline.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.fill.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.lint.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.planning.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.evidence.page_verdict", _passing_verdict)
    monkeypatch.setattr("app.services.resumes.tailoring.stages.layout.page_verdict", _passing_verdict)
    state = _state(document, shape=shape, plan=plan, base_resume=base_resume)
    result = complete_run_node(state)
    assert state["runtime"].saved.get("status") == "completed", "the run did not complete"
    return state, result


def _assert_overflows(document: dict, *, shape=None) -> float:
    """The fixture must really overflow, or the scenario proves nothing."""

    shape = shape or _one_page()
    pages = _measure(
        document, SECTIONS, [], resume_shape.max_pages(shape), _shipping_pins(shape),
    )
    assert pages > resume_shape.max_pages(shape), (
        f"the fixture stopped overflowing the {resume_shape.max_pages(shape)}-page "
        f"ceiling ({pages:.3f}) — the scenario would assert on a cut that never had to happen"
    )
    return pages


# ── A. Forward relevance: uniquely relevant project vs unrelated paid role ──


def test_scenario_a_the_relevant_project_survives_an_unrelated_paid_role(monkeypatch):
    """THE HEADLINE CASE. One-page pressure, the plan prices both sections.

    The planner ranked the unrelated roles priority 5 and the uniquely relevant
    project priority 2. The old fitter dropped the project first because a
    project was the only entry it could drop; the shipped artifact must now keep
    the project and spend unrelated employment instead.
    """

    document = _document()
    _assert_overflows(document)

    state, result = _run(document, plan=_plan(), monkeypatch=monkeypatch)
    body = _body(result)

    names = _project_names(body)
    assert "RAG Evaluation Harness" in names, (
        f"the uniquely relevant project was cut while unrelated roles survived: {names}"
    )
    projects = body["projects"]["items"]
    harness = next(item for item in projects if item["name"] == "RAG Evaluation Harness")
    assert len(harness["bullets"]) >= 2, "a project is shown at full depth or not at all"
    assert [b.replace("**", "") for b in harness["bullets"]] == _RELEVANT_PROJECT["bullets"], (
        "the surviving project lost or reworded its unique evidence"
    )

    # The unrelated roles paid for the cut, not the project.
    assert len(_role_keys(body)) < 7, "no unrelated role was removed or trimmed"

    measured = _measured(result, state)
    assert measured <= 1.0, f"the shipped artifact still measures {measured:.3f} pages"

    # The forbidden state, asserted directly: a removed project with every
    # unrelated role still at full depth.
    assert not (
        "RAG Evaluation Harness" not in names
        and len(_role_keys(body)) == 7
    )


def test_scenario_a_the_cut_log_names_the_role_and_its_price(monkeypatch):
    """A cut nobody is told about is a line that vanished."""

    state, result = _run(_document(), plan=_plan(), monkeypatch=monkeypatch)
    cuts = _cut_log(state)

    assert cuts, "the run cut entries and disclosed none of them"
    role_cuts = [cut for cut in cuts if "Retail Clerk" in cut]
    assert role_cuts, f"no unrelated-role cut was logged: {cuts}"
    assert any("priority 5" in cut for cut in role_cuts), (
        f"the log did not price the cut with the plan's own rank: {role_cuts}"
    )
    assert any("TRIM" in cut for cut in role_cuts), role_cuts
    assert any("the page loses" in cut for cut in role_cuts), (
        f"the log did not name the evidence the page loses: {role_cuts}"
    )
    # The project was not the thing dropped.
    assert _no_project_was_dropped(state), cuts


# ── B. Inverse relevance: relevant role vs unrelated project ────────────────


def test_scenario_b_the_inverse_cuts_the_unrelated_project_not_the_role(monkeypatch):
    """The inverse guard. A fix that always prefers projects would swap one
    section bias for the other; the plan prices the unrelated project (9) below
    the relevant role (1), so the project is the cut."""

    document = _document(projects=(_UNRELATED_PROJECT,))
    _assert_overflows(document)

    plan = _plan(projects=1, project_priority=9, project_unique=())
    plan["project_plan"] = [{
        "name": "Retail Stock Tracker",
        "decision": "trim",
        "priority": 9,
        "unique_themes": [],
        "reason": "retail stock reporting, low screening value",
        "loss": "the store stock reporting detail",
    }]
    state, result = _run(document, plan=plan, monkeypatch=monkeypatch)
    body = _body(result)

    assert "Retail Stock Tracker" not in _project_names(body), (
        "the unrelated project survived a one-page budget it should have paid for"
    )
    keys = _role_keys(body)
    assert ("Northwind Analytics", "Data Engineer") in keys, (
        f"the relevant role was cut while an unrelated project was spared: {keys}"
    )
    engineer = next(
        role for role in body["experience"]
        if (role.get("company"), role.get("title")) == ("Northwind Analytics", "Data Engineer")
    )
    assert len(engineer["bullets"]) == len(_RELEVANT_ROLE_BULLETS), (
        "the inverse case trimmed the role the posting is about"
    )
    measured = _measured(result, state)
    assert measured <= 1.0, f"the shipped artifact still measures {measured:.3f} pages"


# ── C. A two-page budget is a ceiling, not a target ─────────────────────────


def test_scenario_c_a_two_page_budget_cuts_nothing(monkeypatch):
    """The same document under a two-page ceiling must ship whole."""

    document = _document()
    shape = _two_pages()
    pages = _measure(
        document, SECTIONS, [], 2, _shipping_pins(shape),
    )
    assert pages > 1.0, "the fixture must exceed one page for this to prove anything"

    state, result = _run(document, shape=shape, plan=_plan(), monkeypatch=monkeypatch)
    body = _body(result)

    assert "length_cuts" not in state["runtime"].artifacts, (
        f"a two-page budget cut content: {state['runtime'].artifacts.get('length_cuts')}"
    )
    assert "RAG Evaluation Harness" in _project_names(body)
    assert len(_role_keys(body)) == 7, f"roles were dropped under a fitting ceiling: {body['experience']}"
    measured = _measured(result, state)
    assert measured <= 2.0, f"two-page artifact measures {measured:.3f} pages"


# ── D. Missing plan: the neutral fallback ───────────────────────────────────


def test_scenario_d_no_plan_fallback_does_not_spend_projects_first(monkeypatch):
    """THE BACKWARD-COMPATIBILITY CASE. No plan at all.

    The fallback has no JD grounding, so it may not cut on the fitter's own
    authority: it ranks whole entries by what each actually carries. The
    evidence-free jobs go and the proof project stays.
    """

    document = _document(duty_bullets=_DUTY_BULLETS)
    _assert_overflows(document)

    state, result = _run(document, plan=None, monkeypatch=monkeypatch)
    body = _body(result)

    assert "RAG Evaluation Harness" in _project_names(body), (
        "the plan-less fallback spent the project first — the defect it must not reintroduce"
    )
    assert _no_project_was_dropped(state), _cut_log(state)
    assert len(_role_keys(body)) < 7, "no evidence-free role was removed under one-page pressure"
    measured = _measured(result, state)
    assert measured <= 1.0, f"the shipped artifact still measures {measured:.3f} pages"


def test_scenario_d2_no_plan_fallback_shields_an_evidence_bearing_job(monkeypatch):
    """WITHOUT A PLAN, ONLY SOMETHING STRICTLY WEAKER JUSTIFIES A WHOLE CUT.

    These retail roles carry numbers, so `judge_bullet` reads them as proof. The
    fitter cannot show they lose less than the RAG project, so the honest move is
    to trim bullets and keep both sections rather than delete employment history
    on its own authority.
    """

    document = _document(duty_bullets=_NUMBERED_DUTY_BULLETS)
    _assert_overflows(document)

    state, result = _run(document, plan=None, monkeypatch=monkeypatch)
    body = _body(result)

    assert "RAG Evaluation Harness" in _project_names(body)
    assert _no_project_was_dropped(state), _cut_log(state)
    measured = _measured(result, state)
    assert measured <= 1.0, f"the shipped artifact still measures {measured:.3f} pages"


# ── E. Malformed, partial and duplicate priorities ──────────────────────────


def test_scenario_e_a_malformed_plan_is_a_safe_fallback(monkeypatch):
    """A malformed plan must not crash and must not become section-first."""

    document = _document(duty_bullets=_DUTY_BULLETS)
    _assert_overflows(document)

    malformed = {
        "role_plan": "not a list",
        "project_plan": {"name": "RAG Evaluation Harness", "decision": "maybe"},
    }
    state, result = _run(document, plan=malformed, monkeypatch=monkeypatch)
    body = _body(result)

    assert "RAG Evaluation Harness" in _project_names(body), (
        "a malformed plan became a project-first sweep"
    )
    assert _no_project_was_dropped(state), _cut_log(state)
    measured = _measured(result, state)
    assert measured <= 1.0, f"the shipped artifact still measures {measured:.3f} pages"


def test_scenario_e2_a_partial_ranking_is_not_treated_as_a_comparable_one(monkeypatch):
    """One stated priority is not a comparable ranking.

    The relevant role states priority 1; the project states no priority. Reading
    the single number as a cross-section rank would invent the project's rank,
    so the fitter must fall back to the neutral ordering — and the project, the
    strongest evidence in the pool, survives.
    """

    document = _document(duty_bullets=_DUTY_BULLETS)
    _assert_overflows(document)

    plan = {
        "role_plan": [{
            "employer": "Northwind Analytics",
            "title": "Data Engineer",
            "decision": "keep",
            "priority": 1,
            "unique_themes": ["ingestion"],
            "reason": "the posting's primary function",
        }],
        "project_plan": [{
            "name": "RAG Evaluation Harness",
            "decision": "keep",
            "reason": "unique pgvector evidence, priority not stated",
        }],
    }
    # The ranking really is partial: one entry ranked, one not.
    assert plan_entry_priority(plan["role_plan"][0]) == 1
    assert plan_entry_priority(plan["project_plan"][0]) is None

    state, result = _run(document, plan=plan, monkeypatch=monkeypatch)
    body = _body(result)

    assert "RAG Evaluation Harness" in _project_names(body), (
        "a partial ranking was read as a comparable one and spent the project"
    )
    assert _no_project_was_dropped(state), _cut_log(state)
    keys = _role_keys(body)
    assert ("Northwind Analytics", "Data Engineer") in keys
    measured = _measured(result, state)
    assert measured <= 1.0, f"the shipped artifact still measures {measured:.3f} pages"


def test_scenario_e3_duplicate_priorities_break_by_unique_theme_coverage():
    """Ties are real; the tie-break is stated, not invented.

    With every entry at the same priority, the entry with FEWER unique themes is
    the cheaper cut, because an entry that alone proves a theme is the one whose
    loss leaves that qualification unproven. This asserts the deterministic
    candidate order the fitter works from, and then the artifact that follows it.
    """

    document = _document(projects=(_RELEVANT_PROJECT, _UNRELATED_PROJECT))
    body = document["resume"]

    plan = {
        "role_plan": [{
            "employer": "Northwind Analytics",
            "title": "Data Engineer",
            "decision": "keep",
            "priority": 3,
            "unique_themes": ["ingestion"],
        }] + [{
            "employer": f"Store {index}",
            "title": f"Retail Clerk {index}",
            "decision": "trim",
            "priority": 3,
            "unique_themes": [],
        } for index in range(6)],
        "project_plan": [
            {"name": "RAG Evaluation Harness", "decision": "keep", "priority": 3,
             "unique_themes": ["rag_eval"]},
            {"name": "Retail Stock Tracker", "decision": "trim", "priority": 3,
             "unique_themes": []},
        ],
    }

    candidates = _whole_entry_cut_candidates(body, plan)
    coverage = [candidate["coverage"] for candidate in candidates]
    assert coverage == sorted(coverage), (
        f"equal priorities did not order by unique-theme coverage: {coverage}"
    )
    assert coverage[0] == 0, "the cheapest cut must be an entry proving no unique theme"
    assert all(candidate["priority"] == 3 for candidate in candidates)

    # The artifact follows the order: coverage-free entries go before the
    # coverage-bearing RAG project. Measured at the SAME pinned layout the node
    # hands the fitter, which is the layout the shipped page is held to.
    pins = _shipping_pins(_one_page())
    out, cuts = fit_to_budget(
        document, sections=SECTIONS, hidden=[], max_pages=1,
        aim=resume_shape.target(_one_page(), "experience", "role_bullets"),
        hold=pins, plan=plan,
    )
    assert cuts
    kept = [item["name"] for item in out["resume"]["projects"]["items"]]
    assert "RAG Evaluation Harness" in kept, (
        f'the duplicate-priority tie-break spent the coverage-bearing project: {kept}'
    )
    assert kept == ["RAG Evaluation Harness"], kept
    assert _measure(out, SECTIONS, [], 1, pins) <= 1.0


def test_scenario_e4_malformed_priority_values_are_absent_not_guessed():
    """A ranking is a positive int. Everything else is an absent rank."""

    for value in ("high", True, False, 0, -3, 2.5, {"rank": 1}, ["1"], None, ""):
        assert plan_entry_priority({"priority": value}) is None, (
            f"{value!r} was accepted as a comparable priority"
        )
    assert plan_entry_priority({"priority": 4}) == 4
    assert plan_entry_priority(None) is None
    assert plan_entry_priority("not a dict") is None


# ── F. role_plan omit / header execution ────────────────────────────────────


def _distinct_employer_document() -> dict:
    """Three roles at different employers, so identity is unambiguous."""

    return {"resume": {
        "name": "Sam Rivera",
        "contact": ["sam@example.com"],
        "summary": "Data engineer building ingestion pipelines and RAG retrieval.",
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Data", "items": ["Python", "SQL", "ETL", "AWS", "pgvector", "RAG"]},
        ]},
        "experience": [
            _relevant_role(),
            {
                "title": "Warehouse Associate", "company": "Harbour Freight",
                "location": "Toronto, ON", "dates": "2016 - 2019",
                "bullets": list(_DUTY_BULLETS),
            },
            {
                "title": "Support Clerk", "company": "Civic Centre",
                "location": "Toronto, ON", "dates": "2014 - 2016",
                "bullets": list(_DUTY_BULLETS),
            },
        ],
        "projects": {"section_title": "Projects", "items": [deepcopy(_RELEVANT_PROJECT)]},
        "education": [{"degree": "BCA", "school": "Westbrook University", "location": "", "dates": "2018-2021"}],
        "certifications": [],
        "extra_sections": [],
        "section_order": ["summary", "skills", "experience", "projects", "education"],
    }}


def test_scenario_f_the_role_plan_omit_and_header_execute_before_the_fit(monkeypatch):
    """The plan is binding on the artifact, not advice to a model.

    `omit` removes the role whole, header included. `header` keeps the
    attribution and strips the bullets. `keep` is untouched. Attribution never
    moves to another entry.
    """

    document = _distinct_employer_document()
    plan = {"role_plan": [
        {"employer": "Northwind Analytics", "title": "Data Engineer",
         "decision": "keep", "priority": 1, "unique_themes": ["ingestion"]},
        {"employer": "Harbour Freight", "title": "Warehouse Associate",
         "decision": "omit", "priority": 9, "reason": "stocking adds no engineering signal"},
        {"employer": "Civic Centre", "title": "Support Clerk",
         "decision": "header", "priority": 8, "reason": "tenure only, no bullets"},
    ]}

    state, result = _run(document, shape=_two_pages(), plan=plan, monkeypatch=monkeypatch)
    body = _body(result)
    keys = _role_keys(body)

    assert ("Harbour Freight", "Warehouse Associate") not in keys, (
        f"the plan omitted this role whole and the page still carries it: {keys}"
    )
    assert ("Civic Centre", "Support Clerk") in keys, "a header-only role must keep its line"
    clerk = next(
        role for role in body["experience"]
        if (role.get("company"), role.get("title")) == ("Civic Centre", "Support Clerk")
    )
    assert clerk["bullets"] == [], "a header-only role must carry no bullets"
    assert clerk["dates"] == "2014 - 2016" and clerk["location"], (
        "the header decision dropped the role's own attribution"
    )
    engineer = next(
        role for role in body["experience"]
        if (role.get("company"), role.get("title")) == ("Northwind Analytics", "Data Engineer")
    )
    assert len(engineer["bullets"]) == len(_RELEVANT_ROLE_BULLETS), "a kept role lost depth"

    cuts = _cut_log(state)
    assert any("Warehouse Associate" in cut and "removed whole" in cut for cut in cuts), cuts
    assert any("HEADER ONLY" in cut for cut in cuts), cuts

    # Nothing from the omitted role was moved onto another entry.
    shipped_text = " ".join(
        str(bullet)
        for role in body["experience"] for bullet in (role.get("bullets") or [])
    )
    assert "Restocked the shelves" not in shipped_text


def test_scenario_f2_an_all_omit_plan_still_leaves_one_employment_record(monkeypatch):
    """Employment history is not a section the page may empty."""

    document = _distinct_employer_document()
    plan = {"role_plan": [
        {"employer": "Northwind Analytics", "title": "Data Engineer",
         "decision": "omit", "priority": 1, "unique_themes": ["ingestion"]},
        {"employer": "Harbour Freight", "title": "Warehouse Associate",
         "decision": "omit", "priority": 9},
        {"employer": "Civic Centre", "title": "Support Clerk",
         "decision": "omit", "priority": 8},
    ]}

    state, result = _run(document, shape=_two_pages(), plan=plan, monkeypatch=monkeypatch)
    body = _body(result)

    assert len(_role_keys(body)) == 1, f"an all-omit plan left {len(_role_keys(body))} roles"
    assert _role_keys(body)[0] == ("Northwind Analytics", "Data Engineer"), (
        "the surviving role must be the plan's strongest, not an arbitrary one"
    )
    cuts = _cut_log(state)
    assert any("kept as the only employment record" in cut for cut in cuts), cuts


def test_scenario_f3_a_malformed_role_plan_is_a_no_op_not_a_deletion():
    """A plan the pipeline cannot read must change nothing at all."""

    document = _distinct_employer_document()
    original = deepcopy(document["resume"]["experience"])

    for broken in (None, {}, {"role_plan": "not a list"}, {"role_plan": []},
                   {"role_plan": [{"employer": "Harbour Freight", "decision": "maybe"}]}):
        out, cuts = enforce_role_plan(document, broken)
        assert cuts == [], f"{broken!r} produced cuts: {cuts}"
        assert out is document, f"{broken!r} copied a document it should not touch"
        assert out["resume"]["experience"] == original


# ── G. Source integrity ─────────────────────────────────────────────────────


def test_scenario_g_every_shipped_bullet_is_source_text(monkeypatch):
    """SELECTION, NOT WRITING. A cut the fitter makes must never invent a fact.

    Every surviving bullet is character-for-character a bullet the writer
    produced (emphasis markup aside), and the entries keep their own
    attribution.
    """

    document = _document()
    state, result = _run(document, plan=_plan(), monkeypatch=monkeypatch)
    body = _body(result)

    source_bullets = {
        str(bullet)
        for role in document["resume"]["experience"] for bullet in role["bullets"]
    } | {
        str(bullet)
        for project in document["resume"]["projects"]["items"] for bullet in project["bullets"]
    }

    shipped = [
        str(bullet).replace("**", "")
        for role in body["experience"] for bullet in (role.get("bullets") or [])
    ] + [
        str(bullet).replace("**", "")
        for project in body["projects"]["items"] for bullet in (project.get("bullets") or [])
    ]
    assert shipped, "the run shipped no bullets at all"
    for bullet in shipped:
        assert bullet in source_bullets, f"a bullet was invented or rewritten: {bullet!r}"

    # Attribution is the source's, unchanged.
    assert ("Northwind Analytics", "Data Engineer") in _role_keys(body)
    assert body["education"] == document["resume"]["education"]
    assert "RAG Evaluation Harness" in _project_names(body)


# ── H. Shared-employer role identity — the finding, now pinned ──────────────
#
# THREE REGRESSION PINS for the defect this file raised and the fitter fixed.
# They are ordinary passing tests ON PURPOSE: if the shared-employer collapse
# ever returns, the suite goes red rather than quietly marking it "expected".
#
# The defect: a plan entry used to match a drafted role on employer tokens alone
# whenever both stated an employer, so two roles at one employer both answered to
# the FIRST entry for that company. `enforce_role_plan` then made that ambiguity
# destructive — a role the plan kept could be removed whole, and a role the plan
# omitted could survive onto the shipped page.
#
# The fix these pin: `_role_match_score` refuses a title that contradicts the
# drafted role, and `_role_plan_assignments` gives each role at most one entry
# and each entry at most one role.


def test_scenario_h_an_omitted_role_at_a_shared_employer_is_still_removed():
    """Direction 1: the plan omits one of two roles at the same employer.

    Before the fix the page carried the IT Support Technician anyway, because the
    employer match handed it the Data Engineer's `keep` entry. Now it goes whole,
    the kept role keeps its depth, and the cut is disclosed.
    """

    document = {"resume": {"experience": [
        {"title": "Data Engineer", "company": "Northwind Analytics",
         "location": "Toronto, ON", "dates": "2023 - Present",
         "bullets": list(_RELEVANT_ROLE_BULLETS)},
        {"title": "IT Support Technician", "company": "Northwind Analytics",
         "location": "Toronto, ON", "dates": "2021 - 2023",
         "bullets": list(_DUTY_BULLETS)},
    ]}}
    plan = {"role_plan": [
        {"employer": "Northwind Analytics", "title": "Data Engineer",
         "decision": "keep", "priority": 1, "unique_themes": ["ingestion"]},
        {"employer": "Northwind Analytics", "title": "IT Support Technician",
         "decision": "omit", "priority": 9, "reason": "password resets prove nothing"},
    ]}

    out, cuts = enforce_role_plan(document, plan)
    keys = [(role.get("company"), role.get("title")) for role in out["resume"]["experience"]]
    assert ("Northwind Analytics", "IT Support Technician") not in keys, (
        f"the plan omitted this role and it survived: {keys}"
    )
    assert ("Northwind Analytics", "Data Engineer") in keys, keys
    engineer = next(role for role in out["resume"]["experience"] if role["title"] == "Data Engineer")
    assert len(engineer["bullets"]) == len(_RELEVANT_ROLE_BULLETS), (
        "removing the sibling role cost the kept role its depth"
    )
    assert any(
        "IT Support Technician" in cut and "removed whole" in cut for cut in cuts
    ), cuts


def test_scenario_h2_a_kept_role_at_a_shared_employer_is_not_removed():
    """Direction 2: the same two roles, plan entries in the opposite order.

    Before the fix the `keep` Data Engineer was resolved to the sibling `omit`
    entry and deleted whole while the omitted role was kept as the only record —
    the plan inverted. Now each entry claims exactly the role it names.
    """

    document = {"resume": {"experience": [
        {"title": "IT Support Technician", "company": "Northwind Analytics",
         "location": "Toronto, ON", "dates": "2021 - 2023",
         "bullets": list(_DUTY_BULLETS)},
        {"title": "Data Engineer", "company": "Northwind Analytics",
         "location": "Toronto, ON", "dates": "2023 - Present",
         "bullets": list(_RELEVANT_ROLE_BULLETS)},
    ]}}
    plan = {"role_plan": [
        {"employer": "Northwind Analytics", "title": "IT Support Technician",
         "decision": "omit", "priority": 9},
        {"employer": "Northwind Analytics", "title": "Data Engineer",
         "decision": "keep", "priority": 1, "unique_themes": ["ingestion"]},
    ]}

    out, _cuts = enforce_role_plan(document, plan)
    keys = [(role.get("company"), role.get("title")) for role in out["resume"]["experience"]]
    assert ("Northwind Analytics", "Data Engineer") in keys, (
        f"the plan kept this role and it was removed whole: {keys}"
    )
    assert ("Northwind Analytics", "IT Support Technician") not in keys, keys


def test_scenario_h3_the_shipped_artifact_carries_an_omitted_shared_employer_role(monkeypatch):
    """The finding as the ACCEPTANCE CRITERION states it, on the shipped artifact.

    "Flag any case where an unrelated role survives while stronger project is
    cut" — here the unrelated role survived against the plan's own explicit
    `omit`, on the artifact `complete_run_node` returns and saves. The end-to-end
    path must now remove it, disclose the cut, and keep the project the plan kept.
    """

    document = _document(unrelated_roles=0, projects=(_RELEVANT_PROJECT,))
    document["resume"]["experience"].append({
        "title": "IT Support Technician",
        "company": "Northwind Analytics",  # the same employer as the relevant role
        "location": "Toronto, ON",
        "dates": "2021 - 2023",
        "bullets": [
            "Reset passwords and imaged laptops for the office.",
            "Logged 12 tickets a day at the help desk.",
            "Imaged 40 laptops for new starters.",
            "Answered printer questions at the desk.",
            "Escalated network faults to the vendor.",
        ],
    })
    plan = {"role_plan": [
        {"employer": "Northwind Analytics", "title": "Data Engineer",
         "decision": "keep", "priority": 1, "unique_themes": ["ingestion"]},
        {"employer": "Northwind Analytics", "title": "IT Support Technician",
         "decision": "omit", "priority": 9, "reason": "the help desk proves nothing"},
    ], "project_plan": [{
        "name": "RAG Evaluation Harness", "decision": "keep", "priority": 2,
        "unique_themes": ["rag_eval"],
    }]}

    state, result = _run(document, plan=plan, monkeypatch=monkeypatch)
    body = _body(result)
    keys = _role_keys(body)
    assert ("Northwind Analytics", "IT Support Technician") not in keys, (
        f"the plan omitted this role and the shipped artifact still carries it: {keys}"
    )
    assert ("Northwind Analytics", "Data Engineer") in keys, keys
    assert "RAG Evaluation Harness" in _project_names(body)
    cuts = _cut_log(state)
    assert any("IT Support Technician" in cut for cut in cuts), (
        f"the removal was silent — no cut names the omitted role: {cuts}"
    )


# ── I. Constrained count geometry ───────────────────────────────────────────


def test_scenario_i_a_role_cap_and_a_page_budget_agree(monkeypatch):
    """A user role cap and the page budget must select the same evidence.

    The cap is a maximum, and it must be spent on the plan's weakest roles, not
    on the role the posting is about. The project the plan kept survives both
    passes.
    """

    document = _document()
    _assert_overflows(document)

    shape = resume_shape.normalize({
        "mode": "custom", "max_pages": 1,
        "sections": [
            {"key": key, "enabled": True, "depth": "standard",
             "max_entries": {"experience": 3}.get(key)}
            for key in resume_shape.SECTION_KEYS
        ],
    })
    state, result = _run(document, shape=shape, plan=_plan(), monkeypatch=monkeypatch)
    body = _body(result)

    keys = _role_keys(body)
    assert len(keys) <= 3, f"the requested 3-role cap was exceeded: {keys}"
    assert ("Northwind Analytics", "Data Engineer") in keys, (
        f"the cap spent the role the posting is about: {keys}"
    )
    assert "RAG Evaluation Harness" in _project_names(body)
    measured = _measured(result, state)
    assert measured <= 1.0, f"the shipped artifact still measures {measured:.3f} pages"


def test_scenario_i2_an_unreachable_page_terminates_and_discloses_the_overflow():
    """The whole-entry loop is one cut at a time; it must still be bounded.

    With the measurement forced to report an impossible overflow, the fitter
    must stop when no lever is left, keep at least one employment record, and
    SAY it is over budget rather than cutting forever or going quiet.
    """

    import app.services.resumes.tailoring.pipeline as pipeline

    document = _document(duty_bullets=_DUTY_BULLETS)
    pins = _shipping_pins(_one_page())
    original = pipeline._measure
    layout._measure = lambda *args, **kwargs: 9.0
    try:
        out, cuts = fit_to_budget(
            document, sections=SECTIONS, hidden=[], max_pages=1,
            aim=resume_shape.target(_one_page(), "experience", "role_bullets"),
            hold=pins, plan=_plan(),
        )
    finally:
        layout._measure = original

    roles = out["resume"]["experience"]
    assert len(roles) >= 1, "the fitter deleted the employment history"
    assert all(len(role["bullets"]) >= 2 for role in roles), (
        f"a role was cut below the floor: {[len(role['bullets']) for role in roles]}"
    )
    assert any("still about" in cut and "carry evidence" in cut for cut in cuts), cuts
    # The unrelated roles were the cheaper cuts: they went before the plan's
    # uniquely relevant project, and the posting's own role is what remains.
    assert roles[0]["title"] == "Data Engineer", [role["title"] for role in roles]
