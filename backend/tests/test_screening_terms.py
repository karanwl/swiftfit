"""The source-support map guides selection, not JD word-for-word coverage.

The page rejects unsupported terms and pasted posting prose, but does not
require every supported phrase or skill to print. Career facts still come from
the original resume; relevance and natural writing decide what earns space.
"""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring.pipeline import _screening_term_findings, lint_draft_resume  # noqa: E402
from app.services.resumes.tailoring.prompts.prompts import (  # noqa: E402
    CORE_TAILORING_RULES,
    JOB_INTENT_SCHEMA,
    POSITIONING_PLAN_SCHEMA,
    build_fill_prompt,
    build_job_intent_prompt,
    build_positioning_plan_prompt,
    build_simple_polish_prompt,
    build_single_stage_tailoring_prompt,
)
from app.services.resumes.tailoring.stages import findings
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring import fill

SOURCE = """Operations Coordinator, Northline Freight, 2022 - Present
- Rebuilt the weekly fleet report in Excel and Power BI, ending 6 hours of manual assembly.
- Reconciled 1,200 monthly invoices against carrier manifests.
Skills: Excel, Power BI, Postgres
"""

def _draft(summary="", bullets=(), skills=(), certs=()):
    return {
        "resume": {
            "name": "A", "contact": [], "summary": summary,
            "skills": {"section_title": "Skills", "groups": [{"title": "Tools", "items": list(skills)}]},
            "experience": [{"title": "Operations Coordinator", "company": "Northline Freight",
                            "location": "", "dates": "2022 - Present", "bullets": list(bullets)}],
            "projects": {"section_title": "", "items": []},
            "education": [], "certifications": list(certs), "extra_sections": [], "section_order": [],
        }
    }

def _entry(term, support, print_as="", evidence="", placement=None):
    # `bullet` BY DEFAULT, because these tests are about whether a term is on
    # the page at all. `placement` is a separate contract - "which half of the
    # page" - and the tests for it name it explicitly.
    return {"term": term, "support": support, "source_evidence": evidence, "print_as": print_as,
            "placement": placement or ("bullet" if support != "unsupported" else "omit")}

# ── The lint ────────────────────────────────────────────────────────────────

def test_a_supported_term_printed_in_its_print_as_form_is_clean():
    plan = {"term_map": [_entry("Microsoft Excel", "direct", "Microsoft Excel", "weekly fleet report in Excel")]}
    draft = _draft(bullets=["Rebuilt the weekly fleet report in **Microsoft Excel**"], skills=["Power BI"])
    assert _screening_term_findings(draft, plan, SOURCE) == []

def test_a_supported_term_printed_as_the_postings_own_term_is_clean():
    # The plan decorated it ("SQL (PostgreSQL)"); the page printed the posting's
    # exact term. A screen matching "SQL" is satisfied, so no finding.
    plan = {"term_map": [_entry("SQL", "direct", "SQL (PostgreSQL)", "Postgres")]}
    draft = _draft(skills=["SQL", "Power BI"])
    assert _screening_term_findings(draft, plan, SOURCE) == []

def test_supported_work_can_use_its_own_words_without_a_jd_phrase_quota():
    plan = {"term_map": [_entry("Microsoft Excel", "direct", "Microsoft Excel", "weekly fleet report in Excel")]}
    draft = _draft(bullets=["Rebuilt the weekly fleet report in Excel"], skills=["Excel"])
    assert _screening_term_findings(draft, plan, SOURCE) == []

def test_supported_terms_do_not_require_all_jd_names_or_tools():
    plan = {"term_map": [_entry("Power BI", "direct", "Power BI"), _entry("Java", "direct", "Java")]}
    draft = _draft(skills=["PowerBI", "JavaScript"])
    assert _screening_term_findings(draft, plan, SOURCE) == []

def test_an_unsupported_term_the_source_never_states_is_reported_as_fabrication():
    plan = {"term_map": [_entry("Tableau", "unsupported")]}
    draft = _draft(skills=["Excel", "Tableau"])
    findings = _screening_term_findings(draft, plan, SOURCE)
    assert len(findings) == 1
    assert "unsupported screening term" in findings[0]
    assert '"Tableau"' in findings[0]

def test_an_unsupported_term_the_source_plainly_states_is_not_reported():
    # The planner was wrong, the source says it; the lint checks the source
    # before calling the page a fabrication.
    plan = {"term_map": [_entry("Power BI", "unsupported")]}
    draft = _draft(skills=["Power BI"])
    assert _screening_term_findings(draft, plan, SOURCE) == []

def test_an_unsupported_term_that_is_absent_is_clean():
    plan = {"term_map": [_entry("Tableau", "unsupported"), _entry("Salesforce", "unsupported")]}
    draft = _draft(bullets=["Reconciled 1,200 invoices"], skills=["Excel"])
    assert _screening_term_findings(draft, plan, SOURCE) == []

def test_terms_are_looked_for_everywhere_on_the_page():
    plan = {"term_map": [
        _entry("PMP", "direct", "PMP"),
        _entry("Data Analysis", "direct", "Data Analysis"),
        _entry("root-cause analysis", "transferable", "root-cause analysis"),
    ]}
    draft = _draft(
        summary="Ran **root-cause analysis** on late loads",
        certs=["PMP, Project Management Institute, 2023"],
    )
    draft["resume"]["skills"]["groups"][0]["title"] = "Data Analysis"
    assert _screening_term_findings(draft, plan, SOURCE) == []

def test_no_plan_or_no_term_map_produces_nothing():
    draft = _draft(skills=["Tableau"])
    assert _screening_term_findings(draft, None, SOURCE) == []
    assert _screening_term_findings(draft, {"role_plan": []}, SOURCE) == []
    assert _screening_term_findings(draft, {"term_map": "not a list"}, SOURCE) == []

def test_malformed_entries_are_skipped():
    plan = {"term_map": [None, "x", {"support": "direct"}, {"term": "", "support": "direct"}]}
    assert _screening_term_findings(_draft(), plan, SOURCE) == []

def test_the_lint_runs_inside_lint_draft_resume():
    plan = {"term_map": [_entry("Tableau", "unsupported")]}
    draft = _draft(
        summary="Operations coordinator who rebuilt fleet reporting in Power BI and reconciles carrier invoices monthly.",
        bullets=["Rebuilt the weekly fleet report in **Power BI**, ending 6 hours of manual assembly"],
        skills=["Excel", "Power BI", "Postgres", "Tableau"],
    )
    findings = lint_draft_resume(draft, base_resume=SOURCE, positioning_plan=plan)
    assert any("unsupported screening term" in f for f in findings)

def test_a_term_stapled_to_the_end_of_a_bullet_is_not_proof():
    """THE CONTRACT ASKED FOR THIS AND GOT IT LITERALLY.

    "Print it inside the bullet that carries those actions" is satisfied, by
    a model that cannot find such a bullet, by appending the term to the
    nearest one. A real Cisco run shipped a PostgreSQL job queue "applying
    operating system fundamentals" and API retries "demonstrating networking
    concepts".
    """
    plan = {"term_map": [
        _entry("operating system fundamentals", "transferable", "operating system fundamentals"),
        _entry("networking concepts", "transferable", "networking concepts"),
    ]}
    draft = _draft(bullets=[
        "Replaced background threads with a durable PostgreSQL job queue, applying operating system fundamentals to reliable service operation.",
        "Own API integrations including retries and failure handling, demonstrating networking concepts.",
    ])
    findings = _screening_term_findings(draft, plan, SOURCE)
    stapled = [f for f in findings if "NAMING a screening term" in f]
    assert len(stapled) == 1 and "2 bullet(s)" in stapled[0]

def test_a_comma_less_bullet_is_not_its_own_tail():
    # 2 of 8 shape matches across 2,277 real bullets were whole sentences.
    plan = {"term_map": [_entry("CRM", "direct", "CRM")]}
    draft = _draft(bullets=["Utilized CRM tools to track interactions and manage the sales pipeline"])
    assert not [
        f for f in _screening_term_findings(draft, plan, "crm tools")
        if "NAMING a screening term" in f
    ]

def test_a_term_at_the_end_of_a_sentence_is_found():
    """`.` is in the token class for "Node.js" and it swallowed the full stop,
    so a term landing LAST in its bullet matched nothing and every one of them
    was reported as printing nowhere on the page. Inherited with the check."""
    plan = {"term_map": [_entry("Node.js", "direct", "Node.js", "node")]}
    draft = _draft(bullets=["Built the frontend service in Node.js."])
    assert _screening_term_findings(draft, plan, "node") == []

def test_long_jd_sentence_cannot_be_repackaged_as_a_resume_bullet_or_summary():
    from fastapi import HTTPException
    from app.services.resumes.tailoring.stages.editorial_safety import copied_jd_findings
    from app.services.resumes.tailoring.pipeline import _assert_no_copied_jd_prose
    jd = "Build scalable and reliable backend services that drive measurable business outcomes for our clients."
    base = "EXPERIENCE\nAcme | Engineer\n- Built a Python API for orders.\n"
    copied = _draft(summary="Engineer who builds scalable and reliable backend services that drive measurable business outcomes.",
                    bullets=["Built scalable and reliable backend services that drive measurable business outcomes."])
    findings = copied_jd_findings(copied, base, jd)
    assert len(findings) == 2
    assert any(f.startswith("summary:") for f in findings)
    assert any(f.startswith("role Northline Freight:") for f in findings)
    assert any("copied JD phrase" in f for f in lint_draft_resume(
        copied, base_resume=base, job_description=jd))
    copied["resume"]["projects"]["items"] = [{"name": "Personal API", "bullets": [
        "Built scalable and reliable backend services that drive measurable business outcomes."]}]
    assert any(f.startswith("project Personal API:") for f in copied_jd_findings(copied, base, jd))

    class Runtime:
        def __init__(self):
            self.artifacts = []
        def artifact(self, key, value):
            self.artifacts.append((key, value))

    runtime = Runtime()
    import pytest
    with pytest.raises(HTTPException) as error:
        _assert_no_copied_jd_prose(copied, base, jd, runtime)
    assert error.value.status_code == 502
    assert runtime.artifacts[0][0] == "copied_jd_prose_block"

def test_supported_skill_and_source_sentence_are_not_jd_copying():
    from app.services.resumes.tailoring.stages.editorial_safety import copied_jd_findings
    jd = "Build scalable and reliable backend services that drive measurable business outcomes using PostgreSQL."
    base = ("EXPERIENCE\nAcme | Engineer\n"
            "- Built scalable and reliable backend services that drive measurable business outcomes.\n"
            "SKILLS\nPostgreSQL\n")
    draft = _draft(bullets=["Built scalable and reliable backend services that drive measurable business outcomes."],
                   skills=["PostgreSQL"])
    assert copied_jd_findings(draft, base, jd) == []

# ── The prompts ─────────────────────────────────────────────────────────────

def test_the_contracts_carry_the_term_fields():
    assert '"screening_terms"' in JOB_INTENT_SCHEMA
    assert '"term_map"' in POSITIONING_PLAN_SCHEMA
    assert '"print_as"' in POSITIONING_PLAN_SCHEMA
    assert "direct|transferable|unsupported" in POSITIONING_PLAN_SCHEMA

def test_the_intent_analyst_extracts_terms_from_the_posting_alone():
    prefix, _ = build_job_intent_prompt("jd")
    assert "screening_terms" in prefix
    assert "verbatim" in prefix
    assert "no inferred equivalents" in prefix.lower()

def test_the_planner_decides_support_against_the_source_not_the_posting():
    prefix, _ = build_positioning_plan_prompt("resume", {"screening_terms": []})
    assert "term_map" in prefix
    # The safe wording has the ORIGINAL RESUME as the grammatical subject.
    assert "find what the ORIGINAL RESUME states for it" in prefix
    assert 'never "Salesforce"' in prefix
    assert "appears on the page in no form" in prefix

def test_every_writing_pass_is_handed_the_keyword_contract():
    writer, _ = build_single_stage_tailoring_prompt("r", "jd")
    fill, _ = build_fill_prompt("r", "jd", {}, {"pages": 0.7, "bullets": 4, "lines": 8})
    polish, _ = build_simple_polish_prompt("r", "jd", {})
    for prompt in (writer, fill, polish):
        assert "term_map" in prompt
        assert "print_as" in prompt
        assert "unsupported" in prompt

def test_the_rulebook_binds_alignment_to_the_source_and_forbids_stuffing():
    # EVIDENCE_INTERPRETATION_RULES is shared into CORE_TAILORING_RULES and the
    # positioning-plan prompt, so this one block is what every writing pass
    # and the planner actually see - there is no separate "ATS ALIGNMENT"
    # section to duplicate it in.
    assert "NOT a quota of words to print" in CORE_TAILORING_RULES
    assert "A supported fact matters more than a matching phrase" in CORE_TAILORING_RULES
    assert "Coverage is not density" in CORE_TAILORING_RULES
    assert '"familiar with X,"' in CORE_TAILORING_RULES
    # Skills items are what a parser reads most reliably, so they stay canonical.
    assert 'no "(basic)" or "(familiar)" qualifiers' in CORE_TAILORING_RULES

def test_a_competency_is_not_forced_into_skills_by_the_plan():
    """Even a planner's `both` placement is not permission to pad Skills."""
    plan = {"term_map": [
        {"term": "machine learning", "support": "transferable", "print_as": "Machine Learning",
         "placement": "both", "source_evidence": "ready for machine learning"},
        {"term": "Python", "support": "direct", "print_as": "Python",
         "placement": "both", "source_evidence": "python"},
    ]}
    draft = _draft(
        bullets=["Produced a curated dataset ready for machine learning."],
        skills=["Python", "SQL"],
    )
    findings = [f for f in _screening_term_findings(draft, plan, "python machine learning")
                if "placed in SKILLS" in f]
    assert findings == []

def test_a_term_placed_in_a_bullet_only_is_left_alone():
    plan = {"term_map": [
        {"term": "root-cause analysis", "support": "transferable", "print_as": "root-cause analysis",
         "placement": "bullet", "source_evidence": "traced failures"},
    ]}
    draft = _draft(bullets=["Traced failures across requests and data, a root-cause analysis each week."])
    assert not [f for f in _screening_term_findings(draft, plan, "traced failures")
                if "placed in SKILLS" in f]

def test_the_rulebook_prefers_a_named_product_to_a_competency_phrase():
    assert "READ THE ENTIRE ORIGINAL RESUME for Skills candidates" in CORE_TAILORING_RULES
    assert "WHEN A SLOT IS CONTESTED, JD RELEVANCE WINS" in CORE_TAILORING_RULES
    assert "NEVER WIDEN A GROUP'S LABEL TO JUSTIFY AN ITEM" in CORE_TAILORING_RULES
