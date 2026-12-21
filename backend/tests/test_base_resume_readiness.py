"""The base-resume readiness checks and the approval-gated change engine.

Pure functions, no database: one resume that breaks each rule on purpose, and
the change engine driven the way the MCP tools drive it.
"""

from __future__ import annotations

from datetime import date

import pytest
from fastapi import HTTPException

from app.services.resumes import base_resume_readiness as readiness

TODAY = date(2026, 6, 1)

GOOD_BULLET = (
    "Reduced weekly invoice processing time from 10 hours to 4 hours, measured over 3 months, "
    "by building a Python reconciliation script for the finance team."
)


def _resume(**overrides):
    resume = {
        "name": "Jane Doe",
        "contact": {"email": "jane@example.com", "phone": "", "location": "Toronto, ON", "links": []},
        "summary": "Analyst with 12 years of experience building data tools.",
        "skills_section_title": "Technical Toolkit",
        "skills": [{"label": "", "items": ["Python", "Tableau", "SQL/dbt"]}],
        "experience": [
            {
                "title": "Data Analyst", "company": "Northwind", "location": "", "subtitle": "",
                "dates": "Jan 2023 - Present",
                "bullets": [
                    "Impact: Built dashboards in Power BI for 40 managers across 6 regional offices to track carrier delays and costs.",
                    "I partnered with operations - we cut manual reporting by 30% for the regional team every single week.",
                ],
            },
            {
                "title": "Personal Project", "company": "Self", "location": "", "subtitle": "",
                "dates": "2021 – 2022",
                "bullets": ["Built a recipe app, see Project Atlas for details on the backend and the deployment."],
            },
        ],
        "education": [{"degree": "BSc Statistics", "school": "X University", "location": "", "dates": "", "bullets": []}],
        "certifications": [],
        "additional_sections": [{"heading": "Side Work", "items": [
            {"title": "ATLAS", "subtitle": "", "dates": "", "bullets": [
                "Built dashboards in Power BI for 40 managers across 6 regional offices to track carrier delays and costs.",
            ]},
        ]}],
        "extra_sections": [],
    }
    resume.update(overrides)
    return resume


def _codes(report):
    return {f["code"] for f in report["findings"]}


def _find(report, code):
    return [f for f in report["findings"] if f["code"] == code]


# ── review ───────────────────────────────────────────────────────────────────


def test_every_rule_family_is_detected():
    report = readiness.review(_resume(), account_email="jane.doe@work.com", today=TODAY)
    assert report["ready_to_tailor"] is False
    expected = {
        "section_name",          # 1: "Technical Toolkit", "Side Work"
        "missing_dates",         # 1: education without dates
        "date_format",           # 1: "2021 – 2022" has no months
        "mixed_separator",       # 1: "-" vs "–"
        "thin_entry",            # 2: current role with 2 bullets
        "project_under_jobs",    # 3: "Personal Project" listed as a job
        "project_type",          # 3: project without a type
        "label_prefix",          # 8: "Impact: ..."
        "first_person",          # 8: "I partnered"
        "hyphen_clause",         # 8: "operations - we"
        "cross_reference",       # 5: "see Project Atlas"
        "duplicate",             # 5: same dashboard bullet under job and project
        "number_repeated",       # 6: 40 and 6 printed twice
        "number_context",        # 6: no baseline / measurement
        "skill_one_name",        # 7: "SQL/dbt"
        "skill_unbacked",        # 7: Tableau never appears in a bullet
        "tool_not_listed",       # 7: Power BI used, not listed
        "codename",              # 8: ATLAS
        "years_mismatch",        # 9: 12 years claimed, dates span ~5
        "contact_email",         # 10: differs from account email
    }
    assert expected <= _codes(report), expected - _codes(report)


def test_findings_are_ordered_worst_first_and_numbered():
    report = readiness.review(_resume(), account_email="jane@example.com", today=TODAY)
    severities = [f["severity"] for f in report["findings"]]
    assert severities == sorted(severities, key=readiness.SEVERITIES.index)
    assert [f["id"] for f in report["findings"]] == [f"F{i}" for i in range(1, len(severities) + 1)]
    assert report["counts"]["fix"] == severities.count("fix")


def test_findings_point_at_the_entry_by_name_and_carry_questions():
    report = readiness.review(_resume(), today=TODAY)
    thin = _find(report, "thin_entry")[0]
    assert thin["where"] == "Data Analyst — Northwind"
    assert thin["ref"] == ["experience", 0]
    # Targeted questions: what, tools, scale, result and how it was measured.
    assert any("tools" in q for q in thin["ask"]) and any("measured" in q for q in thin["ask"])
    unbacked = {f["text"]: f for f in _find(report, "skill_unbacked")}
    assert "Tableau" in unbacked and "remove" in unbacked["Tableau"]["ask"]


def test_a_well_formed_resume_has_no_mechanical_problems():
    bullets = [
        GOOD_BULLET,
        "Built a SQL data quality check suite that flagged 120 broken records per week against the previous manual review baseline, measured over 8 weeks.",
        "Partnered with the operations team to automate carrier reporting in Python, saving 6 hours per week compared with the manual baseline, an estimate from timesheets.",
        "Led migration of 14 legacy reports to SQL views, reducing monthly refresh failures from 9 to 1, measured in the incident log over two quarters.",
    ]
    resume = _resume(
        summary="Analyst with 3 years of experience building data tools.",
        skills_section_title="Skills",
        skills=[{"label": "", "items": ["Python", "SQL"]}],
        experience=[{"title": "Data Analyst", "company": "Northwind", "location": "", "subtitle": "",
                     "dates": "Jan 2023 - Present", "bullets": bullets}],
        education=[{"degree": "BSc Statistics", "school": "X University", "location": "",
                    "dates": "Sep 2016 - May 2020", "bullets": []}],
        additional_sections=[],
    )
    report = readiness.review(resume, account_email="jane@example.com", today=TODAY)
    fixes = [f for f in report["findings"] if f["severity"] == "fix"]
    assert fixes == [], fixes
    assert not {"thin_entry", "first_person", "label_prefix", "duplicate", "years_mismatch"} & _codes(report)


def test_hidden_sections_are_not_reviewed_as_bullets():
    report = readiness.review(_resume(), hidden_sections=["additional_sections"], today=TODAY)
    assert not [f for f in _find(report, "duplicate")]


def test_an_empty_resume_is_one_finding_not_a_crash():
    report = readiness.review({}, today=TODAY)
    assert _codes(report) == {"empty"} and report["ready_to_tailor"] is False


# ── changes ──────────────────────────────────────────────────────────────────


def _bullet_ref(i=0):
    return ["experience", 0, "bullets", i]


def test_a_draft_that_invents_a_number_or_tool_is_refused():
    resume = _resume()
    with pytest.raises(HTTPException) as caught:
        readiness.normalize_changes(resume, [{
            "id": "c1", "op": "add_bullet", "ref": ["experience", 0],
            "text": "Built a forecasting model in Snowflake that cut stockouts by 18% across 6 regional offices, measured.",
            "basis": "user_answer", "source": "I built a forecasting model that helped with stockouts.",
        }])
    detail = caught.value.detail
    assert "18%" in detail and "Snowflake" in detail and "never invent" in detail


def test_a_draft_backed_by_the_quoted_answer_is_accepted_and_labelled_new():
    resume = _resume()
    shown = readiness.normalize_changes(resume, [{
        "id": "c1", "op": "add_bullet", "ref": ["experience", 0],
        "text": "Built a stockout forecast in Snowflake that cut stockouts by 18% over one quarter, measured against the prior quarter.",
        "basis": "user_answer", "source": "Forecast was in Snowflake; stockouts dropped 18% vs the previous quarter.",
    }])
    assert shown[0]["kind"] == "new" and shown[0]["original"] == ""
    assert shown[0]["where"] == "Data Analyst — Northwind"
    assert shown[0]["source"].startswith("Forecast")


def test_user_answers_must_be_quoted():
    with pytest.raises(HTTPException, match="quote"):
        readiness.normalize_changes(_resume(), [{
            "id": "c1", "op": "add_bullet", "ref": ["experience", 0], "text": "Built a thing.", "basis": "user_answer",
        }])


def test_a_stale_original_is_refused_rather_than_overwriting():
    with pytest.raises(HTTPException, match="does not match"):
        readiness.normalize_changes(_resume(), [{
            "id": "c1", "op": "replace", "ref": _bullet_ref(0), "original": "Something older", "text": "New text.",
        }])


def test_two_changes_to_one_field_are_refused():
    resume = _resume()
    original = resume["experience"][0]["bullets"][0]
    with pytest.raises(HTTPException, match="already targets"):
        readiness.normalize_changes(resume, [
            {"id": "a", "op": "replace", "ref": _bullet_ref(0), "original": original, "text": "Built dashboards."},
            {"id": "b", "op": "remove", "ref": _bullet_ref(0), "original": original},
        ])


def test_reworded_drafts_show_the_original_and_their_own_rule_breaks():
    resume = _resume()
    original = resume["experience"][0]["bullets"][0]
    shown = readiness.normalize_changes(resume, [{
        "id": "c1", "op": "replace", "ref": _bullet_ref(0), "original": original,
        "text": "Built Power BI dashboards that 40 managers across 6 regional offices used to track carrier delays and costs.",
    }])
    assert shown[0]["kind"] == "reworded" and shown[0]["original"] == original
    assert shown[0]["checks"] == []


def test_only_approved_and_edited_changes_are_applied():
    resume = _resume()
    first, second = resume["experience"][0]["bullets"]
    shown = readiness.normalize_changes(resume, [
        {"id": "keep", "op": "replace", "ref": _bullet_ref(0), "original": first,
         "text": "Built Power BI dashboards for 40 managers across 6 regional offices to track carrier delays and costs."},
        {"id": "drop", "op": "remove", "ref": _bullet_ref(1), "original": second},
        {"id": "mine", "op": "add_skill", "text": "Power BI"},
        {"id": "move", "op": "move_to_projects", "ref": ["experience", 1], "original": "Personal Project",
         "text": "Recipe sharing web app", "project_type": "Personal"},
    ])
    updated, applied, rejected = readiness.apply_decisions(resume, shown, [
        {"id": "keep", "decision": "edit", "text": "Built Power BI dashboards used by 40 managers to track carrier delays."},
        {"id": "drop", "decision": "reject"},
        {"id": "mine", "decision": "approve"},
        {"id": "move", "decision": "approve"},
    ])
    assert updated["experience"][0]["bullets"] == [
        "Built Power BI dashboards used by 40 managers to track carrier delays.", second,
    ]
    assert "Power BI" in updated["skills"][0]["items"]
    assert [e["title"] for e in updated["experience"]] == ["Data Analyst"]
    moved = updated["additional_sections"][0]["items"][-1]
    assert moved == {"title": "Recipe sharing web app", "subtitle": "Personal", "dates": "2021 – 2022",
                     "bullets": resume["experience"][1]["bullets"]}
    assert {a["id"] for a in applied} == {"keep", "mine", "move"}
    assert next(a for a in applied if a["id"] == "keep")["edited"] is True
    assert rejected == [{"id": "drop", "kind": "removed"}]
    # The input is never mutated: a preview must not change what is stored.
    assert resume["experience"][0]["bullets"] == [first, second]


def test_every_change_needs_a_decision():
    resume = _resume()
    first = resume["experience"][0]["bullets"][0]
    shown = readiness.normalize_changes(resume, [
        {"id": "a", "op": "remove", "ref": _bullet_ref(0), "original": first},
        {"id": "b", "op": "add_skill", "text": "Power BI"},
    ])
    with pytest.raises(HTTPException, match="has not decided on b"):
        readiness.apply_decisions(resume, shown, [{"id": "a", "decision": "approve"}])


def test_removals_do_not_shift_other_changes():
    resume = _resume()
    first, second = resume["experience"][0]["bullets"]
    shown = readiness.normalize_changes(resume, [
        {"id": "rm", "op": "remove", "ref": _bullet_ref(0), "original": first},
        {"id": "rw", "op": "replace", "ref": _bullet_ref(1), "original": second,
         "text": "Partnered with operations to cut manual reporting by 30% for the regional team."},
    ])
    updated, _, _ = readiness.apply_decisions(
        resume, shown, [{"id": "rm", "decision": "approve"}, {"id": "rw", "decision": "approve"}]
    )
    assert updated["experience"][0]["bullets"] == [
        "Partnered with operations to cut manual reporting by 30% for the regional team."
    ]
