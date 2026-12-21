"""The positioning plan chooses which employment roles appear, and the page is
held to it.

Measured before this existed: over 78 harness runs on twelve profiles the
writer omitted a source role once, with the rulebook saying in so many words
that whole roles may be omitted. A permission is not a decision.
"""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring.pipeline import (  # noqa: E402
    _role_matches,
    _role_plan_findings,
    enforce_role_plan,
    lint_draft_resume,
)
from app.services.resumes.tailoring.prompts.prompts import (  # noqa: E402
    CORE_TAILORING_RULES,
    POSITIONING_PLAN_SCHEMA,
    build_fill_prompt,
    build_positioning_plan_prompt,
    build_simple_polish_prompt,
    build_single_stage_tailoring_prompt,
)
from app.services.resumes.tailoring.stages import findings
from app.services.resumes.tailoring import fill


def _role(title, company, bullets):
    return {"title": title, "company": company, "location": "", "dates": "2020 - 2022", "bullets": bullets}


def _draft(*roles):
    return {
        "name": "Sam Rivera", "contact": {}, "summary": "", "skills": [],
        "experience": list(roles), "education": [], "certifications": [],
    }


PLAN = {"role_plan": [
    {"employer": "Northgate Building Supplies (construction hardware distributor)", "title": "Operations Coordinator",
     "decision": "keep", "reason": "carries the reporting evidence"},
    {"employer": "Aesop Strategies Pvt. Ltd.", "title": "Data Analytics Intern",
     "decision": "trim", "reason": "one dashboard bullet supports the case"},
    {"employer": "Keystone Guard", "title": "Shift Supervisor",
     "decision": "omit", "reason": "guard scheduling proves nothing the posting asks for"},
]}


def test_an_omitted_role_on_the_page_is_a_finding():
    draft = _draft(
        _role("Operations Coordinator", "Northgate Building Supplies", ["Built a dashboard covering 40 deliveries a day."]),
        _role("Data Analytics Intern", "Aesop Strategies", ["Built a Power BI dashboard over 20 securities."]),
        _role("Shift Supervisor", "Keystone Guard", ["Investigated 8-9 incidents a week."]),
    )
    findings = _role_plan_findings(draft, PLAN)
    assert len(findings) == 1
    assert findings[0].startswith("Shift Supervisor — Keystone Guard: the positioning plan decided this role is OMITTED")
    assert "guard scheduling proves nothing" in findings[0]
    assert "header included" in findings[0]


def test_the_page_that_follows_the_plan_has_no_role_findings():
    draft = _draft(
        _role("Operations Coordinator", "Northgate Building Supplies", ["Built a dashboard."]),
        _role("Data Analytics Intern", "Aesop Strategies", ["Built a Power BI dashboard."]),
    )
    assert _role_plan_findings(draft, PLAN) == []


def test_a_kept_role_missing_from_the_page_is_a_finding():
    draft = _draft(_role("Data Analytics Intern", "Aesop Strategies", ["Built a dashboard."]))
    findings = _role_plan_findings(draft, PLAN)
    assert len(findings) == 1
    assert "decided to KEEP this role" in findings[0]
    assert "restore it from the original resume" in findings[0]


def test_a_header_only_role_carrying_bullets_is_a_finding():
    plan = {"role_plan": [{"employer": "Keystone Guard", "title": "Shift Supervisor", "decision": "header", "reason": "tenure"}]}
    draft = _draft(_role("Shift Supervisor", "Keystone Guard", ["Investigated incidents.", "Adjusted schedules."]))
    findings = _role_plan_findings(draft, plan)
    assert len(findings) == 1
    assert "HEADER ONLY" in findings[0] and "2 bullet(s)" in findings[0]
    # With the bullets gone the header is exactly what was decided.
    assert _role_plan_findings(_draft(_role("Shift Supervisor", "Keystone Guard", [])), plan) == []


def test_no_plan_or_a_malformed_one_says_nothing():
    draft = _draft(_role("Shift Supervisor", "Keystone Guard", ["x"]))
    assert _role_plan_findings(draft, None) == []
    assert _role_plan_findings(draft, {}) == []
    assert _role_plan_findings(draft, {"role_plan": "not a list"}) == []
    assert _role_plan_findings(draft, {"role_plan": [{"employer": "Keystone Guard", "decision": "maybe"}]}) == []


def test_employer_matching_is_whole_containment_not_a_shared_word():
    # The source's parenthetical and the page's clean name are one employer.
    assert _role_matches({"employer": "Northgate Building Supplies (construction hardware distributor)"},
                         {"company": "Northgate Building Supplies"})
    assert _role_matches({"employer": "Aesop Strategies Pvt. Ltd."}, {"company": "Aesop Strategies"})
    # Two security firms are not one because they share "Security".
    assert not _role_matches({"employer": "Keystone Guard"}, {"company": "Acme Security"})
    # No employer on either side: the title decides.
    assert _role_matches({"employer": "", "title": "Shift Supervisor"}, {"company": "", "title": "Shift Supervisor"})
    assert not _role_matches({"employer": "", "title": "Shift Supervisor"}, {"company": "", "title": "Operations Coordinator"})


def test_the_lint_carries_the_plan_and_puts_the_selection_first():
    draft = _draft(
        _role("Operations Coordinator", "Northgate Building Supplies", ["Built a dashboard covering 40 deliveries a day."]),
        _role("Data Analytics Intern", "Aesop Strategies", ["Built a Power BI dashboard over 20 securities."]),
        _role("Shift Supervisor", "Keystone Guard", ["Investigated 8-9 incidents a week."]),
    )
    findings = lint_draft_resume(draft, positioning_plan=PLAN)
    assert findings and "OMITTED" in findings[0]
    assert not any("OMITTED" in f for f in lint_draft_resume(draft))


def test_every_prompt_in_the_chain_carries_the_selection():
    assert '"role_plan"' in POSITIONING_PLAN_SCHEMA
    planner, _ = build_positioning_plan_prompt("resume text", {"role_family": "x"}, page_budget=1)
    assert "`role_plan` IS THE EMPLOYMENT SELECTION" in planner
    # "roughly 12-16 evidence bullets" was measured against the DEFAULT
    # 10pt/0.5in layout, and the planner selected against it: a real Cisco run
    # dropped the Projects section - the page's only quantified outcomes -
    # when the skills section grew. BEHAVIOR CHANGE (page-conscious
    # tailoring): the layout no longer tightens at all, so the planner is no
    # longer told it does; the ceiling is stated as a ceiling with no content
    # quotas, and the geometry is compared before any cut.
    assert "ceiling of 1 page(s)" in planner
    assert "creates no content quotas" in planner
    assert "roughly 12-16 evidence bullets" not in planner
    assert "When measured geometry shows the document exceeds its page ceiling" in planner
    planner_two, _ = build_positioning_plan_prompt("resume text", {"role_family": "x"}, page_budget=2)
    assert "ceiling of 2 page(s)" in planner_two
    writer, _ = build_single_stage_tailoring_prompt("resume", "jd")
    assert "`role_plan` in the fixed plan is the employment selection" in writer
    assert "role decided `omit` does not appear on the page at all" in writer
    # The default rulebook says it in its own voice, so a user reading the
    # default prompt in Settings sees where the selection comes from.
    assert "`fixed_positioning_plan.role_plan` is supplied" in CORE_TAILORING_RULES
    fill, _ = build_fill_prompt("resume", "jd", {"experience": []}, {"lines": 5, "bullets": 3, "pages": 0.8, "missing_pages": 0.2})
    assert "decided `omit` is NEVER restored" in fill
    polish, _ = build_simple_polish_prompt("resume", "jd", {"experience": []})
    assert "remove a role it decided `omit`" in polish


def test_a_plan_without_a_role_plan_degrades_visibly_instead_of_requeueing():
    """Shipped without a live round on the production model, so a planner that
    never returns the key must not turn every run into an endless requeue."""

    from tests.test_simple_tailoring_pipeline import FakeRuntime, JOB_INTENT, POSITIONING_PLAN
    from app.services.resumes.tailoring.pipeline import plan_positioning_node

    class Recording(FakeRuntime):
        def __init__(self, replies):
            super().__init__(replies)
            self.events = []

        def event(self, agent, status, message, data=None):
            self.events.append((agent, status, message))

    bare = {k: v for k, v in POSITIONING_PLAN.items() if k != "role_plan"}
    runtime = Recording({"resume_positioning_planner": bare})
    state = {"runtime": runtime, "base_resume": "x", "job_intent": JOB_INTENT, "company": "", "role_title": ""}
    planned = plan_positioning_node(state)
    assert planned["positioning_plan"]["role_plan"] == []
    assert any("no role_plan" in message for _agent, _status, message in runtime.events)

    runtime = Recording({"resume_positioning_planner": POSITIONING_PLAN})
    planned = plan_positioning_node({**state, "runtime": runtime})
    assert planned["positioning_plan"]["role_plan"] == POSITIONING_PLAN["role_plan"]
    assert runtime.events == []


def test_the_planner_is_told_the_page_budget_of_the_shape():
    from tests.test_simple_tailoring_pipeline import FakeRuntime, JOB_INTENT, POSITIONING_PLAN
    from app.services.resumes.tailoring.pipeline import plan_positioning_node

    runtime = FakeRuntime({"resume_positioning_planner": POSITIONING_PLAN})
    runtime.shape = {"mode": "custom", "max_pages": 2, "sections": []}
    plan_positioning_node({"runtime": runtime, "base_resume": "x", "job_intent": JOB_INTENT, "company": "", "role_title": ""})
    # BEHAVIOR CHANGE (page-conscious tailoring): the budget is stated as the
    # selected layout's ceiling with no content quotas, and the planner is
    # told the geometry decides after generation rather than a bullet count.
    assert "ceiling of 2 page(s)" in runtime.calls[0][1]
    assert "creates no content quotas" in runtime.calls[0][1]


# ── The lint has a deterministic half, and this is it ───────────────────────
#
# A PERMISSION IS NOT A DECISION, AND A FINDING IS NOT AN ENFORCEMENT. Over 78
# harness runs the shipped page carried every source role in 77 of them; the
# plan's `role_plan` was then written, but only `project_plan: omit` got a
# deterministic executor (`enforce_plan_omissions`). A role the planner omitted
# could still be on the page when the fitter priced its cuts — and the fitter,
# cutting by section, took the project instead. `enforce_role_plan` runs the
# plan's own decisions on the finished document, before the page is measured.


def _three_role_draft():
    return _draft(
        _role("Operations Coordinator", "Northgate Building Supplies",
              ["Built a dashboard covering 40 deliveries a day.", "Cut month-end close from 6 days to 2."]),
        _role("Data Analytics Intern", "Aesop Strategies",
              ["Built a Power BI dashboard over 20 securities."]),
        _role("Shift Supervisor", "Keystone Guard",
              ["Investigated 8-9 incidents a week.", "Adjusted schedules for 12 guards."]),
    )


def test_the_plan_omits_a_role_whole_and_deterministically():
    draft = _three_role_draft()
    result, cuts = enforce_role_plan(draft, PLAN)
    companies = [role["company"] for role in result["experience"]]
    assert companies == ["Northgate Building Supplies", "Aesop Strategies"], companies
    # The omitted role leaves NO trace: its facts do not move to another entry.
    assert not any("RBG" in str(role.get("company")) for role in result["experience"])
    assert all("incidents" not in str(bullet) for role in result["experience"] for bullet in role["bullets"])
    assert any("Keystone Guard" in cut and "removed whole, header included" in cut for cut in cuts), cuts
    assert "guard scheduling proves nothing" in cuts[0], cuts
    # The caller decides what to keep: the draft it passed is untouched.
    assert len(draft["experience"]) == 3


def test_a_header_only_role_keeps_its_attribution_and_loses_its_bullets():
    plan = {"role_plan": [
        {"employer": "Keystone Guard", "title": "Shift Supervisor", "decision": "header", "reason": "tenure"},
    ]}
    result, cuts = enforce_role_plan(_three_role_draft(), plan)
    header = result["experience"][2]
    assert header["bullets"] == []
    assert header["title"] == "Shift Supervisor"
    assert header["company"] == "Keystone Guard"
    assert header["dates"] == "2020 - 2022"
    assert any("HEADER ONLY" in cut for cut in cuts), cuts
    # With the bullets already gone there is nothing to cut and nothing returns.
    already = _draft(_role("Shift Supervisor", "Keystone Guard", []))
    same, none = enforce_role_plan(already, plan)
    assert none == [] and same is already


def test_keep_and_trim_roles_are_never_touched():
    draft = _three_role_draft()
    for decision in ("keep", "trim"):
        plan = {"role_plan": [
            {"employer": "Keystone Guard", "title": "Shift Supervisor", "decision": decision, "reason": "x"},
        ]}
        result, cuts = enforce_role_plan(draft, plan)
        assert cuts == [] and result is draft, decision


def test_at_least_one_role_survives_an_omit_everything_plan():
    draft = _three_role_draft()
    plan = {"role_plan": [
        {"employer": role["company"], "title": role["title"], "decision": "omit", "reason": "x"}
        for role in draft["experience"]
    ]}
    result, cuts = enforce_role_plan(draft, plan)
    roles = result["experience"]
    assert len(roles) == 1, "employment history is not a section the page may empty"
    assert any("omitted every role" in cut and "only employment record" in cut for cut in cuts), cuts
    # The strongest ranked role is the one that stays.
    ranked = {"role_plan": [
        {"employer": "Northgate Building Supplies", "decision": "omit", "priority": 9},
        {"employer": "Aesop Strategies", "decision": "omit", "priority": 1},
        {"employer": "Keystone Guard", "decision": "omit", "priority": 5},
    ]}
    kept, _cuts = enforce_role_plan(draft, ranked)
    assert [role["company"] for role in kept["experience"]] == ["Aesop Strategies"]


def test_no_plan_or_a_malformed_one_is_a_no_op():
    draft = _three_role_draft()
    for plan in (
        None, {}, "not a dict",
        {"role_plan": "not a list"},
        {"role_plan": []},
        {"role_plan": [{"employer": "Keystone Guard", "decision": "maybe"}]},
    ):
        result, cuts = enforce_role_plan(draft, plan)
        assert result is draft and cuts == [], plan
    # An empty experience list is left alone rather than filled.
    empty, cuts = enforce_role_plan({"resume": {"experience": []}}, PLAN)
    assert empty["resume"]["experience"] == [] and cuts == []


def test_the_lint_agrees_with_the_enforcement():
    """The deterministic half must not leave the lint finding its own work undone."""

    draft = _three_role_draft()
    plan = {"role_plan": [
        {"employer": "Northgate Building Supplies", "title": "Operations Coordinator", "decision": "keep"},
        {"employer": "Aesop Strategies", "title": "Data Analytics Intern", "decision": "trim"},
        {"employer": "Keystone Guard", "title": "Shift Supervisor", "decision": "header"},
    ]}
    enforced, cuts = enforce_role_plan(draft, plan)
    assert cuts
    assert _role_plan_findings(enforced, plan) == []


# ── An employer is not an identity ──────────────────────────────────────────
#
# THE DESTRUCTIVE CASE, FOUND BY ADVERSARIAL VALIDATION. `_role_matches` matched
# on employer tokens whenever both sides stated one, so TWO roles at one company
# both resolved to the FIRST plan entry for that employer. `enforce_role_plan`
# then executed the wrong decision: the role the plan KEPT was removed whole and
# the role it OMITTED survived. Titles now decide within a shared employer, dates
# break the remaining tie, and the plan is resolved one entry per role.

_SHARED_EMPLOYER_PLAN = {"role_plan": [
    {"employer": "Northwind Analytics", "title": "Data Engineer", "decision": "keep",
     "priority": 1, "unique_themes": ["ingestion"]},
    {"employer": "Northwind Analytics", "title": "IT Support Technician", "decision": "omit",
     "priority": 9, "reason": "password resets prove nothing"},
]}


def _shared_employer_draft(*, engineer_first: bool):
    engineer = _role("Data Engineer", "Northwind Analytics", ["Built ingestion across 14 systems."])
    engineer["dates"] = "2023 - Present"
    support = _role("IT Support Technician", "Northwind Analytics", ["Reset passwords for the office."])
    support["dates"] = "2021 - 2023"
    return _draft(engineer, support) if engineer_first else _draft(support, engineer)


def test_a_shared_employer_does_not_collapse_two_role_decisions():
    """Both plan orders: the omitted role goes, the kept one stays."""

    for engineer_first in (True, False):
        draft = _shared_employer_draft(engineer_first=engineer_first)
        result, cuts = enforce_role_plan(draft, _SHARED_EMPLOYER_PLAN)
        keys = [(role["company"], role["title"]) for role in result["experience"]]
        assert ("Northwind Analytics", "IT Support Technician") not in keys, (engineer_first, keys)
        assert ("Northwind Analytics", "Data Engineer") in keys, (engineer_first, keys)
        assert any("IT Support Technician" in cut for cut in cuts), cuts


def test_a_stated_title_that_conflicts_is_not_the_same_role():
    """The identity rule, at the matcher and at the employer boundary."""

    entry = {"employer": "Northwind Analytics", "title": "Data Engineer"}
    assert _role_matches(entry, {"company": "Northwind Analytics", "title": "Data Engineer"})
    assert not _role_matches(entry, {"company": "Northwind Analytics", "title": "IT Support Technician"})
    # An older plan entry that names only the employer is still a match, because
    # there is no second identifier to contradict.
    assert _role_matches({"employer": "Northwind Analytics"},
                         {"company": "Northwind Analytics", "title": "IT Support Technician"})
    # A different employer is never the same job, whatever the title says.
    assert not _role_matches({"employer": "Acme", "title": "Data Engineer"},
                             {"company": "Northwind Analytics", "title": "Data Engineer"})


def test_dates_disambiguate_two_stints_with_one_title():
    """Same employer, same title, two stints: the entry names ONE of them."""

    older = _role("Consultant", "Acme", ["Ran discovery for 8 clients."])
    older["dates"] = "2018 - 2020"
    newer = _role("Consultant", "Acme", ["Rebuilt the reporting suite."])
    newer["dates"] = "2021 - 2023"
    draft = _draft(older, newer)
    plan = {"role_plan": [
        {"employer": "Acme", "title": "Consultant", "dates": "2021 - 2023",
         "decision": "omit", "reason": "the older engagement is the relevant one"},
    ]}
    result, cuts = enforce_role_plan(draft, plan)
    assert [role["dates"] for role in result["experience"]] == ["2018 - 2020"], cuts


def test_a_title_less_entry_at_a_shared_employer_removes_at_most_one_role():
    """One entry, one role — an under-specified entry cannot delete two jobs."""

    draft = _shared_employer_draft(engineer_first=True)
    plan = {"role_plan": [
        {"employer": "Northwind Analytics", "decision": "omit", "reason": "no title given"},
    ]}
    result, cuts = enforce_role_plan(draft, plan)
    assert len(result["experience"]) == 1, f"one entry removed {2 - len(result['experience'])} jobs"
    assert len(cuts) == 1, cuts


def test_the_plan_is_resolved_one_entry_per_role():
    """The assignment, checked directly: no entry answers for two roles."""

    from app.services.resumes.tailoring.pipeline import _role_plan_assignments

    roles = _shared_employer_draft(engineer_first=True)["experience"]
    assigned = _role_plan_assignments(roles, _SHARED_EMPLOYER_PLAN)
    assert assigned[0] is _SHARED_EMPLOYER_PLAN["role_plan"][0]
    assert assigned[1] is _SHARED_EMPLOYER_PLAN["role_plan"][1]
    # One entry and two roles: exactly one role is claimed, the other is unplanned.
    single = _role_plan_assignments(roles, {"role_plan": [{"employer": "Northwind Analytics",
                                                           "decision": "omit"}]})
    assert sum(entry is not None for entry in single) == 1, single


def test_an_exact_title_outranks_a_vague_earlier_entry():
    """SPECIFICITY BEFORE PLAN ORDER — the scrutiny counterexample.

    Two roles at one employer, no dates: "Data Engineer" and "Data Analyst". The
    plan's FIRST entry is a vague title "Data" deciding `omit`; its second is the
    exact "Data Engineer" deciding `keep`. Containment makes "Data" match both
    roles, so if the assignment ranked plan order over specificity the vague
    `omit` would claim the kept role and the page would lose it. Exact normalized
    titles now outrank containment, so the later `keep` claims its exact role and
    the vague entry takes only what is left.
    """

    from app.services.resumes.tailoring.pipeline import _role_match_score, _role_plan_assignments

    draft = _draft(
        _role("Data Engineer", "Northwind Analytics", ["Built ingestion across 14 systems."]),
        _role("Data Analyst", "Northwind Analytics", ["Built 12 Power BI dashboards."]),
    )
    vague = {"employer": "Northwind Analytics", "title": "Data", "decision": "omit", "reason": "vague"}
    exact = {"employer": "Northwind Analytics", "title": "Data Engineer", "decision": "keep", "priority": 1}
    plan = {"role_plan": [vague, exact]}

    engineer = draft["experience"][0]
    assert _role_match_score(exact, engineer) > _role_match_score(vague, engineer), (
        "an exact title must outrank a contained one"
    )

    assigned = _role_plan_assignments(draft["experience"], plan)
    assert assigned[0] is exact, "the vague entry claimed the exactly-named role"
    assert assigned[1] is vague, assigned

    result, cuts = enforce_role_plan(draft, plan)
    titles = [role["title"] for role in result["experience"]]
    assert titles == ["Data Engineer"], f"the plan's kept role was removed: {titles}"
    assert any("Data Analyst" in cut for cut in cuts), cuts


def test_a_confirming_date_range_breaks_a_tie_between_two_contained_titles():
    """After the title tier, dates decide — not plan order."""

    from app.services.resumes.tailoring.pipeline import _role_plan_assignments

    first = _role("Data", "Acme", ["x"])
    first["dates"] = "2018 - 2020"
    second = _role("Data", "Acme", ["y"])
    second["dates"] = "2021 - 2023"
    # Both titles are contained in each other (identical), so only the date range
    # can tell the entries apart; the entry stating the second stint must claim it.
    plan = {"role_plan": [
        {"employer": "Acme", "title": "Data", "dates": "2021 - 2023", "decision": "omit", "reason": "later"},
    ]}
    assigned = _role_plan_assignments([first, second], plan)
    assert assigned[1] is plan["role_plan"][0], assigned
    assert assigned[0] is None, assigned
