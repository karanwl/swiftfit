"""task-1: a software engineering JD must not spend precious page room on an
unrelated operations-coordinator role while leaving software projects out.

THE REPORTED FAILURE. Given a software engineering posting, a candidate whose
source resume carries both software projects (the direct evidence this posting
is buying) and one unrelated paid role (an operations coordinator stint), the
positioning plan gave "precious room" to the unrelated employment and left the
software projects out. `SELECTION_PRIORITY_CONTRACT` already states the
cross-section rule in prose ("a uniquely relevant project outranks an unrelated
... job however recent or senior"), and `plan_entry_outranks` already executes a
CORRECT plan's ranking deterministically (pinned by
`test_tailoring_editorial_guidance.py::test_a_stronger_project_beats_an_unrelated_role_on_the_comparable_scale`).
So the gap this file addresses is upstream of both of those: what the planner
model sees BEFORE it has decided anything.

THE DEFECT THIS FILE PINS THE FIX FOR. `POSITIONING_PLAN_SCHEMA` is the one
place a model sees a *concrete* `priority` number before it fills the field
in. It holds exactly ONE role and ONE project, so the ONLY numbering on a
shared "no ties, no gaps" scale two entries can honestly carry is the pair
{1, 2} — the schema's original template used `role_plan[0].priority = 1` and
`project_plan[0].priority = 2`, silently modeling "roles rank first" right
beside `SELECTION_PRIORITY_CONTRACT` insisting the two lists share ONE
comparable scale where hiring value, never section, decides the order. A
model that pattern-matches a concrete worked example more readily than it
obeys prose could reproduce exactly the reported failure (a software JD
giving precious room to an unrelated role while leaving software projects
out) even though every rule technically forbade it.

TWO WRONG FIXES WERE TRIED AND REJECTED BEFORE THIS ONE, both on lead review:
  1. Equal values (role=1, project=1) removes the section-order bias but
     creates a TIE, directly contradicting the contract's own "no ties" on
     that identical scale — the schema's worked example would then
     illustrate the violation it exists to forbid.
  2. Distinct-but-gapped values (role=5, project=2) removes the tie, but
     with only ONE role and ONE project in the schema, any gap between the
     two numbers (skipping 3 and 4, here) contradicts "no gaps" on that same
     two-entry scale — the only gapless, tie-free numbering for two entries
     is {1, 2}.

THE ACTUAL FIX honestly accepts what a two-entry "no ties, no gaps" schema
requires: with only {1, 2} available and both entries needing a value,
SOMETHING has to be the `1`. There is no numerically neutral choice — the
schema's job here is not to stay silent on ranking (it cannot, with two
slots to fill under those constraints) but to be RIGHT about the exact
scenario task-1 reports and to say so explicitly, with the inverse
documented immediately alongside. The schema now sets
`project_plan[0].priority = 1` (stronger) and `role_plan[0].priority = 2`
(weaker) — a software-engineering JD where the project directly proves a
required theme and the role (e.g. an unrelated operations-coordinator
stint) does not — and the surrounding comment names the inverse case
explicitly rather than leaving it implicit: `SELECTION_PRIORITY_CONTRACT`
states, in the same sentence, that a role which uniquely proves a required
capability outranks a project that restates it. A field-specific sentence
was also added to the prose contract naming the exact reported scenario, so
the concrete case is stated in prose, not only implied by one schema
literal.

WHAT THIS FILE DOES NOT DO. It does not claim a live-model evaluation. The
30-pair production corpus and its route/model are gated by
`audit/page-conscious-tailoring/validation/README.md`; neither invoking a real
provider nor asserting on its output is available to this task, and no such
call is made or claimed here. Every assertion below is either a static
property of the built prompt strings and schema, or a deterministic
comparison through `plan_entry_priority` / `plan_entry_outranks` — the same
two layers the codebase already uses to validate this contract elsewhere
(see `test_tailoring_editorial_guidance.py` and
`test_cross_section_selection_integration.py`). Whether a specific provider
call actually returns a plan that honours the contract is exactly the
question a real model round would answer, and this file cannot answer it.
"""

from __future__ import annotations

import json

from app.services.resumes.tailoring.prompts.prompts import (
    ENTRY_SELECTION_CONTRACT,
    POSITIONING_PLAN_SCHEMA,
    SELECTION_PRIORITY_CONTRACT,
    SELECTION_PRIORITY_ENFORCEMENT,
    build_fill_prompt,
    build_positioning_plan_prompt,
    build_simple_polish_prompt,
    build_single_stage_tailoring_prompt,
    plan_entry_outranks,
    plan_entry_priority,
)


# ── The schema's two-entry example is a labeled, tie-free, gap-free scenario ─


def test_schema_example_priorities_are_a_complete_untied_ungapped_two_entry_scale():
    """The schema holds exactly one role and one project. On a shared
    "no ties, no gaps" scale, two entries have exactly one valid numbering:
    {1, 2}. Anything else is wrong on this exact schema, for one of two
    reasons this test rules out explicitly:

    - EQUAL values tie, contradicting "no ties" on that identical scale.
    - Values with a GAP between them (e.g. role=5, project=2, skipping 3-4)
      contradict "no gaps" on a two-entry scale just as much as a tie
      contradicts "no ties" — a two-entry set's only gapless membership is
      consecutive integers starting at 1.

    Given {1, 2} is the only legal pair, SOMETHING must be the stronger `1`
    — there is no numerically neutral third option. This test pins the
    deliberate, scenario-specific choice: `project_plan[0]` is the `1`
    (stronger) and `role_plan[0]` is the `2` (weaker), illustrating the
    exact task-1 scenario (a software JD where the project directly proves
    a required theme and the role does not) rather than claiming the
    example is direction-neutral, which two entries cannot honestly be.
    """

    schema = json.loads(POSITIONING_PLAN_SCHEMA)
    role_example = schema["role_plan"][0]
    project_example = schema["project_plan"][0]

    assert isinstance(role_example["priority"], int) and not isinstance(role_example["priority"], bool)
    assert isinstance(project_example["priority"], int) and not isinstance(project_example["priority"], bool)
    assert role_example["priority"] != project_example["priority"], (
        "a tie on the shared scale contradicts the contract's own 'no ties'"
    )
    # The only untied, ungapped numbering for a two-entry scale is {1, 2}.
    assert {role_example["priority"], project_example["priority"]} == {1, 2}, (
        "with exactly one role and one project, any pairing other than "
        "{1, 2} either ties or leaves a gap on this two-entry scale"
    )
    # The deliberate, named choice: the project is the stronger entry here.
    assert project_example["priority"] == 1
    assert role_example["priority"] == 2


def test_the_inverse_case_is_documented_beside_the_schemas_directional_example():
    """The schema literal itself picks a direction (project stronger) for
    this named scenario — it is not claimed to be neutral. The mirror case
    (a role that is the direct evidence) has to be stated explicitly
    somewhere a reader of the schema will see it, so it is not left
    implicit next to a literal that only shows one direction."""

    assert (
        "a role that uniquely proves a required capability outranks a project that restates it"
        in SELECTION_PRIORITY_CONTRACT
    )
    # The contract's own general worked pairing states both directions, so
    # the schema's single directional instance is read beside prose that
    # does not itself favor a section.
    assert "a project at 2 outranks a role at 5" in SELECTION_PRIORITY_CONTRACT
    assert "a role at 2 outranks a project at 5" in SELECTION_PRIORITY_CONTRACT


def test_the_contract_states_the_reported_scenario_by_name():
    """The abstract rule already existed; this pins the concrete field case.

    A model that has seen "an unrelated warehouse shift-supervisor role" as
    the only worked example of an unrelated job might not generalize to an
    operations-coordinator stint beside software projects. Naming the actual
    reported shape closes that gap without adding a quota or an invented
    fact — it is still a comparison instruction, not a fixed rule about any
    specific employer or title.
    """

    assert "For a software engineering posting" in SELECTION_PRIORITY_CONTRACT
    assert "operations coordinator" in SELECTION_PRIORITY_CONTRACT
    assert (
        "the projects are what this posting is buying, and the unrelated job is not"
        in SELECTION_PRIORITY_CONTRACT
    )

    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)
    assert "operations coordinator" in planner


def test_the_contract_states_the_role_vs_role_case_by_name():
    """The reported Magna failure: a SOFTWARE ENGINEERING ROLE was omitted while
    an OPERATIONS COORDINATOR ROLE kept space, because the software role's broad
    themes overlapped the leading software entry (so `unique_themes` emptied and
    it read as "redundant") while the ops role's process themes looked distinct.

    The fix names both halves explicitly: (1) a software role outranks an
    operations role for a software posting, and (2) `unique_themes` empties only
    on genuine evidence duplication, never broad theme overlap.
    """

    assert "The same holds between two ROLES" in SELECTION_PRIORITY_CONTRACT
    assert (
        "a role that is itself software engineering"
        in SELECTION_PRIORITY_CONTRACT
    )
    assert (
        "outranks an operations or coordination role for a software posting"
        in SELECTION_PRIORITY_CONTRACT
    )
    assert "It is empty ONLY when another retained entry" in SELECTION_PRIORITY_CONTRACT
    assert "the SAME evidence" in SELECTION_PRIORITY_CONTRACT
    assert "not merely because it touches the same broad theme" in SELECTION_PRIORITY_CONTRACT


def test_the_contract_still_forbids_a_blanket_anti_employment_rule():
    """The fix must not read as "always prefer projects". It has to stay a
    comparison, so the same sentence keeps the inverse case (a role that
    uniquely proves a required capability beats a restating project)."""

    assert (
        "a role that uniquely proves a required capability outranks a project that restates it"
        in SELECTION_PRIORITY_CONTRACT
    )
    assert "THE NUMBER IS WHAT THIS POSTING IS BUYING, NEVER EMPLOYMENT STATUS" in SELECTION_PRIORITY_CONTRACT


def test_the_contract_ties_unique_themes_to_relevance_before_finalizing():
    """Regression: run fe851dcb093d47c0a36655a1d24c0fb0.

    An entry was given `unique_themes` naming the JD's #2-ranked theme (its own
    claim that no other retained entry proves it) and then ranked `supporting`
    at a priority worse than entries with no unique coverage at all — a
    self-contradiction `planner_ranking_is_broken` cannot see (it only compares
    two entries' declared `relevance` against each other, never an entry's
    `unique_themes` against its own label). The contract now names this
    production case explicitly and states the checkable rule.
    """

    assert "run fe851dcb093d47c0a36655a1d24c0fb0" in ENTRY_SELECTION_CONTRACT
    assert "aws_software_engineering" in ENTRY_SELECTION_CONTRACT
    assert (
        "A `unique_themes` CLAIM IS A COMMITMENT YOUR OWN `relevance`/`priority` MUST HONOUR"
        in ENTRY_SELECTION_CONTRACT
    )
    assert (
        "CANNOT BE RANKED `secondary` OR `irrelevant`, AND ITS `priority` CANNOT BE WORSE"
        in ENTRY_SELECTION_CONTRACT
    )
    assert "does its own `unique_themes` list include a theme no other kept entry" in ENTRY_SELECTION_CONTRACT

    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)
    assert "fe851dcb093d47c0a36655a1d24c0fb0" in planner
    assert "aws_software_engineering" in planner


# ── Scenario A: software JD, software projects vs. an unrelated ops role ────
# The reported failure shape, expressed as the plan the deterministic layer
# must be able to rank correctly once the planner supplies it.


def _software_jd_plan() -> tuple[dict, dict]:
    job_intent = {
        "primary_function": "design, build, and test backend software",
        "ranked_themes": [
            {
                "id": "backend_service_implementation",
                "theme": "implement and test backend services",
                "priority": 1,
                "jd_evidence": ["Design, build, and test RESTful APIs and backend services"],
            },
        ],
    }
    plan = {
        "role_plan": [{
            "employer": "Northline Logistics", "title": "Operations Coordinator",
            "dates": "2022 - 2024", "decision": "omit",
            "reason": "coordinates shipments and vendors; no software implementation evidence",
            "priority": 2, "unique_themes": [], "loss": "none: no unique theme coverage disappears",
        }],
        "project_plan": [{
            "name": "Inventory Sync API", "decision": "keep",
            "reason": "uniquely proves backend API design, implementation, and testing",
            "priority": 1, "unique_themes": ["backend_service_implementation"], "loss": "",
        }],
    }
    return job_intent, plan


def test_scenario_a_the_software_project_outranks_the_unrelated_ops_role():
    """`priority` uses 1 and 2 — a complete, adjacent, ungapped numbering for
    this two-entry universe (one role, one project). The contract's "no ties,
    no gaps" applies to how a real plan numbers every source entry it has;
    with exactly two entries to rank, 1/2 is the only numbering that is
    simultaneously untied AND gapless, so the fixture cannot be read as
    modeling the violation the contract forbids.
    """

    job_intent, plan = _software_jd_plan()
    role = plan["role_plan"][0]
    project = plan["project_plan"][0]

    # The deterministic comparison the fitter and every writer pass rely on.
    assert plan_entry_outranks(project, role) is True
    assert plan_entry_outranks(role, project) is False
    assert plan_entry_priority(project) < plan_entry_priority(role)

    # The writer receives the plan's own numbers, not a re-derived guess.
    writer_prefix, writer_suffix = build_single_stage_tailoring_prompt(
        "resume", "jd", job_intent=job_intent, positioning_plan=plan,
    )
    writer = writer_prefix + writer_suffix
    assert '"priority":1' in writer and '"priority":2' in writer
    assert '"unique_themes":["backend_service_implementation"]' in writer
    assert "Never promote a role because it is paid employment, recent, senior, or longer-tenured" in writer

    # The fill and polish passes read the same plan and the same enforcement
    # line, so a later pass cannot quietly restore the unrelated role.
    fill_prefix, fill_suffix = build_fill_prompt(
        "resume", "jd", {"resume": {"experience": [], "projects": {"items": []}}},
        {"pages": 0.8, "bullets": 3, "lines": 8}, positioning_plan=plan,
    )
    polish_prefix, polish_suffix = build_simple_polish_prompt(
        "resume", "jd", {"resume": {"experience": [], "projects": {"items": []}}},
        positioning_plan=plan,
    )
    for prompt in (fill_prefix + fill_suffix, polish_prefix + polish_suffix):
        assert SELECTION_PRIORITY_ENFORCEMENT.splitlines()[0] in prompt
        assert '"priority":1' in prompt and '"priority":2' in prompt


# ── Scenario B: the inverse — the role IS the genuine evidence ──────────────
# Proves the fix is a comparison, not an anti-employment thumb on the scale:
# when the role itself proves the posting's central theme and the project is
# the unrelated/duplicative entry, the role must outrank the project.


def _role_relevant_plan() -> tuple[dict, dict]:
    job_intent = {
        "primary_function": "design, build, and test backend software",
        "ranked_themes": [
            {
                "id": "backend_service_implementation",
                "theme": "implement and test backend services",
                "priority": 1,
                "jd_evidence": ["Design, build, and test RESTful APIs and backend services"],
            },
        ],
    }
    plan = {
        "role_plan": [{
            "employer": "Coreline Software", "title": "Backend Engineer",
            "dates": "2022 - 2024", "decision": "keep",
            "reason": "owned production REST API design, implementation, and test coverage",
            "priority": 1, "unique_themes": ["backend_service_implementation"], "loss": "",
        }],
        "project_plan": [{
            "name": "Personal Budgeting Spreadsheet Macro", "decision": "omit",
            "reason": "a personal spreadsheet macro restates no distinct backend evidence "
                      "the kept role does not already establish at greater strength",
            "priority": 2, "unique_themes": [], "loss": "none: no unique theme coverage disappears",
        }],
    }
    return job_intent, plan


def test_scenario_b_the_inverse_the_genuinely_relevant_role_outranks_the_weak_project():
    """Again 1/2: the complete, adjacent, ungapped numbering for this
    two-entry universe — see the note on scenario A."""

    job_intent, plan = _role_relevant_plan()
    role = plan["role_plan"][0]
    project = plan["project_plan"][0]

    assert plan_entry_outranks(role, project) is True
    assert plan_entry_outranks(project, role) is False
    assert plan_entry_priority(role) < plan_entry_priority(project)

    writer_prefix, writer_suffix = build_single_stage_tailoring_prompt(
        "resume", "jd", job_intent=job_intent, positioning_plan=plan,
    )
    writer = writer_prefix + writer_suffix
    assert '"priority":1' in writer and '"priority":2' in writer
    assert '"unique_themes":["backend_service_implementation"]' in writer
    # The enforcement line the writer actually reads is symmetric by
    # construction — it ranks BOTH directions on the same `priority` field,
    # so a genuinely relevant role is protected exactly as a genuinely
    # relevant project is in scenario A, and the fix is a comparison rule,
    # never a rule that always favors one section.
    assert "THE PLAN'S `priority` RANKS ROLES AND PROJECTS ON ONE SCALE" in writer
    assert "OUTRANKS EMPLOYMENT STATUS" in writer
    assert "Never promote a role because it is paid employment, recent, senior, or longer-tenured" in writer


# ── Scenario C: a second, unrelated-domain JD keeps the same mechanism ──────
# A contrasting posting (operations/logistics) where the SAME candidate's
# operations-coordinator role becomes the direct evidence and a software side
# project becomes the unrelated entry — proving the rule is JD-relative, not
# a hard-coded preference for "software" or "projects" as a category.


def test_scenario_c_a_logistics_jd_reverses_which_entry_is_relevant():
    job_intent = {
        "primary_function": "coordinate shipments, vendors, and warehouse operations",
        "ranked_themes": [
            {
                "id": "shipment_vendor_coordination",
                "theme": "coordinate shipments and vendor relationships",
                "priority": 1,
                "jd_evidence": ["Coordinate daily shipments and manage vendor relationships"],
            },
        ],
    }
    plan = {
        "role_plan": [{
            "employer": "Northline Logistics", "title": "Operations Coordinator",
            "dates": "2022 - 2024", "decision": "keep",
            "reason": "directly coordinated shipments and vendor relationships at scale",
            "priority": 1, "unique_themes": ["shipment_vendor_coordination"], "loss": "",
        }],
        "project_plan": [{
            "name": "Inventory Sync API", "decision": "omit",
            "reason": "a backend API project shares no evidence with shipment/vendor coordination",
            "priority": 2, "unique_themes": [], "loss": "none: no unique theme coverage disappears",
        }],
    }
    role = plan["role_plan"][0]
    project = plan["project_plan"][0]

    # Again 1/2: the complete, adjacent, ungapped numbering for this
    # two-entry universe — see the note on scenario A.
    assert plan_entry_outranks(role, project) is True
    assert plan_entry_priority(role) < plan_entry_priority(project)

    writer_prefix, writer_suffix = build_single_stage_tailoring_prompt(
        "resume", "jd", job_intent=job_intent, positioning_plan=plan,
    )
    writer = writer_prefix + writer_suffix
    assert '"priority":1' in writer and '"priority":2' in writer
    assert '"unique_themes":["shipment_vendor_coordination"]' in writer


# ── The planner prompt still states the general, JD-agnostic rule ───────────


def test_the_planner_prompt_keeps_the_general_rule_alongside_the_named_example():
    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)

    # The pre-existing general contract is untouched by the added example.
    assert "ONE integer scale shared by `role_plan` and `project_plan`" in planner
    assert "Number them together across both lists, with no ties and no gaps" in planner
    assert "a project at 2 outranks a role at 5" in planner
    # The added, field-specific example sits alongside it.
    assert "operations coordinator" in planner
    assert "software engineering posting" in planner
