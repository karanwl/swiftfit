from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from app.services.career_tools import (
    detect_resume_risks,
    merge_resume_risks,
    resume_risk_notes_text,
    save_resume_risk_note,
    unexplained_resume_risks,
)
from app.services.resumes.tailoring.pipeline import lint_draft_resume
from app.services.resumes.tailoring.prompts.prompts import (
    build_simple_polish_prompt,
    build_single_stage_tailoring_prompt,
)
from app.services.profile import career_profile
from app.services.resumes.tailoring.stages import findings

NOW = datetime(2026, 7, 17, tzinfo=timezone.utc)


def test_risk_policy_has_one_owner_with_compatible_career_tool_exports():
    from app.services import career_tools
    from app.services.resumes import resume_risks

    for name in (
        "detect_resume_risks", "merge_resume_risks", "resume_risk_notes_text",
        "save_resume_risk_note", "unexplained_resume_risks",
    ):
        assert getattr(career_tools, name) is getattr(resume_risks, name)



def _exp(rows):
    return {"experience": [{"company": c, "dates": d} for c, d in rows]}


def test_detects_gap_and_ignores_clean_history():
    assert detect_resume_risks(_exp([("A", "Jan 2018 - Dec 2021"), ("B", "Jan 2022 - Present")]), NOW) == []
    risks = detect_resume_risks(_exp([("A", "Jan 2018 - Mar 2020"), ("B", "May 2021 - Present")]), NOW)
    assert len(risks) == 1 and risks[0]["kind"] == "gap" and "13-month" in risks[0]["label"]


def test_full_calendar_year_is_not_a_short_stint():
    assert detect_resume_risks(_exp([("A", "Jan 2020 - Dec 2020")]), NOW) == []


def test_short_stints_only_flag_as_a_pattern():
    two = detect_resume_risks(_exp([("A", "Jan 2020 - Jun 2020"), ("B", "Jul 2020 - Dec 2020")]), NOW)
    assert any(r["kind"] == "short_stints" for r in two)
    one = detect_resume_risks(_exp([("A", "Jan 2020 - Mar 2020"), ("B", "Apr 2020 - Present")]), NOW)
    assert all(r["kind"] != "short_stints" for r in one)


def test_bad_input_never_raises():
    for bad in (None, {}, {"experience": "nope"}, _exp([("A", "whenever")])):
        assert detect_resume_risks(bad, NOW) == []


def test_merge_carries_answers_forward_by_key():
    detected = detect_resume_risks(_exp([("A", "Jan 2018 - Mar 2020"), ("B", "May 2021 - Present")]), NOW)
    prior = [{"key": detected[0]["key"], "note": "Caregiving sabbatical", "dismissed": False}]

    merged = merge_resume_risks(prior, detected)
    assert merged[0]["note"] == "Caregiving sabbatical"
    assert unexplained_resume_risks(merged) == []
    assert merge_resume_risks(prior, []) == []


def test_notes_text_only_includes_explained_risks():
    text = resume_risk_notes_text([{"label": "13-month gap", "note": "Sabbatical"}, {"label": "x", "note": ""}])
    assert "Sabbatical" in text and text.count("\n") == 0
    assert resume_risk_notes_text([]) == "" and resume_risk_notes_text(None) == ""


def test_save_note_reassigns_json_and_resolves_the_risk():
    original = [{"key": "gap:1", "label": "Gap", "note": "", "dismissed": False}]
    profile = SimpleNamespace(resume_risks=original)

    saved = save_resume_risk_note(profile, "gap:1", "Completed a full-time certificate")

    assert saved["note"] == "Completed a full-time certificate"
    assert saved["dismissed"] is False
    assert profile.resume_risks is not original

    dismissed = save_resume_risk_note(profile, "gap:1", dismiss=True)
    assert dismissed["note"] == ""
    assert dismissed["dismissed"] is True

    blank = save_resume_risk_note(profile, "gap:1")
    assert blank["dismissed"] is False
    assert unexplained_resume_risks(profile.resume_risks) == [blank]


def test_resume_risk_route_persists_note_and_rejects_stale_key(client, register, db_sessions):
    from app.models.tables import CareerProfile, CareerResumeRisk

    headers, user_id = register("risk-note@example.com")
    with db_sessions() as session:
        session.add(CareerProfile(user_id=user_id))
        session.add(CareerResumeRisk(
            user_id=user_id, risk_key="gap:2020-01:2021-02", kind="gap",
            label="13-month gap", period="Jan 2020 to Feb 2021", note="",
            dismissed=False, sort_order=0,
        ))
        session.commit()

    url = "/api/workspace/profile/resume-risk"
    assert client.post(url, json={"risk_key": "gap:2020-01:2021-02"}).status_code == 404  # the local account has no such risk
    response = client.post(url, headers=headers, json={
        "risk_key": "gap:2020-01:2021-02", "explanation": "Family caregiving",
    })
    assert response.status_code == 200, response.text
    assert response.json()["saved_risk"] == {
        "key": "gap:2020-01:2021-02", "note": "Family caregiving", "dismissed": False,
    }
    with db_sessions() as session:
        assert session.query(CareerResumeRisk).filter_by(user_id=user_id).one().note == "Family caregiving"
    stale = client.post(url, headers=headers, json={"risk_key": "missing"})
    assert stale.status_code == 404


def test_risk_notes_reach_both_tailoring_stages():
    notes = "- 13-month gap: Caregiving sabbatical"
    writer = "".join(build_single_stage_tailoring_prompt("R", "JD", "Co", "Analyst", "", risk_notes=notes))
    polish = "".join(build_simple_polish_prompt("R", "JD", {}, [], risk_notes=notes))
    for text in (writer, polish):
        assert "RISK NOTES" in text and "Caregiving sabbatical" in text
    assert "RISK NOTES" not in "".join(build_single_stage_tailoring_prompt("R", "JD", "Co", "Analyst", ""))


def test_linter_flags_unaddressed_note_but_not_a_mention():
    notes = "- 13-month gap: Caregiving sabbatical, kept skills current"
    base_skills = {"groups": [{"title": "Analysis", "items": ["a", "b", "c", "d"]}]}
    bullet = ["Analyzed billing workflows across three regions and cut disputes 30 percent in 2024"]
    ignored = {"resume": {"summary": "Systems analyst with six years in billing operations.",
                          "skills": base_skills, "experience": [{"title": "Analyst", "company": "Co", "bullets": bullet}]}}
    addressed = {"resume": {"summary": "Systems analyst who returned from a caregiving sabbatical with current skills.",
                            "skills": base_skills, "experience": [{"title": "Analyst", "company": "Co", "bullets": bullet}]}}

    assert any("resume risk" in f for f in lint_draft_resume(ignored, {"role_title": "Systems Analyst"}, risk_notes=notes))
    assert not any("resume risk" in f for f in lint_draft_resume(addressed, {"role_title": "Systems Analyst"}, risk_notes=notes))
    assert not any("resume risk" in f for f in lint_draft_resume(ignored, {"role_title": "Systems Analyst"}, risk_notes=""))


# ── The skills list is a fabrication route too ───────────────────────────────

def test_a_skill_the_source_never_mentions_is_flagged():

    from app.services.resumes.tailoring.pipeline import _unsupported_skills

    source = "QA Analyst at Wayfair. Manual testing, TestRail, Cypress, Jira, Postman."
    draft = {"resume": {
        "skills": {"groups": [{"title": "Engineering", "items": [
            "Cypress", "TestRail", "Data Structures", "HTTP", "Systems Thinking",
        ]}]},
        "experience": [{"title": "QA Analyst", "company": "Wayfair",
                        "bullets": ["Automated 120 regression cases in Cypress."]}],
    }}
    findings = _unsupported_skills(draft, source)
    assert findings, "three JD terms with no source footing must be reported"
    for invented in ("Data Structures", "HTTP", "Systems Thinking"):
        assert invented in findings[0]
    for real in ("Cypress", "TestRail"):
        assert f'"{real}"' not in findings[0]


def test_a_rephrased_skill_is_not_flagged():

    from app.services.resumes.tailoring.pipeline import _unsupported_skills

    source = "Built dispatch tooling in Power Automate and reported in Power BI."
    draft = {"resume": {
        "skills": {"groups": [{"title": "Tools", "items": ["Power Automate", "Power BI"]}]},
        "experience": [{"title": "Analyst", "company": "X", "bullets": ["Built the flow."]}],
    }}
    assert _unsupported_skills(draft, source) == []


def test_the_check_is_skipped_without_a_source_resume():

    from app.services.resumes.tailoring.pipeline import _unsupported_skills

    draft = {"resume": {"skills": {"groups": [{"title": "T", "items": ["Anything"]}]},
                        "experience": []}}
    assert _unsupported_skills(draft, "") == []


# ── A number the source never gave ───────────────────────────────────────────

SOURCE = """Supply Sergeant, US Army. Managed the property book in GCSS-Army and cleared a
$2.3M backlog of open transactions in 5 months. Led the COVID-era protocol rollout across
all 6 plants. Own a $310M operating budget.
HR Generalist, Panasonic (2021 - Present). 90-day voluntary turnover fell from 14% to 8%."""


def _flags(bullet: str) -> bool:
    from app.services.resumes.tailoring.pipeline import _unsourced_numbers

    draft = {"resume": {"experience": [{"title": "t", "company": "c", "bullets": [bullet]}]}}
    return bool(_unsourced_numbers(draft, SOURCE))


def test_a_total_retold_as_a_count_is_caught():

    assert _flags("Cleared a backlog of 2,300 open supply transactions in GCSS-Army within 5 months.")
    assert not _flags("Cleared a $2.3M backlog of open transactions in GCSS-Army within 5 months.")


def test_an_invented_date_is_caught():

    assert _flags("Reduced 90-day voluntary turnover from 14% to 8% in 2022.")
    assert not _flags("Reduced 90-day voluntary turnover from 14% to 8%.")


def test_a_digit_inside_a_name_is_not_a_number():

    assert not _flags("Led implementation of COVID-19 protocols across six plants.")
    assert not _flags("Own a $310M operating budget across six plants.")


def test_the_check_needs_the_source():
    from app.services.resumes.tailoring.pipeline import _unsourced_numbers

    assert _unsourced_numbers({"resume": {"experience": [{"bullets": ["999 widgets"]}]}}, "") == []
