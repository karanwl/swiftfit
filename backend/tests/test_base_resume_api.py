

from __future__ import annotations

import pytest

from app.services.resumes.normalized_storage import store_parsed_resume

PARSED = {
    "candidate": {"name": "Ada Lovelace"},
    "skills": ["Python"],
    "experience": [
        {"title": "Engineer", "company": "Acme", "dates": "2021-", "highlights": ["Shipped it"]}
    ],
    "education": [],
    "certifications": [],
}


@pytest.fixture
def signed_in(client, register, db_sessions):
    headers, user_id = register("base-resume-api@example.com")
    session = db_sessions()
    store_parsed_resume(session, user_id, PARSED, "Ada Lovelace\nEngineer at Acme since 2021.")
    session.commit()
    return client, headers, user_id


def test_get_returns_a_document_the_canvas_can_draw(signed_in):
    client, headers, _ = signed_in
    body = client.get("/api/workspace/resume", headers=headers).json()
    assert body["resume"]["name"] == "Ada Lovelace"
    # The shape the editor binds to, not the four flat entry types.
    assert set(body["resume"]) >= {
        "contact", "summary", "skills", "skills_section_title",
        "experience", "education", "certifications",
        "additional_sections", "extra_sections",
    }
    assert body["layout"] == {"section_order": [], "hidden_sections": []}


def test_a_put_round_trips_the_whole_document(signed_in):
    client, headers, _ = signed_in
    resume = client.get("/api/workspace/resume", headers=headers).json()["resume"]
    resume["summary"] = "Nine years of analytics work."
    resume["extra_sections"] = [{
        "title": "Publications",
        "items": [{"heading": "A paper", "subheading": "", "dates": "2024", "bullets": []}],
    }]
    response = client.put(
        "/api/workspace/resume",
        headers=headers,
        json={"resume": resume, "layout": {"section_order": ["summary", "experience"], "hidden_sections": []}},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["resume"]["summary"] == "Nine years of analytics work."
    assert body["resume"]["extra_sections"][0]["title"] == "Publications"
    assert body["layout"]["section_order"] == ["summary", "experience"]

    # And it is what the next GET says, not just what the PUT echoed back.
    assert client.get("/api/workspace/resume", headers=headers).json()["resume"]["summary"] == (
        "Nine years of analytics work."
    )


def test_a_bad_body_does_not_500(signed_in):

    client, headers, _ = signed_in
    response = client.put(
        "/api/workspace/resume", headers=headers, json={"resume": {"experience": "not a list"}, "layout": {}}
    )
    assert response.status_code == 200, response.text
    assert response.json()["resume"]["experience"] == []


def test_undo_refuses_when_there_is_nothing_to_undo(signed_in):
    client, headers, _ = signed_in
    assert client.post("/api/workspace/resume/undo", headers=headers).status_code == 409


def test_undo_puts_back_a_deleted_section(signed_in):
    client, headers, _ = signed_in
    resume = client.get("/api/workspace/resume", headers=headers).json()["resume"]
    resume["experience"] = []
    client.put("/api/workspace/resume", headers=headers, json={"resume": resume, "layout": {}})

    assert client.get("/api/workspace/resume", headers=headers).json()["can_undo"] is True
    restored = client.post("/api/workspace/resume/undo", headers=headers).json()
    assert [item["title"] for item in restored["resume"]["experience"]] == ["Engineer"]
    assert restored["can_undo"] is False

