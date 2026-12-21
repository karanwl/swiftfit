"""The evidence interview: the user supplies the facts no tailoring pass can.

The downstream pipeline can only reorder and reword what the base resume
states — measured on a real run, 22 bullets and five facts, and every pass
fought over the same five. These tests cover the one path that can add a
sixth: ask the person, rewrite with what they said, and never with anything
they did not.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from app.services.resumes.normalized_storage import load_base_resume, save_base_resume
from app.models.tables import CareerProfile, User
from app.services.resumes import resume_evidence
from app.services.resumes.resume_evidence import MAX_QUESTIONS, _acceptable, apply_answers, build_questions, weak_bullets
from app.services.profile import career_profile
from app.services.applications import tailoring
from app.services.profile import career_profile
from app.services.profile import career_profile
from app.services.applications import tailoring as tailoring_service

RESUME = {
    "name": "Sam Rivera",
    "contact": {"email": "k@example.com", "phone": "", "location": "Toronto, ON", "links": []},
    "summary": "Operations coordinator.",
    "skills_section_title": "Skills",
    "skills": [{"label": "Tools", "items": ["Excel", "Power Automate"]}],
    "experience": [
        {
            "title": "Operations Coordinator",
            "company": "Northgate Building Supplies",
            "location": "Toronto, ON",
            "dates": "Oct 2024 - Feb 2026",
            "subtitle": "",
            "bullets": [
                "Redesigned routing logic for 3 drivers, reducing fleet travel distance by 25.6%.",
                "Coordinated daily inbound and outbound transportation across sites.",
                "Reconciled warehouse counts, delivery records, and ERP data.",
                "Automated daily reporting to improve efficiency.",
            ],
        },
        {
            "title": "Shift Supervisor",
            "company": "Keystone Guard",
            "location": "",
            "dates": "Jun 2023 - Nov 2024",
            "subtitle": "",
            "bullets": [
                "Oversaw daily operations and staffing coverage across assigned sites.",
                "Investigated operational incidents and adjusted schedules on short notice.",
            ],
        },
    ],
    "education": [
        {"degree": "BCA", "school": "Westbrook University", "location": "", "dates": "2018 - 2021",
         "bullets": ["Graduated with distinction in the department."]}
    ],
    "certifications": ["Advanced Learning Algorithms - DeepLearning.AI"],
    "projects": {"heading": "Projects", "items": [
        {"title": "Smart Logistics Routing", "subtitle": "", "dates": "",
         "bullets": ["Built an automated routing engine using real-time travel data."]}
    ]},
    "extra_sections": [],
}

@pytest.fixture
def account(db_sessions):
    session = db_sessions()
    user = User(email="evidence@example.com", email_verified=True)
    session.add(user)
    session.flush()
    session.add(CareerProfile(user_id=user.id))
    save_base_resume(session, user.id, deepcopy(RESUME), None, create=True)
    session.commit()
    return session, user

def _stub(monkeypatch, reply):
    calls: list[dict] = []

    def fake(agent, prompt="", config=None, max_tokens=30000, task="", **kwargs):
        calls.append({"agent": agent, "prompt": prompt, "task": task})
        return reply(prompt) if callable(reply) else reply

    import app.services.career_tools as tools
    from app.services.profile import career_profile

    monkeypatch.setattr(tools, "call_json", fake)
    monkeypatch.setattr(career_profile, "call_json", fake)
    monkeypatch.setattr(career_profile, "call_json", fake)
    monkeypatch.setattr(tailoring, "call_json", fake)
    monkeypatch.setattr(tailoring, "call_json", fake)
    monkeypatch.setattr(career_profile, "call_json", fake)
    return calls

# ── Which bullets get asked about ───────────────────────────────────────────

def test_only_weak_employment_and_project_bullets_are_asked_about():

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    census, weak = weak_bullets(normalize_resume_for_latex(RESUME))
    texts = [item["bullet"] for item in weak]

    assert census["proof"] >= 1 and census["bullets"] > census["proof"]
    assert not any("25.6%" in text for text in texts), "a bullet already carrying proof is not asked"
    assert not any("distinction" in text for text in texts), "education is never interviewed"
    assert all(item["ref"][0] in ("experience", "additional_sections") for item in weak)
    assert len(weak) <= MAX_QUESTIONS

def test_employment_is_asked_before_projects_and_the_worst_lines_first():

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    _census, weak = weak_bullets(normalize_resume_for_latex(RESUME))
    roots = [item["ref"][0] for item in weak]
    assert roots == sorted(roots, key=("experience", "additional_sections").index)
    experience = [item for item in weak if item["ref"][0] == "experience"]
    kinds = [item["kind"] for item in experience]
    assert kinds == sorted(kinds, key=("interchangeable", "no_proof", "filler").index)
    assert experience[0]["where"].startswith("Operations Coordinator")

def test_a_hidden_section_is_not_interviewed():

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    _census, weak = weak_bullets(
        normalize_resume_for_latex(RESUME), hidden_sections=["experience"]
    )
    assert all(item["ref"][0] != "experience" for item in weak)

# ── The questions ───────────────────────────────────────────────────────────

def test_questions_come_from_one_model_call_and_are_matched_by_id(monkeypatch):

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    def reply(prompt):
        ids = [line.split()[2].rstrip(":") for line in prompt.splitlines() if line.startswith("- id ")]
        return {"questions": [{"id": i, "question": f"How many for {i}?"} for i in ids]}

    calls = _stub(monkeypatch, reply)
    out = build_questions(normalize_resume_for_latex(RESUME))

    assert len(calls) == 1 and calls[0]["task"] == "resume_revision"
    assert out["questions"], "the fixture has weak bullets"
    for item in out["questions"]:
        assert item["question"] == f"How many for {item['id']}?"
        assert item["bullet"] and item["ref"]

def test_a_failed_question_call_falls_back_to_the_marker_template(monkeypatch):

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    def boom(*args, **kwargs):
        raise RuntimeError("provider down")

    import app.services.career_tools as tools
    from app.services.profile import career_profile

    monkeypatch.setattr(tools, "call_json", boom)
    monkeypatch.setattr(career_profile, "call_json", boom)
    monkeypatch.setattr(career_profile, "call_json", boom)
    monkeypatch.setattr(tailoring, "call_json", boom)
    monkeypatch.setattr(tailoring, "call_json", boom)
    monkeypatch.setattr(career_profile, "call_json", boom)
    out = build_questions(normalize_resume_for_latex(RESUME))
    assert out["questions"]
    assert all(item["question"].endswith("?") for item in out["questions"])

def test_a_malformed_question_is_replaced_not_shown(monkeypatch):

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    _stub(monkeypatch, {"questions": [{"id": "q0", "question": "Quantify this."}]})
    out = build_questions(normalize_resume_for_latex(RESUME))
    assert out["questions"][0]["question"] != "Quantify this."
    assert out["questions"][0]["question"].endswith("?")

# ── The rewrite, and what it may not do ─────────────────────────────────────

def test_a_rewrite_may_only_carry_numbers_the_person_or_the_bullet_stated():

    original = "Coordinated daily inbound and outbound transportation across sites."
    answer = "about 40 deliveries a day across 3 sites"
    assert _acceptable(original, answer, "Coordinated about 40 deliveries a day across 3 sites.")
    assert not _acceptable(original, answer, "Coordinated 45 deliveries a day across 3 sites."), (
        "45 is a figure nobody gave"
    )
    assert not _acceptable(original, answer, original), "an unchanged bullet is not a rewrite"
    assert not _acceptable(original, answer, ""), "nor is an empty one"

def test_answers_rewrite_the_bullets_and_save_into_the_base_resume(account, monkeypatch):

    session, user = account
    state = load_base_resume(session, user.id)
    _census, weak = weak_bullets(state["resume"])
    target = next(item for item in weak if item["bullet"].startswith("Coordinated daily"))

    def reply(prompt):
        return {"bullets": [{
            "id": "a0",
            "bullet": "Coordinated about 40 inbound and outbound deliveries a day across 3 sites.",
        }]}

    calls = _stub(monkeypatch, reply)
    result = apply_answers(
        session, user.id,
        [{"ref": target["ref"], "question": "How many?", "answer": "about 40 deliveries a day across 3 sites"}],
    )
    session.commit()

    assert len(calls) == 1 and calls[0]["task"] == "resume_revision"
    assert len(result["applied"]) == 1 and result["applied"][0]["proof"] is True
    assert result["after"]["proof"] == result["before"]["proof"] + 1

    saved = load_base_resume(session, user.id)["resume"]
    bullets = saved["experience"][0]["bullets"]
    assert "Coordinated about 40 inbound and outbound deliveries a day across 3 sites." in bullets
    assert "Coordinated daily inbound and outbound transportation across sites." not in bullets
    # And the projection tailoring reads was rewritten too.
    from app.services.resumes.normalized_storage import current_resume_document

    assert "about 40 inbound" in current_resume_document(session, user.id).source_text

def test_a_rewrite_with_an_invented_number_keeps_the_original_bullet(account, monkeypatch):

    session, user = account
    state = load_base_resume(session, user.id)
    _census, weak = weak_bullets(state["resume"])
    target = next(item for item in weak if item["bullet"].startswith("Coordinated daily"))

    _stub(monkeypatch, {"bullets": [{
        "id": "a0", "bullet": "Coordinated 120 deliveries a day across 3 sites.",
    }]})
    result = apply_answers(
        session, user.id,
        [{"ref": target["ref"], "question": "How many?", "answer": "across 3 sites, not sure how many"}],
    )
    assert result["applied"] == []
    assert result["after"] == result["before"]
    saved = load_base_resume(session, user.id)["resume"]
    assert "Coordinated daily inbound and outbound transportation across sites." in saved["experience"][0]["bullets"]

def test_blank_answers_cost_no_call_and_change_nothing(account, monkeypatch):

    session, user = account
    calls = _stub(monkeypatch, {"bullets": []})
    result = apply_answers(
        session, user.id,
        [{"ref": ["experience", 0, "bullets", 1], "question": "?", "answer": "   "}],
    )
    assert calls == []
    assert result["applied"] == []

def test_an_answer_cannot_address_a_line_outside_employment_or_projects(account, monkeypatch):

    session, user = account
    calls = _stub(monkeypatch, {"bullets": [{"id": "a0", "bullet": "PhD in everything"}]})
    result = apply_answers(
        session, user.id,
        [{"ref": ["education", 0, "bullets", 0], "question": "?", "answer": "a PhD"}],
    )
    assert calls == [] and result["applied"] == []
    assert load_base_resume(session, user.id)["resume"]["education"][0]["bullets"] == [
        "Graduated with distinction in the department."
    ]

# ── The routes ──────────────────────────────────────────────────────────────

def test_the_routes_are_user_initiated_and_need_a_resume(client, register, monkeypatch):

    headers, _ = register("routes@example.com")
    r = client.post("/api/workspace/resume/evidence/questions", headers=headers)
    assert r.status_code == 409, r.text

    r = client.post(
        "/api/workspace/resume/evidence/answers", headers=headers, json={"answers": [], "surface": "welcome"}
    )
    assert r.status_code == 409, r.text

def test_the_answers_route_applies_what_changed(client, register, db_sessions, monkeypatch):

    headers, user_id = register("record@example.com")
    with db_sessions() as session:
        save_base_resume(session, user_id, deepcopy(RESUME), None, create=True)
        session.commit()

    _stub(monkeypatch, {"bullets": [{
        "id": "a0",
        "bullet": "Coordinated about 40 inbound and outbound deliveries a day across 3 sites.",
    }]})
    r = client.post(
        "/api/workspace/resume/evidence/answers",
        headers=headers,
        json={
            "surface": "welcome",
            "answers": [{
                "ref": ["experience", 0, "bullets", 1],
                "question": "How many?",
                "answer": "about 40 deliveries a day across 3 sites",
            }],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["applied"]) == 1
    assert body["resume"]["experience"][0]["bullets"][1].startswith("Coordinated about 40")

def test_a_freshly_parsed_account_is_imported_before_it_is_interviewed(
    client, register, db_sessions, monkeypatch
):
    """Straight after onboarding's parse there is no document yet, only rows,
    and the summary sits unread in `source_text`. Writing an answer against
    the widened rows would re-render `source_text` without it."""

    from app.services.resumes import resume_import
    from app.services.resumes.normalized_storage import current_resume_document, store_parsed_resume

    headers, user_id = register("fresh@example.com")
    parsed = {
        "candidate": {"name": "Sam Rivera"},
        "skills": ["Excel"],
        "experience": [{
            "title": "Operations Coordinator", "company": "Northgate Building Supplies",
            "dates": "2024 - 2026",
            "highlights": ["Coordinated daily inbound and outbound transportation across sites."],
        }],
        "education": [], "certifications": [], "projects": [],
    }
    source = "Sam Rivera\nSUMMARY\nOperations coordinator who automates the boring parts.\n" * 8
    with db_sessions() as session:
        store_parsed_resume(session, user_id, parsed, source)
        session.commit()
        assert load_base_resume(session, user_id)["needs_import"] is True

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    imported = deepcopy(RESUME)
    imported["summary"] = "Operations coordinator who automates the boring parts."
    monkeypatch.setattr(
        resume_import, "parse_resume_document",
        lambda text, config=None: normalize_resume_for_latex(imported),
    )

    _stub(monkeypatch, lambda prompt: {"questions": []})
    r = client.post("/api/workspace/resume/evidence/questions", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["questions"]

    with db_sessions() as session:
        state = load_base_resume(session, user_id)
        assert state["needs_import"] is False
        assert state["resume"]["summary"].startswith("Operations coordinator who")

    _stub(monkeypatch, {"bullets": [{
        "id": "a0",
        "bullet": "Coordinated about 40 inbound and outbound deliveries a day across 3 sites.",
    }]})
    r = client.post(
        "/api/workspace/resume/evidence/answers", headers=headers,
        json={"surface": "welcome", "answers": [{
            "ref": ["experience", 0, "bullets", 1], "question": "How many?",
            "answer": "about 40 deliveries a day across 3 sites",
        }]},
    )
    assert r.status_code == 200, r.text
    with db_sessions() as session:
        document = current_resume_document(session, user_id)
        assert "automates the boring parts" in document.source_text, "the summary survived the edit"
        assert "about 40 inbound" in document.source_text
