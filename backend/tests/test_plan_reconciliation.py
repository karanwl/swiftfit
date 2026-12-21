"""Five defects read off 18 real runs on 2026-09-17, and what now stops each.

1. The planner's identity was a 13-word capability list the writer had to open
   the summary on, so every summary opened on a stacked list the lints then
   flagged and the polisher could not touch.
2. `avoid` listed the identity's own term in 4 of 34 plans, handing the writer
   two instructions that cannot both be followed.
3. Nothing anchored the identity or the skills grouping, so the same posting
   came out as a different candidate each run.
4. The writer fused source bullets with semicolons to fit a 6-bullet cap; the
   welds were all in the draft, none introduced later.
5. The polisher was handed 12-18 findings and resolved 35% of them.
"""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring.pipeline import (  # noqa: E402
    IDENTITY_MAX_WORDS,
    POLISH_FINDINGS_LIMIT,
    lint_draft_resume,
    prioritize_findings,
    reconcile_positioning_plan,
)
from app.services.resumes.tailoring.prompts.prompts import CORE_TAILORING_RULES, build_positioning_plan_prompt  # noqa: E402
from app.services.resumes.tailoring.stages import findings


# ── 1. The identity is a noun phrase ────────────────────────────────────────


def test_a_capability_list_identity_is_trimmed_to_its_head_phrase():
    plan, notes = reconcile_positioning_plan({
        "functional_identity": "Entry-level data and analytics solution developer supporting requirements-driven "
                               "reporting, dashboard, data preparation, testing, and operational tool delivery",
    })
    assert plan["functional_identity"] == "Entry-level data and analytics solution developer"
    assert notes and "Trimmed" in notes[0]


def test_every_connector_the_planner_used_is_a_cut_point():
    for tail in (" who builds, tests, and documents", " with experience in X", " building and supporting apps",
                 ", reporting and dashboards", " that connects LLMs", " delivering dashboards", " focused on data"):
        plan, _ = reconcile_positioning_plan({"functional_identity": "Junior software developer" + tail})
        assert plan["functional_identity"] == "Junior software developer", tail


def test_a_short_identity_is_left_alone_and_a_long_one_without_a_connector_is_capped():
    plan, notes = reconcile_positioning_plan({"functional_identity": "Supply chain operations and reporting professional"})
    assert plan["functional_identity"] == "Supply chain operations and reporting professional" and notes == []
    plan, _ = reconcile_positioning_plan({"functional_identity": " ".join(["word"] * 12)})
    assert len(plan["functional_identity"].split()) == IDENTITY_MAX_WORDS


# ── 2. `avoid` cannot contain the identity ──────────────────────────────────


def test_an_avoid_term_the_identity_uses_is_dropped_and_others_kept():
    plan, notes = reconcile_positioning_plan({
        "functional_identity": "Junior software developer who builds applications",
        "avoid": ["Junior Software Developer", "Software Developer", "Azure Developer"],
    })
    assert plan["avoid"] == ["Azure Developer"]
    assert any("Dropped" in n for n in notes)


def test_reconciliation_survives_a_malformed_plan():
    assert reconcile_positioning_plan({})[0] == {}
    plan, _ = reconcile_positioning_plan({"functional_identity": "", "avoid": "not a list"})
    assert plan["avoid"] == "not a list"


# ── 4. Welded bullets ───────────────────────────────────────────────────────


def _draft(bullets):
    return {"resume": {"name": "A", "summary": "", "skills": {"section_title": "", "groups": []},
                       "experience": [{"title": "Intern", "company": "Aesop", "location": "", "dates": "2026",
                                       "bullets": bullets}],
                       "projects": {"section_title": "", "items": []}, "education": [], "certifications": []}}


def test_a_welded_bullet_is_reported_and_a_list_bullet_is_not():
    findings = lint_draft_resume(_draft([
        "Automated repetitive business processes, saving about 5 hours per week; collaborated through Git/GitHub, version control, and code reviews.",
        "Debugged malformed request data approximately 2-3 times per week, and used Git/GitHub for version control.",
        "Built a live Power BI operations dashboard giving dispatch, warehouse, and management visibility across 40 daily deliveries.",
    ]))
    weld = [f for f in findings if "weld two contributions" in f]
    assert len(weld) == 1 and "2 bullet(s)" in weld[0]


def test_the_allocation_finding_no_longer_invites_merging():
    findings = lint_draft_resume(_draft([f"Built system number {i} that cut {i * 3}% of manual work" for i in range(1, 9)]))
    over = [f for f in findings if "Cut the" in f]
    assert over and "merging" not in over[0] and "Cut means cut" in over[0]


# ── 5. The polisher's list ──────────────────────────────────────────────────


def test_findings_are_deduplicated_ranked_and_capped():
    findings = (
        ["the summary stacks capabilities (...)"] * 3
        + [f"craft finding {i}" for i in range(6)]
        + ['3 skills item(s) appear nowhere in the original resume: "Tableau"']
        + ["the summary claims ['Software Developer'], which this run's own positioning listed under `avoid`"]
        + ["Aesop: 2 bullet(s) weld two contributions into one"]
        + ["EVIDENCE DENSITY: 7/15 bullets carry evidence"]
    )
    out = prioritize_findings(findings)
    assert len(out) == POLISH_FINDINGS_LIMIT
    assert out[0].startswith("3 skills item(s) appear nowhere")
    assert "listed under `avoid`" in out[1]
    assert "weld two contributions" in out[2]
    assert out.count("the summary stacks capabilities (...)") == 1
    assert "EVIDENCE DENSITY: 7/15 bullets carry evidence" in out
    assert "craft finding 5" not in out  # unranked craft is what falls off the end


def test_prioritize_keeps_original_order_within_a_rank():
    out = prioritize_findings(["b craft", "a craft", "c craft"])
    assert out == ["b craft", "a craft", "c craft"]


# ── 1 + 2 + 3 + 4: the prompts say so too ───────────────────────────────────


def test_the_prompts_preserve_identity_constraints_and_allow_editorial_judgment():
    prefix, _ = build_positioning_plan_prompt("resume", {})
    assert "ONE noun phrase of at most six words" in prefix
    assert "`avoid` and `functional_identity` must not overlap" in prefix
    assert "Evaluate demonstrated work across the source rather than anchoring automatically" in prefix
    assert "The identity is a name, never a list" in CORE_TAILORING_RULES
    # BEHAVIOR CHANGE (page-conscious tailoring): the bullet-cap sentence is
    # gone with the quotas; the rule it carried is now stated as the reason no
    # count may override the source ("Do not use a fixed bullet count as a
    # target, ceiling, or quality test").
    assert "Do not use a fixed bullet count as a target, ceiling, or quality test" in CORE_TAILORING_RULES
    assert "Regroup, rename, merge, or retain skills groups" in CORE_TAILORING_RULES
    assert "Never add filler to reach a group size" in CORE_TAILORING_RULES
