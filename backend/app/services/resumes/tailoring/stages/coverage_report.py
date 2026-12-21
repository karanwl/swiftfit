"""Advisory, source-aware coverage report for a finished tailored resume.

This is not a fabrication oracle or an export gate. The positioning plan can be
wrong; its source quotations and the visible document are shown for review, not
promoted to verified facts. Only exact named-term visibility is automated here.
"""

from __future__ import annotations

import re
from typing import Any

from app.services.resumes.tailoring.stages.schema_guard import resume_object


def _visible(text: str, phrase: str) -> bool:
    phrase = str(phrase or "").strip()
    if not phrase:
        return False
    return bool(re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text, re.I))


def build_report(
    final_resume: dict[str, Any], job_intent: dict[str, Any],
    positioning_plan: dict[str, Any], base_resume: str, account_email: str = "",
) -> dict[str, Any]:
    resume = resume_object(final_resume) or {}
    roles = [r for r in (resume.get("experience") or []) if isinstance(r, dict)]
    projects = resume.get("projects") or {}
    if isinstance(projects, dict):
        items = projects.get("items") or []
    elif isinstance(projects, list):
        items = projects
    else:
        items = []
    evidence = " ".join(
        [str(resume.get("summary") or "")]
        + [str(b) for entry in roles + [p for p in items if isinstance(p, dict)]
           for b in (entry.get("bullets") or []) if isinstance(b, str)]
    )
    skills = resume.get("skills") or {}
    if isinstance(skills, dict):
        groups = skills.get("groups") or []
    elif isinstance(skills, list):
        groups = skills
    else:
        groups = []
    visible_skills = " ".join(
        str(item) for group in groups if isinstance(group, dict) for item in (group.get("items") or [])
    )
    whole_page = evidence + " " + visible_skills
    # Record *where* a match prints. A Skills-only mention is not a demonstrated
    # requirement, and a summary mention is not a bullet either.
    locations: list[tuple[str, str]] = [("summary", str(resume.get("summary") or ""))]
    for index, role in enumerate(roles):
        for bullet_index, bullet in enumerate(role.get("bullets") or []):
            locations.append((f"experience[{index}].bullets[{bullet_index}]", str(bullet)))
    for index, project in enumerate(items):
        if not isinstance(project, dict):
            continue
        for bullet_index, bullet in enumerate(project.get("bullets") or []):
            locations.append((f"projects[{index}].bullets[{bullet_index}]", str(bullet)))
    for group_index, group in enumerate(groups):
        if not isinstance(group, dict):
            continue
        for item_index, item in enumerate(group.get("items") or []):
            locations.append((f"skills[{group_index}].items[{item_index}]", str(item)))
    mapped = {str(row.get("term") or "").casefold(): row for row in (positioning_plan.get("term_map") or [])
              if isinstance(row, dict)}
    requirements = []
    for row in (job_intent.get("screening_terms") or []):
        if not isinstance(row, dict) or not str(row.get("term") or "").strip():
            continue
        term = str(row["term"]).strip()
        plan = mapped.get(term.casefold(), {})
        aliases = [term] + [str(a) for a in (row.get("aliases") or []) if isinstance(a, str)]
        print_as = str(plan.get("print_as") or "")
        if print_as:
            aliases.append(print_as)
        on_page = next((alias for alias in aliases if _visible(whole_page, alias)), "")
        matched_locations = [location for location, text in locations
                             if any(_visible(text, alias) for alias in aliases)]
        demonstrated = any(".bullets[" in location for location in matched_locations)
        source_quote = str(plan.get("source_evidence") or "").strip()
        source_support = str(plan.get("support") or "unknown")
        # The model's plan alone is not evidence. Label an unsupported finding
        # as 'unverified' when the source quote cannot be located verbatim.
        if source_support in {"direct", "transferable"} and (
            not source_quote or source_quote.casefold() not in base_resume.casefold()
        ):
            source_support = "unverified"
        requirements.append({
            "term": term, "required": bool(row.get("required")),
            "source_support": source_support, "source_evidence": source_quote,
            "page_status": "visible" if on_page else "not_visible",
            "visible_as": on_page,
            "locations": matched_locations,
            "demonstrated_in_bullet": demonstrated,
        })
    required = [row for row in requirements if row["required"]]
    demonstrated_required = [row for row in required if row["demonstrated_in_bullet"]
                             and row["source_support"] in {"direct", "transferable"}]
    coverage = {
        "target": 0.80,
        "required_total": len(required),
        "demonstrated_count": len(demonstrated_required),
        "score": round(len(demonstrated_required) / len(required), 3) if required else 1.0,
        "target_met": len(demonstrated_required) >= 0.80 * len(required),
        "unmet_terms": [row["term"] for row in required if row not in demonstrated_required],
    }
    warnings = []
    contact = resume.get("contact") or []
    resume_emails = [str(item).strip() for item in contact if isinstance(item, str)
                     and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", item.strip())]
    if account_email and resume_emails and account_email.casefold() not in {email.casefold() for email in resume_emails}:
        warnings.append({
            "kind": "contact_email_mismatch", "entry": "Contact",
            "message": "Resume contact email differs from the SwiftFit account email; confirm which address applications should use.",
            "resume_email": resume_emails[0], "account_email": account_email,
        })
    for role in (positioning_plan.get("role_plan") or []):
        if isinstance(role, dict) and role.get("allocation") in {"omit", "header"}:
            warnings.append({
                "kind": "role_coverage", "entry": str(role.get("title") or role.get("employer") or "Role"),
                "message": f"Role planned as {role['allocation']}; review its date continuity and lost evidence.",
                "reason": str(role.get("reason") or role.get("loss") or ""),
            })
    for role in roles:
        if len(role.get("bullets") or []) == 1:
            warnings.append({
                "kind": "thin_role", "entry": str(role.get("title") or "Role"),
                "message": "Only one bullet remains; review whether this role needs more evidence.",
            })
    for group in groups:
        if not isinstance(group, dict):
            continue
        for item in (group.get("items") or []):
            skill = str(item or "").strip()
            if skill and not _visible(evidence, skill):
                warnings.append({
                    "kind": "skill_not_demonstrated_on_page", "entry": skill,
                    "message": "Listed skill has no exact visible summary or bullet mention; check its source context.",
                })
    return {
        "requirements": requirements, "must_have_coverage": coverage,
        "warnings": warnings, "review_owner": "applicant",
        "review_checklist": [
            "Check awkward compression and fluency in every shortened bullet.",
            "Check each role's verb tense against its end date.",
            "Confirm skills and role omissions against the base resume and posting.",
        ],
        "note": "Advisory: automated wording matches and planner classifications require human review.",
    }
