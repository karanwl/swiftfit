"""User-authored agent documents can be saved without SwiftFit model stages."""

from __future__ import annotations

import copy
import io
import math
import zipfile
from urllib.parse import urlparse

from pypdf import PdfReader

import pytest

from app.core.config import get_settings


@pytest.fixture
def connector(monkeypatch):
    monkeypatch.setattr(get_settings(), "allow_assistant_connector", True)

from app.models.tables import AgentRun, Application, FINAL_RESUME_ARTIFACT, AgentArtifact
from tests.test_assistant_connector import _call, _connect, _tool_error
from tests.test_external_tailoring import _job, _save_resume
from tests.test_simple_tailoring_pipeline import SAMPLE_RESUME as SPARSE_RESUME

# Accepted imports must actually fill the page. Keep the original tiny fixture
# for underfill cases and construct a source-backed-sized document for tests
# whose concern is auth, ordering, downloads, or versioning rather than density.
SAMPLE_RESUME = copy.deepcopy(SPARSE_RESUME)
SAMPLE_RESUME["resume"]["experience"][0]["bullets"] += [
    f"Documented reporting check {index} for the weekly operations review."
    for index in range(42)
]


def test_single_agent_context_returns_full_owned_job_resume_and_preferences(
    client, connector, register, db_sessions,
):
    owner, user_id = register("agent-context-owner@example.com")
    other, _ = register("agent-context-other@example.com")
    _save_resume(db_sessions, user_id)
    long_jd = "Full job description start. " + ("Build data systems and document outcomes. " * 350) + " Job description end."
    job_id = _job(db_sessions, user_id, description=long_jd)
    access = _connect(client, owner)["access_token"]
    other_access = _connect(client, other)["access_token"]
    default = _call(client, access, "get_agent_resume_context", job_id=job_id)
    assert default["job"]["description"] == long_jd
    assert default["base_resume"]["text"]
    assert "structured" not in default["base_resume"]  # no duplicate copy of the full resume
    assert "layout" not in default["base_resume"]
    assert default["resume_preferences"]["chosen"] is False
    assert default["resume_preferences"]["max_pages"] == 1
    assert default["resume_preferences"]["saved_typography"]["font_size_pt"] == 10.0
    default_capacity = default["resume_preferences"]["page_capacity"]
    assert default_capacity["lines_per_page"] > 40
    assert default_capacity["characters_per_line"] > 60
    assert default_capacity["body_lines_at_page_limit"] == default_capacity["lines_per_page"]
    assert default_capacity["approximate_body_characters_at_page_limit"] == (
        default_capacity["characters_per_line"] * default_capacity["lines_per_page"]
    )
    assert "not a safe" in default_capacity["note"]
    assert default["resume_preferences"]["section_order"] == []
    expected = default["resume_preferences"]["writing_expectations"]
    assert expected["sections"]["include_in_order"] == []
    assert expected["name_headline"]["expected"] is True
    assert expected["name_headline"]["field"] == "resume.target_title"
    assert expected["entry_subtitles"]["expected"] == {"experience": True, "projects": True}
    assert expected["entry_subtitles"]["fields"]["projects"] == "resume.projects.items[].subtitle"
    assert default["output_format"]["example"]["resume"]["section_order"]
    assert "not found" in _tool_error(client, other_access, "get_agent_resume_context", job_id=job_id).lower()
    assert client.get(f"/api/agent/resumes/agent-context/{job_id}", headers=other).status_code == 404

    shape = client.get("/api/workspace/resume-shape", headers=owner).json()["shape"]
    shape.update({"mode": "custom", "max_pages": 2,
                  "layout": {"font_size_pt": 11.25, "margin_vertical_in": 0.35,
                             "margin_horizontal_in": 0.4, "line_spacing": 1.02}})
    shape["sections"][1]["depth"] = "brief"
    shape["sections"][0]["enabled"] = False
    shape["sections"] = [shape["sections"][0], shape["sections"][2], shape["sections"][1],
                         *shape["sections"][3:]]
    assert client.put("/api/workspace/resume-shape", headers=owner, json=shape).status_code == 200
    configured = _call(client, access, "get_agent_resume_context", job_id=job_id)
    prefs = configured["resume_preferences"]
    assert prefs["chosen"] and prefs["mode"] == "custom" and prefs["max_pages"] == 2
    assert prefs["saved_typography"] == shape["layout"]
    capacity = prefs["page_capacity"]
    assert capacity["lines_per_page"] != default_capacity["lines_per_page"]
    assert capacity["characters_per_line"] != default_capacity["characters_per_line"]
    assert capacity["body_lines_at_page_limit"] == 2 * capacity["lines_per_page"]
    assert capacity["approximate_body_characters_at_page_limit"] == (
        2 * capacity["lines_per_page"] * capacity["characters_per_line"]
    )
    assert prefs["sections"][2]["depth"] == "brief"
    assert prefs["section_order"][:2] == ["experience", "skills"]
    assert prefs["sections"][0]["enabled"] is False
    expected = prefs["writing_expectations"]
    assert expected["sections"]["include_in_order"][:2] == ["experience", "skills"]
    assert expected["sections"]["omit_by_default"] == ["summary"]
    assert prefs["typography_bounds"] and "auto-fit" in prefs["rendering_note"]
    assert "reject over-limit" in prefs["rendering_note"]
    with db_sessions() as db:
        assert db.query(AgentRun).filter_by(user_id=user_id, kind="resume_import").count() == 0


@pytest.mark.parametrize(
    "mode,custom_line,expected,text",
    [("skills_only", "", True, None), ("job_title", "", True, "Analytics Engineer"),
     ("custom", "Own saved headline", True, "Own saved headline"),
     ("none", "", False, None)],
)
def test_context_explains_headline_and_entry_subtitle_expectations(
    client, connector, register, db_sessions, mode, custom_line, expected, text,
):
    owner, user_id = register(f"context-headline-{mode}-{bool(custom_line)}@example.com")
    job_id = _job(db_sessions, user_id)
    shape = client.get("/api/workspace/resume-shape", headers=owner).json()["shape"]
    shape.update({"mode": "custom", "headline_mode": mode, "custom_headline": custom_line,
                  "entry_headlines": {"experience": True, "projects": False}})
    assert client.put("/api/workspace/resume-shape", headers=owner, json=shape).status_code == 200
    access = _connect(client, owner)["access_token"]
    context = _call(client, access, "get_agent_resume_context", job_id=job_id)
    hints = context["resume_preferences"]["writing_expectations"]
    assert hints["name_headline"]["expected"] is expected
    assert hints["name_headline"]["field"] == "resume.target_title"
    assert (hints["name_headline"].get("text")) == text
    assert hints["entry_subtitles"]["expected"] == {"experience": True, "projects": False}
    assert "source-backed" in hints["entry_subtitles"]["instruction"]
    assert "subtitle" in context["output_format"]["headline"]


def test_context_uses_only_structured_base_when_it_has_hidden_facts(
    client, connector, register, db_sessions,
):
    from app.services.resumes.normalized_storage import save_base_resume

    owner, user_id = register("agent-context-structured@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    with db_sessions() as db:
        save_base_resume(db, user_id, SAMPLE_RESUME, {"hidden_sections": ["summary"]})
        db.commit()
    response = client.get(f"/api/agent/resumes/agent-context/{job_id}", headers=owner)
    assert response.status_code == 200
    base = response.json()["base_resume"]
    assert "text" not in base
    assert base["structured"]["summary"] == "Operations analyst."


def test_context_without_resume_keeps_empty_text_fallback(client, connector, register, db_sessions):
    owner, user_id = register("agent-context-no-base@example.com")
    job_id = _job(db_sessions, user_id)
    response = client.get(f"/api/agent/resumes/agent-context/{job_id}", headers=owner)
    assert response.status_code == 200
    assert response.json()["base_resume"] == {"text": ""}


def test_agent_context_accepts_deployed_shape_without_unreleased_fields(
    client, connector, register, db_sessions, monkeypatch,
):
    from app.api import agent as agent_api

    owner, user_id = register("agent-context-deployed-shape@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    original_load = agent_api.resume_shape.load

    def deployed_load(db, id):
        shape = original_load(db, id)
        # Those three keys exist only in unrelated local changes; CI checks out
        # the released shape, where they do not exist at all.
        for key in ("tailoring_mode", "exact_bullets", "bold_emphasis"):
            shape.pop(key, None)
        return shape

    monkeypatch.setattr(agent_api.resume_shape, "load", deployed_load)
    context = _call(client, access, "get_agent_resume_context", job_id=job_id)
    assert context["resume_preferences"]["max_pages"] == 1
    assert "font_size_pt" in context["resume_preferences"]["saved_typography"]


def test_agent_context_requires_every_sensitive_read_permission(
    client, connector, register, db_sessions,
):
    owner, user_id = register("agent-context-permissions@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    connection = client.get("/api/connect/assistant/connections", headers=owner).json()["connections"][0]
    url = f"/api/connect/assistant/connections/{connection['id']}/permissions"
    required = {"jobs:read", "profile:read", "resumes:read"}
    for missing in required:
        allowed = sorted(required - {missing})
        assert client.put(url, headers=owner, json={"permissions": allowed}).status_code == 200
        assert "not allowed" in _tool_error(client, access, "get_agent_resume_context", job_id=job_id).lower()
    assert client.put(url, headers=owner, json={"permissions": sorted(required)}).status_code == 200
    assert _call(client, access, "get_agent_resume_context", job_id=job_id)["job"]["job_id"] == job_id


def test_own_agent_resume_saves_and_downloads_without_a_model(
    client, connector, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app.services import llm

    monkeypatch.setattr(pipeline, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("model called")))
    monkeypatch.setattr(layout, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("model called")))
    monkeypatch.setattr(llm, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("model called")))
    owner, user_id = register("own-agent-import@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    assert _call(client, access, "get_agent_resume_format")["example"]["resume"]["experience"]
    resume = copy.deepcopy(SAMPLE_RESUME)
    resume["resume"]["summary"] = "Written under my own agent instructions, not SwiftFit's voice."
    resume["resume"]["section_order"] = ["Professional Experience", "Professional Summary", "Technical Skills", "education"]
    # Saved automatically: no approval flag is needed.
    saved = _call(client, access, "save_agent_authored_resume", job_id=job_id, resume=resume)
    run_id = saved["run_id"]
    assert saved["accepted"] is True
    assert saved["status"] == "completed" and saved["new_version"] is True
    assert resume["resume"]["summary"] in saved["resume_text"]
    # The application opens /tailor?run=<id>, which reads status rather than
    # the MCP download. That response must carry the builder's document.
    detail = client.get(f"/api/agent/runs/{run_id}/status", headers=owner)
    assert detail.status_code == 200
    assert detail.json()["result"]["resume"]["summary"] == resume["resume"]["summary"]
    assert detail.json()["result"]["latex"]
    assert detail.json()["result"]["layout"]["section_order"][:2] == ["experience", "summary"]
    assert saved["resume_text"].index("Rebuilt the weekly reporting pack.") < saved["resume_text"].index("Written under my own agent")
    listing = client.get("/api/agent/runs?kind=resume", headers=owner)
    assert listing.status_code == 200
    assert any(item["id"] == run_id for item in listing.json()["runs"])
    assert client.get(f"/api/agent/runs/{run_id}", headers=owner).json()["result"]["resume"]["name"] == "Taylor Candidate"
    for ext, signature in (("pdf", b"%PDF"), ("docx", b"PK")):
        response = client.get(urlparse(saved[f"{ext}_url"]).path)
        assert response.status_code == 200 and response.content.startswith(signature)
        if ext == "pdf":
            printed = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(response.content)).pages)
        else:
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                printed = archive.read("word/document.xml").decode()
        assert printed.index("Rebuilt the weekly reporting pack.") < printed.index("Written under my own agent")
    # Reordering in the editor persists and changes subsequently downloaded text.
    moved = client.post(f"/api/agent/runs/{run_id}/layout", headers=owner,
                        json={"section_order": ["summary", "experience", "skills", "education"]})
    assert moved.status_code == 200
    again = client.get(f"/api/agent/runs/{run_id}/status", headers=owner).json()
    assert again["result"]["layout"]["section_order"][:2] == ["summary", "experience"]
    downloaded = client.get(f"/api/agent/runs/{run_id}/resume.txt", headers=owner)
    assert downloaded.status_code == 200
    assert downloaded.text.index("Written under my own agent") < downloaded.text.index("Rebuilt the weekly reporting pack.")
    with db_sessions() as db:
        run = db.get(AgentRun, run_id)
        assert (run.kind, run.status, run.user_id) == ("resume_import", "completed", user_id)
        app = db.query(Application).filter_by(user_id=user_id, job_id=job_id).one()
        assert app.tailored_run_id == run_id and app.status == "tailored"
        assert db.query(AgentArtifact).filter_by(run_id=run_id, name=FINAL_RESUME_ARTIFACT).one().data["summary"] == resume["resume"]["summary"]
    repeated = _call(client, access, "save_agent_authored_resume", job_id=job_id,
                     resume=resume, confirmed=True)
    assert repeated["run_id"] == run_id and repeated["new_version"] is False


def test_original_request_controls_headlines_sections_and_order_with_saved_fallback(
    client, connector, register, db_sessions,
):
    owner, user_id = register("own-agent-request-first@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    shape = client.get("/api/workspace/resume-shape", headers=owner).json()["shape"]
    shape["mode"] = "custom"
    shape["headline_mode"] = "none"  # does not veto the agent's requested line
    shape["entry_headlines"]["experience"] = False
    shape["sections"] = [
        next(section for section in shape["sections"] if section["key"] == key)
        for key in ("skills", "experience", "summary", "projects", "education", "certifications")
    ]
    shape["sections"][2]["enabled"] = False
    assert client.put("/api/workspace/resume-shape", headers=owner, json=shape).status_code == 200
    context = _call(client, access, "get_agent_resume_context", job_id=job_id)
    prefs = context["resume_preferences"]
    assert prefs["section_order"][:2] == ["skills", "experience"]
    assert prefs["sections"][2]["enabled"] is False
    fmt = context["output_format"]
    assert "target_title" in fmt["example"]["resume"]
    assert "subtitle" in fmt["example"]["resume"]["experience"][0]
    assert "original request" in prefs["rendering_note"]

    resume = copy.deepcopy(SAMPLE_RESUME)
    resume["resume"].update({"target_title": "Requested Name Headline",
                             "summary": "Requested Summary Section"})
    resume["resume"]["skills"]["groups"] = [{"title": "Tools", "items": ["Unique Skill Token"]}]
    resume["resume"]["experience"][0]["subtitle"] = "Requested Role Headline"
    for requested in (["experience", "summary", "skills"], None):
        if requested is None:
            resume["resume"].pop("section_order")
            expected = ["skills", "experience", "summary"]
        else:
            resume["resume"]["section_order"] = requested
            expected = requested
        saved = _call(client, access, "save_agent_authored_resume", job_id=job_id, resume=resume)
        assert saved["accepted"]
        run_id = saved["run_id"]
        status = client.get(f"/api/agent/runs/{run_id}/status", headers=owner).json()["result"]
        assert status["layout"]["section_order"][:3] == expected
        assert status["layout"]["hidden_sections"] == []
        assert status["resume"]["summary"] == "Requested Summary Section"
        for printed in (
            client.get(f"/api/agent/runs/{run_id}/resume.txt", headers=owner).text,
            "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(
                client.get(f"/api/agent/runs/{run_id}/resume.pdf", headers=owner).content)).pages),
        ):
            assert printed.index("Requested Name Headline") < printed.index("Requested Role Headline")
            assert "Requested Summary Section" in printed
            assert (printed.index("Unique Skill Token") < printed.index("Rebuilt the weekly reporting pack.")) == (requested is None)
        docx = client.get(f"/api/agent/runs/{run_id}/resume.docx", headers=owner).content
        with zipfile.ZipFile(io.BytesIO(docx)) as archive:
            xml = archive.read("word/document.xml").decode()
        assert "Requested Name Headline" in xml and "Requested Role Headline" in xml
        assert "Requested Summary Section" in xml


def test_agent_import_keeps_projects_and_custom_section_in_requested_order(
    client, connector, register, db_sessions,
):
    owner, user_id = register("agent-both-sections@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    resume = copy.deepcopy(SAMPLE_RESUME)
    resume["resume"]["projects"] = {"section_title": "Projects", "items": [
        {"name": "Project Alpha", "bullets": ["Built the project deliverable."]},
    ]}
    resume["resume"]["extra_sections"] = [{
        "title": "How I Work", "items": [
            {"heading": "Approach", "bullets": ["Collaborate early and document decisions."]},
        ],
    }]
    resume["resume"]["section_order"] = ["How I Work", "experience", "Projects", "skills"]

    saved = _call(client, access, "save_agent_authored_resume", job_id=job_id, resume=resume)
    assert saved["accepted"] is True
    run_id = saved["run_id"]
    status = client.get(f"/api/agent/runs/{run_id}/status", headers=owner).json()["result"]
    assert status["layout"]["section_order"][:3] == ["extra:how-i-work", "experience", "projects"]
    assert status["resume"]["extra_sections"][0]["title"] == "How I Work"
    assert status["resume"]["additional_sections"][0]["heading"] == "Projects"
    for printed in (
        saved["resume_text"],
        client.get(f"/api/agent/runs/{run_id}/resume.txt", headers=owner).text,
        "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(
            client.get(f"/api/agent/runs/{run_id}/resume.pdf", headers=owner).content)).pages),
    ):
        assert printed.index("HOW I WORK") < printed.index("EXPERIENCE") < printed.index("PROJECTS")
        assert "Collaborate early" in printed and "Built the project" in printed
    with zipfile.ZipFile(io.BytesIO(client.get(f"/api/agent/runs/{run_id}/resume.docx", headers=owner).content)) as archive:
        xml = archive.read("word/document.xml").decode()
    assert "HOW I WORK" in xml and "PROJECTS" in xml


@pytest.mark.parametrize("custom_slot,project_slot", [
    ("extra_sections", "projects"),
    ("additional_sections", "projects"),
    ("additional_sections", "additional_sections"),
    ("extra_sections", "extra_sections"),
])
def test_agent_import_does_not_drop_a_second_named_section(
    client, connector, register, db_sessions, custom_slot, project_slot,
):
    owner, user_id = register(f"agent-custom-{custom_slot}-{project_slot}@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    resume = copy.deepcopy(SAMPLE_RESUME)
    resume["resume"].pop("projects", None)
    project = {"heading": "Projects", "items": [
        {"title": "Project Alpha", "bullets": ["Built the project deliverable."]},
    ]}
    custom = {"heading": "How I Work", "items": [
        {"title": "Approach", "bullets": ["Collaborate early and document decisions."]},
    ]}
    if project_slot == "projects":
        resume["resume"]["projects"] = {"section_title": "Projects", "items": project["items"]}
    elif project_slot == "extra_sections":
        resume["resume"]["extra_sections"] = [{"title": "Projects", "items": project["items"]}]
    else:
        resume["resume"]["additional_sections"] = [project]
    if custom_slot == "additional_sections":
        resume["resume"].setdefault("additional_sections", []).append(custom)
    else:
        resume["resume"].setdefault("extra_sections", []).append(custom)
    resume["resume"]["section_order"] = ["How I Work", "Projects", "experience"]
    saved = _call(client, access, "save_agent_authored_resume", job_id=job_id, resume=resume)
    assert saved["accepted"] is True
    result = client.get(f"/api/agent/runs/{saved['run_id']}/status", headers=owner).json()["result"]
    assert result["layout"]["section_order"][:3] == ["extra:how-i-work", "projects", "experience"]
    assert result["resume"]["extra_sections"][0]["title"] == "How I Work"
    assert result["resume"]["additional_sections"][0]["heading"] == "Projects"
    for printed in (saved["resume_text"], client.get(
        f"/api/agent/runs/{saved['run_id']}/resume.txt", headers=owner).text):
        assert printed.index("HOW I WORK") < printed.index("PROJECTS") < printed.index("EXPERIENCE")
        assert "Collaborate early" in printed and "Built the project" in printed


def test_agent_import_preserves_multiple_distinct_custom_sections(
    client, connector, register, db_sessions,
):
    owner, user_id = register("agent-multiple-custom@example.com")
    job_id = _job(db_sessions, user_id)
    resume = copy.deepcopy(SAMPLE_RESUME)
    resume["resume"]["extra_sections"] = [
        {"title": "How I Work", "items": [{"heading": "Approach", "bullets": ["Collaborate early."]}]},
        {"title": "Community", "items": [{"heading": "Mentoring", "bullets": ["Mentored peers."]}]},
    ]
    resume["resume"]["section_order"] = ["Community", "How I Work", "experience"]
    response = client.post("/api/agent/resumes/agent-import", headers=owner,
                           json={"job_id": job_id, "resume": resume})
    assert response.status_code == 200
    run_id = response.json()["run_id"]
    result = client.get(f"/api/agent/runs/{run_id}/status", headers=owner).json()["result"]
    assert result["layout"]["section_order"][:3] == ["extra:community", "extra:how-i-work", "experience"]
    text = client.get(f"/api/agent/runs/{run_id}/resume.txt", headers=owner).text
    assert text.index("COMMUNITY") < text.index("HOW I WORK") < text.index("EXPERIENCE")
    assert "Mentored peers." in text and "Collaborate early." in text


def test_agent_import_rejects_custom_sections_it_cannot_print(
    client, connector, register, db_sessions,
):
    owner, user_id = register("agent-invalid-custom@example.com")
    job_id = _job(db_sessions, user_id)
    resume = copy.deepcopy(SAMPLE_RESUME)
    resume["resume"]["extra_sections"] = [
        {"title": "How I Work", "items": [{"heading": "Approach", "bullets": ["Collaborate early."]}]},
        {"title": "How-I-Work", "items": [{"heading": "Again", "bullets": ["Document decisions."]}]},
    ]
    response = client.post("/api/agent/resumes/agent-import", headers=owner,
                           json={"job_id": job_id, "resume": resume})
    assert response.status_code == 422
    assert "unique" in str(response.json()).lower()
    resume["resume"]["extra_sections"][1] = {"title": "", "items": [{"bullets": ["An unnamed row."]}]}
    response = client.post("/api/agent/resumes/agent-import", headers=owner,
                           json={"job_id": job_id, "resume": resume})
    assert response.status_code == 422
    assert "heading" in str(response.json()).lower()


def test_skills_only_rejects_role_headline_and_prints_skills_only(
    client, connector, register, db_sessions,
):
    owner, user_id = register("agent-skills-only@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    shape = client.get("/api/workspace/resume-shape", headers=owner).json()["shape"]
    shape.update({"mode": "auto", "headline_mode": "skills_only"})
    assert client.put("/api/workspace/resume-shape", headers=owner, json=shape).status_code == 200
    resume = copy.deepcopy(SAMPLE_RESUME)
    resume["resume"]["skills"]["groups"] = [{"title": "Tools", "items": ["Python", "SQL"]}]
    resume["resume"]["target_title"] = "Business Analyst | Python · SQL"
    context = client.get(f"/api/agent/resumes/agent-context/{job_id}", headers=owner).json()
    assert "import rejects" in context["resume_preferences"]["writing_expectations"]["name_headline"]["instruction"]

    refused = client.post("/api/agent/resumes/agent-import", headers=owner,
                          json={"job_id": job_id, "resume": resume})
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "skills_only_headline"
    with db_sessions() as db:
        assert db.query(AgentRun).filter_by(user_id=user_id, kind="resume_import").count() == 0

    resume["resume"]["target_title"] = "Python · SQL"
    accepted = client.post("/api/agent/resumes/agent-import", headers=owner,
                           json={"job_id": job_id, "resume": resume})
    assert accepted.status_code == 200
    run_id = accepted.json()["run_id"]
    status = client.get(f"/api/agent/runs/{run_id}/status", headers=owner).json()["result"]
    assert status["resume"]["target_title"] == "Python · SQL"
    printed = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(
        client.get(f"/api/agent/runs/{run_id}/resume.pdf", headers=owner).content)).pages)
    assert "Taylor Candidate\nPython · SQL" in printed
    assert "Business Analyst" not in printed


def test_import_rejects_foreign_job_and_bad_format_without_mutation(
    client, connector, register, db_sessions,
):
    owner, owner_id = register("own-agent-owner@example.com")
    other, other_id = register("own-agent-other@example.com")
    _save_resume(db_sessions, owner_id)
    job_id = _job(db_sessions, owner_id)
    access = _connect(client, owner)["access_token"]
    other_access = _connect(client, other)["access_token"]
    assert "not found" in _tool_error(client, other_access, "save_agent_authored_resume",
                                      job_id=job_id, resume=SAMPLE_RESUME, confirmed=True).lower()
    assert "compatible" in _tool_error(client, access, "save_agent_authored_resume",
                                      job_id=job_id, resume={"resume": "bad"}, confirmed=True).lower()
    with db_sessions() as db:
        assert db.query(AgentRun).filter_by(user_id=owner_id, kind="resume_import").count() == 0
        assert db.query(AgentRun).filter_by(user_id=other_id, kind="resume_import").count() == 0


def test_import_is_write_scoped_and_refuses_active_tailoring(
    client, connector, register, db_sessions, monkeypatch,
):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    owner, user_id = register("own-agent-active@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    connection = client.get("/api/connect/assistant/connections", headers=owner).json()["connections"][0]
    url = f"/api/connect/assistant/connections/{connection['id']}/permissions"
    assert client.put(url, headers=owner, json={"permissions": ["resumes:read"]}).status_code == 200
    assert "not allowed" in _tool_error(client, access, "save_agent_authored_resume",
                                        job_id=job_id, resume=SAMPLE_RESUME, confirmed=True).lower()
    assert client.put(url, headers=owner, json={"permissions": ["resumes:read", "resumes:write"]}).status_code == 200
    started = _call(client, access, "start_agent_tailoring", job_id=job_id)
    assert "underway" in _tool_error(client, access, "save_agent_authored_resume",
                                     job_id=job_id, resume=SAMPLE_RESUME, confirmed=True).lower()
    _call(client, access, "cancel_agent_tailoring_run", run_id=started["run_id"])
    assert _call(client, access, "save_agent_authored_resume",
                 job_id=job_id, resume=SAMPLE_RESUME, confirmed=True)["saved"]


def test_new_import_preserves_previous_version_and_application_stage(
    client, connector, register, db_sessions,
):
    owner, user_id = register("own-agent-version@example.com")
    _save_resume(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    job_id = _job(db_sessions, user_id)
    without_order = copy.deepcopy(SAMPLE_RESUME)
    without_order["resume"].pop("section_order")
    first = _call(client, access, "save_agent_authored_resume", job_id=job_id,
                  resume=without_order, confirmed=True)
    assert client.get(f"/api/agent/runs/{first['run_id']}/status", headers=owner).json()["result"]["layout"]["section_order"] == []
    with db_sessions() as db:
        app = db.query(Application).filter_by(job_id=job_id, user_id=user_id).one()
        app.status = "applied"
        app.manual_latex_saved = True
        db.commit()
    changed = copy.deepcopy(SAMPLE_RESUME)
    changed["resume"]["summary"] = "My agent's revised summary."
    second = _call(client, access, "save_agent_authored_resume", job_id=job_id,
                   resume=changed, confirmed=True)
    assert second["run_id"] != first["run_id"] and second["new_version"]
    with db_sessions() as db:
        app = db.query(Application).filter_by(job_id=job_id, user_id=user_id).one()
        assert app.status == "applied" and app.tailored_run_id == second["run_id"]
        assert app.manual_latex_saved is False
        assert db.get(AgentRun, first["run_id"]).status == "completed"


def _long_resume(bullets_per_role: int, roles: int = 4) -> dict:
    """Four roles of uniform bullets: 11 per role needs tightening to fit one
    page; 13 per role cannot fit one page at any typography SwiftFit allows."""

    resume = copy.deepcopy(SPARSE_RESUME)
    resume["resume"]["experience"] = [
        {"title": f"Analyst {i}", "company": f"Company {i}", "location": "Toronto, ON",
         "dates": f"20{10 + i}-20{11 + i}",
         "bullets": [f"Delivered measurable reporting improvement number {j} across regional teams and stakeholders."
                     for j in range(bullets_per_role)]}
        for i in range(roles)
    ]
    return resume


def _pdf_pages(client, headers, run_id) -> int:
    pdf = client.get(f"/api/agent/runs/{run_id}/resume.pdf", headers=headers).content
    return len(PdfReader(io.BytesIO(pdf)).pages)


def test_rest_import_saves_without_approval_and_still_accepts_old_flag(
    client, connector, register, db_sessions,
):
    owner, user_id = register("no-approval-rest@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    first = client.post("/api/agent/resumes/agent-import", headers=owner,
                        json={"job_id": job_id, "resume": SAMPLE_RESUME})
    assert first.status_code == 200 and first.json()["saved"] is True
    changed = copy.deepcopy(SAMPLE_RESUME)
    changed["resume"]["summary"] = "Second version from an older agent that still sends confirmed."
    for flag in (True, False):  # deprecated and ignored either way
        changed["resume"]["summary"] += "."
        response = client.post("/api/agent/resumes/agent-import", headers=owner,
                               json={"job_id": job_id, "resume": changed, "confirmed": flag})
        assert response.status_code == 200 and response.json()["created"] is True


def test_underfilled_import_is_refused_without_replacing_saved_resume(
    client, connector, register, db_sessions,
):
    owner, user_id = register("underfill-agent@example.com")
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    saved = _call(client, access, "save_agent_authored_resume", job_id=job_id, resume=SAMPLE_RESUME)
    assert saved["accepted"] is True
    sparse = _call(client, access, "save_agent_authored_resume", job_id=job_id, resume=SPARSE_RESUME)
    assert sparse["accepted"] is False and sparse["reason"] == "under_page_fill"
    assert sparse["fit"]["measured_page_count"] == 1
    assert sparse["fit"]["last_page_fill_ratio"] < sparse["fit"]["minimum_last_page_fill_ratio"] == 0.95
    assert sparse["fit"]["lines_short"] > 0
    assert "source-backed" in sparse["fit"]["how_to_use"]
    with db_sessions() as db:
        assert db.query(AgentRun).filter_by(user_id=user_id, kind="resume_import").count() == 1
        assert db.query(Application).filter_by(user_id=user_id, job_id=job_id).one().tailored_run_id == saved["run_id"]


def test_sparse_import_saves_when_agent_opts_out_of_the_density_floor(
    client, connector, register, db_sessions,
):
    """A thin real resume must be savable without padding: the refusal asks for
    source-backed detail first, and allow_sparse is the explicit way out."""
    owner, user_id = register("sparse-optout@example.com")
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    refused = _call(client, access, "save_agent_authored_resume", job_id=job_id, resume=SPARSE_RESUME)
    assert refused["accepted"] is False and "allow_sparse" in refused["message"]
    saved = _call(client, access, "save_agent_authored_resume", job_id=job_id,
                  resume=SPARSE_RESUME, allow_sparse=True)
    assert saved["accepted"] is True and saved["saved"] is True
    assert "page_fill_warning" in saved
    result = client.get(f"/api/agent/runs/{saved['run_id']}/status", headers=owner).json()["result"]
    assert result["under_filled"] is True  # the honest verdict is kept, not hidden
    assert _pdf_pages(client, owner, saved["run_id"]) == 1


def test_resume_needing_tighter_typography_is_fitted_and_accepted(
    client, connector, register, db_sessions,
):
    owner, user_id = register("fit-tighten@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    saved = _call(client, access, "save_agent_authored_resume", job_id=job_id,
                  resume=_long_resume(11), confirmed=True)
    assert saved["accepted"] is True and saved["saved"] is True
    layout = client.get(f"/api/agent/runs/{saved['run_id']}/status", headers=owner).json()["result"]["layout"]
    assert layout["margin_vertical_in"] < 0.5  # SwiftFit tightened it, not the agent
    assert _pdf_pages(client, owner, saved["run_id"]) == 1


def test_agent_import_judges_fit_at_users_saved_typography_not_unpinned_defaults(
    client, connector, register, db_sessions,
):
    owner, user_id = register("agent-saved-typography-fit@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    document = _long_resume(11)

    # The same document fits when the account has not chosen a layout.
    initial = client.post("/api/agent/resumes/agent-import", headers=owner,
                          json={"job_id": job_id, "resume": document})
    assert initial.status_code == 200
    original_run_id = initial.json()["run_id"]

    shape = client.get("/api/workspace/resume-shape", headers=owner).json()["shape"]
    chosen = {"font_size_pt": 11.25, "margin_vertical_in": 0.5,
              "margin_horizontal_in": 0.5, "line_spacing": 1.1}
    shape.update({"mode": "auto", "layout": chosen})
    assert client.put("/api/workspace/resume-shape", headers=owner, json=shape).status_code == 200

    refused = client.post("/api/agent/resumes/agent-import", headers=owner,
                          json={"job_id": job_id, "resume": document})
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "over_page_limit"
    fit = refused.json()["detail"]["fit"]
    assert fit["tightest_typography"] == chosen
    assert fit["pages_at_tightest"] > fit["page_limit"]
    with db_sessions() as db:
        assert db.query(AgentRun).filter_by(user_id=user_id, kind="resume_import").count() == 1
        app = db.query(Application).filter_by(job_id=job_id, user_id=user_id).one()
        assert app.tailored_run_id == original_run_id


def test_chosen_margins_are_held_for_import_fit_and_downloads(
    client, connector, register, db_sessions,
):
    owner, user_id = register("chosen-agent-margins@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    shape = client.get("/api/workspace/resume-shape", headers=owner).json()["shape"]
    shape.update({"mode": "auto", "layout": {"margin_vertical_in": 0.5,
                                               "margin_horizontal_in": 0.5}})
    assert client.put("/api/workspace/resume-shape", headers=owner, json=shape).status_code == 200

    # The refusal must measure overflow at the user's margins, not at 0.3in.
    refused = client.post("/api/agent/resumes/agent-import", headers=owner,
                          json={"job_id": job_id, "resume": _long_resume(13)})
    assert refused.status_code == 422
    fit = refused.json()["detail"]["fit"]
    assert fit["tightest_typography"]["margin_vertical_in"] == 0.5
    assert fit["tightest_typography"]["margin_horizontal_in"] == 0.5
    with db_sessions() as db:
        assert db.query(AgentRun).filter_by(user_id=user_id, kind="resume_import").count() == 0

    accepted = client.post("/api/agent/resumes/agent-import", headers=owner,
                           json={"job_id": job_id, "resume": _long_resume(10)})
    assert accepted.status_code == 200
    run_id = accepted.json()["run_id"]
    status = client.get(f"/api/agent/runs/{run_id}/status", headers=owner).json()["result"]
    assert status["layout"]["pins"]["margin_vertical_in"] == 0.5
    assert status["layout"]["pins"]["margin_horizontal_in"] == 0.5
    assert status["layout"]["margin_vertical_in"] == 0.5
    assert status["layout"]["margin_horizontal_in"] == 0.5
    docx = client.get(f"/api/agent/runs/{run_id}/resume.docx", headers=owner).content
    with zipfile.ZipFile(io.BytesIO(docx)) as archive:
        xml = archive.read("word/document.xml").decode()
    assert 'w:top="720"' in xml and 'w:left="720"' in xml
    assert 'w:bottom="720"' in xml and 'w:right="720"' in xml

    # Later settings do not change the completed run's document.
    shape["layout"] = {"margin_vertical_in": 0.3, "margin_horizontal_in": 0.3}
    assert client.put("/api/workspace/resume-shape", headers=owner, json=shape).status_code == 200
    unchanged = client.get(f"/api/agent/runs/{run_id}/status", headers=owner).json()["result"]["layout"]
    assert unchanged["margin_vertical_in"] == 0.5
    assert unchanged["margin_horizontal_in"] == 0.5
    revised = _long_resume(10)
    revised["resume"]["experience"][0]["bullets"].append("Documented the handoff.")
    refreshed = client.post("/api/agent/resumes/agent-import", headers=owner,
                            json={"job_id": job_id, "resume": revised})
    assert refreshed.status_code == 200 and refreshed.json()["run_id"] != run_id
    new_layout = client.get(f"/api/agent/runs/{refreshed.json()['run_id']}/status",
                            headers=owner).json()["result"]["layout"]
    assert new_layout["margin_vertical_in"] == 0.3
    assert new_layout["margin_horizontal_in"] == 0.3


def test_over_length_resume_is_refused_with_precise_feedback_and_nothing_saved(
    client, connector, register, db_sessions,
):
    owner, user_id = register("fit-over@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    current = _call(client, access, "save_agent_authored_resume", job_id=job_id,
                    resume=SAMPLE_RESUME, confirmed=True)

    refused = _call(client, access, "save_agent_authored_resume", job_id=job_id,
                    resume=_long_resume(13), confirmed=True)
    assert refused["accepted"] is False and refused["saved"] is False
    assert refused["reason"] == "over_page_limit" and "Not saved" in refused["message"]
    fit = refused["fit"]
    assert fit["page_limit"] == 1 and fit["pages_at_tightest"] > 1
    assert fit["lines_over"] > 0 and fit["characters_over"] > fit["lines_over"]
    assert fit["average_bullets_over"] > 0 and fit["lines_per_page"] > 40
    assert fit["tightest_typography"] == {"font_size_pt": 9.5, "margin_vertical_in": 0.3,
                                          "margin_horizontal_in": 0.3, "line_spacing": 0.95}
    sections = {row["section"]: row["lines"] for row in fit["section_lines"]}
    assert sections["experience"] > sections.get("summary", 0)
    assert len(fit["entry_lines"]) == 4
    assert all(row["bullets"] == 13 and row["bullet_lines"] >= 13 for row in fit["entry_lines"])
    assert all(row["last_line_words"] <= 3 for row in fit["short_tail_bullets"])
    assert "lines_over" in fit["how_to_use"]

    # The REST endpoint says the same thing with a 422 and a stable code.
    raw = client.post("/api/agent/resumes/agent-import", headers=owner,
                      json={"job_id": job_id, "resume": _long_resume(13), "confirmed": True})
    assert raw.status_code == 422 and raw.json()["detail"]["code"] == "over_page_limit"

    with db_sessions() as db:
        assert db.query(AgentRun).filter_by(user_id=user_id, kind="resume_import").count() == 1
        app = db.query(Application).filter_by(job_id=job_id, user_id=user_id).one()
        assert app.tailored_run_id == current["run_id"]  # the previous resume stays current


def test_revision_cut_by_the_feedback_is_accepted(client, connector, register, db_sessions):
    owner, user_id = register("fit-revise@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    resume = _long_resume(13)
    fit = _call(client, access, "save_agent_authored_resume", job_id=job_id,
                resume=resume, confirmed=True)["fit"]
    # Cut as many bullets as the feedback says, round-robin from the end of each
    # role — the agent's choice of where; SwiftFit only says how much.
    cut = math.ceil(fit["average_bullets_over"])
    roles = resume["resume"]["experience"]
    for n in range(cut):
        roles[n % len(roles)]["bullets"].pop()
    accepted = _call(client, access, "save_agent_authored_resume", job_id=job_id,
                     resume=resume, confirmed=True)
    assert accepted["accepted"] is True
    assert _pdf_pages(client, owner, accepted["run_id"]) == 1


def test_two_page_limit_accepts_what_one_page_refuses(client, connector, register, db_sessions):
    owner, user_id = register("fit-two-pages@example.com")
    _save_resume(db_sessions, user_id)
    job_id = _job(db_sessions, user_id)
    access = _connect(client, owner)["access_token"]
    shape = client.get("/api/workspace/resume-shape", headers=owner).json()["shape"]
    shape.update({"mode": "auto", "max_pages": 2})
    assert client.put("/api/workspace/resume-shape", headers=owner, json=shape).status_code == 200
    sparse_second_page = _call(client, access, "save_agent_authored_resume", job_id=job_id,
                               resume=_long_resume(13), confirmed=True)
    assert sparse_second_page["accepted"] is False
    assert sparse_second_page["reason"] == "under_page_fill"
    assert sparse_second_page["fit"]["measured_page_count"] == 2
    assert sparse_second_page["fit"]["minimum_last_page_fill_ratio"] == 0.50
    saved = _call(client, access, "save_agent_authored_resume", job_id=job_id,
                  resume=_long_resume(18), confirmed=True)
    assert saved["accepted"] is True
    assert _pdf_pages(client, owner, saved["run_id"]) == 2
