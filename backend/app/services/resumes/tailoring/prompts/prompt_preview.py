"""Run a user's own tailoring prompt against a fixture and report what came back.

WHY A FIXTURE AND NOT THE USER'S REAL RESUME. The question this answers is
"does MY prompt produce output this app can render", and the only thing that
makes it answerable in one provider call is fixing everything except the prompt.
Extended runs use this same single-call prompt builder with the user's page
budget; the preview's short fixture stays within the proxy deadline.

So a pass here is not a promise that every future run is perfect — it is proof
that the prompt, as written, returns the contract. That is the failure people
actually hit, and it is the one they otherwise discover by burning a tailoring
credit.
"""

from __future__ import annotations

import logging
from typing import Any

from app.services.resumes.tailoring.prompts import custom_prompt
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages.extended import (
    _apply_section_selection, build_prompt as build_extended_prompt,
)
from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex
from app.services.resumes.tailoring.stages.schema_guard import coerce_final_resume, validate_final_resume
from app.services.llm import STRICT_JSON, extract_json, generate_text, resolve_llm_options

logger = logging.getLogger(__name__)

#: Deliberately short and deliberately ordinary. A long fixture would make the
#: call slow and the failure mode ambiguous ("did it run out of tokens or ignore
#: the schema?"); a strange one would test the prompt against a case the user
#: will never send it.
FIXTURE_RESUME = """Jordan Avery
jordan.avery@example.com | (555) 010-4477 | Toronto, ON

SUMMARY
Operations coordinator with five years in logistics and reporting.

EXPERIENCE
Operations Coordinator — Northline Freight, Toronto, ON — Mar 2022 to Present
- Rebuilt the weekly fleet-utilization report in Power BI, ending 6 hours of manual assembly each week.
- Coordinated 40 daily shipments across 3 depots and resolved carrier exceptions with dispatch.
- Wrote the intake checklist now used by all 9 coordinators.

Logistics Assistant — Harbour Supply Co., Mississauga, ON — Jun 2020 to Feb 2022
- Reconciled 1,200 monthly invoices against carrier manifests, cutting billing disputes 35%.
- Maintained inventory records for 4 warehouses in NetSuite.

PROJECTS
Shift Handover Tracker — a small internal tool that replaced a shared spreadsheet for 20 staff.

EDUCATION
Diploma, Supply Chain Management — Seneca College, 2020

SKILLS
Power BI, Excel, NetSuite, SQL basics, process documentation
"""

FIXTURE_JOB_DESCRIPTION = """Business Analyst, Supply Chain Operations

We are hiring a business analyst to own reporting and process improvement for our distribution network.

Responsibilities:
- Build and maintain operational dashboards for depot and carrier performance.
- Map current-state processes, identify bottlenecks, and recommend changes.
- Reconcile carrier billing against contracted rates and investigate variances.
- Partner with depot managers to gather requirements and validate assumptions.

Requirements:
- 3+ years in an operations, logistics, or analyst role.
- Strong Excel; experience with a BI tool such as Power BI or Tableau.
- Comfortable working with invoice and shipment data.
"""

def preview_custom_prompt(
    prompt: str, config: dict[str, Any] | None, shape: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One writer call with `prompt` as the rulebook; a verdict on what returned.

    Never raises for a bad prompt — a prompt that produces garbage is the
    ANSWER this endpoint exists to give, not an error condition. It raises only
    when the provider itself could not be reached, because that says nothing
    about the prompt and must not be reported as a prompt failure.
    """

    cleaned = custom_prompt.normalize(prompt)
    warnings = custom_prompt.lint(cleaned)
    selected_shape = resume_shape.normalize(shape)

    stable_prefix, variable_suffix = build_extended_prompt(
        cleaned, selected_shape,
        base_resume=FIXTURE_RESUME, job_description=FIXTURE_JOB_DESCRIPTION,
        company="Northbound Distribution",
        role_title="Business Analyst, Supply Chain Operations",
    )
    options = resolve_llm_options(config, task="tailor_writing")
    raw = generate_text(
        provider=options["provider"],
        model=options["model"],
        stable_prefix=stable_prefix,
        variable_suffix=variable_suffix,
        max_tokens=20000,
        api_key=options["api_key"],
        base_url=options["base_url"],
        system_message=f"You are the extended_single_shot_writer agent in a resume tailoring system. {STRICT_JSON}",
        json_mode=True,
        reasoning=options["reasoning"],
    )

    try:
        parsed = extract_json(raw, repair=True)
    except Exception:
        logger.warning("prompt_preview.unparseable chars=%s", len(raw or ""))
        return {
            "status": "fail",
            "summary": "The response was not valid JSON at all, even after repair.",
            "problems": ["The writer returned text that is not a JSON object."],
            "warnings": warnings,
            "preview": None,
        }

    problems = validate_final_resume(parsed)
    if not problems:
        return {
            "status": "pass",
            "summary": "Your prompt returned a resume in the shape the app renders.",
            "problems": [],
            "warnings": warnings,
            "preview": _preview_of(_apply_section_selection(parsed, selected_shape)),
        }

    # RECOVERABLE IS A REAL, DIFFERENT ANSWER. A live run would repair this and
    # still produce a resume, so calling it a failure would send people to edit
    # a prompt that works — but it costs an extra provider call every time, and
    # that is worth knowing before you save it.
    coerced = coerce_final_resume(parsed)
    if not validate_final_resume(coerced):
        return {
            "status": "warn",
            "summary": "Your prompt works, but the writer returned the wrong shape and the app had to restructure it. Every real run will pay an extra step.",
            "problems": problems,
            "warnings": warnings,
            "preview": _preview_of(_apply_section_selection(coerced, selected_shape)),
        }
    return {
        "status": "fail",
        "summary": "Your prompt returned output the app cannot turn into a resume.",
        "problems": problems,
        "warnings": warnings,
        "preview": None,
    }


def _preview_of(payload: dict[str, Any]) -> dict[str, Any]:
    """What the fixture run actually produced, in the shape the editor shows.

    Normalized rather than raw: the point is to show the page the contract
    yielded, and a person reading their own prompt's output learns more from
    "three roles, nine bullets, this summary" than from the JSON.
    """

    resume = normalize_resume_for_latex(payload)
    roles = resume.get("experience") or []
    return {
        "name": resume.get("name", ""),
        "summary": resume.get("summary", ""),
        "role_count": len(roles),
        "bullet_count": sum(len(role.get("bullets") or []) for role in roles),
        "skill_groups": [group.get("label", "") for group in (resume.get("skills") or [])],
        "first_role": {
            "title": roles[0].get("title", ""),
            "company": roles[0].get("company", ""),
            "bullets": (roles[0].get("bullets") or [])[:3],
        } if roles else None,
    }
