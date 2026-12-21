

from __future__ import annotations

import pytest

from app.services.resumes.normalized_storage import (
    current_resume_document,
    current_resume_text,
    load_base_resume,
    load_parsed_resume,
    merge_parsed_into,
    project_to_parsed,
    save_base_resume,
    store_parsed_resume,
)
from app.models.tables import CareerProfile, ResumeEntry, User

PARSED = {
    "candidate": {"name": "Ada Lovelace"},
    "skills": ["Python", "SQL"],
    "experience": [
        {
            "title": "Senior Engineer",
            "company": "Babbage Ltd",
            "dates": "2021-2024",
            "highlights": ["Shipped the difference engine"],
        }
    ],
    "projects": [{"name": "Note G", "highlights": ["First published algorithm"]}],
    "education": [{"degree": "BSc Mathematics", "school": "Cambridge", "dates": "2018"}],
    "certifications": ["Certified Analyst"],
}

SOURCE = "Ada Lovelace\nSenior Engineer at Babbage Ltd, 2021-2024."


@pytest.fixture
def seeded(db_sessions):
    session = db_sessions()
    user = User(email="base-resume@example.com")
    session.add(user)
    session.flush()
    session.add(CareerProfile(user_id=user.id))
    store_parsed_resume(session, user.id, PARSED, SOURCE)
    session.commit()
    return session, user


def _document(session, user):
    return load_base_resume(session, user.id)["resume"]


# ── Reading an account that predates the editor ──────────────────────────────


def test_a_resume_with_no_structured_column_still_opens_as_a_document(seeded):

    session, user = seeded
    state = load_base_resume(session, user.id)
    assert state["resume"]["name"] == "Ada Lovelace"
    assert [item["title"] for item in state["resume"]["experience"]] == ["Senior Engineer"]
    assert state["resume"]["additional_sections"][0]["items"][0]["title"] == "Note G"


def test_flat_skills_widen_into_one_group_not_one_group_each(seeded):

    session, user = seeded
    skills = _document(session, user)["skills"]
    assert len(skills) == 1
    assert skills[0]["items"] == ["Python", "SQL"]


def test_the_pre_import_floor_keeps_project_and_education_bullets(db_sessions):

    session = db_sessions()
    user = User(email="floor-bullets@example.com")
    session.add(user)
    session.flush()
    session.add(CareerProfile(user_id=user.id))
    parsed = {
        **PARSED,
        "projects": [{"name": "Note G", "highlights": ["First published algorithm", "Second note"]}],
        "education": [{"degree": "BSc Mathematics", "school": "Cambridge", "dates": "2018", "highlights": ["Dean's list"]}],
    }
    store_parsed_resume(session, user.id, parsed, SOURCE)
    session.commit()

    document = load_base_resume(session, user.id)["resume"]
    projects = document["additional_sections"][0]["items"][0]
    assert projects["bullets"] == ["First published algorithm", "Second note"]
    assert document["education"][0]["bullets"] == ["Dean's list"]


def test_the_editor_is_told_when_the_rows_are_all_there_is(seeded):

    session, user = seeded
    assert load_base_resume(session, user.id)["needs_import"] is True
    save_base_resume(session, user.id, _document(session, user), {})
    assert load_base_resume(session, user.id)["needs_import"] is False


# ── Saving writes all three representations ──────────────────────────────────


def test_a_saved_edit_reaches_the_rows_and_the_tailoring_text(seeded):

    session, user = seeded
    resume = _document(session, user)
    resume["experience"].insert(0, {
        "title": "Staff Engineer",
        "company": "Acme",
        "location": "London",
        "dates": "2024 - Present",
        "subtitle": "Platform team",
        "bullets": ["Rebuilt the pipeline"],
    })
    save_base_resume(session, user.id, resume, {})
    session.commit()

    assert [item["title"] for item in load_parsed_resume(session, user.id)["experience"]] == [
        "Staff Engineer", "Senior Engineer",
    ]
    text = current_resume_text(session, user.id)
    assert "Staff Engineer — Acme — 2024 - Present" in text
    assert "Rebuilt the pipeline" in text


def test_fields_the_rows_cannot_hold_survive_a_save(seeded):

    session, user = seeded
    resume = _document(session, user)
    resume["summary"] = "Nine years of analytics work."
    resume["contact"] = {"email": "ada@example.com", "phone": "", "location": "London", "links": []}
    resume["experience"][0]["location"] = "London"
    resume["experience"][0]["subtitle"] = "Platform team"
    resume["extra_sections"] = [{
        "title": "Volunteering",
        "items": [{"heading": "Mentor", "subheading": "", "dates": "2021", "bullets": ["Mentored"]}],
    }]
    save_base_resume(session, user.id, resume, {})
    session.commit()

    stored = _document(session, user)
    assert stored["summary"] == "Nine years of analytics work."
    assert stored["contact"] == {"email": "ada@example.com", "phone": "", "location": "London", "links": []}
    assert stored["experience"][0]["subtitle"] == "Platform team"
    assert stored["extra_sections"][0]["title"] == "Volunteering"
    text = current_resume_text(session, user.id)
    assert "Nine years of analytics work." in text
    assert "VOLUNTEERING" in text


def test_a_section_the_user_added_and_has_not_filled_in_is_not_deleted(seeded):

    session, user = seeded
    resume = _document(session, user)
    resume["extra_sections"] = [{
        "title": "Publications",
        "items": [{"heading": "", "subheading": "", "dates": "", "bullets": []}],
    }]
    save_base_resume(session, user.id, resume, {})
    session.commit()
    assert _document(session, user)["extra_sections"][0]["title"] == "Publications"


# ── Order and visibility ─────────────────────────────────────────────────────


def test_section_order_reaches_the_tailoring_text(seeded):

    session, user = seeded
    resume = _document(session, user)
    save_base_resume(session, user.id, resume, {"section_order": ["education", "experience"]})
    session.commit()
    text = current_resume_text(session, user.id)
    assert text.index("EDUCATION") < text.index("EXPERIENCE")


def test_a_hidden_section_leaves_the_tailoring_text(seeded):

    session, user = seeded
    save_base_resume(
        session, user.id, _document(session, user), {"hidden_sections": ["certifications"]}
    )
    session.commit()
    assert "CERTIFICATIONS" not in current_resume_text(session, user.id)
    # Kept, not deleted — there has to be something to switch back on.
    assert _document(session, user)["certifications"] == ["Certified Analyst"]


# ── The narrow shape chat speaks ─────────────────────────────────────────────


def test_a_chat_edit_does_not_amputate_the_document(seeded):

    session, user = seeded
    resume = _document(session, user)
    resume["summary"] = "Nine years of analytics work."
    resume["contact"] = {"email": "ada@example.com", "phone": "", "location": "", "links": []}
    resume["experience"][0]["location"] = "London"
    resume["extra_sections"] = [{
        "title": "Volunteering",
        "items": [{"heading": "Mentor", "subheading": "", "dates": "2021", "bullets": ["Mentored"]}],
    }]
    save_base_resume(session, user.id, resume, {})
    session.commit()

    parsed = load_parsed_resume(session, user.id)
    parsed["experience"][0]["title"] = "Principal Engineer"
    merged = merge_parsed_into(_document(session, user), parsed)

    assert merged["summary"] == "Nine years of analytics work."
    assert merged["contact"] == {"email": "ada@example.com", "phone": "", "location": "", "links": []}
    assert merged["extra_sections"][0]["title"] == "Volunteering"
    assert merged["experience"][0]["title"] == "Principal Engineer"


def test_a_renamed_role_keeps_its_location_only_when_it_is_recognisable(seeded):

    session, user = seeded
    resume = _document(session, user)
    resume["experience"][0]["location"] = "London"
    save_base_resume(session, user.id, resume, {})

    parsed = load_parsed_resume(session, user.id)
    parsed["experience"][0]["dates"] = "2021-2025"
    assert merge_parsed_into(_document(session, user), parsed)["experience"][0]["location"] == "London"

    parsed = load_parsed_resume(session, user.id)
    parsed["experience"][0]["title"] = "Gardener"
    parsed["experience"][0]["company"] = "Kew"
    assert merge_parsed_into(_document(session, user), parsed)["experience"][0]["location"] == ""




# ── Undo, and what it is for ─────────────────────────────────────────────────


def test_typing_does_not_spend_the_undo_slot(seeded):

    session, user = seeded
    resume = _document(session, user)
    resume["experience"][0]["title"] = "Principal Engineer"
    save_base_resume(session, user.id, resume, {})
    session.commit()
    assert load_base_resume(session, user.id)["can_undo"] is False


def test_deleting_something_does_spend_it(seeded):

    session, user = seeded
    resume = _document(session, user)
    resume["experience"] = []
    save_base_resume(session, user.id, resume, {})
    session.commit()
    assert load_base_resume(session, user.id)["can_undo"] is True


def test_undo_restores_the_document_not_just_the_rows(seeded):

    session, user = seeded
    from app.services.resumes.normalized_storage import restore_resume_snapshot

    resume = _document(session, user)
    resume["summary"] = "Nine years of analytics work."
    save_base_resume(session, user.id, resume, {})
    session.commit()

    stripped = _document(session, user)
    stripped["experience"] = []
    save_base_resume(session, user.id, stripped, {})
    session.commit()

    restore_resume_snapshot(session, user.id)
    session.commit()
    restored = _document(session, user)
    assert [item["title"] for item in restored["experience"]] == ["Senior Engineer"]
    assert restored["summary"] == "Nine years of analytics work."


# ── A new upload replaces the document ───────────────────────────────────────


def test_a_fresh_upload_clears_the_structured_document(seeded):

    session, user = seeded
    save_base_resume(session, user.id, _document(session, user), {})
    session.commit()
    assert current_resume_document(session, user.id).structured is not None

    store_parsed_resume(
        session,
        user.id,
        {"candidate": {"name": "Grace Hopper"}, "skills": ["COBOL"], "experience": []},
        "Grace Hopper\nRear Admiral.",
    )
    session.commit()
    assert current_resume_document(session, user.id).structured is None
    assert _document(session, user)["name"] == "Grace Hopper"


# ── The projection the rows are written from ─────────────────────────────────


def test_the_projection_flattens_groups_without_losing_a_skill(seeded):
    session, user = seeded
    resume = _document(session, user)
    resume["skills"] = [
        {"label": "Languages", "items": ["Python", "SQL"]},
        {"label": "Tools", "items": ["Tableau", "Python"]},
    ]
    assert project_to_parsed(resume)["skills"] == ["Python", "SQL", "Tableau"]


def test_every_entry_type_reaches_the_rows(seeded):

    session, user = seeded
    save_base_resume(session, user.id, _document(session, user), {})
    session.commit()
    document = current_resume_document(session, user.id)
    types = {
        row.entry_type
        for row in session.query(ResumeEntry).filter(ResumeEntry.document_id == document.id)
    }
    assert types == {"experience", "project", "education", "certification"}


# ── Blank rows: on the surface, never in the document ────────────────────────


def test_a_blank_row_survives_a_save_and_prints_nothing():

    from app.services.resumes.tailoring.rendering.document import resume_plan
    from app.services.resumes.tailoring.rendering.rendering import build_resume_latex, normalize_resume_for_latex

    resume = normalize_resume_for_latex({
        "name": "Ada Lovelace",
        "experience": [{"title": "Engineer", "company": "Acme", "bullets": ["Shipped it", ""]}],
        "certifications": ["Certified Analyst", ""],
    })
    assert resume["experience"][0]["bullets"] == ["Shipped it", ""]
    assert resume["certifications"] == ["Certified Analyst", ""]

    plan = resume_plan(resume)
    experience = next(section for section in plan["sections"] if section["key"] == "experience")
    bullets = next(
        block for block in experience["groups"][0]["blocks"] if block["kind"] == "bullets"
    )
    assert [item["printable"] for item in bullets["items"]] == [True, False]

    latex = build_resume_latex(resume)
    # One `\item ` per printable line — the bullet and the certification — and
    # not a third for either blank. (`\item` alone also matches `\itemsep` in
    # the preamble, hence the trailing space.)
    assert latex.count(r"\item ") == 2
    assert "Shipped it" in latex and "Certified Analyst" in latex


def test_a_hidden_section_still_reaches_the_matcher(seeded):

    session, user = seeded
    save_base_resume(
        session, user.id, _document(session, user), {"hidden_sections": ["certifications"]}
    )
    session.commit()
    assert load_parsed_resume(session, user.id)["certifications"] == ["Certified Analyst"]
