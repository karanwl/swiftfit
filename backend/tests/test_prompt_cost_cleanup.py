"""Guard the instructions retained when removing historical incident prose.

These are prompt-contract tests, not evidence of model-output quality parity.
"""

from app.services.resumes.tailoring.prompts.prompts import (
    build_fill_prompt,
    build_job_intent_prompt,
    build_positioning_plan_prompt,
)
import pytest


def test_screening_and_unsupported_terms_survive_incident_cleanup():
    prefix, suffix = build_job_intent_prompt("Review code; document testing.", "Example", "Engineer")
    assert "GO THROUGH THE RESPONSIBILITIES SECTION TOO" in prefix
    assert "participate in code reviews, testing, debugging, documentation" in prefix
    assert "keep the 20-35" in prefix
    assert "Review code; document testing." in suffix
    assert "Measured on a data-engineering posting" not in prefix
    plan, _ = build_positioning_plan_prompt("Source facts", {})
    assert "ONE ENTRY PER SCREENING TERM, INCLUDING THE ONES THE CANDIDATE LACKS" in plan
    assert "Marking a term `unsupported` is what keeps it off the page" in plan
    assert "Measured on a data-engineering posting" not in plan


@pytest.mark.parametrize("strict", [False, True, "underfilled"])
def test_fill_keeps_factuality_certification_and_headroom_rules(strict):
    draft = {"resume": {"experience": [], "projects": {"items": []}, "certifications": ["Original credential"]}}
    prefix, suffix = build_fill_prompt(
        "Source facts", "Job duties", draft,
        {"pages": 0.7, "bullets": 2, "lines": 4}, strict=strict,
    )
    assert "CERTIFICATIONS ARE SETTLED AND YOU RETURN THEM UNCHANGED" in prefix
    assert "the exact list the draft carries, in its order, adding none" in prefix
    assert "ADD AT MOST" in prefix
    assert "a CEILING and not a target. Never exceed it." in prefix
    assert "RETURN THE DRAFT UNCHANGED" in prefix
    assert "Never invent career facts, estimate metrics, or embellish scope" in prefix
    assert "restored 21 certificates across 90 runs" not in prefix
    assert "measured over 30 runs" not in prefix
    assert "Original credential" in suffix
