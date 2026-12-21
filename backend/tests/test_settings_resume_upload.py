

from __future__ import annotations

import pytest

from app.services.resumes import resume_import
from app.services.resumes.normalized_storage import (
    load_base_resume,
    load_parsed_resume,
    store_parsed_resume,
)
from app.models.tables import CareerProfile, User

UPLOADED = """
Grace Hopper
grace@example.com | 555-0199 | Arlington, VA
https://example.com/grace

SUMMARY
Compiler pioneer with four decades on machines nobody else would touch.

TECHNICAL SKILLS
Languages: COBOL, FLOW-MATIC
Systems: UNIVAC

EXPERIENCE
Rear Admiral, US Navy - Arlington, VA - 2022-2026
- Wrote the first compiler
- Standardised the language

EDUCATION
PhD Mathematics, Yale, 1934
""" * 4

#: What the document parse returns for the text above. The parse itself is a
#: provider call and is stubbed; what is under test is what the account does
#: with one.
DOCUMENT = {
    "name": "Grace Hopper",
    "contact": {
        "email": "grace@example.com",
        "phone": "555-0199",
        "location": "Arlington, VA",
        "links": ["https://example.com/grace"],
    },
    "summary": "Compiler pioneer with four decades on machines nobody else would touch.",
    "skills_section_title": "Technical Skills",
    "skills": [
        {"label": "Languages", "items": ["COBOL", "FLOW-MATIC"]},
        {"label": "Systems", "items": ["UNIVAC"]},
    ],
    "experience": [
        {
            "title": "Rear Admiral",
            "company": "US Navy",
            "location": "Arlington, VA",
            "dates": "2022-2026",
            "subtitle": "",
            "bullets": ["Wrote the first compiler", "Standardised the language"],
        }
    ],
    "education": [
        {"degree": "PhD Mathematics", "school": "Yale", "location": "", "dates": "1934", "bullets": []}
    ],
    "certifications": [],
    "projects": {"heading": "", "items": []},
    "extra_sections": [],
}

#: The resume the account already had, so every assertion below is also an
#: assertion that the replace actually replaced.
OLD_PARSED = {
    "candidate": {"name": "Ada Lovelace"},
    "skills": ["Python"],
    "experience": [
        {"title": "Engineer", "company": "Babbage", "dates": "2019-2021", "highlights": ["Old bullet"]}
    ],
    "education": [],
    "certifications": [],
    "projects": [],
}


@pytest.fixture
def account(db_sessions, monkeypatch):
    session = db_sessions()
    user = User(email="upload@example.com", email_verified=True)
    session.add(user)
    session.flush()
    session.add(CareerProfile(user_id=user.id))
    store_parsed_resume(session, user.id, OLD_PARSED, "Ada Lovelace, Engineer at Babbage.")
    session.commit()
    monkeypatch.setattr(resume_import, "parse_resume_document", lambda text, config=None: DOCUMENT)
    return session, user


def _upload(session, user, text=UPLOADED):

    from app.api import workspace as workspace_api
    from app.schemas import OnboardingResumePayload

    return workspace_api.upload_base_resume.__wrapped__(
        OnboardingResumePayload(resume_text=text), user, session
    ) if hasattr(workspace_api.upload_base_resume, "__wrapped__") else workspace_api.upload_base_resume(
        OnboardingResumePayload(resume_text=text), user, session
    )


def test_the_editor_gets_the_resume_that_was_uploaded(account):

    session, user = account
    _upload(session, user)

    state = load_base_resume(session, user.id)
    resume = state["resume"]

    assert resume["name"] == "Grace Hopper"
    # THE FOUR THE FLOOR COULD NOT HOLD. Each of these came back empty before,
    # on a resume whose text plainly contained it.
    assert resume["summary"].startswith("Compiler pioneer")
    assert resume["contact"]["email"] == "grace@example.com"
    assert resume["contact"]["phone"] == "555-0199"
    assert resume["contact"]["location"] == "Arlington, VA"
    assert [group["label"] for group in resume["skills"]] == ["Languages", "Systems"]
    assert resume["experience"][0]["location"] == "Arlington, VA"

    # And nothing of the previous resume survived the replace.
    assert "Ada Lovelace" not in str(resume)
    assert all(role["company"] != "Babbage" for role in resume["experience"])


def test_the_editor_does_not_ask_to_import_what_it_already_has(account):

    session, user = account
    _upload(session, user)
    assert load_base_resume(session, user.id)["needs_import"] is False


def test_matching_rows_are_projected_from_the_document(account):

    session, user = account
    _upload(session, user)

    parsed = load_parsed_resume(session, user.id)
    assert parsed["candidate"]["name"] == "Grace Hopper"
    assert "COBOL" in parsed["skills"] and "UNIVAC" in parsed["skills"]
    assert parsed["experience"][0]["company"] == "US Navy"
    assert "Wrote the first compiler" in parsed["experience"][0]["highlights"]


def test_the_replace_is_undoable(account):

    session, user = account
    state = _upload(session, user)
    assert state["can_undo"] is True


def test_a_stub_is_refused_rather_than_installed(account):

    from fastapi import HTTPException

    session, user = account
    with pytest.raises(HTTPException) as raised:
        _upload(session, user, "too short")
    assert raised.value.status_code == 422
    assert load_base_resume(session, user.id)["resume"]["experience"][0]["company"] == "Babbage"


def test_an_empty_parse_does_not_wipe_the_resume(account, monkeypatch):

    from fastapi import HTTPException

    session, user = account
    monkeypatch.setattr(
        resume_import, "parse_resume_document",
        lambda text, config=None: {"name": "", "experience": [], "education": []},
    )
    with pytest.raises(HTTPException) as raised:
        _upload(session, user)
    assert raised.value.status_code == 422
    assert load_base_resume(session, user.id)["resume"]["experience"][0]["company"] == "Babbage"
