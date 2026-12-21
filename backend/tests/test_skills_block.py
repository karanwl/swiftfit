"""The skills section is authored by the model. This file is why.

THREE ATTEMPTS AT A DETERMINISTIC ASSEMBLER, AND WHAT EACH ONE DID.

  1. Grouped by keyword from a hand-written tech vocabulary. It filed "ERP" under
     "Programming & Querying" beside Python and SQL, and put "Power BI" in an
     "AI & Data" row. The vocabulary also detected ZERO items in the operations,
     healthcare, finance, teaching and technician resumes, so it could only ever
     have helped software candidates.
  2. Replaced that vocabulary with the O*NET gazetteer (6,685 names, 171
     categories) — better coverage, same wrong job: it still had to infer the ROW
     from a keyword, and grouping is where meaning lives.
  3. Moved before the polisher so a model could correct it. It then opened a
     duplicate heading beside the writer's own ("Engineering Practices" beside
     "Data Engineering Practices"), and that new row EVICTED "Power BI" from the
     row it belonged in. On the run of 2026-09-22 23:12, all ten tools it added
     were still listed as missing AFTER polish — the polisher discarded every
     one, and shipped a cleaner three-row section of its own.

The writer's draft was the better section every time. So the division is now:
the MODEL authors and judges, and this codebase only enforces FACTS — a page may
not claim what the source does not state, and a proven tool the list omits is
reported as a finding the polisher can act on. These tests hold that line.
"""
from __future__ import annotations

import inspect
import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring import pipeline  # noqa: E402
from app.services.resumes.tailoring.pipeline import lint_draft_resume  # noqa: E402
from app.services.resumes.tailoring.stages import findings

SOURCE = (
    "Python, SQL, PySpark, Spark SQL, ETL, Data Pipelines, Data Integration, Data Quality, "
    "Data Validation, Data Modeling, Dimensional Modeling, AWS, AWS Glue, Amazon S3, "
    "Amazon Redshift, PostgreSQL, Git, GitHub, Pytest, Integration Testing, Debugging, "
    "Code Review, Technical Documentation, Agile, Linux, systemd, Caddy, Power BI, Parquet."
)

BULLETS = [
    "Designed AWS Glue ETL data pipelines with PySpark and Spark SQL over Amazon S3.",
    "Built multi-source data integration with data validation across customer and device data.",
    "Created traceable data lineage and configured the AWS Glue Data Catalog for queryable lakehouse structures.",
    "Designed an Amazon Redshift data warehouse with a star-schema data model.",
    "Ran the stack on Linux with systemd and Caddy, performing code review and writing technical documentation.",
]


# ── The assembler is gone, and may not come back ────────────────────────────


def test_no_deterministic_skills_assembler_exists():
    """THE DECISION, PINNED. A fourth attempt should have to argue with this.

    Each attempt looked reasonable in isolation and each produced a defect only
    a run could reveal: a wrong row, a duplicate heading, an eviction, or work
    the polisher silently discarded. If a future round wants to add one back, the
    evidence it needs is in this file's docstring.
    """
    for name in ("build_skills_block", "_kind_group", "_open_row",
                 "_group_kind_index", "_PRODUCT_KINDS", "_PRODUCT_GROUP_LABELS"):
        assert not hasattr(pipeline, name), f"{name} is back — see this file's docstring"


def test_neither_graph_node_edits_the_skills_section():
    """It shipped from BOTH ends of the graph at various points: first after the
    polisher (so its mistakes were final), then before it (so its mistakes became
    the polisher's problem). Neither node may author it."""
    from app.services.resumes.tailoring.pipeline import complete_run_node, plan_and_write_resume_node

    for node in (complete_run_node, plan_and_write_resume_node):
        source = inspect.getsource(node)
        assert "build_skills_block" not in source
        assert "skills_edits" not in source
        assert "_open_row" not in source


# ── What code still does: enforce the facts ─────────────────────────────────


def test_a_tool_the_source_does_not_state_is_still_reported():
    """THE ONE GUARANTEE WORTH KEEPING. The assembler could add an item the source
    did not state — that was its whole hazard. The factual check remains."""
    draft = {"resume": {
        "name": "A", "summary": "", "experience": [], "projects": {"items": []},
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Cloud", "items": ["AWS", "Kubernetes"]},
        ]},
        "education": [], "certifications": [], "extra_sections": [], "section_order": [],
    }}
    findings = lint_draft_resume(draft, None, base_resume="AWS, Python, SQL.")
    assert any("appear nowhere in the original resume" in f for f in findings), findings


def test_a_proven_tool_the_list_omits_is_still_reported_for_the_polisher():
    """THE PROMOTION FINDING IS THE REPLACEMENT FOR THE ASSEMBLER.

    It names the tools the finished bullets prove and the source states, and the
    polisher decides. On the 23:12 run that finding named ten tools and the
    polisher discarded them — which is why `build_simple_polish_prompt` now says
    plainly that this section is not the one to cut for height.
    """
    draft = {"resume": {
        "name": "A", "summary": "",
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Programming & Querying", "items": ["Python", "SQL"]},
        ]},
        "experience": [{"company": "X", "bullets": BULLETS}],
        "projects": {"items": []}, "education": [], "certifications": [],
        "extra_sections": [], "section_order": [],
    }}
    findings = lint_draft_resume(draft, None, base_resume=SOURCE)
    promotion = [f for f in findings if "already proven by a bullet" in f]
    assert promotion, findings
    for tool in ("PySpark", "Amazon Redshift", "Code Review"):
        assert f'"{tool}"' in promotion[0], promotion[0]


# ── The polisher is the pass that judges ────────────────────────────────────


def test_the_polisher_protects_jd_relevant_skills_for_height():
    from app.services.resumes.tailoring.prompts.prompts import build_simple_polish_prompt

    polish, _ = build_simple_polish_prompt("resume", "jd", {})
    assert "PROTECT JD-RELEVANT SKILLS WHEN FITTING THE PAGE" in polish
    assert "A tool from an unrelated project has no protected slot" in polish
    assert "CUT LIKE AN EDITOR, NOT LIKE A SHORTER" in polish
    # ...and it is given the order, because an unordered "cut" trims everywhere.
    assert "A bullet that states no number and names no system goes before one that does" in polish
    assert "1.3 pages of genuine proof beats one page of compressed prose" in polish
