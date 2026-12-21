"""Extended mode: the user's prompt writes the resume once; the app fits it to length."""
from __future__ import annotations

import os
from copy import deepcopy

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes import resume_shape  # noqa: E402
from app.services.resumes.tailoring.rendering.layout_fit import overflow_report  # noqa: E402
from app.services.resumes.tailoring.stages import extended  # noqa: E402
from tests.test_complete_run_node import _document, _filled_document, _paginating_document  # noqa: E402

USER_PROMPT = (
    "Write like a confident senior recruiter. Lead every bullet with a strong verb and a business outcome. "
    "Keep the summary to two lines and favour the posting's vocabulary throughout."
)


class Runtime:
    run_id = "extended-run"
    degraded: list = []
    external_executor = False

    def __init__(self, answers, *, mode="extended", prompt=USER_PROMPT, shape=None):
        self.shape = {**(shape or resume_shape.default_shape()), "tailoring_mode": mode}
        self.tailoring_prompt = prompt
        self.answers = list(answers)
        self.calls: list[tuple[str, str, str]] = []
        self.artifacts: dict = {}
        self.events: list = []
        self.saved: dict = {}
        self.latex = ""

    def call_json_cached(self, agent, prefix, suffix, max_tokens=30000):
        self.calls.append((agent, prefix, suffix))
        return deepcopy(self.answers.pop(0))

    def event(self, *args, **kwargs):
        self.events.append(args)

    def artifact(self, name, data, kind="json"):
        self.artifacts[name] = data

    def save_resume_latex(self, latex):
        self.latex = latex

    def update_run(self, **kwargs):
        self.saved.update(kwargs)


def _state(runtime):
    return {"runtime": runtime, "base_resume": "Sam Rivera. Data engineer. Python, SQL, AWS Glue.",
            "job_description": "Data engineer: SQL, Python, ETL on AWS.", "company": "Acme",
            "role_title": "Data Engineer", "mcp_servers": {}}


def test_routing_requires_extended_and_a_saved_prompt():
    assert extended.applies(Runtime([], mode="strict")) is False
    assert extended.applies(Runtime([], prompt="")) is False
    assert extended.applies(Runtime([])) is True


def test_one_call_with_the_users_prompt_and_an_app_length_contract():
    runtime = Runtime([_document()])
    extended.run(_state(runtime))
    assert [agent for agent, *_ in runtime.calls] == [extended.WRITER_AGENT]
    prefix = runtime.calls[0][1]
    # MCP-style: full writing freedom, the exact page limit, no invented line
    # quota up front. Precise measured numbers appear only when it overflows.
    assert prefix.startswith(USER_PROMPT)
    assert "Page limit: 1." in prefix
    assert "body lines" not in prefix and "characters at the standard layout" not in prefix
    # None of the strict pipeline's writing rules ride along.
    assert "PRIORITIES" not in prefix and "FIXED-POSITIONING CONTRACT" not in prefix
    result = runtime.saved["result"]
    assert runtime.saved["status"] == "completed"
    assert result["tailoring_mode"] == "extended" and result["graph"]["path"] == "extended_single_shot"
    assert result["length_control"] == {"budget_pages": 1, "revisions": 0, "fits": True, "lines_over": 0}
    assert runtime.latex.startswith(r"\documentclass")


def test_extended_fit_uses_the_agent_authored_unpinned_typography(monkeypatch):
    seen_holds = []
    original = extended.overflow_report

    def measure(page, **kwargs):
        seen_holds.append(kwargs["hold"])
        return original(page, **kwargs)

    monkeypatch.setattr(extended, "overflow_report", measure)
    shape = {**resume_shape.default_shape(), "mode": "custom", "max_pages": 1,
             "font_size_pt": 14, "line_spacing": 1.15}
    runtime = Runtime([_document()], shape=shape)
    extended.run(_state(runtime))
    assert seen_holds == [{}]


def test_overflow_is_fed_back_with_exact_numbers_and_a_shorter_revision_is_adopted():
    long_page = _paginating_document()
    before = overflow_report(long_page, max_pages=1)
    assert before["lines_over"] > 0
    runtime = Runtime([long_page, _document()])
    extended.run(_state(runtime))
    agents = [agent for agent, *_ in runtime.calls]
    assert agents == [extended.WRITER_AGENT, extended.REVISION_AGENT]
    feedback = runtime.calls[1][2]
    initial = runtime.artifacts["extended_length_control"]["history"][0]
    assert initial["lines_over"] > 0
    assert f"Over by about {initial['lines_over']} lines" in feedback
    assert "Lines used per section:" in feedback and "experience" in feedback
    assert "Largest entries (bullet lines):" in feedback
    assert "current_resume:" in feedback
    # The revision reuses the same prompt prefix: the user's rules still decide what to cut.
    assert runtime.calls[1][1] == runtime.calls[0][1]
    control = runtime.saved["result"]["length_control"]
    assert control["fits"] is True and control["revisions"] == 1
    assert not runtime.saved["result"]["warnings"]


def test_a_revision_that_is_not_shorter_is_rejected_and_the_overflow_is_reported():
    long_page = _paginating_document()
    longer = deepcopy(long_page)
    longer["resume"]["experience"][0]["bullets"].append(
        "Added another long bullet that makes the page longer rather than shorter than the draft before it."
    )
    runtime = Runtime([long_page, longer, longer])
    final = extended.run(_state(runtime))["final_resume"]
    assert len(runtime.calls) == 1 + extended.MAX_LENGTH_REVISIONS
    # The second request tells the model its last attempt did not go far enough.
    assert "it was not short enough" in runtime.calls[2][2]
    history = runtime.artifacts["extended_length_control"]["history"]
    assert [entry.get("accepted") for entry in history[1:]] == [False, False]
    assert len(final["resume"]["experience"][0]["bullets"]) == len(long_page["resume"]["experience"][0]["bullets"])
    warning = " ".join(runtime.saved["result"]["warnings"])
    assert "lines (~" in warning and "over the 1-page budget" in warning


def test_custom_shape_only_drafts_chosen_sections_in_saved_order():
    shape = {**resume_shape.default_shape(), "mode": "custom", "max_pages": 1,
             "exact_bullets": {"experience": 4, "projects": 5}}
    shape["sections"] = [
        {**section, "enabled": False, "max_entries": 0} if section["key"] == "projects" else section
        for section in shape["sections"]
    ]
    shape["sections"] = sorted(shape["sections"], key=lambda section: {
        "experience": 0, "skills": 1, "summary": 2,
    }.get(section["key"], 3))
    page = _document()
    page["resume"]["section_order"] = ["projects", "summary", "skills", "experience"]
    page["resume"]["target_title"] = "Portfolio engineer"
    page["resume"]["extra_sections"] = [{"title": "Awards", "items": [{"heading": "Award", "bullets": ["Winner"]}]}]
    runtime = Runtime([page], shape=shape)
    final = extended.run(_state(runtime))["final_resume"]
    prompt = runtime.calls[0][1]
    assert "Wanted sections, in this exact display order: Work experience (experience), Skills (skills)" in prompt
    assert "Unwanted sections, do not draft: Projects (projects)" in prompt
    assert final["resume"]["target_title"] == "Portfolio engineer"
    assert final["resume"]["projects"]["items"] == []
    assert final["resume"]["extra_sections"] == []
    assert final["resume"]["section_order"] == resume_shape.enabled_section_keys(resume_shape.normalize(shape))
    assert "AWS Data Lakehouse" not in runtime.latex and "Award" not in runtime.latex
    assert runtime.latex.index("WORK EXPERIENCE") < runtime.latex.index("SKILLS")
    assert runtime.saved["result"]["layout"]["section_order"] == final["resume"]["section_order"]
    assert "exact_bullet_contract" not in runtime.saved["result"]
    assert "Page limit: 1." in prompt and "exactly 4 bullets" not in prompt


def test_enabled_section_without_draft_content_is_reported_not_invented():
    page = _document()
    page["resume"]["certifications"] = []
    runtime = Runtime([page], shape={**resume_shape.default_shape(), "mode": "custom"})
    final = extended.run(_state(runtime))["final_resume"]
    assert final["resume"]["certifications"] == []
    assert any("Requested section(s) not drafted: Certifications" in warning
               for warning in runtime.saved["result"]["warnings"])


def test_disabled_sections_reintroduced_during_length_revision_are_removed():
    shape = {**resume_shape.default_shape(), "mode": "custom", "max_pages": 1}
    shape["sections"] = [
        {**section, "enabled": False} if section["key"] == "projects" else section
        for section in shape["sections"]
    ]
    first, revision = _filled_document(roles=4), _document()
    first["resume"]["experience"] *= 4  # still over the budget after Projects are removed
    runtime = Runtime([first, revision], shape=shape)
    final = extended.run(_state(runtime))["final_resume"]
    assert len(runtime.calls) == 2  # the second model response reintroduced Projects
    assert final["resume"]["projects"]["items"] == []
    assert runtime.saved["status"] == "completed"
    assert runtime.saved["result"]["layout"]["hidden_sections"] == ["projects"]


def test_only_disabled_sections_cannot_be_shipped_as_an_empty_resume():
    shape = {**resume_shape.default_shape(), "mode": "custom"}
    shape["sections"] = [
        {**section, "enabled": section["key"] == "experience"}
        for section in shape["sections"]
    ]
    page = _document()
    page["resume"]["experience"] = []
    runtime = Runtime([page], shape=shape)
    with pytest.raises(HTTPException, match="no content in the sections enabled"):
        extended.run(_state(runtime))


def test_overflow_report_is_zero_for_a_page_that_fits_and_names_sections():
    report = overflow_report(_document(), max_pages=1)
    assert report["fits"] is True and report["lines_over"] == 0
    assert {row["section"] for row in report["section_lines"]} >= {"experience", "skills"}
