"""Section names are furniture the model does not get to redesign."""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring.pipeline import _apply_positioning_plan, canonical_section_titles  # noqa: E402


def _draft(projects_title, skills_title):
    return {"resume": {
        "summary": "", "experience": [],
        "projects": {"section_title": projects_title, "items": [{"name": "SwiftFit", "bullets": ["x"]}]},
        "skills": {"section_title": skills_title, "groups": [{"title": "Tools", "items": ["SQL"]}]},
    }}


def test_the_projects_section_is_called_projects_whatever_the_model_wrote():
    for title in ("Selected Projects", "SELECTED TECHNICAL PROJECTS", "Selected Project", "Key Projects", "", None):
        out = canonical_section_titles(_draft(title, "Skills"))
        assert out["resume"]["projects"]["section_title"] == "Projects", title
        assert out["resume"]["projects"]["items"][0]["name"] == "SwiftFit"


def test_a_legacy_heading_key_is_replaced_not_kept_beside_the_title():
    draft = _draft("Projects", "Skills")
    draft["resume"]["projects"]["heading"] = "Selected Projects"
    out = canonical_section_titles(draft)
    assert "heading" not in out["resume"]["projects"]
    assert out["resume"]["projects"]["section_title"] == "Projects"


def test_standard_skills_headings_keep_their_name_in_standard_casing_and_others_become_skills():
    cases = {
        "Technical Skills": "Technical Skills", "TECHNICAL SKILLS": "Technical Skills", "Core Skills": "Core Skills",
        "core  competencies": "Core Competencies", "Skills": "Skills", "Technical Toolkit": "Skills",
        "Selected Technical Skills": "Skills", "": "Skills",
    }
    for given, expected in cases.items():
        assert canonical_section_titles(_draft("Projects", given))["resume"]["skills"]["section_title"] == expected, given


def test_it_survives_a_draft_without_the_sections_or_without_a_resume():
    assert canonical_section_titles({"resume": {"summary": "x"}}) == {"resume": {"summary": "x"}}
    assert canonical_section_titles({"positioning": {}}) == {"positioning": {}}
    assert canonical_section_titles("not a dict") == "not a dict"  # type: ignore[arg-type]


def test_every_adopted_model_output_goes_through_it():
    # `_apply_positioning_plan` is the seam every writer/polish/fill/repair
    # output passes; the titles are fixed there even when there is no plan.
    out = _apply_positioning_plan(_draft("Selected Projects", "Technical Toolkit"), None)
    assert out["resume"]["projects"]["section_title"] == "Projects"
    assert out["resume"]["skills"]["section_title"] == "Skills"
    out = _apply_positioning_plan(_draft("Selected Projects", "Skills"), {"functional_identity": "x"})
    assert out["resume"]["projects"]["section_title"] == "Projects" and out["positioning"]["functional_identity"] == "x"

