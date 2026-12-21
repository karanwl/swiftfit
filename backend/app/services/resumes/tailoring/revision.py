

from __future__ import annotations

import json
import logging
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.matching.job_fit import extract_signal_text
from app.models.tables import (FINAL_RESUME_ARTIFACT, AgentArtifact, AgentEvent, AgentRun, Application, JobRecord, User)
from app.services.resumes.normalized_storage import current_resume_text
from app.services.resumes.tailoring.pipeline import (
    _with_target_title, build_prompt, resolve_risk_notes, resolve_tailoring_prompt, resume_has_content,
)
from app.services.runs.agent_events import next_agent_event_sequence
from app.services.resumes.tailoring.rendering import layout_policy
from app.services.resumes.tailoring.rendering.layout_fit import page_verdict
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.prompts.prompts import FINAL_RESUME_SCHEMA
from app.services.resumes.tailoring.stages.schema_guard import coerce_final_resume, validate_final_resume
from app.services.resumes.tailoring.prompts import custom_prompt
from app.services.resumes.tailoring.rendering.rendering import (
    available_sections,
    apply_latex_page_layout,
    build_resume_latex,
    normalize_resume_for_latex,
)
from app.services.llm import STRICT_JSON, extract_json, generate_text, resolve_llm_options
from app.services.resumes.resume_storage import RUN_NOT_LINKED_DETAIL, application_for_run, application_resume_latex, save_application_resume_latex

logger = logging.getLogger(__name__)


def _require_linked(db: Session, run: AgentRun) -> None:
    """Refuse an edit to a run that is no longer its application's resume.

    Checked at the door, before any write or LLM call, because every door
    ends by writing the application's LaTeX and that write has nowhere to go
    (`resume_storage.RunNotLinked`). A revision that found out at the end had
    already paid for the model call.
    """

    if application_for_run(db, run.id) is None:
        raise HTTPException(status_code=409, detail=RUN_NOT_LINKED_DETAIL)


def _current_draft(db: Session, run: AgentRun) -> dict[str, Any]:

    latex = application_resume_latex(db, run.id)
    if latex:
        return {"resume_latex": latex}
    artifact = db.scalar(select(AgentArtifact).where(AgentArtifact.run_id == run.id, AgentArtifact.name == FINAL_RESUME_ARTIFACT))
    if artifact and isinstance(artifact.data, dict):
        return artifact.data
    result = run.result or {}
    return {"resume": result.get("resume")} if result.get("resume") else result


def _revision_sources(db: Session, user: User, run: AgentRun) -> tuple[str, str]:

    stored_input = run.input if isinstance(run.input, dict) else {}
    base_resume = (stored_input.get("base_resume") or current_resume_text(db, user.id)).strip()
    job_description = (stored_input.get("job_description") or "").strip()
    if len(job_description) < 80:
        app = db.scalar(select(Application).where(Application.user_id == user.id, Application.tailored_run_id == run.id))
        job = db.get(JobRecord, app.job_id) if app and app.job_id else None
        if job and job.user_id == user.id and len((job.description or "").strip()) >= 80:
            job_description = job.description.strip()
    return base_resume, job_description


def _structured_draft(db: Session, run_id: str) -> dict[str, Any] | None:

    artifact = db.scalar(
        select(AgentArtifact).where(AgentArtifact.run_id == run_id, AgentArtifact.name == FINAL_RESUME_ARTIFACT)
    )
    return artifact.data if artifact and isinstance(artifact.data, dict) else None


def _entry_key(*parts: Any) -> tuple[str, ...]:
    return tuple(" ".join(str(part or "").split()).lower() for part in parts)


def _carry_subtitles(revised: list[dict[str, Any]], previous: list[dict[str, Any]], key_fields: tuple[str, ...]) -> None:
    """Fill each revised entry's empty `subtitle` from the matching previous entry.

    Matched by the entry's identity (title and company for a role, title for a
    project), because a revision may drop or reorder entries; when an identity
    is not found and the list kept its length, the entry at the same position
    is the same entry with a reworded title.
    """

    by_identity: dict[tuple[str, ...], str] = {}
    for item in previous:
        subtitle = str(item.get("subtitle") or "").strip()
        key = _entry_key(*(item.get(field) for field in key_fields))
        if subtitle and any(key) and key not in by_identity:
            by_identity[key] = subtitle
    same_length = len(revised) == len(previous)
    for index, item in enumerate(revised):
        if str(item.get("subtitle") or "").strip():
            continue
        carried = by_identity.get(_entry_key(*(item.get(field) for field in key_fields)))
        if carried is None and same_length:
            carried = str(previous[index].get("subtitle") or "").strip() or None
        if carried:
            item["subtitle"] = carried


def keep_headlines(revised: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    """Carry the user's headlines through a model revision.

    THE HEADLINES ARE THE USER'S. The line under the name (`target_title`) and
    the line under each job and project (`subtitle`) are set and edited on the
    canvas, and the revision schema carries neither — so a revision returned a
    document without them, and every headline the person had written vanished
    the moment they asked for an unrelated change.

    The name headline is the current document's, always: it was resolved from
    the run's frozen shape when the run completed, and any later change to it
    was the user's own edit. An entry headline the model did write is kept;
    one it dropped is restored from the entry it came from.
    """

    out = normalize_resume_for_latex(revised)
    before = normalize_resume_for_latex(previous)
    out["target_title"] = before.get("target_title") or ""
    _carry_subtitles(out.get("experience") or [], before.get("experience") or [], ("title", "company"))
    revised_projects = next(
        (section.get("items") or [] for section in out.get("additional_sections") or [] if section.get("items")), [],
    )
    previous_projects = next(
        (section.get("items") or [] for section in before.get("additional_sections") or [] if section.get("items")), [],
    )
    _carry_subtitles(revised_projects, previous_projects, ("title",))
    return out


def _save_final_resume_artifact(db: Session, run_id: str, resume: dict[str, Any]) -> dict[str, Any]:

    normalized = normalize_resume_for_latex(resume)
    existing = db.scalar(
        select(AgentArtifact).where(AgentArtifact.run_id == run_id, AgentArtifact.name == FINAL_RESUME_ARTIFACT)
    )
    if existing:
        existing.data = normalized
    else:
        db.add(AgentArtifact(run_id=run_id, name=FINAL_RESUME_ARTIFACT, kind="json", data=normalized))
    return normalized


def save_latex_edits(
    db: Session, user: User, run_id: str, latex: str, *, autosave: bool = False
) -> dict[str, Any]:

    run = db.get(AgentRun, run_id)
    if not run or run.user_id != user.id:
        raise HTTPException(status_code=404, detail="Run not found")
    _require_linked(db, run)
    latex = str(latex or "")
    cleaned = latex.strip()
    if len(cleaned) < 80:
        raise HTTPException(status_code=400, detail="There is not enough LaTeX content to save.")
    if "\\begin{document}" not in latex or "\\end{document}" not in latex:
        raise HTTPException(status_code=400, detail="Save a complete LaTeX document with begin/end document tags.")

    saved_at = datetime.now(timezone.utc).isoformat()
    save_application_resume_latex(db, run.id, latex, manually_edited=True)

    run.result = {
        **(run.result or {}),
        "manual_latex_saved": True,
        "manual_latex_saved_at": saved_at,
    }
    if not autosave:
        db.add(
            AgentEvent(
                run_id=run.id,
                sequence=next_agent_event_sequence(db, run.id),
                agent="user_editor",
                status="completed",
                message="Saved user-edited LaTeX as final resume",
                data={"manual_latex_saved_at": saved_at},
            )
        )

    app = db.scalar(select(Application).where(Application.user_id == user.id, Application.tailored_run_id == run.id))
    if app:
        app.status = "tailored"

    db.commit()
    db.refresh(run)
    return {"run_id": run.id, "latex": latex, "manual_latex_saved_at": saved_at}


def revise_resume(db: Session, user: User, run_id: str, feedback: str, config: dict[str, Any]) -> dict[str, Any]:

    run = db.get(AgentRun, run_id)
    if not run or run.user_id != user.id:
        raise HTTPException(status_code=404, detail="Run not found")
    _require_linked(db, run)
    if not run.result:
        raise HTTPException(status_code=400, detail="This run has no tailored resume to revise yet.")
    feedback = (feedback or "").strip()
    if not feedback:
        raise HTTPException(status_code=400, detail="Describe the change you want before revising.")

    base_resume, job_description = _revision_sources(db, user, run)
    if len(base_resume.strip()) < 80:
        raise HTTPException(status_code=400, detail="This run does not have the original resume available for revision.")
    if len(job_description.strip()) < 80:
        raise HTTPException(
            status_code=400,
            detail=(
                "This run does not have the original job description available for revision. "
                "Paste the full JD into the custom JD tailor and create a new tailored resume."
            ),
        )
    current_draft = _current_draft(db, run)
    tailoring_prompt = custom_prompt.normalize(resolve_tailoring_prompt(db, user.id))
    risk_notes = resolve_risk_notes(db, user.id)

    options = resolve_llm_options(config, task="resume_revision")
    revision_instructions = f"""{tailoring_prompt}

You are revising an already-tailored resume.
Use all three source documents below:
- original_resume is the factual source of truth for the candidate.
- candidate_provided_history_context contains only the candidate's own explanation for a gap/transition; it may support that explanation but no other career claim.
- original_job_description is the target job; keep the revision aligned to it.
- current_tailored_resume is the modified resume to edit, not the source of truth.
Never say the JD is missing when original_job_description is provided.
Do not invent facts that are absent from original_resume.
{custom_prompt.JSON_OUTPUT_CONTRACT}"""
    stable_prefix = build_prompt(
        revision_instructions,
        schema=FINAL_RESUME_SCHEMA,
        sections={
            "original_resume": base_resume,
            "candidate_provided_history_context": risk_notes or "(none)",
            "original_job_description": extract_signal_text(job_description, max_chars=10000),
        },
    )
    variable_suffix = (
        "\n\nApply the requested changes to current_tailored_resume. Preserve factual integrity. "
        "Return only the final resume JSON schema above.\n\n"
        f"current_tailored_resume:\n{json.dumps(current_draft, separators=(',', ':'))}\n\n"
        f"user_feedback:\n{feedback}"
    )

    db.close()

    try:
        raw = generate_text(
            provider=options["provider"],
            model=options["model"],
            stable_prefix=stable_prefix,
            variable_suffix=variable_suffix,
            max_tokens=30000,
            api_key=options["api_key"],
            base_url=options["base_url"],
            system_message=f"You are the resume_reviser in an agentic resume tailoring system. {STRICT_JSON}",
            cache_key=f"resume-tailor-revise-user-{user.id}",
            reasoning=options["reasoning"],
        )
        parsed = extract_json(raw)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Resume revision failed: {exc}") from exc
    revised = parsed if isinstance(parsed, dict) else {"resume": parsed}
    # THE SAME GATE THE WRITER GOES THROUGH, for the same reason: this prompt
    # leads with the user's own tailoring rulebook, so a wrong-shaped response
    # is an ordinary outcome here too. There is no second model call on this
    # path — a revision is synchronous and the user is waiting — so it coerces
    # once and refuses only what coercion cannot save.
    schema_problems = validate_final_resume(revised)
    if schema_problems:
        logger.warning("revision.schema_violation run_id=%s problems=%s", run_id, schema_problems)
        revised = coerce_final_resume(revised)
        if validate_final_resume(revised):
            raise HTTPException(
                status_code=502,
                detail=(
                    "The revision came back in a shape this app cannot render. If you are using a custom "
                    "tailoring prompt, check it in Settings; otherwise try the revision again."
                ),
            )

    run = db.get(AgentRun, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    previous = _structured_draft(db, run.id) or (run.result or {}).get("resume")
    if isinstance(previous, dict) and previous:
        revised = keep_headlines(revised, previous)
    else:
        frozen_shape = resume_shape.for_run(run.input, run.result)
        if frozen_shape["headline_mode"] != "job_title":
            revised = _with_target_title(revised, resume_shape.headline_for(frozen_shape, ""))
    prefs = layout_policy.preferences((run.result or {}).get("layout"))

    # A REVISION CHANGES HOW MUCH THERE IS TO FIT, and this door used to be the
    # only one that knew it — it carried its own copy of the refit, guarded by
    # its own reading of `source`. The sibling door (`save_resume_content`) had
    # neither, which is how an edit could push a fitted one-page resume to 1.05
    # pages and leave the layout where it was. Both now resolve, because the
    # numbers are not stored for either of them to reuse.
    budget = _page_budget(run)
    layout = layout_policy.resolve(revised, prefs, max_pages=budget)

    latex = build_resume_latex(revised, **layout_policy.render_args(layout))
    db.add(
        AgentEvent(
            run_id=run.id,
            sequence=next_agent_event_sequence(db, run.id),
            agent="resume_reviser",
            status="completed",
            message=feedback,
            data={},
        )
    )

    save_application_resume_latex(db, run.id, latex)
    normalized_resume = _save_final_resume_artifact(db, run.id, revised)

    run.result = {
        **(run.result or {}),
        "kind": "tailoring",
        "run_id": run.id,
        "layout": layout_policy.stored_layout(prefs),
        **page_verdict(revised, layout, max_pages=budget),
        "available_sections": available_sections(revised),
    }
    db.commit()
    db.refresh(run)
    return {"run_id": run.id, "resume": normalized_resume, "latex": latex}


def _page_budget(run: AgentRun) -> int:
    """Fit an edited document to the page ceiling it was originally given.

    Downloads already use the run's frozen shape. Reading the account's current
    preference here made an edit fit to a different ceiling from its PDF/DOCX,
    so the text size and spacing could change again on download.
    """

    return resume_shape.max_pages(resume_shape.for_run(run.input, run.result))


def relayout_resume(
    db: Session,
    user: User,
    run_id: str,
    section_order: list[str] | None,
    hidden_sections: list[str],
    margin_vertical_in: float | None,
    margin_horizontal_in: float | None,
    font_size_pt: float | None,
    line_spacing: float | None,
    preserve_latex: bool = True,
    fit: bool = False,
) -> dict[str, Any]:

    run = db.get(AgentRun, run_id)
    if not run or run.user_id != user.id:
        raise HTTPException(status_code=404, detail="Run not found")
    if not run.result:
        raise HTTPException(status_code=400, detail="This run has no tailored resume to lay out yet.")
    _require_linked(db, run)

    structured = _structured_draft(db, run.id)
    current_layout = (run.result or {}).get("layout") or {}
    budget = _page_budget(run)
    current_latex = application_resume_latex(db, run.id) or str(
        (run.result or {}).get("latex") or ""
    )
    stored_order = list(current_layout.get("section_order") or (available_sections(structured) if structured else []))
    stored_hidden = list(current_layout.get("hidden_sections") or [])
    requested_order = section_order or stored_order
    requested_hidden = hidden_sections or []
    structure_changed = (
        list(requested_order) != stored_order or set(requested_hidden) != set(stored_hidden)
    )
    # THE PINS THIS REQUEST LEAVES BEHIND. A number the reader named is a
    # number they chose; everything else stays derived. `pins_from_request`
    # needs to know what the panel was showing when they dragged, so the
    # layout is resolved once BEFORE the request is applied.
    held = layout_policy.preferences(current_layout)
    before = layout_policy.resolve(
        structured,
        {
            "section_order": requested_order,
            "hidden_sections": requested_hidden,
            "pins": held["pins"],
        },
        max_pages=budget,
    )
    if fit:
        # BACK UNDER THE FITTER. The reader is not choosing numbers here, they
        # are giving the choice up — so this ignores whatever the sliders
        # currently read and drops every pin, which is all it now takes to put
        # the page back under the policy.
        if structured is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "This resume has no structured content to re-fit from — it was tailored "
                    "before the field editor existed. Set the margins and text size by hand, or "
                    "re-tailor it to get the fitter back."
                ),
            )
        pins: dict[str, float] = {}
        # `preserve_latex` is deliberately LEFT ALONE. Fitting changes four
        # numbers in the preamble and nothing else, so it takes the patching
        # path like any other slider move — which is what lets someone who has
        # hand-edited their LaTeX re-fit the page without being told to choose
        # between the fitter and their edits.
    else:
        pins = layout_policy.pins_from_request(before, {
            "margin_vertical_in": margin_vertical_in,
            "margin_horizontal_in": margin_horizontal_in,
            "font_size_pt": font_size_pt,
            "line_spacing": line_spacing,
        })

    prefs = {
        "section_order": requested_order,
        "hidden_sections": requested_hidden,
        "pins": pins,
    }
    # A HAND-EDITED LATEX RUN HAS NO DOCUMENT TO MEASURE, so `resolve` returns
    # the anchor under its pins and the preamble patch below writes exactly
    # what the reader asked for — the same numbers, by a shorter road.
    resolved = layout_policy.resolve(structured, prefs, max_pages=budget)
    margin_vertical_in = resolved["margin_vertical_in"]
    margin_horizontal_in = resolved["margin_horizontal_in"]
    font_size_pt = resolved["font_size_pt"]
    line_spacing = resolved["line_spacing"]

    manually_edited = bool((run.result or {}).get("manual_latex_saved"))
    needs_rebuild = structure_changed or not preserve_latex
    if needs_rebuild and manually_edited:
        raise HTTPException(
            status_code=409,
            detail=(
                "Section reordering/hiding is disabled after direct LaTeX edits because rebuilding sections would "
                "overwrite those edits. Reorder the edited LaTeX directly; margins, text size, and line spacing remain safe."
            ),
        )
    if needs_rebuild and structured is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "This resume has no structured content to rebuild from — it was tailored before the "
                "field editor existed. Margins, text size, and line spacing still work; reordering or "
                "hiding sections needs a resume tailored (or re-tailored) since."
            ),
        )
    if needs_rebuild:
        # Guaranteed by the `needs_rebuild and structured is None` guard above.
        assert structured is not None
        latex = build_resume_latex(structured, **layout_policy.render_args(resolved))
    elif current_latex:
        latex = apply_latex_page_layout(
            current_latex, margin_vertical_in, margin_horizontal_in, font_size_pt, line_spacing
        )
    elif structured is not None:
        # No structural change requested, but nothing to patch either — a run
        # with a structured draft and somehow no LaTeX at all yet.
        latex = build_resume_latex(structured, **layout_policy.render_args(resolved))
    else:
        # Neither a structured draft nor stored LaTeX to fall back on —
        # nothing here can produce a resume. Same story as the other two
        # structured-content guards above.
        raise HTTPException(
            status_code=400,
            detail=(
                "This resume has no structured content and no saved LaTeX to rebuild from — "
                "it was tailored before the field editor existed. Re-tailor it to continue."
            ),
        )
    # WHAT IS STORED IS WHAT THE READER CHOSE — their order, what they hid, and
    # the numbers they actually moved. The four page metrics are not written:
    # `source: "manual"` used to be stamped here on EVERY request, so dragging
    # a section to reorder it froze all four numbers against every future
    # refit, for a gesture about section order.
    save_application_resume_latex(db, run.id, latex)

    run.result = {
        **(run.result or {}),
        "kind": "tailoring",
        "run_id": run.id,
        "layout": layout_policy.stored_layout(prefs),
        **(
            page_verdict(structured, resolved, max_pages=budget)
            if structured is not None
            else {}
        ),
    }
    db.commit()
    db.refresh(run)
    return {
        "run_id": run.id,
        "latex": latex,
        # The RESOLVED layout, because the panel has to show the numbers that
        # were drawn, not the preferences they came from.
        "layout": resolved,
        "available_sections": available_sections(structured) if structured else requested_order,
    }


def replace_resume_text(
    db: Session, user: User, run_id: str, old_text: str, new_text: str
) -> dict[str, Any]:
    """Replace exactly one visible field, without asking a model to rewrite the page.

    The old field value is a compare-and-swap guard: a stale or ambiguous quote
    must never change a different bullet (or silently overwrite a later edit).
    """
    run = db.get(AgentRun, run_id)
    if not run or run.user_id != user.id:
        raise HTTPException(status_code=404, detail="Run not found")
    _require_linked(db, run)
    if run.status != "completed" or not run.result:
        raise HTTPException(status_code=400, detail="This run has no finished tailored resume to edit yet.")
    if (run.result or {}).get("manual_latex_saved"):
        raise HTTPException(status_code=409, detail="This resume has hand-edited LaTeX; edit that LaTeX directly instead.")
    draft = _structured_draft(db, run_id)
    body = draft.get("resume") if isinstance(draft, dict) and isinstance(draft.get("resume"), dict) else draft
    if not isinstance(body, dict) or not isinstance(body.get("name"), str):
        raise HTTPException(status_code=400, detail="This resume has no structured content to edit. Re-tailor it first.")
    if not old_text or not old_text.strip() or not new_text or not new_text.strip():
        raise HTTPException(status_code=400, detail="Supply a nonempty old and replacement field value.")
    if old_text == new_text:
        raise HTTPException(status_code=400, detail="The replacement must differ from the original field.")

    updated = deepcopy(draft)
    matches: list[tuple[Any, str | int]] = []

    def visit(value: Any, parent: Any = None, key: str | int | None = None) -> None:
        if isinstance(value, dict):
            for child_key, child in value.items():
                # section_order controls layout, not visible prose. Positioning
                # is outside the resume object and is never traversed.
                if child_key not in {"section_order", "section_order_raw"}:
                    visit(child, value, child_key)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(child, value, index)
        elif isinstance(value, str) and value == old_text and parent is not None and key is not None:
            matches.append((parent, key))

    visit(updated["resume"] if isinstance(updated.get("resume"), dict) else updated)
    if len(matches) != 1:
        raise HTTPException(
            status_code=409,
            detail="Original text must match exactly one current resume field. Read the latest resume and choose a unique full field value.",
        )
    parent, key = matches[0]
    parent[key] = new_text
    # The final-writer schema is for MODEL OUTPUT, not a saved editor document.
    # Saved artifacts are normalized: contact is an object, projects live in
    # additional_sections, and skills are a list. Running the writer validator
    # on that shape rejects every second edit (e.g. "contact is an object")
    # even when only a summary or bullet changed. Validate the document in its
    # actual storage shape, and refuse edits the normalizer would silently drop.
    before = normalize_resume_for_latex(draft)
    after = normalize_resume_for_latex(updated)
    if not after["name"].strip() or not any(
        (after["experience"], after["education"], after["certifications"],
         any(section["items"] for section in after["additional_sections"]),
         any(section["items"] for section in after["extra_sections"]))
    ):
        raise HTTPException(status_code=400, detail="The edit would remove the resume's name or all its entries.")
    if after == before:
        raise HTTPException(status_code=400, detail="That change would not appear in the saved resume. Choose a visible field.")
    return save_resume_content(db, user, run_id, updated)


def save_resume_content(db: Session, user: User, run_id: str, resume: dict[str, Any]) -> dict[str, Any]:

    run = db.get(AgentRun, run_id)
    if not run or run.user_id != user.id:
        raise HTTPException(status_code=404, detail="Run not found")
    if not run.result:
        raise HTTPException(status_code=400, detail="This run has no tailored resume to edit yet.")
    _require_linked(db, run)
    if (run.result or {}).get("manual_latex_saved"):
        raise HTTPException(
            status_code=409,
            detail=(
                "The inline builder is disabled after direct LaTeX edits, because rebuilding from "
                "the structured resume would overwrite those edits. Edit the LaTeX directly instead."
            ),
        )
    normalized = _save_final_resume_artifact(db, run.id, resume)
    if not resume_has_content(normalized):
        raise HTTPException(status_code=400, detail="That resume has no content to save.")

    # THE DOOR THAT USED TO SHIP A STALE PAGE. This rebuilt the LaTeX from the
    # four stored numbers, so an edit that added a bullet re-rendered at a
    # layout chosen for the document BEFORE the bullet — and then reported the
    # new, worse length underneath it. It resolves like every other door now;
    # a pin the reader set still stands, because pins are preferences and the
    # rest is derived.
    prefs = layout_policy.preferences((run.result or {}).get("layout"))
    budget = _page_budget(run)
    layout = layout_policy.resolve(normalized, prefs, max_pages=budget)
    latex = build_resume_latex(normalized, **layout_policy.render_args(layout))
    save_application_resume_latex(db, run.id, latex)

    db.add(
        AgentEvent(
            run_id=run.id,
            sequence=next_agent_event_sequence(db, run.id),
            agent="user_editor",
            status="completed",
            message="Saved structured resume edit",
            data={},
        )
    )

    run.result = {
        **(run.result or {}),
        "kind": "tailoring",
        "run_id": run.id,
        # EVERY WRITE NORMALISES THE STORED SHAPE. Reads interpret the legacy
        # one, so nothing depends on this — but a row left holding a 1.00in
        # margin and `source: "fitted"` is a fossil waiting for the next reader
        # who trusts it, including readers in other repositories.
        "layout": layout_policy.stored_layout(prefs),
        # The edit changed how much there is, so the page verdict the tailor
        # page shows has to move with it — measured at the layout just
        # resolved, which is the one that was drawn.
        **page_verdict(normalized, layout, max_pages=budget),
        "available_sections": available_sections(normalized),
    }
    db.commit()
    db.refresh(run)
    return {"run_id": run.id, "resume": normalized, "latex": latex}
