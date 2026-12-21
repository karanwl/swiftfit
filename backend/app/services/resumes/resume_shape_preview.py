

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.services.resumes.tailoring.rendering.layout_fit import (
    estimate_body_height_pt,
    section_heights_pt,
    usable_height_pt,
)
from app.services.resumes import resume_shape as shape_module

logger = logging.getLogger(__name__)

#: A stand-in used only when the account has no parsed resume yet — during
#: setup the resume step comes first, but the wizard must not show an empty
#: box to someone who skipped it. Deliberately average: two roles, one project.
_SKETCH = {
    "candidate": {"name": "Your Name"},
    "skills": [f"Skill {n}" for n in range(1, 15)],
    "experience": [
        {"title": "Most recent role", "company": "Company", "dates": "2023 - Present",
         "highlights": ["A representative bullet of about fourteen words describing the work and its result."] * 7},
        {"title": "Previous role", "company": "Earlier company", "dates": "2021 - 2023",
         "highlights": ["A representative bullet of about fourteen words describing the work and its result."] * 5},
    ],
    "projects": [
        {"name": "A project", "highlights": ["A representative project bullet of roughly fourteen words in length."] * 4},
    ],
    "education": [{"degree": "Your degree", "school": "Your school", "dates": "2017 - 2021"}],
    "certifications": ["A certification", "Another certification"],
}

#: Roughly how long a tailored bullet runs. The rulebook asks for 12-20 words
#: that fill one printed line, so the preview uses a mid-range line rather than
#: the candidate's raw resume wording, which is often much shorter or longer
#: than what tailoring will produce.
_SPECIMEN_BULLET = (
    "Rebuilt the weekly reporting flow and cut four hours of manual assembly each week."
)
_SPECIMEN_SUMMARY_WORD = "experience "


def _sized_resume(parsed: dict[str, Any], shape: dict[str, Any]) -> dict[str, Any]:

    custom = shape.get("mode") == "custom"
    # Illustrative even split only: generated resumes spend these section
    # depths as total budgets (depth × selected entries) by plan priority.
    # The preview has no job posting or positioning plan with which to choose
    # which specimen entry should borrow another's unused bullets.
    role_budget = shape_module.budget(shape, "experience", "role_bullets")
    project_budget = shape_module.budget(shape, "projects", "project_bullets")
    group_budget = shape_module.budget(shape, "skills", "skill_groups")
    summary_words = shape_module.budget(shape, "summary", "summary_words")
    # THE EXPLICIT ENTRY CAPS, as the counts a person chose. `None` is dynamic,
    # and the illustrative group/entry counts below are the app's own sketch —
    # they are not a promise about allocation, only a page-sized drawing.
    group_limit = shape_module.max_entries(shape, "skills")
    role_limit = shape_module.max_entries(shape, "experience")
    project_limit = shape_module.max_entries(shape, "projects")

    skills = [str(s) for s in (parsed.get("skills") or []) if str(s or "").strip()]
    if (shape_module.max_pages(shape) == 1
            and "summary" in shape_module.hidden_section_keys(shape)
            and "skills" not in shape_module.hidden_section_keys(shape)):
        # Match the writer's evidence-gated seven-line aim in four or five
        # groups. A sparse imported resume still previews fewer groups; a rich
        # one reserves space for groups that may wrap to a second line.
        if len(skills) >= 20:
            group_budget = max(group_budget, min(5, max(4, (len(skills) + 5) // 6)))
    # ...and the user's own cap wins over the sketch, in either direction.
    if group_limit is not None:
        group_budget = min(group_budget, group_limit)
    groups = []
    for index in range(group_budget):
        start = index * len(skills) // group_budget if skills else index * 5
        end = (index + 1) * len(skills) // group_budget if skills else (index + 1) * 5
        chunk = skills[start:end] or [f"Skill {index * 5 + n}" for n in range(1, 6)]
        groups.append({"title": f"Skills group {index + 1}", "items": chunk[:6]})

    def entries(
        source: list[Any], budget: int, name_keys: tuple[str, ...], limit: int | None
    ) -> list[dict[str, Any]]:
        out = []
        for item in (source or [])[:limit]:
            if not isinstance(item, dict):
                continue
            count = min(budget, max(1, len(item.get("highlights") or []) or budget))
            out.append({
                **{k: str(item.get(k) or "") for k in name_keys},
                "bullets": [_SPECIMEN_BULLET] * count,
            })
        return out

    sized: dict[str, Any] = {
        "name": str((parsed.get("candidate") or {}).get("name") or "Your Name"),
        "contact": ["your.email@example.com", "555-0100", "City, Region"],
        "summary": (_SPECIMEN_SUMMARY_WORD * max(6, summary_words // 2)).strip(),
        "skills": {"section_title": "Skills", "groups": groups},
        "experience": entries(
            parsed.get("experience") or [], role_budget, ("title", "company", "dates"), role_limit,
        ),
        "education": [
            {k: str(item.get(k) or "") for k in ("degree", "school", "dates")}
            for item in (parsed.get("education") or []) if isinstance(item, dict)
        ],
        "certifications": [str(c) for c in (parsed.get("certifications") or []) if str(c or "").strip()],
        "section_order": shape_module.enabled_section_keys(shape) if custom else [],
    }
    # ZERO PROJECTS IS AN ANSWER, NOT AN EMPTY LIST: the drawing drops the
    # section rather than showing a heading over nothing.
    if project_limit != 0:
        sized["projects"] = {"section_title": "Projects", "items": entries(
            parsed.get("projects") or [], project_budget, ("name", "dates"), project_limit,
        )}
    return {"resume": sized}


def preview(db: Session, user_id: int, shape: dict[str, Any]) -> dict[str, Any]:

    from app.services.resumes.normalized_storage import load_parsed_resume

    try:
        parsed = load_parsed_resume(db, user_id) or {}
    except Exception:
        logger.warning("resume_shape_preview.parse_load_failed user_id=%s", user_id, exc_info=True)
        parsed = {}
    has_resume = bool(parsed.get("experience") or parsed.get("skills"))
    sized = _sized_resume(parsed if has_resume else _SKETCH, shape)

    order = shape_module.enabled_section_keys(shape)
    hidden = shape_module.hidden_section_keys(shape)
    pages = shape_module.max_pages(shape)
    layout = shape_module.selected_layout(shape)
    # HORIZONTAL MARGIN IS THE ONLY MARGIN THE BODY HEIGHT SEES. It sets the
    # column width, so it moves how many lines a bullet takes; the vertical
    # margin only decides how much of the page those lines have to fill, and
    # `usable_height_pt` is where it belongs. Passing all four through here —
    # as this did — is what layout_fit's narrower signatures refuse.
    layout_kwargs = {
        "font_size_pt": layout["font_size_pt"],
        "margin_horizontal_in": layout["margin_horizontal_in"],
        "line_spacing": layout["line_spacing"],
    }
    total = estimate_body_height_pt(
        sized,
        section_order=order or None,
        hidden_sections=hidden or None,
        **layout_kwargs,
    )
    estimated_pages = total / usable_height_pt(layout["margin_vertical_in"])
    usable = usable_height_pt(layout["margin_vertical_in"]) * pages

    labels = {s["key"]: s["label"] for s in shape_module.SECTIONS}
    bands = [
        {
            "key": key,
            "label": "Name and contact" if key == "header" else labels.get(key, key),
            "height_pt": round(height, 1),
            "share": round(height / total, 4) if total else 0.0,
        }
        for key, height in section_heights_pt(
            sized, section_order=order or None, hidden_sections=hidden or None, **layout_kwargs
        )
    ]

    return {
        "bands": bands,
        "pages": pages,
        "estimated_pages": round(estimated_pages, 4),
        "fill": round(min(1.5, (total / usable) if usable else 0), 4),
        "fits": estimated_pages <= pages,
        "font_size_pt": layout["font_size_pt"],
        "margin_in": layout["margin_vertical_in"],
        "margin_vertical_in": layout["margin_vertical_in"],
        "margin_horizontal_in": layout["margin_horizontal_in"],
        "line_spacing": layout["line_spacing"],
        "reason": "Illustrative estimate at selected settings; the generated PDF is measured separately.",
        "from_resume": has_resume,
    }
