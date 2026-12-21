"""The skills section is read by a keyword screen AND by a person, and it was
only organized for the first.

Measured over 257 shipped sections (the run corpus lived under `eval/` and has
since been removed from the repository): 84% of 269
groups were labelled "X & Y", 33% used a container word ("Tools", "Systems",
"Methods", one literal "Data & Other"), 22% carried fewer than four items, and
18 sections shipped a single group. The exact terms the posting screens for
were present throughout - the defect is categorization, not matching.

These tests hold the two halves apart: the structural tells are caught, and
the forms the ATS contract asks for (acronym glosses, the posting's own
surface terms) are left alone.
"""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring.pipeline import (  # noqa: E402
    _skills_depth_finding,
    _skills_shape_findings,
    lint_draft_resume,
)
from app.services.resumes.tailoring.prompts.prompts import CORE_TAILORING_RULES  # noqa: E402
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages import findings


#: Clean groups used to top a fixture up to the three-group floor, so an ITEM
#: test states only the group it is about and is not coupled to the shape
#: policy.
#:
#: EVERY ITEM HERE MUST BE A NAMED THING. This fixture is the positive
#: control for the section's shape, and the capability check reads it too, so
#: it holds no "X Strategies" / "X Processes" item to trip over: a filler that
#: fires the leak proves nothing about the item under test except that the
#: filler is bad.
_FILLER = [
    ("Observability", ["Grafana", "Prometheus", "Datadog", "Sentry", "OpenTelemetry", "Log Aggregation", "Alerting", "Tracing", "Dashboards", "Uptime Monitoring", "Error Budgets", "Incident Review", "Metrics Pipelines"]),
    ("Version Control", ["Git", "GitHub Actions", "Code Review", "Trunk-Based Development", "Continuous Integration", "Release Tagging", "Pull Requests", "Merge Queues", "Rebasing", "Changelogs", "Semantic Versioning", "Hooks", "Submodules"]),
    ("Documentation", ["Runbooks", "Architecture Decision Records", "API Reference", "Onboarding Guides", "Changelogs", "Diagrams", "Style Guides", "Handover Notes", "Postmortems", "Specifications", "Tutorials", "Release Notes", "Glossaries"]),
    ("Collaboration", ["Requirements Gathering", "Stakeholder Communication", "Estimation", "Retrospectives", "Pairing", "Technical Writing", "Demos", "Mentoring", "Backlog Grooming", "Planning", "Handoffs", "Design Review", "Escalation"]),
]


def _resume(groups, certifications=(), pad=True):
    groups = list(groups)
    if pad:
        for filler in _FILLER:
            if len(groups) >= 5:
                break
            if filler[0] not in {g[0] for g in groups}:
                groups.append(filler)
    return {
        "name": "A", "contact": [], "summary": "",
        "skills": {"section_title": "Skills", "groups": [
            {"title": title, "items": list(items)} for title, items in groups
        ]},
        "experience": [], "projects": {"section_title": "", "items": []},
        "education": [], "certifications": list(certifications),
        "extra_sections": [], "section_order": [],
    }


#: THE OWNER'S STATED IDEAL SECTION (2026-09-22), used verbatim as the
#: positive control: whatever else these checks do, they must not fire on the
#: section the product is aiming at. It pairs domains with an ampersand in
#: five of six labels, sets every group on ONE line, opens its last group with
#: the label repeated as an item, and carries a three-item group - all of
#: which earlier rules of mine flagged.
CLEAN = _resume([
    ("Languages & Backend", ["Python", "SQL", "FastAPI", "REST APIs", "Web Services", "Asynchronous APIs"]),
    ("Databases & Data", ["PostgreSQL", "pgvector", "PySpark", "Data Pipelines", "Query Optimization"]),
    ("Testing & Reliability", ["QA", "Pytest", "Integration Testing", "Debugging", "Root Cause Analysis", "Pydantic Validation"]),
    ("Cloud & Systems", ["Linux", "AWS", "Docker", "systemd", "Caddy", "Background Workers", "Job Queues"]),
    ("Web & Development Tools", ["React", "Next.js", "TypeScript", "JavaScript", "Git", "GitHub", "GitHub Actions"]),
    ("Machine Learning", ["Machine Learning", "Vector Search", "LLM Integration"]),
], pad=False)


def _item_findings(resume) -> list[str]:
    """Only the item-level finding. An ITEM test must not fail because the
    group it uses to illustrate one is too short to fill two lines."""
    return [f for f in _skills_shape_findings(resume) if f.startswith("skills item(s):")]


def _one(resume) -> str:
    findings = _skills_shape_findings(resume)
    assert findings, "expected a finding"
    return " ".join(findings)


# ── The control ─────────────────────────────────────────────────────────────


def test_a_well_organized_section_is_clean():
    assert _skills_shape_findings(CLEAN) == []


def test_no_skills_section_is_not_a_finding():
    assert _skills_shape_findings(_resume([], pad=False)) == []


def test_no_summary_page_asks_for_proven_skills_it_omits():
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    page = {"resume": _resume([
        ("Languages", ["Python", "SQL", "PySpark", "TypeScript", "JavaScript"]),
        ("Data Platforms", ["AWS", "AWS Glue", "Amazon S3", "PostgreSQL", "Parquet"]),
        ("Delivery", ["Git", "CI/CD", "Docker", "Linux", "pytest"]),
    ], pad=False)}
    more = ["Amazon Redshift", "Amazon Athena", "Power BI", "Airflow", "dbt",
            "Data Modeling", "Data Quality", "GitHub Actions", "Kubernetes"]
    source = "Built with " + ", ".join(more) + "."
    posting = "Required: " + ", ".join(more) + "."
    finding = _skills_depth_finding(page, shape, source, posting)
    assert finding.startswith("SKILLS DEPTH:")
    # BEHAVIOR CHANGE (page-conscious tailoring): the count quota is gone. The
    # finding still asks for the supported items the page omits and still
    # leaves the amount to the page, now in words instead of a 25-to-36 band.
    assert "keep every distinct supported item the page can print" in finding
    assert "Amazon Redshift" in finding
    assert "Kubernetes" in finding
    assert "source-only tools" in finding
    from app.services.resumes.tailoring.pipeline import POLISH_FINDINGS_LIMIT, prioritize_findings
    crowd = [f"unranked finding {n}" for n in range(POLISH_FINDINGS_LIMIT + 4)]
    assert finding in prioritize_findings(crowd + [finding])

    # The candidate's structure is decisive. A summary or a two-page budget
    # does not inherit this compact-page expansion check.
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = True
    assert _skills_depth_finding(page, shape, source, posting) == ""


def test_no_summary_page_does_not_pad_a_short_source():
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    page = {"resume": _resume([("Languages", ["Python", "SQL"])], pad=False)}
    assert _skills_depth_finding(page, shape, "Python, SQL", "Python and SQL required") == ""


def test_seven_one_line_groups_are_sent_back_for_regrouping():
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    page = {"resume": _resume([
        ("Languages", ["Python", "SQL", "TypeScript"]),
        ("Data", ["PySpark", "Parquet", "Airflow"]),
        ("Databases", ["PostgreSQL", "Redshift", "Athena"]),
        ("Cloud", ["AWS", "Docker", "Linux"]),
        ("Backend", ["FastAPI", "Pydantic", "REST API"]),
        ("Analytics", ["Power BI", "Excel", "Tableau"]),
        ("Delivery", ["Git", "CI/CD", "pytest"]),
    ], pad=False)}
    finding = _skills_depth_finding(page, shape, "", "")
    assert finding.startswith("SKILLS GROUPING:")
    assert "7 groups for 7 printed lines" in finding
    # BEHAVIOR CHANGE (page-conscious tailoring): "four or five coherent
    # groups" was a group-count quota. The finding now asks for the fewest
    # groups the supported items need, which is the same instruction without
    # the number.
    assert "into the fewest coherent groups the items need" in finding
    assert "Preserve their useful named items" in finding


def test_a_group_over_two_lines_is_sent_back_for_redistribution():
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    page = {"resume": _resume([
        ("Data Engineering", ["Dimensional Modeling and Schema Design"] * 18),
        ("Cloud", ["AWS", "Docker", "Linux"]),
        ("Backend", ["Python", "FastAPI", "PostgreSQL"]),
        ("Delivery", ["Git", "CI/CD", "pytest"]),
    ], pad=False)}
    assert "more than two printed lines" in _skills_depth_finding(page, shape, "", "")


def test_five_groups_can_print_seven_lines_without_exceeding_two_each():
    from app.services.resumes.tailoring.rendering.layout_fit import skills_group_lines

    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    page = {"resume": _resume([
        ("Languages & Backend", ["Python", "SQL", "Spark SQL", "PySpark", "TypeScript",
                                 "JavaScript", "FastAPI", "Pydantic", "REST API", "pytest",
                                 "Integration Testing", "Data Validation"]),
        ("Data Engineering & Warehousing", ["AWS Glue", "Amazon S3", "ETL", "ELT",
                                             "Parquet", "Data Pipelines", "PostgreSQL",
                                             "Amazon Redshift", "Amazon Athena", "pgvector",
                                             "Dimensional Modeling", "Data Warehousing"]),
        ("Cloud & Delivery", ["AWS", "Docker", "Linux", "Git", "GitHub Actions", "CI/CD"]),
        ("Analytics & Operations", ["Power BI", "Excel", "Google OR-Tools", "ERP"]),
        ("Engineering Practices", ["Agile", "Code Review", "Root Cause Analysis"]),
    ], pad=False)}
    lines = skills_group_lines(page)
    assert [count for _, count in lines] == [2, 2, 1, 1, 1]
    assert _skills_depth_finding(page, shape, "", "") == ""


def test_compact_page_still_requests_source_backed_depth_with_one_missing_jd_match():
    from app.services.resumes.tailoring.pipeline import _shipping_pins
    from app.services.resumes.tailoring.rendering.layout_fit import skills_group_lines

    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    page = {"resume": _resume([
        ("Programming & Query", ["Python", "SQL", "PySpark", "Spark SQL", "TypeScript", "JavaScript"]),
        ("Cloud & Data Platforms", ["AWS", "AWS Glue", "Amazon S3", "Amazon Redshift", "Amazon Athena", "AWS Glue Data Catalog"]),
        ("Databases & Data Engineering", ["PostgreSQL", "pgvector", "NoSQL", "ETL", "ELT", "Parquet", "Data Pipelines", "Data Modeling", "Dimensional Modeling"]),
        ("Testing & Development Practices", ["Git", "GitHub Actions", "CI/CD", "Docker", "pytest", "Integration Testing", "Code Review", "Debugging", "Agile"]),
        ("Backend & Web", ["FastAPI", "REST APIs", "Pydantic", "Next.js", "SQLAlchemy"]),
    ], pad=False)}
    # BEHAVIOR CHANGE (page-conscious tailoring): the compact page's typography
    # is no longer hard-coded. Resume Shape font size, margins and spacing are
    # saved settings and every measurement is taken at them, so the lines this
    # section prints are counted at the shipping layout (`_shipping_pins`).
    pins = _shipping_pins(shape)
    assert pins == {
        "margin_vertical_in": 0.5, "margin_horizontal_in": 0.5,
        "font_size_pt": 10.0, "line_spacing": 1.0,
    }
    assert sum(n for _, n in skills_group_lines(page, pins)) == 7
    finding = _skills_depth_finding(
        page, shape,
        "Built data quality and validation for an AWS Data Lakehouse.",
        "Develop data quality checks and reliable pipelines.",
    )
    assert finding.startswith("SKILLS DEPTH: ")
    assert '"Data Quality"' in finding
    assert '"Data Lakehouse"' not in finding, "a source-only tool is not a JD match"


def test_sparse_jd_section_surfaces_concrete_source_implementations():
    from app.services.resumes.tailoring.pipeline import _skills_depth_candidates

    page = {"resume": _resume([
        ("Languages", ["Python", "SQL"]),
        ("Data Engineering", ["Spark", "ETL", "Data Pipelines"]),
        ("Cloud", ["AWS", "Amazon S3", "PostgreSQL"]),
        ("Delivery", ["Git", "CI/CD"]),
    ], pad=False)}
    source = "Python, SQL, Spark SQL, AWS Glue, Amazon S3, Amazon Athena, Data Validation, GitHub Actions, Caddy"
    posting = "Build Spark and AWS data pipelines with data quality checks and CI/CD."
    plan = {"term_map": [
        {"term": "Spark", "support": "direct", "placement": "skills", "source_evidence": "Spark SQL"},
        {"term": "AWS", "support": "direct", "placement": "skills", "source_evidence": "AWS Glue, Amazon S3, Amazon Athena"},
        {"term": "data quality checks", "support": "direct", "placement": "bullet", "source_evidence": "Data Validation"},
        {"term": "CI/CD", "support": "direct", "placement": "skills", "source_evidence": "GitHub Actions"},
    ]}
    candidates = _skills_depth_candidates(page, source, posting, plan)
    assert candidates == ["Spark SQL", "AWS Glue", "Amazon Athena", "Data Validation", "GitHub Actions"]
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    finding = _skills_depth_finding(page, shape, source, posting, plan)
    assert "Spark SQL" in finding and "Data Validation" in finding


def test_depth_finding_respects_the_planners_bullet_placements():
    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    page = {"resume": _resume([
        ("Languages", ["Python", "SQL", "PySpark", "Spark SQL", "TypeScript", "JavaScript"]),
        ("Data Platforms", ["AWS", "AWS Glue", "Amazon S3", "PostgreSQL", "Parquet", "Amazon Redshift"]),
        ("Delivery", ["Git", "CI/CD", "Docker", "Linux", "pytest", "Agile", "ETL", "ELT"]),
        ("Backend", ["FastAPI", "Pydantic", "React", "Next.js"]),
    ], pad=False)}
    source = "Built data pipelines, data quality checks and debugging workflows."
    posting = "Data pipelines, data quality checks and debugging required."
    plan = {"term_map": [
        {"term": "data pipelines", "support": "direct", "placement": "bullet"},
        {"term": "data quality checks", "support": "direct", "placement": "bullet"},
        {"term": "debugging", "support": "direct", "placement": "bullet"},
    ]}
    assert _skills_depth_finding(page, shape, source, posting, plan) == ""


def test_bullet_tool_promotion_requires_a_jd_connection():
    from app.services.resumes.tailoring.pipeline import _promotion_finding

    posting = "Build ETL data pipelines with AWS and Parquet."
    plan = {"term_map": [
        {"term": "AWS", "support": "direct", "source_evidence": "AWS S3 backups and data pipelines"},
        {"term": "ETL", "support": "direct", "source_evidence": "Parquet ETL pipelines"},
    ]}
    finding = _promotion_finding(_page_with_tools(), _SOURCE, posting, plan)
    assert '"Parquet"' in finding
    for item in ("Caddy", "Power BI", "OpenAI", "WhatsApp Business API"):
        assert f'"{item}"' not in finding


def test_no_summary_shape_prompts_writer_and_polisher_for_printed_lines():
    from app.services.resumes.tailoring.prompts.prompts import (
        build_simple_polish_prompt, build_single_stage_tailoring_prompt,
    )

    shape = resume_shape.default_shape()
    shape["mode"] = "custom"
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    writer, writer_end = build_single_stage_tailoring_prompt("source", "posting", shape=shape)
    polish, _ = build_simple_polish_prompt("source", "posting", {}, shape=shape)
    # BEHAVIOR CHANGE (page-conscious tailoring): the writer and polisher are
    # told to print every distinct supported item the page can carry and to let
    # the posting and the source decide the groups — no item or group count.
    # The no-summary clause is the compact-page half of that, and the length
    # block states the no-quota rule for every section.
    assert "A one-page layout without a summary changes available geometry" in writer + writer_end
    assert "copy generic capability phrases to meet a target count" in writer + writer_end
    assert "neither a minimum nor maximum bullet, skill, group, or project count is prescribed" in writer + writer_end
    assert "rebuild Skills with every distinct supported" in polish
    assert "as many coherent groups as those items need" in polish
    assert "entire original resume" in polish.lower()
    assert "3 groups of 4-6 items" not in writer


# ── Labels ──────────────────────────────────────────────────────────────────


def test_a_label_that_names_no_subject_is_still_caught():
    # "Tools" and "Platforms" are legitimate headings - the owner's ideal uses
    # "Web & Development Tools". What is left is the label naming nothing.
    resume = _resume([
        ("Other", ["Figma", "Notion", "Slack", "Jira"]),
        ("Miscellaneous", ["Excel", "Planner", "SharePoint", "Visio"]),
    ])
    text = _one(resume)
    assert "Other" in text and "Miscellaneous" in text


def test_the_organization_finding_is_one_finding_not_three():
    # Labels, sizes and count are one edit to one section, and the polisher is
    # handed at most POLISH_FINDINGS_LIMIT findings for the whole page.
    resume = _resume([("Data & Other", ["SQL basics", "Figma"])], pad=False)
    assert len(_skills_shape_findings(resume)) <= 2


# ── Items ───────────────────────────────────────────────────────────────────


def test_a_proficiency_hedge_is_an_apology():
    resume = _resume([
        ("Marketing Platforms", ["Klaviyo", "Shopify", "Google Analytics", "SQL basics"]),
        ("Financial Reporting", ["Variance Analysis", "Month-end Close", "Consolidations", "Forecasting"]),
    ])
    text = _one(resume)
    assert "SQL basics" in text and "proficiency hedge" in text


def test_an_acronym_gloss_is_not_a_hedge():
    # THE ATS CONTRACT ASKS FOR EXACTLY THIS FORM, so a blanket "no
    # parentheses" rule would fight it.
    resume = _resume([
        ("Supply Chain Management", [
            "Warehouse Management Systems (WMS)", "Sales & Operations Planning (S&OP)",
            "Inventory Management", "Distribution Network Management",
        ]),
        ("Operations Leadership", ["Team Leadership", "P&L Management", "Contract Negotiation", "Process Improvement"]),
    ], pad=True)
    assert _item_findings(resume) == []


def test_a_certificate_belongs_to_the_certifications_section():
    resume = _resume(
        [
            ("Data Analysis", ["Python", "SQL", "Tableau", "IBM Data Analyst Professional Certificate"]),
            ("Statistics", ["Regression Analysis", "Experimental Design", "Gradient Boosting", "Sampling"]),
        ],
        certifications=["IBM Data Analyst Professional Certificate"],
    )
    text = _one(resume)
    assert "IBM Data Analyst Professional Certificate" in text
    assert "credentials or qualifications rather than skills" in text


def test_a_belt_is_the_credential_and_the_method_is_not():
    # "Lean Six Sigma" is the methodology and belongs in skills where the
    # source shows it in use; the Black Belt is the certificate.
    method = _resume(
        [
            ("Process Improvement", ["Lean Six Sigma", "Value Stream Mapping", "Cycle Counting", "Kaizen"]),
            ("Operations Leadership", ["Team Leadership", "P&L Management", "Contract Negotiation", "Forecasting"]),
        ],
        certifications=["Lean Six Sigma Green Belt"],
        pad=True,
    )
    assert _item_findings(method) == []

    belt = _resume(
        [
            ("Process Improvement", ["Lean Six Sigma Black Belt", "Value Stream Mapping", "Cycle Counting", "Kaizen"]),
            ("Operations Leadership", ["Team Leadership", "P&L Management", "Contract Negotiation", "Forecasting"]),
        ],
        certifications=["Lean Six Sigma Green Belt"],
    )
    assert "Lean Six Sigma Black Belt" in _one(belt)


def test_a_degree_is_an_entry_condition_not_a_skill():
    # From a real Cisco run whose minimum qualification read "A Bachelor's
    # degree with 2 years of work experience": the term_map printed it as a
    # skills item, inches above the Education section that already said it.
    resume = _resume([
        ("Backend Development", ["Python", "FastAPI", "PostgreSQL", "Bachelor's degree"]),
        ("Infrastructure", ["Linux", "AWS", "Docker", "GitHub Actions"]),
    ])
    assert "Bachelor's degree" in _one(resume)


def test_the_word_and_welds_two_skills_but_an_ampersand_name_does_not():
    welded = _resume([
        ("Backend Development", ["Python", "FastAPI", "REST API design and integration", "PostgreSQL"]),
        ("Infrastructure", ["Linux", "AWS", "Docker", "GitHub Actions"]),
    ])
    assert "join two skills" in _one(welded)

    # 24 items across 257 real sections carry " & " and every one is an
    # established compound a reader takes as one thing; none carried " and ".
    established = _resume([
        ("Industrial Maintenance", [
            "Health & Safety Compliance", "Hydraulic & Pneumatic Systems",
            "Preventive Maintenance", "Work Order Management",
        ]),
        ("Manufacturing Operations", ["CNC Machining", "Quality Control", "Troubleshooting", "CMMS"]),
    ], pad=True)
    assert _item_findings(established) == []


def test_a_lowercase_phrase_is_posting_prose_and_a_lowercase_tool_name_is_not():
    lifted = _resume([
        ("Quality Engineering", ["pytest", "root cause analysis", "machine learning", "GitHub Actions"]),
        ("Backend Development", ["Python", "FastAPI", "PostgreSQL", "Docker"]),
    ])
    text = _one(lifted)
    assert "root cause analysis" in text and "machine learning" in text

    tools = _resume([
        ("Data Analysis", ["pandas", "scikit-learn", "pytest", "Python"]),
        ("Visualization", ["Tableau", "Power BI", "Dash", "Matplotlib"]),
    ], pad=True)
    assert _item_findings(tools) == []


def test_a_one_letter_language_is_not_a_certificate():
    # `in` read "R" as part of "IBM Data Analyst Professional Certificate" and
    # flagged it on 27 of 257 real sections.
    resume = _resume(
        [
            ("Languages", ["Python", "R", "SQL", "Scala"]),
            ("Visualization", ["Tableau", "Power BI", "Dash", "Matplotlib"]),
        ],
        certifications=["IBM Data Analyst Professional Certificate"],
        pad=True,
    )
    assert _item_findings(resume) == []


# ── The posting's requirement in a skills-item costume ──────────────────────


def test_a_posting_phrase_is_caught_however_it_is_capitalized():
    """THE TITLE-CASE RULE DOES NOT CATCH THIS ONE.

    `_SKILL_LIFTED_PHRASE_RE` reads a lowercase item as copied prose. The
    items that actually shipped are capitalized — "Evaluation Strategies",
    "Scalable, Reliable Backend Services" — and casing is not the defect: the
    item names what the work achieves or what the employer is hiring for,
    which is untestable in an interview and reads as machine output.
    """
    resume = _resume([
        ("Backend", ["Python", "FastAPI", "Evaluation Strategies", "Benchmarking Processes"]),
        ("Platform", ["PostgreSQL", "Docker", "Scalable, Reliable Backend Services", "AI/ML Concepts"]),
    ], pad=True)
    text = _one(resume)
    for item in ("Evaluation Strategies", "Benchmarking Processes",
                 "Scalable, Reliable Backend Services", "AI/ML Concepts"):
        assert item in text, f"{item} was not reported"
    assert "posting's requirement wearing a skills-item costume" in text


def test_a_soft_skill_claim_is_caught_and_the_bare_noun_is_not():
    # The adjective is the tell: it grades a quality instead of naming a
    # thing, and no source resume states "strong".
    claimed = _resume([
        ("Interpersonal", ["Strong Problem Solving", "Python", "PostgreSQL", "FastAPI"]),
        ("Databases", ["SQL", "Pydantic", "RAG", "Vector Search"]),
    ], pad=True)
    assert "Strong Problem Solving" in _one(claimed)

    plain = _resume([
        ("Interpersonal", ["Problem Solving", "Python", "PostgreSQL", "FastAPI"]),
        ("Databases", ["SQL", "Pydantic", "RAG", "Vector Search"]),
    ], pad=True)
    assert _item_findings(plain) == []


def test_a_named_thing_survives_the_capability_check():
    """THE POSITIVE CONTROL, and it is the user's own list.

    "Python, FastAPI, PostgreSQL, Pydantic, RAG, Vector Search, Pytest are
    good." Every one of those has to come through the new check untouched, and
    so do the named techniques the section already carries.
    """
    resume = _resume([
        ("Languages & Backend", ["Python", "SQL", "FastAPI", "REST APIs", "Pydantic"]),
        ("Databases & Data", ["PostgreSQL", "pgvector", "RAG", "Vector Search", "Query Optimization"]),
        ("Testing & Reliability", ["Pytest", "Integration Testing", "Root Cause Analysis", "Debugging"]),
    ], pad=False)
    assert _item_findings(resume) == []


def test_a_product_gloss_is_not_mistaken_for_a_capability_phrase():
    """THE GLOSS MARKS A PRODUCT, so an item carrying one is left alone.

    "Third-Party Logistics (3PL)" and "Dash (Python Framework)" are a product
    with its expansion — the form the ATS contract asks for — and a check that
    judged the words inside the parentheses would report both as capability
    phrases.
    """
    resume = _resume([
        ("Logistics", ["Third-Party Logistics (3PL)", "Warehouse Management Systems (WMS)", "Routing"]),
        ("Visualization", ["Dash (Python Framework)", "Tableau", "Power BI"]),
    ], pad=True)
    assert _item_findings(resume) == []


def test_the_section_has_no_group_target():
    """A COUNT IS AN INSTRUCTION TO MAKE THE SECTION BIGGER.

    Five groups, then three, were both lint floors. Measured over 259 stored
    pages, the three-group floor fired on 217 of them — sections of one or two
    real rows, which is not a defect — and the item a writer reaches for to
    fill a row is the posting's own requirement sentence. So a section is never
    failed for being small, and two concrete rows pass exactly as three do.
    """
    one = _resume([
        ("Languages & Backend", ["Python", "SQL", "FastAPI", "PostgreSQL", "Pytest", "Docker"]),
    ], pad=False)
    assert _skills_shape_findings(one) == []

    two = _resume([
        ("Languages & Backend", ["Python", "SQL", "FastAPI"]),
        ("Databases & Data", ["PostgreSQL", "pgvector", "Pydantic"]),
    ], pad=False)
    assert _skills_shape_findings(two) == []

    three = _resume([
        ("Languages & Backend", ["Python", "SQL", "FastAPI"]),
        ("Databases & Data", ["PostgreSQL", "pgvector", "Pydantic"]),
        ("Testing & Reliability", ["Pytest", "Vector Search", "RAG"]),
    ], pad=False)
    assert _skills_shape_findings(three) == []


def test_a_label_naming_nothing_is_the_only_shape_finding_left():
    """THE ITEM CHECKS ARE WHAT JUDGE SIZE NOW.

    A row of three is finished; a row padded with a capability phrase is
    reported by the item check, not by a count.
    """
    padded = _resume([
        ("Other", ["Python", "FastAPI", "Evaluation Strategies"]),
        ("Databases & Data", ["PostgreSQL", "pgvector", "Pydantic"]),
    ], pad=False)
    findings = _skills_shape_findings(padded)
    assert any("ORGANIZED FOR THE SCREEN" in f for f in findings), "the label is still caught"
    assert any(f.startswith("skills item(s):") for f in findings), "the padded item is still caught"
    visible = [f for f in findings if "against a target of at least" in f]
    assert not visible, "a group count is not a finding any more"


def test_the_capability_check_runs_inside_lint_draft_resume():
    draft = {"resume": _resume([
        ("Backend", ["Python", "FastAPI", "Evaluation Strategies"]),
        ("Platform", ["PostgreSQL", "Docker", "Kubernetes"]),
        ("Testing", ["Pytest", "Root Cause Analysis", "Integration Testing"]),
    ], pad=False)}
    findings = lint_draft_resume(draft)
    assert any("Evaluation Strategies" in f for f in findings)


# ── Wiring ──────────────────────────────────────────────────────────────────


def test_the_check_runs_inside_lint_draft_resume():
    draft = {"resume": _resume([("Data & Other", ["SQL basics", "Figma"])])}
    findings = lint_draft_resume(draft)
    assert any("ORGANIZED FOR THE SCREEN AND NOT FOR THE READER" in f for f in findings)


def test_the_findings_survive_the_polishers_cap():
    """THE CHECK FIRING IS NOT THE CHECK BEING READ.

    Both skills findings matched no needle in `_FINDING_RANK` and ranked 5.
    Real `draft_lint` volumes are a median of 8 against a cap of 8, so on 152
    of 260 stored runs (58%) the organization finding was ranked off the end
    of the list and never handed to the polisher — which is why a second run
    of the same Cisco posting shipped "Backend and Web Services" and "REST
    API design and integration" with the check flagging both.
    """
    from app.services.resumes.tailoring.pipeline import POLISH_FINDINGS_LIMIT, prioritize_findings

    org = _one(_resume([
        ("Data & Other", ["FastAPI", "PostgreSQL", "Docker", "GitHub Actions"]),
        ("Platforms & Systems", ["Linux", "AWS", "GitHub Actions", "Docker"]),
    ]))
    item = next(
        f for f in _skills_shape_findings(_resume([
            ("Backend Development", ["Python", "FastAPI", "PostgreSQL", "Bachelor's degree"]),
            ("Infrastructure", ["Linux", "AWS", "Docker", "GitHub Actions"]),
        ]))
        if f.startswith("skills item(s):")
    )

    crowd = [f"unranked filler finding number {n}" for n in range(POLISH_FINDINGS_LIMIT + 4)]
    kept = prioritize_findings(crowd + [org, item])
    assert org in kept, "the organization finding was ranked off the end again"
    assert item in kept, "the item finding was ranked off the end again"


def test_every_finding_is_ranked():
    """A LINT THAT IS NOT RANKED IS HALF A LINT.

    `prioritize_findings` sorts by `_FINDING_RANK` and cuts at
    POLISH_FINDINGS_LIMIT; anything matching no needle ranks 5 and is dropped
    on the 58% of real runs that produce eight or more findings. It has
    happened three times in that tuple now — the "is the aim" line, both
    skills findings, and the stapled-term check, which fired correctly on a
    real Cisco run and never reached the pass that could act on it.

    This walks the findings these checks actually produce and fails if any of
    them would fall to the default.
    """
    from app.services.resumes.tailoring.pipeline import _FINDING_RANK, _screening_term_findings

    def rank(text: str) -> int:
        for level, needle in _FINDING_RANK:
            if needle in text:
                return level
        return 5

    produced: list[str] = _skills_shape_findings(_resume(
        [("Data & Other", ["SQL basics", "Figma", "Bachelor's degree", "A and B"])], pad=False,
    ))
    produced += _screening_term_findings(
        _draft_with_tail(), {"term_map": [
            {"term": "networking concepts", "support": "transferable",
             "print_as": "networking concepts", "placement": "bullet", "source_evidence": "api"},
            {"term": "Kubernetes", "support": "direct", "print_as": "Kubernetes",
             "placement": "both", "source_evidence": "k8s"},
        ]}, "api k8s",
    )
    assert produced, "the fixtures stopped producing findings"
    unranked = [f for f in produced if rank(f) == 5]
    assert not unranked, f"these findings would be cut before the polisher sees them: {unranked}"


def _draft_with_tail():
    return {"resume": {
        "name": "A", "contact": [], "summary": "",
        "skills": {"section_title": "Skills", "groups": [{"title": "Cloud", "items": ["AWS"]}]},
        "experience": [{"title": "T", "company": "C", "location": "", "dates": "2026", "bullets": [
            "Own API integrations including retries and failure handling, demonstrating networking concepts.",
        ]}],
        "projects": {"section_title": "", "items": []}, "education": [], "certifications": [],
        "extra_sections": [], "section_order": [],
    }}


def test_the_polisher_is_not_told_skills_findings_are_optional():
    from app.services.resumes.tailoring.prompts.prompts import build_simple_polish_prompt

    prompt, _ = build_simple_polish_prompt("r", "jd", {})
    # The old line named "skills-group size" among the findings that "do not
    # override" the model's own editorial choices, so even a finding that
    # survived the cap arrived pre-excused.
    assert "skills-group size" not in prompt
    assert "SKILLS IS AN EXCEPTION TO THE MINIMAL-DIFF RULE" in prompt
    assert "Recheck every source Skills row" in prompt
    assert "remove credentials and unrelated tools" in prompt


def test_the_rulebook_asks_for_a_section_a_person_can_read():
    assert "THE SECTION IS READ BY A PERSON TOO" in CORE_TAILORING_RULES
    assert "Languages & Backend" in CORE_TAILORING_RULES  # the target, shown to the writer
    # BEHAVIOR CHANGE (page-conscious tailoring): the rulebook's own quota
    # ("AT LEAST FIVE GROUPS", then "25 to 36 high-signal distinct items") is
    # gone. It now asks for distinct, relevant groups and leaves the number to
    # the source and the posting, which is what this pair of assertions holds.
    assert "distinct, relevant groups" in CORE_TAILORING_RULES
    assert "available layout determine the number and depth of groups" in CORE_TAILORING_RULES
    assert "entire original resume" in CORE_TAILORING_RULES.lower()
    assert "Certifications and education have their own sections" in CORE_TAILORING_RULES
    assert "a DEGREE never is" in CORE_TAILORING_RULES
    assert "CAPITALIZATION IS THE SECTION'S, NOT THE POSTING'S" in CORE_TAILORING_RULES
    # The ATS half must survive the readability half.
    assert "Warehouse Management Systems (WMS)" in CORE_TAILORING_RULES
    # ...and the concrete-only half, which is what the user wrote in about.
    assert "A SKILL IS A THING WITH A NAME" in CORE_TAILORING_RULES
    assert "Scalable, Reliable Backend Services" in CORE_TAILORING_RULES
    assert "AI/ML Concepts" in CORE_TAILORING_RULES
    # The old rule was a quota, and the padding it produced is the defect.
    assert "AT LEAST FIVE GROUPS" not in CORE_TAILORING_RULES


def test_the_rulebook_spends_space_on_a_rich_supported_skills_inventory():
    assert "GIVE THE SELECTED JD-RELEVANT SKILLS REAL SPACE" in CORE_TAILORING_RULES
    assert "generic or repetitive duty bullet" in CORE_TAILORING_RULES
    assert "term map is a minimum coverage contract" in CORE_TAILORING_RULES
    assert "source-only product unrelated to this posting" in CORE_TAILORING_RULES


def test_no_skills_item_count_ceiling_remains_anywhere():
    """BEHAVIOR CHANGE (page-conscious tailoring): the 36-item ceiling is gone.

    It existed twice: as `_cap_skills`, a deterministic truncation the pipeline
    ran after every model pass, and as a `SKILLS COUNT:` lint finding asking the
    polisher to delete the weakest items. Both removed supported, JD-relevant
    evidence to satisfy a number while the page's real limits — printed lines
    and the rendered density verdict — went unmeasured. This holds both doors
    shut: no truncation helper, and no count finding on a 48-item list.
    """
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app.services.resumes.tailoring.pipeline import lint_draft_resume

    assert not hasattr(pipeline, "_cap_skills"), "the count truncation came back"

    groups = [
        {"title": f"Group {index}", "items": [f"Skill {index}-{number}" for number in range(8)]}
        for index in range(6)
    ]
    draft = {"resume": _resume([], pad=False)}
    draft["resume"]["skills"]["groups"] = groups
    findings = lint_draft_resume(draft, {"role_title": "Data Engineer"})
    assert not [text for text in findings if "SKILLS COUNT" in text], findings
    assert len(groups[0]["items"]) == 8


def test_the_promotion_finding_carries_the_space_trade_too():
    # The writer may not be the pass that acts; the finding is what the polisher
    # reads, so the remedy has to be stated there as well.
    from app.services.resumes.tailoring.pipeline import _promotion_finding

    finding = _promotion_finding(_page_with_tools(), _SOURCE)
    # BEHAVIOR CHANGE (page-conscious tailoring): the group count is left to
    # the source and posting instead of "four or five".
    assert "use as many coherent groups as the supported items need" in finding
    assert "let a group wrap to a second" in finding
    assert "project" in finding, "the finding does not say where the space comes from"


def test_the_planner_is_told_the_page_tightens_before_content_is_cut():
    """THE SECTION WAS CUT TO FIT A LAYOUT THE FITTER NEVER HAD TO STAY AT.

    A real Cisco run dropped the Projects section — the only quantified
    outcomes on the page — when the skills section grew from 3 rows to 6.
    Measured on that exact content with the project restored: 1.107 pages at
    the default 10pt/0.5in/1.0, 0.910 once the fitter closes the margins to
    0.3in, and `fit_layout` returns fits=True at FULL 10pt type. Nothing had
    to be cut. The planner had been handed a flat "roughly 12-16 evidence
    bullets", measured against the loosest layout, and selected against that.
    """
    from app.services.resumes.tailoring.prompts.prompts import build_positioning_plan_prompt

    prompt, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)
    # BEHAVIOR CHANGE (page-conscious tailoring): there is no layout tightening
    # to lean on any more — the saved typography is fixed, so a document that
    # exceeds its ceiling can only be made to fit by selection. The planner's
    # contract now says exactly that: compare whole-role omission against
    # shortening by hiring relevance, and do not reflexively compress.
    assert "When measured geometry shows the document exceeds its page ceiling" in prompt
    assert "Do not automatically drop a role or compress every section" in prompt
    assert "never rewrite" in prompt
    # The old flat number is what produced the cut.
    assert "roughly 12-16 evidence bullets" not in prompt


def test_a_gloss_does_not_vouch_for_a_lowercase_phrase():
    """"quality assurance (QA)" shipped in four of five real runs beside
    "Testing" and "Debugging". Testing the whole string for an absent capital
    let the "(QA)" stand in for one; the words outside the parentheses are
    what carry the case."""
    resume = _resume([
        ("Testing & Reliability", ["quality assurance (QA)", "Testing", "Debugging", "Pytest"]),
    ])
    assert "quality assurance (QA)" in _one(resume)

    # The acronym gloss on a properly-cased term is still untouched.
    kept = _resume([
        ("Supply Chain", ["Warehouse Management Systems (WMS)", "Sales & Operations Planning (S&OP)",
                          "Inventory Management", "Distribution Network Management"]),
    ])
    assert not [f for f in _item_findings(kept) if "lowercase multi-word" in f]


def test_the_planner_drops_a_role_rather_than_compressing_every_section():
    """Owner's rule: two roles at full depth beat three squeezed. The observed
    failure was the skills section collapsing from six groups to three
    ("Web, Databases & Systems" over PostgreSQL, React, Next.js, TypeScript,
    Linux and AWS) to buy room a whole role could have paid for."""
    from app.services.resumes.tailoring.prompts.prompts import build_positioning_plan_prompt

    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)
    # BEHAVIOR CHANGE (page-conscious tailoring): with the page's typography
    # fixed, "two roles at full depth beat three squeezed" is no longer advice
    # about buying room from the margins — it is a selection rule. The prompt
    # states it as one: decide whole-role omission against shortening by
    # hiring relevance and evidence loss.
    assert "compare whole-role omission, shortening, and other edits by" in planner
    assert "Do not automatically drop a role or compress every section" in planner
    assert "DO NOT MISTAKE SPARSE ROWS FOR COMPLETE SELECTION" in CORE_TAILORING_RULES


def test_the_fill_router_sees_thin_projects_not_only_thin_roles():
    """THE HOLE THE ROLE RULE LEFT.

    `fill_headroom` counted role bullets only - a fair simplification while
    every page carried three roles. The first run after the planner was told
    to drop a role rather than compress every section shipped two roles at
    5/5, headroom 0, the fill pass skipped, and the page at 88.3% with BOTH
    projects stripped to one bullet and the project carrying 25.6%/23.4%/38%
    dropped. The router asked "is a role short?" and never looked at the
    twelve percent of blank page underneath.
    """
    from app.services.resumes.tailoring.prompts.prompts import fill_headroom

    thin_projects = {"resume": {
        "experience": [{"bullets": ["b"] * 5}, {"bullets": ["b"] * 5}],
        "projects": {"items": [{"name": "A", "bullets": ["b"]}, {"name": "B", "bullets": ["b"]}]},
    }}
    room = fill_headroom(thin_projects, None)
    assert room["headroom"] > 0, "the fill pass would be skipped over a page with a hole in it"
    assert room["project_counts"] == [1, 1]

    # And a page whose projects are already at the aim still stops.
    at_aim = {"resume": {
        "experience": [{"bullets": ["b"] * 5}, {"bullets": ["b"] * 5}],
        "projects": {"items": [{"name": "A", "bullets": ["b"] * 5}]},
    }}
    assert fill_headroom(at_aim, None)["headroom"] == 0


# ── The promotion the rulebook always asked for and nothing checked ─────────


def _page_with_tools() -> dict:
    """The shipped page from run dd81a786, in miniature: three named rows, and
    bullets that name Parquet, S3, systemd, Caddy, the model providers and
    Power BI while the list carries none of them."""

    return {
        "name": "Sam Rivera", "summary": "",
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Languages & Data", "items": ["Python", "SQL", "JSON", "TypeScript", "JavaScript"]},
            {"title": "Backend, APIs & Testing", "items": ["FastAPI", "REST APIs", "Pydantic", "Integration Testing", "pytest"]},
            {"title": "Cloud, Systems & Databases", "items": ["AWS", "Docker", "Linux", "PostgreSQL", "pgvector", "Amazon Redshift"]},
        ]},
        "experience": [{"company": "SwiftFit.app", "bullets": [
            "Built enterprise-scale data solutions including ingestion across 14 applicant tracking systems, versioned embeddings, Parquet processing, PostgreSQL job queues.",
            "Designed a provider abstraction for OpenAI, Anthropic Claude, and Google Gemini, model routing, structured logging, token and cost monitoring.",
            "Migrated the full stack to a self-managed Linux server using PostgreSQL 18, systemd, Caddy, Docker, AWS S3 backups, and verified point-in-time recovery.",
            "Built and supported Power BI dashboards and automated daily reporting, removing 45 minutes of manual work each day.",
            "Owned WhatsApp Business API integrations, including request handling, JSON response validation, rate limiting and delivery tracking.",
        ]}],
        "projects": {"items": []},
    }


#: The source resume the run was built from. Every promoted tool must appear
#: here too — that is the check's whole safety property.
_SOURCE = (
    "Technical skills: PostgreSQL, Amazon Redshift, Amazon Athena, NoSQL, pgvector, "
    "Python, SQL, FastAPI, Pydantic, pytest, TypeScript, JavaScript, JSON, Docker, "
    "Linux, systemd, Caddy, AWS, AWS S3, Parquet, OpenAI, Anthropic, Claude, Gemini, "
    "Google OAuth, Power BI, WhatsApp Business API, GitHub Actions."
)


def test_the_promotion_finding_names_the_tools_the_bullets_prove_and_skills_omits():
    """THE SECTION THE USER CALLED SPARSE.

    16 concrete items across three rows filling 54% of the column, while the
    page's own bullets named Parquet, S3, systemd, Caddy, OpenAI, Claude,
    Gemini, OAuth and Power BI and the skills list carried none of them. The
    rulebook asked for that promotion; nothing checked it.
    """
    from app.services.resumes.tailoring.pipeline import _promotion_finding

    finding = _promotion_finding(_page_with_tools(), _SOURCE)
    assert finding, "the gap the user reported produced no finding"
    # "Power BI" and not O*NET's "Microsoft Power BI": the taxonomy's canonical
    # form is offered only when the page's own text uses it, so the item stays
    # the words the candidate actually wrote.
    for tool in ("Parquet", "systemd", "Caddy", "Power BI", "OpenAI",
                 "Anthropic", "Claude", "Gemini", "WhatsApp Business API"):
        assert f'"{tool}"' in finding, f"{tool} was not offered for promotion"
    assert "already proven by a bullet" in finding
    # "AWS S3" is NOT offered — the list already carries "AWS", and a row whose
    # name the reader can see is noise. The coverage test below holds that.


def test_a_tool_the_source_never_names_is_never_promoted():
    """THE SAFETY PROPERTY, AND THE REASON THIS IS AN ALLOWLIST.

    This finding tells the page to ADD an item, so a false positive is a
    fabricated skill rather than a missed one. The tool is promoted only when
    the ORIGINAL RESUME also states it, which makes the new item a restatement
    of something the candidate already wrote down.
    """
    from app.services.resumes.tailoring.pipeline import _promotion_finding

    page = _page_with_tools()
    # The bullets name it and the base resume does not: an invention if added.
    page["experience"][0]["bullets"].append("Deployed the service on Kubernetes with Terraform.")
    assert "Kubernetes" not in _promotion_finding(page, _SOURCE)
    assert "Terraform" not in _promotion_finding(page, _SOURCE)
    # ...and it is offered the moment the source does state it.
    assert "Kubernetes" in _promotion_finding(page, _SOURCE + " Kubernetes, Terraform.")


def test_no_source_text_means_no_finding():
    # Nothing to check the promotion against, so nothing is offered: silence is
    # the only honest answer when the candidate's own resume is not in hand.
    from app.services.resumes.tailoring.pipeline import _promotion_finding

    assert _promotion_finding(_page_with_tools(), "") == ""


def test_a_tool_already_in_the_list_is_not_offered_again():
    from app.services.resumes.tailoring.pipeline import _promotion_finding

    page = _page_with_tools()
    page["skills"]["groups"][2]["items"].append("systemd")
    finding = _promotion_finding(page, _SOURCE)
    assert "systemd" not in finding
    # The rest of the gap is still reported.
    assert "Caddy" in finding


def test_a_listed_parent_name_covers_the_product_built_on_it():
    """"AWS" IN THE LIST MEANS "S3" IS NOT A GAP.

    Suggesting a name the reader can already see is how this finding would
    become noise, and the polisher is being asked to add a row.
    """
    from app.services.resumes.tailoring.pipeline import _promotion_finding

    finding = _promotion_finding(_page_with_tools(), _SOURCE)
    offered = {name.strip('"') for name in __import__("re").findall(r'"[^"]+"', finding)}
    # AS A STANDALONE ITEM. "S3" is reachable only inside `"AWS S3"`, which is
    # the name to print; a listed "AWS" must not make the bare "S3" a second
    # suggestion beside it.
    assert "S3" not in offered, offered
    assert "Docker" not in offered and "Linux" not in offered and "PostgreSQL" not in offered


def test_plain_english_is_not_mistaken_for_a_tool():
    """THE FAILURE MODE OF A CAPITALISED-WORD DETECTOR.

    "Go live", "R", "a dashboard", "linear time" all look like product names to
    a shape test. This one is an allowlist for exactly that reason.
    """
    from app.services.resumes.tailoring.pipeline import _promotion_finding

    page = _page_with_tools()
    page["experience"][0]["bullets"] = [
        "Go live with the release next week, and keep response times linear under load.",
        "Write R and Python analysis for the dashboard, in a dash of extra time.",
    ]
    finding = _promotion_finding(page, _SOURCE + " Go, R.")
    assert finding == "", finding


def test_the_promotion_runs_inside_lint_draft_resume():
    draft = {"resume": _page_with_tools()}
    findings = lint_draft_resume(draft, None, base_resume=_SOURCE)
    promotion = [f for f in findings if "already proven by a bullet" in f]
    assert promotion, findings
    # It rides the ranked needle the polisher already prioritises.
    assert any(f.startswith("skills item(s):") for f in promotion)


def test_the_planner_is_told_a_project_yields_to_skills():
    """THE DECISION IS MADE BEFORE THE WRITER SEES THE PAGE.

    A writer handed a full project plan and a skills target satisfies the plan —
    which is what happened on ad31ea2d, where three projects took 229pt (11.4
    skills rows) while four proven tools had nowhere to go. So the strategy has
    to be decided where depth is allocated, not left to the writer to
    re-litigate.
    """
    from app.services.resumes.tailoring.prompts.prompts import build_positioning_plan_prompt

    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)
    assert "A PROJECT YIELDS TO JD-RELEVANT SKILLS" in planner
    assert "section_strategy" in planner
    assert "Do not trade a strong project bullet for a source-only tool" in planner
