from app.services.resumes.tailoring.stages.coverage_report import build_report


def test_report_separates_visible_supported_terms_and_absent_requirements():
    source = "Engineer at Northwind. Built a Node.js API. Worked with Excel."
    resume = {"resume": {
        "summary": "Backend engineer", "experience": [
            {"title": "Engineer", "company": "Northwind", "bullets": ["Built a Node.js API."]},
            {"title": "Contractor", "company": "Other", "bullets": ["Delivered project."]},
        ],
        "skills": {"groups": [{"title": "Backend", "items": ["Node.js", "Excel"]}]},
    }}
    intent = {"screening_terms": [
        {"term": "Node.js", "required": True},
        {"term": "Excel", "required": True},
        {"term": "Power BI", "required": True},
    ]}
    plan = {"term_map": [
        {"term": "Node.js", "support": "direct", "source_evidence": "Built a Node.js API."},
        {"term": "Excel", "support": "direct", "source_evidence": "Worked with Excel."},
        {"term": "Power BI", "support": "unsupported"},
    ], "role_plan": [{"title": "Old role", "allocation": "omit", "reason": "Page space"}]}
    result = build_report(resume, intent, plan, source)
    requirements = {row["term"]: row for row in result["requirements"]}
    assert requirements["Node.js"]["page_status"] == "visible"
    assert requirements["Excel"]["page_status"] == "visible"
    assert requirements["Power BI"]["source_support"] == "unsupported"
    assert requirements["Power BI"]["page_status"] == "not_visible"
    assert requirements["Node.js"]["locations"] == ["experience[0].bullets[0]", "skills[0].items[0]"]
    assert requirements["Node.js"]["demonstrated_in_bullet"] is True
    assert requirements["Excel"]["locations"] == ["skills[0].items[1]"]
    assert requirements["Excel"]["demonstrated_in_bullet"] is False
    assert result["must_have_coverage"] == {
        "target": 0.8, "required_total": 3, "demonstrated_count": 1,
        "score": 0.333, "target_met": False, "unmet_terms": ["Excel", "Power BI"],
    }
    assert any(w["kind"] == "skill_not_demonstrated_on_page" and w["entry"] == "Excel"
               for w in result["warnings"])
    assert any(w["kind"] == "role_coverage" for w in result["warnings"])
    assert result["review_owner"] == "applicant"


def test_contact_email_mismatch_is_advisory_and_shows_both_addresses():
    report = build_report(
        {"resume": {"contact": ["resume@example.com"], "experience": []}},
        {}, {}, "resume@example.com", account_email="login@example.com",
    )
    mismatch = next(w for w in report["warnings"] if w["kind"] == "contact_email_mismatch")
    assert mismatch["resume_email"] == "resume@example.com"
    assert mismatch["account_email"] == "login@example.com"


def test_unverifiable_plan_quote_is_not_presented_as_source_proof():
    result = build_report(
        {"resume": {"experience": [], "skills": {"groups": []}}},
        {"screening_terms": [{"term": "MCP", "required": True}]},
        {"term_map": [{"term": "MCP", "support": "direct", "source_evidence": "Built MCP server"}]},
        "Built a REST API",
    )
    assert result["requirements"][0]["source_support"] == "unverified"
    assert result["must_have_coverage"]["target_met"] is False


def test_unsupported_bullet_does_not_clear_must_have_target():
    result = build_report(
        {"resume": {"experience": [{"company": "X", "bullets": ["Built a Tableau dashboard."]}]}},
        {"screening_terms": [{"term": "Tableau", "required": True}]},
        {"term_map": [{"term": "Tableau", "support": "unsupported"}]},
        "Built dashboards using Excel.",
    )
    assert result["requirements"][0]["demonstrated_in_bullet"] is True
    assert result["must_have_coverage"]["score"] == 0.0
    assert result["must_have_coverage"]["target_met"] is False


def test_no_must_haves_has_no_repair_shortfall():
    result = build_report({"resume": {}}, {}, {}, "")
    assert result["must_have_coverage"]["score"] == 1.0
    assert result["must_have_coverage"]["target_met"] is True
