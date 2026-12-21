

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from app.services.resumes.tailoring.pipeline import (
    _LINT_METRIC_RE,
    _duplicate_claim,
    lint_draft_resume,
)
from app.services.resumes.tailoring.stages import findings

FIXTURE = Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"
JOB = {"company": "Porter Airlines Inc.", "role_title": "Intermediate Specialist, AI and Automation"}


@pytest.fixture
def shipped() -> dict:
    return json.loads(FIXTURE.read_text())


@pytest.fixture
def healthy(shipped) -> dict:

    from app.services.resumes.tailoring.stages.quality import judge_bullet

    data = deepcopy(shipped)
    resume = data["resume"]
    # Trimming for LENGTH alone does not make a resume good, and an earlier
    # version of this fixture did exactly that: six bullets per role, of which
    # four proved nothing. It measured 22% evidence and the evidence rules were
    # right to fail it. "Healthy" means every line earns its place.
    for role in resume["experience"]:
        role["bullets"] = [b for b in role["bullets"] if judge_bullet(b).is_proof][:6]
    projects = []
    for project in resume["projects"]["items"]:
        project["bullets"] = [
            b for b in project["bullets"] if judge_bullet(b).is_proof and "25.6" not in b
        ][:4]
        # TWO BULLETS OR THE PROJECT GOES — one is a fragment under the project
        # rule (owner's rule, 2026-09-22). This fixture builds a page that is
        # meant to pass, so it has to obey the rule it is being tested against.
        if len(project["bullets"]) >= 2:
            projects.append(project)
    resume["projects"]["items"] = projects
    resume["summary"] = (
        "Operations coordinator building automation used by the team - Power Automate "
        "flows, routing tools and reporting that replaced manual work at a 40-delivery-a-day "
        "distributor."
    )
    return data


# ── The metric detector ──────────────────────────────────────────────────────

@pytest.mark.parametrize("bullet", [
    "Automated reporting, eliminating 45 minutes of daily manual compilation.",
    "Managed staffing coverage for a team of 5 across assigned sites.",
    "Analyzed routing workflows for 3 drivers and roughly 40 daily deliveries.",
    "Reduced fleet travel distance by 25.6%.",
    "Cut month-end close from 6 days to 2 in 2025.",
    "Saved $1.2M in annual freight spend.",
    "Resolved incidents across 12 markets.",
    "Delivered 2.5x throughput on the same hardware.",
    "Shipped the tool to 40,000 users.",
])
def test_real_measurements_are_recognised(bullet):

    assert _LINT_METRIC_RE.search(bullet), bullet


@pytest.mark.parametrize("bullet", [
    "Built a Python 3 service for the Q3 release.",
    "Integrated AWS S3 storage for delivery photos.",
    "Documented business processes and workflow changes.",
    "Coordinated user acceptance testing and rollout of new tools.",
])
def test_version_and_quarter_numbers_are_not_measurements(bullet):

    assert not _LINT_METRIC_RE.search(bullet), bullet


def test_the_shipped_resume_no_longer_gets_the_false_metric_finding(shipped):

    findings = lint_draft_resume(shipped, JOB)
    assert not [f for f in findings if "carries no measurable outcome" in f]


# ── Allocation ───────────────────────────────────────────────────────────────

def test_an_over_long_role_is_flagged_with_how_much_to_cut(shipped):
    findings = lint_draft_resume(shipped, JOB)
    role = [f for f in findings if f.startswith("Northgate Building Supplies: 12 bullets")]
    assert role, findings
    # The auto budget is 7 per role (raised for the denser 0.5in anchor), so a
    # 12-bullet role is told to cut 5.
    assert "4-6" in role[0] and "Cut the 5" in role[0]


def test_an_over_long_project_is_flagged(shipped):
    # Seven is the ceiling for a project as for a role (owner's rule,
    # 2026-09-17); the fixture's six-bullet project is within it, so the
    # over-long case is built on top of it.
    from copy import deepcopy

    data = deepcopy(shipped)
    project = next(p for p in data["resume"]["projects"]["items"] if p["name"] == "Agentic AI Career Assistant")
    assert len(project["bullets"]) == 6
    # Six is past the aim of five; it stands only when every bullet proves
    # something, and this fixture's do not.
    aim = [f for f in lint_draft_resume(data, JOB) if 'project "Agentic AI Career Assistant" has 6 bullets where 5 is the aim' in f]
    assert aim and "Cut to 5" in aim[0]
    project["bullets"] = project["bullets"] + ["Added a second pass", "Added a third pass"]
    findings = lint_draft_resume(data, JOB)
    assert [f for f in findings if 'project "Agentic AI Career Assistant" has 8 bullets' in f and "projects carry 7" in f]
    assert not [f for f in findings if "where 5 is the aim" in f and "Agentic AI Career Assistant" in f]


def test_a_sixth_bullet_stands_when_every_bullet_proves_something(shipped):
    from copy import deepcopy

    from app.services.resumes.tailoring.stages.quality import judge_bullet

    data = deepcopy(shipped)
    role = data["resume"]["experience"][0]
    proofs = [b for b in role["bullets"] if judge_bullet(b).is_proof]
    role["bullets"] = (proofs * 3)[:6]
    assert len(role["bullets"]) == 6 and all(judge_bullet(b).is_proof for b in role["bullets"])
    findings = lint_draft_resume(data, JOB)
    assert not [f for f in findings if "where 5 is the aim" in f and f.startswith(role["company"])]


def test_a_correctly_allocated_resume_is_left_alone(healthy):

    # ALLOCATION, NOT SKILLS LABELLING. The shared layout fixture's skills
    # groups are titled "AI & Automation" / "Application & Cloud Development"
    # / "Data & Delivery Methods", which the 2026-09-22 organization check
    # correctly flags. Renaming them in the fixture drops its measured height
    # 1.2421 -> 1.2255 pages (a discrete line-wrap, not a width gradient) and
    # re-opens six layout calibrations that have nothing to do with this test.
    # The fixture stays; this test keeps its own subject.
    remaining = [
        f for f in lint_draft_resume(healthy, JOB)
        if "ORGANIZED FOR THE SCREEN AND NOT FOR THE READER" not in f
    ]
    assert not [f for f in remaining if not f.startswith("the resume fills only")], remaining
