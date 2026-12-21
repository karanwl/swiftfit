"""The two lint checks that were calling correct pages wrong.

Both were found by running 30 real resume/posting pairs through the shipping
graph and reading what the linter said about the output, not by reading the
checks. Neither is a new rule: both are the same rule, no longer misfiring.
"""
from __future__ import annotations

from copy import deepcopy

import pytest

from app.services.resumes.tailoring.pipeline import _summary_bridges_to_posting, lint_draft_resume
from app.services.resumes.tailoring.prompts.prompts import CORE_TAILORING_RULES
from app.services.resumes.tailoring.stages import findings

ANALYST_JD = """Unity Health Toronto is seeking a Data Analyst to join our Decision
Support team. Reporting to the Manager of Decision Support, the analyst supports
clinical and operational programs with the data they need to make decisions about
patient flow, capacity and quality.

Responsibilities
Build and maintain reports on length of stay, occupancy, readmission and emergency
department wait times
Write SQL against the hospital data warehouse to answer questions from program directors
Work with clinical managers to define what a metric actually means before building it
Prepare quarterly performance packages for program leadership
Support the annual capacity planning cycle with historical trend analysis
Document report logic and data definitions

Qualifications
Undergraduate degree in health informatics, statistics, epidemiology or a related field
Two or more years of analytical experience, ideally in healthcare
Strong SQL. Experience with Tableau or Power BI
Ability to explain analysis to people who are not analysts
Experience with hospital administrative data is an asset
Knowledge of Ontario health system funding models is an asset
"""


def _draft(summary: str, skills: list[str] | None = None) -> dict:
    return {"resume": {
        "name": "Daniel Okafor",
        "summary": summary,
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Analysis", "items": skills or ["Python", "SQL", "Tableau", "Excel"]},
        ]},
        "experience": [{
            "title": "Mathematics Teacher", "company": "HWDSB", "dates": "Sep 2016 - Jun 2026",
            "bullets": [
                "Analyzed four years of assessment results and redesigned the two units driving failure rates.",
                "Built a spreadsheet gradebook model the department adopted across 9 teachers.",
                "Ran the department timetable and course selection process for 3 years.",
            ],
        }],
    }}


# ── The identity finding fired on every honest career change ─────────────────

def test_an_honest_opening_that_bridges_is_left_alone():
    # The rulebook tells a career changer to open with their real title. This
    # summary does that AND names what the posting is about, so there is
    # nothing to act on - yet the check fired on 40% of pages, every one of
    # them a career change, saying "do NOT claim it" about a title the page
    # was not claiming.
    summary = (
        "Mathematics teacher who analyzes assessment data and builds the reports "
        "clinical managers plan capacity from."
    )
    findings = lint_draft_resume(
        _draft(summary), {"role_title": "Data Analyst", "company": "Unity Health"},
        job_description=ANALYST_JD,
    )
    assert not [f for f in findings if "different identity" in f]


def test_an_honest_opening_with_no_bridge_is_still_flagged():
    # The case worth a finding: a real identity and nothing connecting it to
    # the posting, so the reader is left to infer the link.
    summary = (
        "Mathematics teacher with a decade in secondary education, mentoring new "
        "staff and running the timetable for a large department."
    )
    findings = lint_draft_resume(
        _draft(summary), {"role_title": "Data Analyst", "company": "Unity Health"},
        job_description=ANALYST_JD,
    )
    assert [f for f in findings if "different identity" in f]


@pytest.mark.parametrize("summary,jd,expected", [
    ("Teacher analyzing clinical data into capacity reports.", ANALYST_JD, True),
    ("Teacher who mentors staff and runs a timetable.", ANALYST_JD, False),
    # UNKNOWN IS NOT PROVEN: this suppresses an honesty finding, so with no
    # posting to compare against it must not claim the bridge is there.
    ("Teacher analyzing clinical data into capacity reports.", "", False),
])
def test_the_bridge_is_only_claimed_when_it_is_visible(summary, jd, expected):
    assert _summary_bridges_to_posting(summary, jd) is expected


# ── Ordinary morphology was being reported as fabrication ────────────────────

SOURCE = """Daniel Okafor
EXPERIENCE
Mathematics Teacher - HWDSB
- Built a Python and SQLite pipeline over six years of public results.
- Maintained the industrial mechanic millwright equipment log.
"""


@pytest.mark.parametrize("skill", ["SQL", "SQLite", "Python", "Mechanical Systems"])
def test_a_morphological_variant_of_a_source_term_is_supported(skill):
    # "SQLite" in the source does not make "SQL" an invention, and "industrial
    # mechanic millwright" does not make "Mechanical Systems" one. Asserted on
    # the NAMED skill rather than on the finding's absence, so an unrelated
    # item in the same fixture cannot make this pass or fail by accident.
    findings = lint_draft_resume(
        _draft("Teacher building SQL reporting.", ["Python", skill, "Pipelines", "Reporting"]),
        {"role_title": "Data Analyst"}, base_resume=SOURCE,
    )
    named = " ".join(f for f in findings if "appear nowhere in the original" in f)
    assert skill not in named, named


@pytest.mark.parametrize("skill", ["Jira", "Kubernetes", "Salesforce"])
def test_a_term_the_source_never_mentions_is_still_caught(skill):
    # The check exists for exactly this, and prefix matching must not blunt it.
    findings = lint_draft_resume(
        _draft("Teacher building SQL reporting.", ["Python", skill, "Pipelines", "Reporting"]),
        {"role_title": "Data Analyst"}, base_resume=SOURCE,
    )
    named = " ".join(f for f in findings if "appear nowhere in the original" in f)
    assert skill in named, f"prefix matching must not blunt the check: {named}"


# ── The two prompt rules ─────────────────────────────────────────────────────

def test_the_skills_rule_names_the_source_as_its_subject():
    # The same lesson the certificate rule had to learn independently: a rule
    # that points at the posting to decide what MATTERS gets read, one step on,
    # as pointing at it to decide what EXISTS.
    #
    # Re-pinned 2026-09-14. The new rulebook keeps the rule and keeps the
    # source as its subject ("require direct evidence"), but it no longer
    # states the second half as plainly — the posting's role in SELECTING from
    # the source is now only implied by "useful to the posting".
    assert "require direct evidence or explicit candidate confirmation" in CORE_TAILORING_RULES
    assert "Do not stop at literal JD terms" in CORE_TAILORING_RULES


def test_the_item_count_decides_the_group_count():
    # WEAKER THAN WHAT IT REPLACES. The old rule named the failure ("TWO FULL
    # GROUPS BEAT THREE WHERE ONE IS THIN"); the new one states the principle
    # and leaves the anti-pattern unnamed.
    # Re-pinned 2026-09-18 to the compact rulebook's wording; the rule is unchanged.
    assert "group sizes and source headings are not quotas" in CORE_TAILORING_RULES
    assert "Never add filler to reach a group size" in CORE_TAILORING_RULES
