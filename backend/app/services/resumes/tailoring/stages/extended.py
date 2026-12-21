"""Extended mode: the user's own prompt writes the resume in one pass.

WHAT THE APP STILL OWNS, AND NOTHING ELSE. In Extended mode the candidate's
saved prompt is the whole writing instruction: there is no job analysis,
positioning plan, polisher, filler, headliner, fact check or editorial repair
around it. The app keeps only what it must to ship a document:

1. The output contract: one JSON object in the resume schema. A wrong shape is
   restructured (`enforce_final_schema`), never rewritten for content.
2. The existing structured editor and renderer. The prompt chooses the
   headline, entries, bullets and claims. When the user chose a custom Resume
   Shape, only its enabled sections, in saved order, are drafted and shipped;
   missing enabled sections are reported without inventing content. Saved
   entry and bullet caps do not constrain the prompt. The user's page budget
   and readable typography remain binding presentation constraints.
3. Length. This is the part that needs reasoning, because a model cannot see a
   page:

   a. Before writing, the agent sees the same page limit and full sources as
      the MCP agent-authored path, not a prescriptive per-section or line quota.
   b. After writing, typography absorbs what it can. Like MCP imports, the
      layout search may tighten type, leading and margins inside the readable
      bounds; saved typography is guidance rather than a pin for Extended.
   c. Whatever typography cannot absorb is measured at the TIGHTEST permitted
      layout and handed back to the same prompt as precise feedback: lines over,
      characters over, average bullets over, and lines per section. The model
      decides what to cut or condense; the app never chooses content.
   d. At most `MAX_LENGTH_REVISIONS` such rounds. A revision that is not shorter
      is not adopted. A page still over budget after the last round ships with
      a warning naming the exact remaining overflow, instead of being silently
      cut.

   An under-filled page is opened up by typography only (same bounds), since
   the user's prompt, not the app, decides how much to say.
"""
from __future__ import annotations

import json
import logging
from copy import deepcopy
from typing import Any

from app.services.resumes import resume_shape
from app.services.resumes.tailoring.prompts import custom_prompt
from app.services.resumes.tailoring.prompts.prompts import FINAL_RESUME_SCHEMA
from app.services.resumes.tailoring.rendering import layout_policy
from app.services.resumes.tailoring.rendering.layout_fit import overflow_report, page_verdict
from app.services.resumes.tailoring.rendering.rendering import (
    available_sections, build_resume_latex, normalize_resume_for_latex,
)

logger = logging.getLogger(__name__)

WRITER_AGENT = "extended_single_shot_writer"
REVISION_AGENT = "extended_length_revision"
MAX_LENGTH_REVISIONS = 2


def applies(runtime: Any) -> bool:
    """Extended AND a saved prompt. Without a prompt there is nothing to run single-shot."""
    shape = resume_shape.normalize(getattr(runtime, "shape", None))
    return shape["tailoring_mode"] == "extended" and custom_prompt.is_custom(getattr(runtime, "tailoring_prompt", ""))


def _length_contract(shape: dict[str, Any]) -> str:
    """Match MCP's page contract without guessing a content quota in advance."""
    pages = resume_shape.max_pages(shape)
    return (
        f"Page limit: {pages}. Write the complete resume the user's instructions call for; "
        "SwiftFit will fit the typography within its readable bounds. "
        "If the rendered resume still exceeds the page limit, the next request "
        "will give you measured cut targets. Choose the changes yourself."
    )


def _section_contract(shape: dict[str, Any]) -> str:
    """Tell the writer exactly which saved sections to draft in Custom mode."""
    if shape["mode"] != "custom":
        return "Section selection: automatic; choose useful sections under the user's prompt."
    wanted = resume_shape.enabled_section_keys(shape)
    unwanted = resume_shape.hidden_section_keys(shape)
    labels = {section["key"]: section["label"] for section in resume_shape.SECTIONS}
    describe = lambda keys: ", ".join(f"{labels[key]} ({key})" for key in keys) or "none"
    return (
        f"Wanted sections, in this exact display order: {describe(wanted)}.\n"
        f"Unwanted sections, do not draft: {describe(unwanted)}; also do not add extra_sections.\n"
        "The JSON schema includes keys for unwanted sections: leave those fields empty. "
        "If you cannot truthfully populate a wanted section, leave it empty; the app will report it to the user. "
        "Do not invent or pad content to fill a section."
    )


def _apply_section_selection(page: dict[str, Any], shape: dict[str, Any]) -> dict[str, Any]:
    """Ensure disabled content never enters the editor, artifact, or downloads."""
    if shape["mode"] != "custom":
        return page
    result = deepcopy(page)
    resume = result["resume"]
    for key in resume_shape.hidden_section_keys(shape):
        if key == "summary":
            resume[key] = ""
        elif key in ("experience", "education", "certifications"):
            resume[key] = []
        elif key in ("skills", "projects"):
            resume[key] = {"section_title": key.title(), "groups" if key == "skills" else "items": []}
    # Extra sections have no corresponding Resume Shape switch. Custom mode
    # means ONLY the sections the person explicitly selected above.
    resume["extra_sections"] = []
    resume["section_order"] = resume_shape.enabled_section_keys(shape)
    return result


def build_prompt(user_prompt: str, shape: dict[str, Any], *, base_resume: str, job_description: str,
                 company: str, role_title: str) -> tuple[str, str]:
    """The user's prompt governs content and structure; the app owns rendering and length."""
    stable_prefix = f"""{custom_prompt.normalize(user_prompt)}

APPLICATION CONTRACT — response format, chosen section layout and page budget. Your prompt controls wording, item selection, entry depth, bullet counts and claims WITHIN the user's chosen sections. The app uses the existing structured editor and resume renderer; saved entry and bullet counts do not constrain this Extended run.
{_section_contract(shape)}
{_length_contract(shape)}
{custom_prompt.JSON_OUTPUT_CONTRACT}

Output schema:
{FINAL_RESUME_SCHEMA}

original_resume:
{base_resume or '(not provided)'}"""
    variable_suffix = f"""
target_company: {company or '(not stated)'}
target_role: {role_title or '(not stated)'}

job_description:
{job_description or '(not provided)'}"""
    return stable_prefix, variable_suffix


def _feedback(report: dict[str, Any], attempt: int, previous: dict[str, Any] | None) -> str:
    sections = ", ".join(f"{row['section']} {row['lines']}" for row in report["section_lines"])
    lines = [
        f"LENGTH FEEDBACK (revision {attempt} of {MAX_LENGTH_REVISIONS}). Your resume does not fit its "
        f"{report['budget_pages']}-page budget even at the tightest layout the candidate allows.",
        f"- Measured: {report['pages_at_tightest']:.2f} pages; target {report['budget_pages']}.",
        f"- Over by about {report['lines_over']} lines (~{report['characters_over']} characters, "
        f"~{report['average_bullets_over']} average bullets). A line holds ~{report['characters_per_line']} characters; "
        f"a page holds ~{report['lines_per_page']} lines.",
        f"- Lines used per section: {sections}.",
    ]
    entries = report.get("entry_lines") or []
    if entries:
        lines.append("- Largest entries (bullet lines): " + "; ".join(
            f"{row['entry']} {row['bullet_lines']}" for row in entries[:5]
        ) + ".")
    tails = report.get("short_tail_bullets") or []
    if tails:
        lines.append("- Bullets with a short extra line (trim these words to save a line): "
                     + "; ".join(
                         f"{row['entry']} bullet {row['bullet_index'] + 1}, "
                         f"{row['last_line_words']} word(s) on the last line"
                         for row in tails[:5]
                     ) + ".")
    if previous is not None:
        lines.append(
            f"- Your previous revision measured {previous['pages_at_tightest']:.2f} pages "
            f"({previous['lines_over']} lines over); it was not short enough."
        )
    lines.append(
        "Return the COMPLETE revised resume in the same JSON schema, removing at least the stated overflow. "
        "Decide what to shorten, merge or remove according to the user's prompt. "
        "Keep the response in the existing resume JSON format and within the page budget."
    )
    return "\n".join(lines)


def run(state: dict[str, Any]) -> dict[str, Any]:
    """Write, fit and complete an Extended run. Saves the run like `complete_run_node`."""
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout as layout_stage
    from app.services.resumes.tailoring.stages.planning import enforce_final_schema
    from app.models.tables import FINAL_RESUME_ARTIFACT

    runtime = state["runtime"]
    shape = resume_shape.normalize(getattr(runtime, "shape", None))
    budget = resume_shape.max_pages(shape)
    prefix, suffix = build_prompt(
        runtime.tailoring_prompt, shape,
        base_resume=state.get("base_resume") or "", job_description=state.get("job_description") or "",
        company=state.get("company") or "", role_title=state.get("role_title") or "",
    )
    runtime.event(WRITER_AGENT, "running", "Writing the resume in one pass with your tailoring prompt")
    draft = runtime.call_json_cached(WRITER_AGENT, prefix, suffix, max_tokens=30000)
    draft = _apply_section_selection(enforce_final_schema(runtime, draft, custom=True), shape)
    from app.services.resumes.tailoring.rendering import document
    printable = document.visible_sections(document.resume_plan(normalize_resume_for_latex(draft)))
    if not printable:
        from fastapi import HTTPException
        detail = (
            "Your prompt drafted no content in the sections enabled in Resume Shape. "
            "Enable the needed sections or update the prompt, then tailor again."
            if shape["mode"] == "custom"
            else "Your tailoring prompt returned no usable resume."
        )
        raise HTTPException(status_code=502, detail=detail)

    # Agent-authored MCP imports treat saved typography as guidance, not hard
    # pins. Holding all four saved values here forced the in-app writer to
    # discard content that the MCP renderer could fit by tightening the page.
    pins: dict[str, float] = {}

    def measure(page: dict[str, Any]) -> dict[str, Any]:
        # The normalized draft carries the user's chosen section order, and
        # disabled content was removed before any length measurement.
        report = overflow_report(page, max_pages=budget, hold=pins)
        if not report["fits"]:
            # Share the same per-entry and short-wrapped-bullet cues given to
            # MCP imports. These are suggestions, never deterministic edits.
            from app.services.resumes.agent_import import _entry_rows
            from app.services.resumes.tailoring.rendering.layout_fit import LIST_LEFTMARGIN_EM, _column_pt

            geometry = report["tightest_layout"]
            font_pt = geometry["font_size_pt"]
            inner_pt = max(1.0, _column_pt(geometry["margin_horizontal_in"]) - LIST_LEFTMARGIN_EM * font_pt)
            report["entry_lines"], report["short_tail_bullets"] = _entry_rows(
                normalize_resume_for_latex(page), inner_pt, font_pt,
            )
        return report

    # `report` always describes the draft that will ship. A rejected revision
    # is kept only to tell the model, next round, that it did not go far enough.
    report = measure(draft)
    history: list[dict[str, Any]] = [{"draft": "initial", "pages_at_tightest": report["pages_at_tightest"],
                                      "lines_over": report["lines_over"]}]
    rejected: dict[str, Any] | None = None
    for revision in range(1, MAX_LENGTH_REVISIONS + 1):
        if report["fits"]:
            break
        runtime.event(REVISION_AGENT, "running",
                      f"Over the page budget by ~{report['lines_over']} lines; asking your prompt to revise")
        try:
            candidate = runtime.call_json_cached(
                REVISION_AGENT, prefix,
                suffix + "\n\n" + _feedback(report, revision, rejected)
                + "\n\ncurrent_resume:\n" + json.dumps(draft, ensure_ascii=False),
                max_tokens=30000,
            )
            candidate = _apply_section_selection(enforce_final_schema(runtime, candidate, custom=True), shape)
        except pipeline.TailoringCancelled:
            raise
        except Exception:
            logger.warning("extended.length_revision_failed run_id=%s", runtime.run_id, exc_info=True)
            history.append({"revision": revision, "accepted": False, "reason": "call_failed"})
            break
        measured = measure(candidate)
        accepted = (
            bool(document.visible_sections(document.resume_plan(normalize_resume_for_latex(candidate))))
            and measured["pages_at_tightest"] < report["pages_at_tightest"]
        )
        history.append({"revision": revision, "accepted": accepted,
                        "pages_at_tightest": measured["pages_at_tightest"], "lines_over": measured["lines_over"]})
        if accepted:
            draft, report, rejected = candidate, measured, None
        else:
            rejected = measured
    runtime.artifact("extended_length_control", {"budget_pages": budget, "history": history, "final": report})

    # The prompt owns its headline and content; when the user explicitly chose
    # a section layout, enforce that order in every renderer and editor view.
    sections = available_sections(draft)
    prefs = {"pins": pins}
    if shape["mode"] == "custom":
        prefs["section_order"] = resume_shape.enabled_section_keys(shape)
        prefs["hidden_sections"] = resume_shape.hidden_section_keys(shape)
    resolved = layout_policy.resolve(draft, prefs, max_pages=budget)
    verdict = page_verdict(draft, resolved, max_pages=budget)
    if verdict.get("over_budget"):
        # A fit search is a layout estimate; the PDF renderer is the oracle.
        # Re-measure at the same tightest layout used for model feedback before
        # reporting an overflow that typography could have absorbed.
        prefs = {**prefs, "pins": {**pins, **report["tightest_layout"]}}
        resolved = layout_policy.resolve(draft, prefs, max_pages=budget)
        verdict = page_verdict(draft, resolved, max_pages=budget)
    fill = layout_stage._rendered_fill(verdict, pages=budget) if not verdict.get("density_satisfied") else None
    if fill is not None and fill < pipeline.ONE_PAGE_DENSITY_FLOOR:
        adjusted = layout_stage._adjust_typography_to_floor(draft, resolved, budget=budget)
        if adjusted is not None:
            new_layout, _new_verdict = adjusted
            opened = {key: float(new_layout[key]) for key in
                      ("font_size_pt", "line_spacing", "margin_vertical_in", "margin_horizontal_in")}
            prefs = {**prefs, "pins": {**pins, **opened}}
            resolved = layout_policy.resolve(draft, prefs, max_pages=budget)
            verdict = page_verdict(draft, resolved, max_pages=budget)
            runtime.artifact("typography_adjustment", {"before_fill": round(fill, 4), "after": opened})

    warnings: list[str] = []
    if shape["mode"] == "custom":
        from app.services.resumes.tailoring.rendering import document

        printed = {
            section["key"] for section in document.visible_sections(
                document.resume_plan(normalize_resume_for_latex(draft),
                                     section_order=prefs["section_order"],
                                     hidden_sections=prefs["hidden_sections"])
            )
        }
        missing = [
            section["label"] for section in resume_shape.SECTIONS
            if section["key"] in resume_shape.enabled_section_keys(shape)
            and section["key"] not in printed
        ]
        if missing:
            warnings.append(
                "Requested section(s) not drafted: " + ", ".join(missing)
                + ". Add truthful source material or revise your custom prompt; no content was invented to fill them."
            )
    if verdict.get("over_budget"):
        warnings.append(
            f"Your resume is still about {report['lines_over']} lines (~{report['characters_over']} characters) "
            f"over the {budget}-page budget at the tightest layout, after {len(history) - 1} revision request(s). "
            "Shorten it in the editor, or adjust your tailoring prompt."
        )
    latex = build_resume_latex(draft, **layout_policy.render_args(resolved))
    runtime.save_resume_latex(latex)
    runtime.artifact(FINAL_RESUME_ARTIFACT, normalize_resume_for_latex(draft))
    result = {
        "kind": "tailoring",
        "run_id": runtime.run_id,
        "job_analysis": {"company": state.get("company", ""), "role_title": state.get("role_title", ""), "intent": {}},
        "graph": {"framework": "langgraph", "name": "resume_tailoring_graph", "path": "extended_single_shot",
                  "mcp_ready": True, "mcp_servers": sorted(state.get("mcp_servers", {}).keys())},
        "positioning": {},
        "layout": layout_policy.stored_layout(prefs),
        "degraded": list(getattr(runtime, "degraded", [])),
        **verdict,
        "available_sections": sections,
        "warnings": warnings,
        "tailoring_mode": "extended",
        "length_control": {"budget_pages": budget, "revisions": len(history) - 1,
                           "fits": report["fits"], "lines_over": report["lines_over"]},
    }
    if getattr(runtime, "external_executor", False):
        runtime.event("orchestrator", "finalizing", "Extended resume measured and rendered")
    runtime.update_run(status="completed", result=result)
    if not getattr(runtime, "external_executor", False):
        runtime.event("orchestrator", "completed", "Extended single-shot resume run completed")
    return {"final_resume": draft}
