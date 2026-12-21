"""Regression for section-level depth: a higher-priority entry can borrow unused space."""
from __future__ import annotations

import pytest

from app.services.resumes.tailoring.depth_allocation import Entry, allocate_section, match_priority_by_name
from app.services.resumes.tailoring.prompts.prompts import fill_headroom, fill_source_evidence
from app.services.resumes.tailoring.pipeline import fit_to_budget, lint_draft_resume
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.stages import findings
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring.stages import planning
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill


def _shape(depth="standard"):
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    for section in shape["sections"]:
        if section["key"] in {"experience", "projects"}:
            section["depth"] = depth
    return shape


def _document():
    return {"resume": {"name": "Sample", "experience": [
        {"company": "Agent Works", "title": "AI Engineer", "bullets": ["Delivered an agent orchestration service with tool calling, LLM API routing, and guardrails."] * 7},
        {"company": "API Works", "title": "Software Engineer", "bullets": ["Implemented reliable API integrations and automated deployment workflows."] * 4},
        {"company": "City Delivery", "title": "Operations Coordinator", "bullets": ["Helped operations teams coordinate planning."] * 2},
    ], "projects": {"items": []}}}


PLAN = {"role_plan": [
    {"employer": "Agent Works", "title": "AI Engineer", "priority": 1, "decision": "keep"},
    {"employer": "API Works", "title": "Software Engineer", "priority": 2, "decision": "keep"},
    {"employer": "City Delivery", "title": "Operations Coordinator", "priority": 5, "decision": "trim"},
], "project_plan": [], "term_map": [{"term": "agent orchestration", "print_as": "agent orchestration", "support": "direct"}]}


def test_actual_employer_field_matches_its_plan():
    assert match_priority_by_name("Agent Works", "AI Engineer", PLAN["role_plan"]) == 1


def test_priority_one_role_borrows_slack_and_gets_first_growth_slot():
    allocation = allocate_section([Entry(0, 7, 1), Entry(1, 4, 2), Entry(2, 2, 5)], 5)
    assert allocation.budget == 15
    assert [allocation.allowance(i) for i in range(3)] == [8, 5, 2]
    room = fill_headroom(_document(), _shape(), "", PLAN)
    assert room["role_allowances"] == [8, 5, 2]
    findings = lint_draft_resume(_document(), {"role_title": "AI Engineer"}, shape=_shape(), positioning_plan=PLAN)
    assert not any("Agent Works: 7 bullets" in finding and "Cut" in finding for finding in findings)


@pytest.mark.parametrize("depth,counts", [(4, (6, 3, 2)), (5, (7, 4, 2)), (7, (8, 5, 3))])
def test_brief_standard_detailed_obey_section_budget_and_eight_bullet_ceiling(depth, counts):
    entries = [Entry(i, count, i + 1) for i, count in enumerate(counts)]
    allocation = allocate_section(entries, depth)
    assert allocation.budget == 3 * depth
    assert allocation.allowance(0) <= 8
    assert sum(min(count, allocation.allowance(i)) for i, count in enumerate(counts)) <= allocation.budget


def test_over_budget_cut_is_charged_to_weaker_role_first():
    result = allocate_section([Entry(0, 8, 1), Entry(1, 5, 2), Entry(2, 4, 5)], 5)
    assert result.allowance(0) == 8
    assert result.allowance(2) < 4


def test_operations_job_can_rank_the_operations_role_first():
    # The same rule favors operations when THAT is the hiring function; no
    # employer or software-keyword special case may decide the allocation.
    result = allocate_section([Entry(0, 2, 5), Entry(1, 4, 2), Entry(2, 7, 1)], 5)
    assert result.budget == 15
    assert result.allowance(2) == 8
    assert result.allowance(0) == 2


def test_overflow_fitter_cuts_the_weak_role_before_the_agent_role(monkeypatch):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    document = _document()
    roles = document["resume"]["experience"]
    roles[0]["bullets"].append("Deployed a guarded model-routing path with evaluated tool use.")
    roles[1]["bullets"].append("Validated client integrations with schema checks.")
    roles[2]["bullets"].extend(["Tracked dispatcher schedules."] * 2)
    monkeypatch.setattr(pipeline, "_measure", lambda draft, *_args: (
        0.9 if len(draft["resume"]["experience"][2]["bullets"]) <= 2 else 1.2
    ))
    monkeypatch.setattr(fill, "_measure", lambda draft, *_args: (
        0.9 if len(draft["resume"]["experience"][2]["bullets"]) <= 2 else 1.2
    ))
    monkeypatch.setattr(lint, "_measure", lambda draft, *_args: (
        0.9 if len(draft["resume"]["experience"][2]["bullets"]) <= 2 else 1.2
    ))
    monkeypatch.setattr(planning, "_measure", lambda draft, *_args: (
        0.9 if len(draft["resume"]["experience"][2]["bullets"]) <= 2 else 1.2
    ))
    monkeypatch.setattr(evidence, "_measure", lambda draft, *_args: (
        0.9 if len(draft["resume"]["experience"][2]["bullets"]) <= 2 else 1.2
    ))
    monkeypatch.setattr(findings, "_measure", lambda draft, *_args: (
        0.9 if len(draft["resume"]["experience"][2]["bullets"]) <= 2 else 1.2
    ))
    monkeypatch.setattr(layout, "_measure", lambda draft, *_args: (
        0.9 if len(draft["resume"]["experience"][2]["bullets"]) <= 2 else 1.2
    ))
    result, cuts = fit_to_budget(document, sections=["experience"], hidden=[],
                                 max_pages=1, aim=5, plan=PLAN)
    assert len(result["resume"]["experience"][0]["bullets"]) == 8
    assert len(result["resume"]["experience"][2]["bullets"]) == 2
    assert cuts and all("City Delivery" in cut for cut in cuts)


def test_unranked_section_keeps_original_per_entry_cap():
    result = allocate_section([Entry(0, 7), Entry(1, 4), Entry(2, 2)], 5)
    assert not result.ranked
    assert [result.allowance(i) for i in range(3)] == [5, 5, 5]


def test_projects_have_independent_slack():
    roles = allocate_section([Entry(0, 7, 1), Entry(1, 2, 5)], 5)
    projects = allocate_section([Entry(0, 5, 3), Entry(1, 1, 6)], 3)
    assert roles.allowance(0) == 8
    assert projects.allowance(0) == 5
    assert projects.budget == 6


def test_source_facts_offer_priority_one_role_before_irrelevant_numbered_operations():
    source = """Agent Works | AI Engineer
- Built agent orchestration with LLM tool calling and guardrails for production tasks.
- Automated retrieval with vector search and evaluation to catch regressions.
API Works | Software Engineer
- Integrated external APIs with retries and validation.
City Delivery | Operations Coordinator
- Reduced paper handling by 31% for delivery operations.
"""
    document = _document()
    document["resume"]["experience"][0]["bullets"] = [
        "Implemented a production service with validated outputs and reliable execution."
    ] * 7
    result = fill_source_evidence(document, source, _shape(),
                                  "Design agent orchestration with LLM tool calling", PLAN)
    assert result and result[0].startswith("Agent Works:")
    assert any("agent orchestration" in item for item in result)
