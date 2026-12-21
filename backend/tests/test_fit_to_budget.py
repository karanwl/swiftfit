"""A ONE-PAGE BUDGET THAT NOTHING ENFORCES IS A SUGGESTION.

THE RUN THAT PROMPTED THIS, 2026-09-22: one-page budget, the writer produced 14
bullets across three roles, the lint said "the resume runs about 1.3 pages and
does not fit ... cut the weakest supported evidence", the polisher cut some, and
`complete_run_node` measured the result — found it still over — wrote an event
saying so, and SHIPPED IT. The run's own metadata recorded the contradiction:
"budget 2 of 1 pages", "page fill 130%", density 42%.

Every pass upstream is entitled to be wrong about length. The writer allocates
before it can see a typeset page; the lint's asks are requests; the polisher is
a minimal-diff editor. What was missing is the last resort, and these tests pin
it: deterministic selection, no rewording, weakest first, and every cut named.

Owner's rule taken as the tie-break, 2026-09-22: trim to fit, then tell them
what went. A 1.3-page document labelled "1 page" is the one thing the user
explicitly did not ask for.
"""

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring.pipeline import (  # noqa: E402
    _FIT_MIN_ROLE_BULLETS,
    _fit_rank,
    fit_to_budget,
)
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.stages import findings
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring.stages import planning
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill

ONE_PAGE = {**resume_shape.default_shape(), "mode": "auto", "max_pages": 1}
TWO_PAGES = {**resume_shape.default_shape(), "mode": "auto", "max_pages": 2}
SECTIONS = ["summary", "experience", "projects"]
AIM = resume_shape.target(ONE_PAGE, "experience", "role_bullets")

#: Proof, then duties. Distinct numbers on purpose: `judge_bullet` reads a
#: repeated metric as a repeated claim, so a fixture that copies one proof line
#: into every role describes a shorter resume than it looks like and would not
#: overflow the page this pass exists to enforce.
PROOF = [
    "Cut cold search time from 32-47 seconds to 2-4 seconds by rebuilding the ranking path.",
    "Automated the weekly reconciliation that previously took 45 minutes of manual work.",
    "Reduced fleet travel distance 25.6% at comparable delivery volume using routing tools.",
    "Built ingestion across 14 applicant tracking systems with 2.5M job postings.",
    "Migrated the stack to Linux with PostgreSQL 18, Docker and systemd services.",
    "Owned WhatsApp Business API integrations with rate limiting and delivery tracking.",
    "Diagnosed 2-3 API and data validation issues per week through root-cause analysis.",
    "Raised forecast accuracy from 71% to 86% by replacing the spreadsheet with SQL models.",
    "Cut month-end close from 6 days to 2 by rebuilding the reconciliation workflow.",
    "Eliminated 12 hours of weekly manual entry by integrating the CRM with the ERP.",
    "Supported 13 users across nine coordinators after a phased rollout.",
    "Served 1,553 graded results from a labelled evaluation set for QA.",
]
DUTIES = [
    "Gathered requirements from operations users and management for internal tools.",
    "Participated in iterative development and refinement of internal tools.",
    "Documented routing, planning and reporting workflows for future maintenance.",
    "Developed and maintained Python backend functionality for internal applications.",
    "Translated business requirements into backend workflows and validation logic.",
    "Wrote SQL queries to retrieve, validate and prepare data for reporting.",
    "Used Git and GitHub for source control, change management and code reviews.",
    "Created technical documentation for application features and REST APIs.",
    "Worked on application deployment, database infrastructure and containerization.",
    "Supported the wider operations team with ad hoc requests and questions.",
]


def _roles_at(counts: list[int], *, proof_each: int = 1) -> dict:
    roles = []
    for i, n in enumerate(counts):
        bullets = [PROOF[(i * 5 + k) % len(PROOF)] for k in range(min(proof_each, n))]
        bullets += [f"{DUTIES[(i * 4 + j) % len(DUTIES)]} ({i}.{j})" for j in range(n - len(bullets))]
        roles.append({
            "title": f"Engineer {i}", "company": f"Employer {i}", "location": "Toronto, ON",
            "dates": f"20{20 + i} - 20{21 + i}", "bullets": bullets,
        })
    return {"resume": {
        "name": "A", "contact": ["a@example.com"], "summary": "Software developer.",
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Languages & Backend", "items": ["Python", "FastAPI", "PostgreSQL", "Pydantic", "Pytest"]},
            {"title": "Databases & Data", "items": ["pgvector", "RAG", "Vector Search", "SQL"]},
        ]},
        "experience": roles, "projects": {"section_title": "", "items": []},
        "education": [{"degree": "BCA", "school": "DAV", "location": "", "dates": "2018-2021"}],
        "certifications": [], "extra_sections": [],
        "section_order": ["summary", "skills", "experience", "education"],
    }}


def _with_projects(resume: dict) -> dict:
    """The real run's projects, at the depth the writer gave them.

    Distinct bullets rather than one number repeated: `judge_bullet` reads a
    metric claimed on five lines as five interchangeable lines, so a fixture
    built by copying one proof bullet describes a document that is already
    shorter than it prints.
    """

    names = [
        "Smart Logistics Routing & Delivery Management Platform",
        "AWS Data Lakehouse - STEDI Human Balance Analytics",
        "Agentic Resume Tailoring Platform",
        "Real-Time Fleet Telemetry Dashboard",
    ]
    resume["resume"]["projects"] = {"section_title": "Projects", "items": [
        {
            "name": name,
            "bullets": [
                PROOF[(index * 3 + k) % len(PROOF)] if k < 2 else DUTIES[(index * 3 + k) % len(DUTIES)]
                for k in range(5)
            ],
        }
        for index, name in enumerate(names)
    ]}
    return resume


def _over_one_page() -> dict:
    """A document that genuinely will not fit one page, asserted not assumed.

    THE ASSERTION IS AGAINST THE RESOLVED LAYOUT, which is what the renderer
    ships and what `fit_to_budget` measures — margins at 0.3in, leading 0.95,
    type at its floor. A fixture that only overflows at the *default* layout is
    a fixture the fitter can absorb by tightening, which is not the case this
    pass exists for.
    """

    resume = _with_projects(_roles_at([6, 5, 5, 4], proof_each=3))
    resolved = _measure(resume)
    assert resolved > 1.0, f"the fixture stopped overflowing one page ({resolved:.2f})"
    return resume


def _measure(resume, *, max_pages=1):
    from app.services.resumes.tailoring.pipeline import _measure as measure_fit

    return measure_fit(resume, SECTIONS, [], max_pages)


def _fit(resume, *, max_pages=1, sections=SECTIONS, aim=AIM):
    return fit_to_budget(resume, sections=sections, hidden=[], max_pages=max_pages, aim=aim)


# ── The control ─────────────────────────────────────────────────────────────


def test_a_document_that_already_fits_is_untouched():
    short = _roles_at([3, 3])
    assert _measure(short) <= 1.0
    result, cuts = _fit(short)
    assert cuts == []
    assert result is short, "a fitting document must not be copied, let alone edited"


def test_a_two_page_budget_leaves_the_same_document_alone():
    # The ceiling is the user's, not a target: three roles at the aim fit two
    # pages, and a trimmer that ignores the budget would cut them anyway.
    resume = _roles_at([5, 5, 5])
    result, cuts = _fit(resume, max_pages=2)
    assert cuts == []
    assert result["resume"]["experience"][0]["bullets"] == resume["resume"]["experience"][0]["bullets"]


# ── It fits ─────────────────────────────────────────────────────────────────


def test_a_one_page_budget_is_actually_honoured():
    resume = _over_one_page()
    result, cuts = _fit(resume)
    assert cuts, "nothing was cut from a document that does not fit"
    assert _measure(result) <= 1.0, f"still {_measure(result):.2f} pages"


def test_the_cuts_are_named_for_the_person_whose_resume_it_is():
    result, cuts = _fit(_over_one_page())
    # "Trim to fit, then tell them what went" — a cut nobody is told about is a
    # line that vanished. Every cut names the role or the project it came from.
    assert cuts
    assert all(c.strip() for c in cuts)
    assert any("Employer 0" in c for c in cuts), cuts
    assert any("dropped for length" in c for c in cuts), cuts


# ── What it is allowed to touch ─────────────────────────────────────────────


def test_a_role_is_never_cut_below_two_bullets():
    # One bullet is a summary of a job, not a record of it, and a role the page
    # cannot afford is a role to drop whole — which this pass never does.
    result, _cuts = _fit(_over_one_page())
    for role in result["resume"]["experience"]:
        assert len(role["bullets"]) >= _FIT_MIN_ROLE_BULLETS, role["company"]


def test_education_and_certifications_are_facts_and_are_untouched():
    resume = _over_one_page()
    resume["resume"]["certifications"] = ["DeepLearning.AI - RAG"]
    result, _cuts = _fit(resume)
    assert result["resume"]["education"] == resume["resume"]["education"]
    assert result["resume"]["certifications"] == ["DeepLearning.AI - RAG"]
    assert result["resume"]["name"] == "A"


def test_a_bullet_is_removed_whole_and_never_rewritten():
    resume = _over_one_page()
    original = {
        str(b) for role in resume["resume"]["experience"] for b in role["bullets"]
    }
    result, _cuts = _fit(resume)
    # Every surviving bullet is one that was there before, character for
    # character: this pass selects, it does not edit prose.
    for role in result["resume"]["experience"]:
        for bullet in role["bullets"]:
            assert str(bullet) in original, bullet


# ── How it chooses ──────────────────────────────────────────────────────────


def test_the_weakest_bullet_is_ranked_first():
    doc = _roles_at([3, 3])["resume"]
    ranked = [ref for *_rest, ref in _fit_rank(doc)]
    from app.services.resumes.tailoring.stages.quality import judge_bullet

    by_ref = {}
    for index, role in enumerate(doc["experience"]):
        for position, bullet in enumerate(role["bullets"]):
            by_ref[f"experience:{index}:{position}"] = judge_bullet(str(bullet))

    tiers = [
        (0 if by_ref[ref].is_interchangeable else 1 if not by_ref[ref].is_proof else 2)
        for ref in ranked
    ]
    assert tiers == sorted(tiers), f"a proven bullet was ranked above a weak one: {ranked}"
    assert tiers[0] == 0, "the first cut should be a bullet that could be anyone's"


def test_a_fitting_cut_leaves_the_aim_and_the_strongest_evidence_alone():
    """A QUARTER-PAGE CUT SHOULD NOT COST A ROLE ITS DEPTH.

    The first draft of this pass dropped every project whenever anything had to
    go: on a document that needed a quarter of a page it removed four projects
    and still had room to spare. What it takes now is the least project, or the
    one bullet a role holds above its aim — never a role driven under the aim to
    pay for a cut a project could cover.
    """
    resume = _over_one_page()
    aim = AIM
    result, _cuts = _fit(resume)
    assert _measure(result) <= 1.0
    counts = [len(r["bullets"]) for r in result["resume"]["experience"]]
    assert all(count <= aim for count in counts), counts
    # The leading role keeps its opening proof bullet, which is the line a
    # recruiter reads first.
    assert result["resume"]["experience"][0]["bullets"][0] == PROOF[0]


def test_bullets_above_the_aim_go_before_aimed_for_ones():
    # The writer is asked for five. A sixth is a line it was never entitled to,
    # so it is the first thing the page gives up — in document order, because
    # the rulebook says each role leads with its strongest evidence.
    resume = _over_one_page()
    counts = [len(r["bullets"]) for r in resume["resume"]["experience"]]
    assert max(counts) > AIM, "the fixture stopped carrying bullets above the aim"
    result, cuts = _fit(resume)
    for role in result["resume"]["experience"]:
        assert len(role["bullets"]) <= AIM
    assert any("above the" in c and "aim" in c for c in cuts), cuts


# ── When it runs out of levers ──────────────────────────────────────────────


def test_the_floor_holds_even_when_the_page_can_never_be_reached():
    """THE OUTCOME WORSE THAN BEING LONG, AND THE GUARD THAT PREVENTS IT.

    The cut loop takes whatever its ranking offers, one bullet at a time, and
    stops when the page fits — or, in this state, when nothing is left it is
    allowed to take. Measured with the measurement itself made to report an
    impossible overflow, because the failure is latent: every real fixture the
    trimmer meets reaches one page well before the floor, so nothing else
    exercises the branch that refuses to keep cutting.

    What must hold is the floor and the disclosure: roles keep two bullets, and
    the run says plainly that it is still over rather than going quiet.
    """
    import app.services.resumes.tailoring.pipeline as pipeline

    resume = _roles_at([5, 5, 5], proof_each=5)
    original = pipeline._measure
    layout._measure = lambda *args, **kwargs: 9.0  # never fits, at any price
    try:
        result, cuts = fit_to_budget(
            resume, sections=SECTIONS, hidden=[], max_pages=1, aim=AIM,
        )
    finally:
        layout._measure = original

    for role in result["resume"]["experience"]:
        assert len(role["bullets"]) == _FIT_MIN_ROLE_BULLETS, role["company"]
    assert any("still about" in c for c in cuts), cuts
    assert any("carry evidence" in c for c in cuts), cuts


# ── A project is shown or it is not ─────────────────────────────────────────


#: Text the promotion lint checks a candidate tool against. Any string works
#: here — a fragment is a fragment whatever the source says.
_SOURCE = "PostgreSQL, Python, PySpark, AWS S3, systemd, Parquet, Power BI."



def _with_a_fragment() -> dict:
    """Two projects — one at depth, one holding a single bullet.

    Run bc5e84cc shipped exactly this: a two-bullet project beside a one-bullet
    one, which reads as a section that ran out of room halfway through.
    """

    resume = _roles_at([3, 3])
    resume["resume"]["projects"] = {"section_title": "Projects", "items": [
        {"name": "Smart Logistics Routing", "bullets": [PROOF[0], PROOF[1], PROOF[2]]},
        {"name": "AWS Data Lakehouse - STEDI", "bullets": [DUTIES[0]]},
    ]}
    return resume


def test_a_one_bullet_project_is_dropped_whole():
    """AND ON A PAGE THAT FITS, which is where this defect actually appears.

    Run bc5e84cc shipped a two-bullet project beside a one-bullet one on a page
    with room to spare, so the sweep cannot live inside the fitter — it runs on
    every document, from `complete_run_node`.
    """
    from app.services.resumes.tailoring.pipeline import _FIT_MIN_PROJECT_BULLETS, drop_fragment_projects

    resume = _with_a_fragment()
    assert _measure(resume) <= 1.0, "the fixture should FIT — that is the point"
    result, cuts = drop_fragment_projects(resume)
    kept = [p["name"] for p in result["resume"]["projects"]["items"]]
    assert _FIT_MIN_PROJECT_BULLETS == 2
    assert kept == ["Smart Logistics Routing"], kept
    assert any("fragment" in c for c in cuts), cuts
    # The original is not mutated — the caller decides what to keep.
    assert len(resume["resume"]["projects"]["items"]) == 2
    # A document with no fragment comes back untouched and silent.
    clean, none = drop_fragment_projects(_roles_at([3, 3]))
    assert none == []
    assert clean is not None


def test_a_cut_never_leaves_a_project_holding_one_bullet():
    """THE CUT IS THE EDIT NOTHING DOWNSTREAM CAN UNDO.

    `_may_cut` refuses the second-to-last bullet, and the sweep removes a
    project that arrived as a fragment — so no path through `fit_to_budget`
    can return a one-bullet project.
    """
    from app.services.resumes.tailoring.pipeline import _FIT_MIN_PROJECT_BULLETS

    # BOTH PROJECTS ARRIVE VALID — 3 and 2 bullets — and the page is grown so
    # the trimmer has to act. What must hold is that it never takes the 2-bullet
    # project down to the fragment the rulebook forbids.
    resume = _roles_at([5, 5, 5, 5, 5], proof_each=3)
    resume["resume"]["projects"] = {"section_title": "Projects", "items": [
        {"name": "One", "bullets": [PROOF[0], PROOF[1], PROOF[2], PROOF[3], PROOF[4]]},
        {"name": "Two", "bullets": [PROOF[5], PROOF[6], PROOF[7], PROOF[8], PROOF[9]]},
    ]}
    assert _measure(resume) > 1.0, "the fixture must overflow for the trimmer to act"
    result, cuts = _fit(resume, sections=["experience", "projects"])
    assert cuts, "the page did not need trimming, so nothing was proved"
    for project in result["resume"]["projects"]["items"]:
        assert len(project["bullets"]) >= _FIT_MIN_PROJECT_BULLETS, project["name"]


def test_a_lint_names_the_fragment_and_offers_dropping_it():
    from app.services.resumes.tailoring.pipeline import lint_draft_resume

    findings = lint_draft_resume(_with_a_fragment(), None, base_resume=_SOURCE)
    fragment = [f for f in findings if "carries ONE bullet" in f]
    assert fragment, findings
    assert "AWS Data Lakehouse - STEDI" in fragment[0]
    assert "drop the project" in fragment[0]


def test_a_project_with_no_bullets_is_named_too():
    from app.services.resumes.tailoring.pipeline import lint_draft_resume

    resume = _with_a_fragment()
    resume["resume"]["projects"]["items"][1]["bullets"] = []
    findings = lint_draft_resume(resume, None, base_resume=_SOURCE)
    assert any("heading and no bullets" in f for f in findings), findings


def test_a_two_bullet_project_is_not_a_fragment():
    from app.services.resumes.tailoring.pipeline import lint_draft_resume

    resume = _with_a_fragment()
    resume["resume"]["projects"]["items"][1]["bullets"] = [PROOF[3], DUTIES[1]]
    findings = lint_draft_resume(resume, None, base_resume=_SOURCE)
    assert not [f for f in findings if "carries ONE bullet" in f], findings


# ── The overflow order is PRICED, ACROSS SECTIONS ───────────────────────────
#
# THE DEFECT THESE PIN. `fit_to_budget` could only drop a project, so on overflow
# it spent the whole project list before a role was ever considered — even a role
# the positioning plan had already decided to omit, and even when the projects it
# took were the page's only evidence for a qualification. The plan's comparable
# `priority` (1 = strongest, one scale shared by `role_plan` and `project_plan`)
# is the order the final artifact must obey. These tests inspect the RETURNED
# document and the measured fit, not the prompt.


def _unrelated_role_fixture() -> dict:
    """One employment role carrying no evidence at all, beside proof-bearing projects.

    The role states duties only — no metric, no named system, no change — which
    is what an unrelated job looks like on the page, and it is distinguishable
    from the projects by a measure the fitter already trusts (`judge_bullet`)
    rather than by a section preference.
    """

    resume = _over_one_page()
    resume["resume"]["experience"][3]["bullets"] = [
        f"{DUTIES[index]} (unrelated {index})" for index in range(5)
    ]
    assert _measure(resume) > 1.0, "the fixture must overflow for the fitter to act"
    return resume


def _plan_decisions(*, omitted_role: int, omitted_project: str | None = None) -> dict:
    """Every role and project decided, with the omitted role/project named."""

    return {
        "role_plan": [
            {
                "employer": f"Employer {index}",
                "title": f"Engineer {index}",
                "decision": "omit" if index == omitted_role else "keep",
                "reason": "scheduling history proves nothing this posting screens for"
                if index == omitted_role else "carries the posting's evidence",
            }
            for index in range(4)
        ],
        "project_plan": [
            {
                "name": name,
                "decision": "omit" if name == omitted_project else "keep",
                "reason": "telemetry work restates the roles" if name == omitted_project else "",
            }
            for name in (
                "Smart Logistics Routing & Delivery Management Platform",
                "AWS Data Lakehouse - STEDI Human Balance Analytics",
                "Agentic Resume Tailoring Platform",
                "Real-Time Fleet Telemetry Dashboard",
            )
        ],
    }


def test_an_unrelated_role_yields_before_the_projects_the_plan_kept():
    """Plan-aware fallback: the decision rank prices a ROLE against a PROJECT."""

    resume = _over_one_page()
    # Without the plan the old code took the tail project; with it, the role the
    # planner decided to omit is the cheapest whole entry on the page.
    result, cuts = fit_to_budget(
        resume, sections=SECTIONS, hidden=[], max_pages=1, aim=AIM,
        plan=_plan_decisions(omitted_role=3),
    )
    companies = [role["company"] for role in result["resume"]["experience"]]
    projects = [project["name"] for project in result["resume"]["projects"]["items"]]
    assert "Employer 3" not in companies, companies
    assert companies == ["Employer 0", "Employer 1", "Employer 2"]
    assert len(projects) == 4, f"a kept project was spent on a role the plan omitted: {projects}"
    assert _measure(result) <= 1.0
    assert any("Employer 3" in cut and "OMIT" in cut for cut in cuts), cuts


def test_the_inverse_holds_a_kept_role_survives_an_unrelated_project():
    """The order is not "roles lose" — a plan-omitted project goes first."""

    resume = _over_one_page()
    plan = _plan_decisions(omitted_role=-1, omitted_project="Real-Time Fleet Telemetry Dashboard")
    # Only the leading role is explicitly kept, so the projects are the pool.
    plan["role_plan"] = plan["role_plan"][:1]
    result, cuts = fit_to_budget(
        resume, sections=SECTIONS, hidden=[], max_pages=1, aim=AIM, plan=plan,
    )
    companies = [role["company"] for role in result["resume"]["experience"]]
    projects = [project["name"] for project in result["resume"]["projects"]["items"]]
    assert companies == ["Employer 0", "Employer 1", "Employer 2", "Employer 3"], companies
    assert "Real-Time Fleet Telemetry Dashboard" not in projects, projects
    assert "Agentic Resume Tailoring Platform" in projects
    assert _measure(result) <= 1.0
    assert any("Real-Time Fleet Telemetry Dashboard" in cut for cut in cuts), cuts


def test_the_comparable_priority_orders_a_role_against_a_project():
    """The canonical cross-section scale: one `priority`, both sections.

    1 is the strongest hiring value. A TRIMMABLE role at 8 must yield before a
    TRIMMABLE project at 2 however recent or senior the role is — that is the
    planner's contract in `prompts.SELECTION_PRIORITY_CONTRACT`. `keep` entries
    are never in this pool at all (see
    `test_a_keep_decision_is_never_a_whole_entry_cut_even_at_the_weakest_priority`
    below); this test uses `trim` for the entries priority is meant to order,
    so the assertion is actually exercising priority order and not the
    (removed) behaviour of overriding `keep`.
    """

    resume = _over_one_page()
    roles = ["Employer 0", "Employer 1", "Employer 2", "Employer 3"]
    role_priorities = {"Employer 0": 1, "Employer 1": 3, "Employer 2": 4, "Employer 3": 8}
    project_priorities = {
        "Agentic Resume Tailoring Platform": 2,
        "Smart Logistics Routing & Delivery Management Platform": 5,
        "AWS Data Lakehouse - STEDI Human Balance Analytics": 6,
        "Real-Time Fleet Telemetry Dashboard": 7,
    }
    plan = {
        "role_plan": [
            {"employer": employer, "title": employer.replace("Employer", "Engineer"),
             "decision": "trim", "priority": role_priorities[employer]}
            for employer in roles
        ],
        "project_plan": [
            {"name": name, "decision": "trim", "priority": priority}
            for name, priority in project_priorities.items()
        ],
    }
    result, cuts = fit_to_budget(
        resume, sections=SECTIONS, hidden=[], max_pages=1, aim=AIM, plan=plan,
    )
    companies = [role["company"] for role in result["resume"]["experience"]]
    projects = [project["name"] for project in result["resume"]["projects"]["items"]]
    assert "Employer 3" not in companies, companies
    assert "Agentic Resume Tailoring Platform" in projects, projects
    assert _measure(result) <= 1.0
    assert any("priority 8" in cut for cut in cuts), cuts


def test_a_keep_decision_is_never_a_whole_entry_cut_even_at_the_weakest_priority():
    """Production regression (run fe851dcb093d47c0a36655a1d24c0fb0).

    A `keep` role at priority 4 was deleted whole while priorities 1-3 (two
    `keep` projects and the lead `keep` role) printed and priorities 5-9 were
    already `omit` and never printed at all — so the `keep` role was the single
    weakest entry STILL ON THE PAGE once the fitter reached the whole-entry
    pass, and the `ranked` branch cut it purely on `priority`, never reading
    `decision`. `keep` must protect the entry from a WHOLE cut regardless of
    where its priority number falls relative to other printing entries; only
    `trim`/`header`/`omit` entries (or an entry the plan never priced) are
    eligible for that cut. The `keep` role may still lose bullets down to its
    floor via the aim cut / weakest-bullet sweep — it must not lose the entry.
    """

    resume = _over_one_page()
    roles = ["Employer 0", "Employer 1", "Employer 2", "Employer 3"]
    # Employer 3 mirrors "Aesop Strategies": a supporting KEEP role at the
    # weakest priority among entries that actually print.
    role_plan = [
        {"employer": "Employer 0", "title": "Engineer 0", "decision": "keep", "priority": 1},
        {"employer": "Employer 1", "title": "Engineer 1", "decision": "omit", "priority": 6},
        {"employer": "Employer 2", "title": "Engineer 2", "decision": "omit", "priority": 7},
        {"employer": "Employer 3", "title": "Engineer 3", "decision": "keep", "priority": 4},
    ]
    project_plan = [
        {"name": "Agentic Resume Tailoring Platform", "decision": "keep", "priority": 2},
        {"name": "Smart Logistics Routing & Delivery Management Platform", "decision": "keep", "priority": 3},
        {"name": "AWS Data Lakehouse - STEDI Human Balance Analytics", "decision": "omit", "priority": 8},
        {"name": "Real-Time Fleet Telemetry Dashboard", "decision": "omit", "priority": 9},
    ]
    plan = {"role_plan": role_plan, "project_plan": project_plan}

    result, cuts = fit_to_budget(
        resume, sections=SECTIONS, hidden=[], max_pages=1, aim=AIM, plan=plan,
    )
    companies = [role["company"] for role in result["resume"]["experience"]]
    assert "Employer 3" in companies, (
        f"a KEEP role was deleted whole even though it was only the weakest "
        f"PRINTING priority, not the weakest overall: {companies}"
    )
    role = next(r for r in result["resume"]["experience"] if r["company"] == "Employer 3")
    assert len(role.get("bullets") or []) >= _FIT_MIN_ROLE_BULLETS, (
        "a kept role that survives must still keep at least its bullet floor"
    )
    assert not any("Employer 3" in cut and "dropped for length" in cut for cut in cuts), cuts
    assert _measure(result) <= 1.0, "the page must still fit by trimming bullets, not deleting the kept role"


def test_without_a_plan_no_section_is_spent_before_the_other():
    """The fallback is NOT project-first, and it never empties the roles.

    With no plan the fitter cannot know which section carries the posting's
    evidence, so it prices each whole entry by the same `judge_bullet` verdict
    `_fit_rank` uses for individual bullets. The role here states no evidence at
    all, so it goes first — before any project — and healthy employment history
    and every project survive.
    """

    resume = _unrelated_role_fixture()
    result, cuts = fit_to_budget(resume, sections=SECTIONS, hidden=[], max_pages=1, aim=AIM)
    companies = [role["company"] for role in result["resume"]["experience"]]
    projects = [project["name"] for project in result["resume"]["projects"]["items"]]
    assert "Employer 3" not in companies, f"the evidence-free role survived: {companies}"
    assert companies, "the page must keep at least one role"
    assert len(projects) == 4, f"the fallback spent projects before a weaker role: {projects}"
    assert _measure(result) <= 1.0
    assert any("Employer 3" in cut for cut in cuts), cuts


def test_a_malformed_plan_falls_back_to_the_evidence_order():
    """Malformed plan output is just "no rank stated" — never a crash or a section."""

    resume = _unrelated_role_fixture()
    for malformed in (
        None,
        {},
        "not a dict",
        {"role_plan": "not a list"},
        {"role_plan": [{"employer": "Employer 3", "decision": "maybe"}]},
        {"role_plan": [{"employer": "Employer 3", "priority": "high"}], "project_plan": [None]},
    ):
        result, _cuts = fit_to_budget(
            resume, sections=SECTIONS, hidden=[], max_pages=1, aim=AIM, plan=malformed,
        )
        companies = [role["company"] for role in result["resume"]["experience"]]
        assert "Employer 3" not in companies, (malformed, companies)
        assert companies, malformed
        assert _measure(result) <= 1.0, malformed


def test_duplicate_priorities_cut_the_entry_with_fewer_unique_themes_first():
    """A tie is broken by the coverage the entry alone supplies, not by section.

    The planner numbers every entry, but a duplicated or malformed number must
    not let the fitter delete the one entry that proves a theme nothing else
    does. Fewer `unique_themes` goes first, whichever section it is in.
    """

    from app.services.resumes.tailoring.pipeline import _whole_entry_cut_candidates

    doc = {
        "experience": [
            {"title": "Role A", "company": "Alpha", "bullets": ["Built a dashboard."]},
            {"title": "Role B", "company": "Beta", "bullets": ["Ran the shift."]},
        ],
        "projects": {
            "items": [
                {"name": "Project A", "bullets": ["Built a pipeline."]},
                {"name": "Project B", "bullets": ["Wrote a report."]},
            ]
        },
    }
    plan = {
        "role_plan": [
            {"employer": "Alpha", "decision": "trim", "priority": 2, "unique_themes": ["t1"]},
            {"employer": "Beta", "decision": "trim", "priority": 2, "unique_themes": []},
        ],
        "project_plan": [
            {"name": "Project A", "decision": "trim", "priority": 2, "unique_themes": ["t2", "t3"]},
            {"name": "Project B", "decision": "trim", "priority": 2, "unique_themes": ["t4"]},
        ],
    }
    order = [
        (candidate["section"], candidate["label"], candidate["coverage"])
        for candidate in _whole_entry_cut_candidates(doc, plan)
    ]
    assert [coverage for _section, _label, coverage in order] == [0, 1, 1, 2], order
    assert order[0] == ("experience", "Role B — Beta", 0), order


def test_a_two_page_budget_makes_no_plan_aware_cuts():
    """The ceiling is the user's: a document that fits two pages is not trimmed."""

    resume = _roles_at([5, 5, 5])
    plan = {"role_plan": [
        {"employer": f"Employer {index}", "title": f"Engineer {index}", "decision": "trim", "priority": index + 1}
        for index in range(3)
    ]}
    result, cuts = fit_to_budget(
        resume, sections=SECTIONS, hidden=[], max_pages=2, aim=AIM, plan=plan,
    )
    assert cuts == []
    assert result is resume


def test_the_fallback_never_spends_a_section_and_never_deletes_proven_roles():
    """Neutral ordering, checked directly on the candidate list.

    An unplanned role that states a metric or a named system is NOT a candidate:
    the fitter has no comparable way to rank its evidence against a project's
    without inventing relevance, so it may only cut a job that proves nothing.
    What is left is ordered by what each entry carries — never by section.
    """

    from app.services.resumes.tailoring.pipeline import _whole_entry_cut_candidates

    doc = {
        "experience": [
            {"title": "Data Engineer", "company": "Northwind",
             "bullets": [PROOF[0], PROOF[1], PROOF[2]]},
            {"title": "Shift Supervisor", "company": "RBG",
             "bullets": [f"{DUTIES[0]} (a)", f"{DUTIES[1]} (b)"]},
        ],
        "projects": {"items": [
            {"name": "Relevant Platform", "bullets": [PROOF[3], PROOF[4]]},
            {"name": "Unrelated Dashboard", "bullets": [f"{DUTIES[2]} (c)", f"{DUTIES[3]} (d)"]},
        ]},
    }
    order = [
        (candidate["section"], candidate["label"])
        for candidate in _whole_entry_cut_candidates(doc, None)
    ]
    assert ("experience", "Data Engineer — Northwind") not in order, order
    # The evidence-free role is the cheapest whole entry on the page, so it goes
    # before every project — which is the fallback NOT being project-first.
    assert order[0] == ("experience", "Shift Supervisor — RBG"), order


def test_without_a_plan_evidence_bearing_roles_are_not_deleted_to_fit():
    """A plan-less page keeps its jobs: the fitter cuts bullets, not employment."""

    resume = _roles_at([5] * 8, proof_each=5)
    assert _measure(resume) > 1.0, "the fixture must overflow for the fitter to act"
    result, cuts = fit_to_budget(resume, sections=SECTIONS, hidden=[], max_pages=1, aim=AIM)
    assert len(result["resume"]["experience"]) == 8, "a proven role was deleted without a plan"
    assert not any("dropped for length" in cut and "Employer" in cut for cut in cuts), cuts
    assert _measure(result) <= 1.0


def test_when_nothing_can_be_cut_the_overflow_is_reported_not_the_roles():
    """The guard against the fitter emptying the page to buy a fit it cannot get.

    With the measurement forced to report an impossible overflow, the whole-entry
    pass must still refuse to drop a role that carries evidence: the honest
    answer is the overflow message, not a shorter career.
    """

    import app.services.resumes.tailoring.pipeline as pipeline

    resume = _over_one_page()
    original = pipeline._measure
    layout._measure = lambda *args, **kwargs: 9.0
    try:
        result, cuts = fit_to_budget(resume, sections=SECTIONS, hidden=[], max_pages=1, aim=AIM)
    finally:
        layout._measure = original

    assert len(result["resume"]["experience"]) == 4, "a role carrying evidence was dropped"
    assert any("still about" in cut for cut in cuts), cuts
    assert any("carry evidence" in cut for cut in cuts), cuts


def _headline_balance_fixture():
    """Two jobs and a two-bullet project, with one overlong supporting job."""
    return {"resume": {
        "name": "Ada", "target_title": "Data Engineer | Python · Spark",
        "contact": ["ada@example.com"], "summary": "Building reliable pipelines for operations teams.",
        "experience": [
            {"title": "Lead Engineer", "company": "Northwind", "subtitle": "Python · Spark",
             "bullets": [PROOF[0], PROOF[1]]},
            {"title": "Analyst", "company": "Northgate", "subtitle": "SQL · Tableau",
             "bullets": [PROOF[2], PROOF[3], DUTIES[0], DUTIES[1], DUTIES[2]]},
        ],
        "projects": {"section_title": "Projects", "items": [
            {"name": "Route planner", "subtitle": "Python · routing",
             "bullets": [PROOF[4], PROOF[5]]},
        ]},
        "skills": {"section_title": "Skills", "groups": []},
        "education": [], "certifications": [],
    }}


def test_headline_balance_pays_for_a_line_from_an_overlong_entry_before_dropping_a_project(monkeypatch):
    """A headline must not turn a healthy project into one line or erase it.

    Simulated measurement means only ONE printed line must go. The old ordering
    deleted the entire project before ever considering the duty lines in the
    five-bullet role. The new ordering keeps both entries and trims one weak
    bullet, then checks the page again.
    """
    import app.services.resumes.tailoring.pipeline as pipeline

    resume = _headline_balance_fixture()
    original = resume["resume"]["experience"][1]["bullets"][:]
    monkeypatch.setattr(pipeline, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" and len(role["bullets"]) >= 5
                        for role in draft["resume"]["experience"]) else 1.05
    ))
    monkeypatch.setattr(fill, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" and len(role["bullets"]) >= 5
                        for role in draft["resume"]["experience"]) else 1.05
    ))
    monkeypatch.setattr(lint, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" and len(role["bullets"]) >= 5
                        for role in draft["resume"]["experience"]) else 1.05
    ))
    monkeypatch.setattr(planning, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" and len(role["bullets"]) >= 5
                        for role in draft["resume"]["experience"]) else 1.05
    ))
    monkeypatch.setattr(evidence, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" and len(role["bullets"]) >= 5
                        for role in draft["resume"]["experience"]) else 1.05
    ))
    monkeypatch.setattr(findings, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" and len(role["bullets"]) >= 5
                        for role in draft["resume"]["experience"]) else 1.05
    ))
    monkeypatch.setattr(layout, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" and len(role["bullets"]) >= 5
                        for role in draft["resume"]["experience"]) else 1.05
    ))
    result, cuts = fit_to_budget(
        resume, sections=SECTIONS, hidden=[], max_pages=1, aim=7,
        plan={"role_plan": [
            {"employer": "Northwind", "decision": "keep"},
            {"employer": "Northgate", "decision": "trim"},
        ], "project_plan": [{"name": "Route planner", "decision": "keep"}]},
    )
    assert len(result["resume"]["projects"]["items"]) == 1
    assert all(len(role["bullets"]) >= 2 for role in result["resume"]["experience"])
    assert len(result["resume"]["projects"]["items"][0]["bullets"]) == 2
    assert len(result["resume"]["experience"][1]["bullets"]) == 4
    assert len(original) == 5 and len(resume["resume"]["experience"][1]["bullets"]) == 5
    assert any("Northgate" in message and "headline" in message for message in cuts), cuts


def test_no_headline_follows_existing_plan_aware_whole_entry_order(monkeypatch):
    import app.services.resumes.tailoring.pipeline as pipeline

    resume = _headline_balance_fixture()
    resume["resume"]["target_title"] = ""
    for entry in resume["resume"]["experience"] + resume["resume"]["projects"]["items"]:
        entry["subtitle"] = ""
    monkeypatch.setattr(pipeline, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" for role in draft["resume"]["experience"]) else 1.05
    ))
    monkeypatch.setattr(fill, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" for role in draft["resume"]["experience"]) else 1.05
    ))
    monkeypatch.setattr(lint, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" for role in draft["resume"]["experience"]) else 1.05
    ))
    monkeypatch.setattr(planning, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" for role in draft["resume"]["experience"]) else 1.05
    ))
    monkeypatch.setattr(evidence, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" for role in draft["resume"]["experience"]) else 1.05
    ))
    monkeypatch.setattr(findings, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" for role in draft["resume"]["experience"]) else 1.05
    ))
    monkeypatch.setattr(layout, "_measure", lambda draft, *_args: (
        0.99 if not any(role["company"] == "Northgate" for role in draft["resume"]["experience"]) else 1.05
    ))
    result, cuts = fit_to_budget(resume, sections=SECTIONS, hidden=[], max_pages=1, aim=7,
                                 plan={"role_plan": [
                                     {"employer": "Northwind", "decision": "keep"},
                                     {"employer": "Northgate", "decision": "trim"},
                                 ], "project_plan": [{"name": "Route planner", "decision": "keep"}]})
    assert [role["company"] for role in result["resume"]["experience"]] == ["Northwind"]
    assert any("Northgate" in message for message in cuts)


def test_headline_balance_never_creates_a_single_bullet_entry(monkeypatch):
    import app.services.resumes.tailoring.pipeline as pipeline

    resume = _headline_balance_fixture()
    # The only role with slack has three bullets. The fitter cannot fit by
    # taking two from it; after the first cut it must use another allowed lever.
    resume["resume"]["experience"][1]["bullets"] = [PROOF[2], DUTIES[0], DUTIES[1]]
    monkeypatch.setattr(pipeline, "_measure", lambda draft, *_args: 1.05)
    monkeypatch.setattr(fill, "_measure", lambda draft, *_args: 1.05)
    monkeypatch.setattr(lint, "_measure", lambda draft, *_args: 1.05)
    monkeypatch.setattr(planning, "_measure", lambda draft, *_args: 1.05)
    monkeypatch.setattr(evidence, "_measure", lambda draft, *_args: 1.05)
    monkeypatch.setattr(findings, "_measure", lambda draft, *_args: 1.05)
    monkeypatch.setattr(layout, "_measure", lambda draft, *_args: 1.05)
    result, _ = fit_to_budget(resume, sections=SECTIONS, hidden=[], max_pages=1, aim=5)
    for role in result["resume"]["experience"]:
        assert len(role["bullets"]) >= 2
    for project in result["resume"]["projects"]["items"]:
        assert len(project["bullets"]) >= 2


def test_headline_rich_page_keeps_complete_jobs_and_projects_in_rendered_pdf():
    """The actual renderer agrees: added headline lines are paid for by surplus
    bullets, not by deleting a section or shrinking an entry to one bullet."""
    from app.services.resumes.tailoring.rendering import layout_policy
    from app.services.resumes.tailoring.rendering.layout_fit import page_verdict

    resume = _over_one_page()
    for role in resume["resume"]["experience"]:
        role["subtitle"] = "Python · Spark · AWS"
    for project in resume["resume"]["projects"]["items"]:
        project["subtitle"] = "Python · Airflow"
    result, cuts = _fit(resume)
    doc = result["resume"]
    assert any("balance the headline lines" in message for message in cuts)
    assert len(doc["experience"]) == len(resume["resume"]["experience"])
    assert len(doc["projects"]["items"]) == len(resume["resume"]["projects"]["items"])
    assert all(len(entry["bullets"]) >= 2 for entry in doc["experience"] + doc["projects"]["items"])
    assert all(entry["subtitle"] for entry in doc["experience"] + doc["projects"]["items"])
    prefs = {"section_order": SECTIONS, "hidden_sections": [], "pins": {}}
    layout = layout_policy.resolve(result, prefs, max_pages=1)
    verdict = page_verdict(result, layout, max_pages=1)
    assert verdict["measurement"] == "rendered"
    assert verdict["measured_page_count"] == 1 and not verdict["over_budget"]
