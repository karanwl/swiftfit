"""Selected work experience must survive validation without forced gap filling."""

from __future__ import annotations

import pytest

from app.services.resumes.tailoring import pipeline
from app.services.resumes.tailoring.stages import findings
from app.services.resumes.tailoring.prompts.prompts import (
    build_fill_prompt,
    build_simple_polish_prompt,
    build_single_stage_tailoring_prompt,
)
from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex
from app.services.resumes.tailoring.stages.schema_guard import coerce_final_resume, validate_final_resume
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill

BASE_RESUME = """Jane Doe
jane@example.com | Toronto, ON

Professional Summary
Operations professional with seven years across analysis and coordination.

Work Experience
Senior Analyst, Northwind Ltd, Toronto - Jan 2022 - Present
- Cut month-end close from 9 days to 4 across 18 entities
Coordinator, Contoso, Toronto - Mar 2020 - Dec 2021
- Ran daily dispatch for 12 drivers
Clerk, Initech, Toronto - Jun 2017 - Feb 2020
- Reconciled 400 invoices a week

Education
BComm, University of Toronto, 2013 - 2017
"""

NORTHWIND = ("Senior Analyst", "Northwind Ltd", "Jan 2022 - Present")
CONTOSO = ("Coordinator", "Contoso", "Mar 2020 - Dec 2021")
INITECH = ("Clerk", "Initech", "Jun 2017 - Feb 2020")


def draft(*roles: tuple[str, str, str]) -> dict:
    return {
        "resume": {
            "name": "Jane Doe",
            "experience": [
                {"title": title, "company": company, "dates": dates, "bullets": ["Did the work"]}
                for title, company, dates in roles
            ]
        }
    }


@pytest.mark.parametrize("omitted", [NORTHWIND, CONTOSO, INITECH], ids=["newest", "middle", "oldest"])
def test_omitted_roles_do_not_trigger_restoration(omitted, monkeypatch):
    """Adding an unselected role to the source must not create a lint finding.

    In particular, the middle-role case used to demand a header to close the
    22-month gap even when that role supplied no evidence for the posting.
    """
    monkeypatch.setattr(pipeline, "_length_findings", lambda *args: [])
    monkeypatch.setattr(fill, "_length_findings", lambda *args: [])
    monkeypatch.setattr(lint, "_length_findings", lambda *args: [])
    selected = draft(*(role for role in (NORTHWIND, CONTOSO, INITECH) if role != omitted))
    selected_source = BASE_RESUME.splitlines()
    role_line = next(i for i, line in enumerate(selected_source) if omitted[1] in line)
    del selected_source[role_line:role_line + 2]

    findings = pipeline.lint_draft_resume(selected, {}, base_resume=BASE_RESUME)
    assert findings == pipeline.lint_draft_resume(
        selected, {}, base_resume="\n".join(selected_source)
    )
    validated = coerce_final_resume(selected)
    assert validate_final_resume(validated) == []
    rendered = normalize_resume_for_latex(validated)
    assert [
        {key: role[key] for key in ("title", "company", "dates", "bullets")}
        for role in rendered["experience"]
    ] == selected["resume"]["experience"]


@pytest.mark.parametrize("stage", ["writer", "polish", "fill"])
def test_each_default_editing_stage_allows_selection_from_the_entire_history(stage):
    selected = draft(NORTHWIND, INITECH)
    if stage == "writer":
        parts = build_single_stage_tailoring_prompt(BASE_RESUME, "Financial analyst")
    elif stage == "polish":
        parts = build_simple_polish_prompt(BASE_RESUME, "Financial analyst", selected)
    else:
        parts = build_fill_prompt(
            BASE_RESUME, "Financial analyst", selected,
            {"pages": 0.8, "bullets": 3, "lines": 6},
        )
    prompt = "".join(parts)
    assert "WORK EXPERIENCE - REVIEW EVERY SOURCE ROLE" in prompt
    assert "You may omit whole roles from any point in the history" in prompt
    assert "Omission never licenses changing dates" in prompt
    assert "Omit whole roles only from the oldest end" not in prompt
    assert "Preserve intervening employment entries at least as headers" not in prompt
