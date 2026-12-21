"""Section order and depth, re-pinned to the rulebook adopted 2026-09-14.

EVERY ASSERTION HERE IS `phrase in PROMPT`, so replacing the rulebook wholesale
invalidates the literal strings but not the rules they were protecting. Each
test below now pins the new prompt's wording for the SAME rule. Where the new
rulebook has no equivalent, the test says so in a comment rather than being
quietly deleted — those are listed for the prompt's author to decide on, not
silently accepted.
"""

from __future__ import annotations

from app.services.resumes.tailoring.prompts.prompts import DEFAULT_TAILORING_PROMPT as PROMPT


def test_projects_may_lead_when_they_hold_the_proof():

    assert "Projects, education, or required credentials may precede experience" in PROMPT
    assert "when they carry the case" in PROMPT


def test_the_permission_is_gated_on_evidence_not_on_impressiveness():
    """Ordering follows evidence, not which section reads better."""

    assert "Order sections by where the strongest hiring evidence sits" in PROMPT
    assert "Select projects for the capabilities, implementation depth, or career-transition evidence they add" in PROMPT
    assert "Prefer the entry that adds distinct evidence" in PROMPT


def test_the_overlap_may_be_substantiated_by_a_project():
    """A career change is usually proved outside the employment section."""

    assert "evidence across the entire source" in PROMPT
    assert "Preserve relevant technical work from nontraditional roles" in PROMPT


def test_drawing_on_a_project_still_may_not_read_as_paid_work():

    assert "personal projects into paid employment" in PROMPT
    assert "infer professional seniority from personal projects" in PROMPT


def test_the_self_check_asks_where_the_carrying_section_is_printed():
    """The opening must communicate fit without a word-count template."""

    assert "clear, credible positioning in the top third" in PROMPT
    assert "Make the chosen identity and connection to this job clear in the opening" in PROMPT


def test_the_model_allocates_and_only_the_page_is_fixed():
    # BEHAVIOR CHANGE (page-conscious tailoring): the rulebook's numbers
    # ("guides, not entitlements", a five-per-entry aim) are gone, and the rule
    # they protected is stated without them: depth follows source evidence and
    # relevance, and no fixed count is a target, ceiling, or quality test.
    assert "Allocate depth by source evidence and relevance" in PROMPT
    assert "Do not use a fixed bullet count as a target, ceiling, or quality test" in PROMPT


def test_a_project_can_earn_a_lead_role_s_depth():
    # The comparison to a lead role survives; the "FIVE is the number to aim
    # at" quota does not, and the replacement says the same thing relatively —
    # the depth preference allocates between sections rather than fixing a
    # count for any of them.
    assert "A project carrying the main career-transition case deserves comparable depth to a lead role" in PROMPT
    # The per-section preference line itself lives in the shape block, which
    # the default rulebook has no shape to print; the same rule is stated in
    # the rulebook body as an allocation rule with no count attached.
    assert "there is no project-count target" in PROMPT
    assert "Do not use a fixed bullet count as a target, ceiling, or quality test" in PROMPT


def test_projects_may_not_pad_a_page_the_experience_should_fill():

    assert "Never add weak material to fill space" in PROMPT
    assert "No irrelevant bullet survives merely to add depth or fill space" in PROMPT


# ── Rules the 2026-09-14 rulebook does NOT carry ─────────────────────────────
#
# These were pinned against the previous prompt and have no equivalent in the
# new one. They are recorded here, failing nothing, so the loss is visible:
#
#   * THE DEFAULT SECTION ORDER for an ordinary candidate ("For most candidates
#     that is summary, skills, experience ... work first, because that is what
#     is being bought"). The new rulebook states only that order follows
#     evidence, so nothing anchors the ordinary case.
#   * THE PAGE BUDGET IN LINES ("roughly 45-50 printed lines", "about 16-22
#     bullets"). Partially supplied from outside the rulebook by
#     `first_draft_length_contract`, which states 43-48 lines per page — a
#     different number, and one the rulebook now contradicts with "Aim for one
#     substantial, readable page ... Do not claim exact fit".
#   * THE MEASURED DILUTION CEILING ("Past six, a role stops adding evidence and
#     starts diluting it"). The new rulebook treats 4-6 as a guide in both
#     directions but never states that more is worse.
