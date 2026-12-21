"""Store a user agent's finished resume without running SwiftFit's writing graph."""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tables import AgentArtifact, AgentRun, Application, FINAL_RESUME_ARTIFACT, JobRecord, User
from app.services.resumes import resume_shape
from app.services.resumes.resume_storage import save_application_resume_latex
from app.services.resumes.tailoring.rendering import document as resume_document, layout_policy
from app.services.resumes.tailoring.rendering.docx_render import render_resume_docx, render_resume_text
from app.services.resumes.tailoring.rendering.pdf_render import render_resume_pdf
from app.services.resumes.tailoring.rendering.layout_fit import (
    FIT_MAX_PAGE_FILL,
    LIST_LEFTMARGIN_EM,
    _column_pt,
    _page_arithmetic,
    layout_at,
    page_verdict,
    pages_for_layout,
    section_heights_pt,
    text_width_pt,
    wrap_runs,
)
from app.services.resumes.tailoring.rendering.rendering import (
    available_sections, build_resume_latex, normalize_resume_for_latex,
)
from app.services.resumes.tailoring.stages.schema_guard import validate_final_resume

MAX_IMPORT_BYTES = 200_000

#: A bullet whose last wrapped line holds this many words or fewer can lose a
#: whole line by trimming those few words — the cheapest cut a writer can make.
SHORT_TAIL_WORDS = 3
#: Caps on the per-entry detail, so feedback for a long resume stays readable.
MAX_ENTRY_ROWS = 20
MAX_TAIL_ROWS = 15
#: Representative resume prose, used only to turn a line into a character count.
_SAMPLE_PROSE = "Built reporting pipelines that cut manual reconciliation time for finance teams"


class OverPageLimit(HTTPException):
    """The import exceeds the page limit at the tightest permitted typography.

    Nothing is stored. SwiftFit never cuts the agent's wording, so it hands
    back where the overflow is and lets the agent decide what to change.
    """

    def __init__(self, feedback: dict[str, Any]):
        super().__init__(status_code=422, detail={
            "code": "over_page_limit",
            "message": (
                f"Not saved: this resume needs {feedback['pages_at_tightest']:.2f} pages even at the "
                f"tightest typography allowed by your settings, and the page limit is {feedback['page_limit']}. "
                f"Cut about {feedback['lines_over']} lines (~{feedback['characters_over']} characters) "
                "and resubmit. The current resume for this job is unchanged."
            ),
            "fit": feedback,
        })


class UnderPageFill(HTTPException):
    """The rendered page is too sparse; refuse without replacing the saved run."""

    def __init__(self, feedback: dict[str, Any]):
        super().__init__(status_code=422, detail={
            "code": "under_page_fill",
            "message": (
                f"Not saved: the final page fills {feedback['last_page_fill_ratio']:.0%} "
                f"of its usable height; it must fill at least {feedback['minimum_last_page_fill_ratio']:.0%}. "
                f"Add about {feedback['lines_short']} lines of source-backed content, "
                "then resubmit. If the person's resume and answers hold nothing more to add, "
                "resubmit unchanged with allow_sparse=true: it is saved with a short last page "
                "rather than padded. The current resume for this job is unchanged."
            ),
            "fit": feedback,
        })


def underfill_feedback(normalized: dict[str, Any], verdict: dict[str, Any],
                       layout: dict[str, Any], *, max_pages: int) -> dict[str, Any]:
    """Explain the rendered density shortfall at the typography actually saved."""

    count = int(verdict["measured_page_count"])
    minimum = 0.95 if count == 1 else 0.50
    ratio = float(verdict["last_page_fill_ratio"])
    line_pt, _, height_pt = _page_arithmetic(normalized, layout)
    font_pt = float(layout["font_size_pt"])
    column = _column_pt(float(layout["margin_horizontal_in"]))
    sample_width = text_width_pt(_SAMPLE_PROSE, font_pt)
    chars_per_line = int(len(_SAMPLE_PROSE) * column / sample_width) if sample_width > 0 else 100
    lines_short = math.ceil(max(0.0, minimum - ratio) * height_pt / line_pt) if line_pt > 0 else 0
    return {
        "page_limit": int(max_pages),
        "measured_page_count": count,
        "last_page_fill_ratio": ratio,
        "minimum_last_page_fill_ratio": minimum,
        "lines_short": lines_short,
        "approximate_characters_short": lines_short * chars_per_line,
        "actual_typography": {key: layout[key] for key in layout_policy.PINNABLE},
        "section_lines": [
            {"section": key, "lines": round(height / line_pt) if line_pt > 0 else 0}
            for key, height in section_heights_pt(
                normalized, font_size_pt=font_pt,
                margin_horizontal_in=float(layout["margin_horizontal_in"]),
                line_spacing=float(layout["line_spacing"]),
                section_order=layout.get("section_order") or None,
            )
        ],
        "how_to_use": (
            "Add only source-backed facts from the person's resume or answers; do not invent claims "
            "to fill space. If there is nothing more to add (ask the person if unsure), resubmit with "
            "allow_sparse=true and it is saved as is. The existing resume was not replaced."
        ),
    }


def _entry_rows(normalized: dict[str, Any], inner_pt: float, font_pt: float) -> tuple[list, list]:
    """Per-entry line totals and short-tail bullets, at the measured layout."""

    entries: list[dict[str, Any]] = []
    tails: list[dict[str, Any]] = []

    def visit(section: str, label: str, index: int, bullets: list[Any]) -> None:
        total = 0
        for position, text in enumerate(bullets):
            lines = wrap_runs(resume_document.rich_runs(str(text)), inner_pt, font_pt)
            total += len(lines)
            if len(lines) > 1:
                tail_words = len("".join(piece for piece, _bold in lines[-1]).split())
                if tail_words <= SHORT_TAIL_WORDS:
                    tails.append({"section": section, "entry": label, "entry_index": index,
                                  "bullet_index": position, "lines": len(lines),
                                  "last_line_words": tail_words,
                                  "bullet": str(text)[:160]})
        if bullets:
            entries.append({"section": section, "entry": label, "entry_index": index,
                            "bullets": len(bullets), "bullet_lines": total})

    for index, role in enumerate(normalized.get("experience") or []):
        visit("experience", " — ".join(p for p in (role.get("title"), role.get("company")) if p),
              index, [b for b in role.get("bullets") or [] if str(b).strip()])
    for section in normalized.get("additional_sections") or []:
        for index, item in enumerate(section.get("items") or []):
            visit("projects", str(item.get("title") or ""), index,
                  [b for b in item.get("bullets") or [] if str(b).strip()])
    for index, item in enumerate(normalized.get("education") or []):
        visit("education", " — ".join(p for p in (item.get("degree"), item.get("school")) if p),
              index, [b for b in item.get("bullets") or [] if str(b).strip()])
    for section in normalized.get("extra_sections") or []:
        for index, item in enumerate(section.get("items") or []):
            visit(section.get("key") or "extra", str(item.get("heading") or section.get("title") or ""),
                  index, [b for b in item.get("bullets") or [] if str(b).strip()])
    entries.sort(key=lambda row: row["bullet_lines"], reverse=True)
    tails.sort(key=lambda row: row["last_line_words"])
    return entries[:MAX_ENTRY_ROWS], tails[:MAX_TAIL_ROWS]


def overflow_feedback(
    normalized: dict[str, Any], *, max_pages: int, section_order: list[str] | None,
    hold: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Where an over-length import overflows, after permitted typography is exhausted.

    Measured at the tightest layout compatible with saved settings, because anything the
    layout could still absorb is not the writer's to cut. The target sits a
    hair under the limit (`FIT_MAX_PAGE_FILL`) so a revision that cuts exactly
    this much does not land on the page break inside the estimator's error.
    """

    layout = layout_at(1.0, hold)
    measured = {**layout, "section_order": section_order, "hidden_sections": None}
    pages = pages_for_layout(normalized, measured)
    target = FIT_MAX_PAGE_FILL * max_pages
    line_pt, bullet_pt, height_pt = _page_arithmetic(normalized, measured)
    font_pt = layout["font_size_pt"]
    column = _column_pt(layout["margin_horizontal_in"])
    sample = text_width_pt(_SAMPLE_PROSE, font_pt)
    chars_per_line = int(len(_SAMPLE_PROSE) * column / sample) if sample > 0 else 100
    over_pt = max(0.0, pages - target) * height_pt
    lines_over = math.ceil(over_pt / line_pt) if over_pt > 0 and line_pt > 0 else 0
    sections = [
        {"section": key, "lines": round(height / line_pt) if line_pt > 0 else 0}
        for key, height in section_heights_pt(
            normalized, font_size_pt=font_pt,
            margin_horizontal_in=layout["margin_horizontal_in"],
            line_spacing=layout["line_spacing"], section_order=section_order,
        )
    ]
    entries, tails = _entry_rows(normalized, max(1.0, column - LIST_LEFTMARGIN_EM * font_pt), font_pt)
    return {
        "page_limit": int(max_pages),
        "pages_at_tightest": round(pages, 3),
        "over_pages": round(max(0.0, pages - target), 3),
        "lines_over": lines_over,
        "characters_over": lines_over * chars_per_line,
        "average_bullets_over": round(over_pt / bullet_pt, 1) if bullet_pt > 0 else 0.0,
        "lines_per_page": int(height_pt / line_pt) if line_pt > 0 else 0,
        "characters_per_line": chars_per_line,
        "tightest_typography": layout,
        "section_lines": sections,
        "entry_lines": entries,
        "short_tail_bullets": tails,
        "how_to_use": (
            "Cut at least lines_over lines, in whatever way the person prefers: drop or merge "
            "bullets, shorten an entry, or remove a section. Each short_tail_bullets item spills "
            "onto an extra line by only last_line_words words, so trimming those words saves a "
            "full line. SwiftFit has already tried the tightest typography your saved settings permit; it does not cut "
            "wording itself. Resubmit the revised resume."
        ),
    }


def _check_skills_only_headline(normalized: dict[str, Any]) -> None:
    """Never publish a role under the name when Skills only was selected.

    The agent writes `target_title` as free text, so a prompt alone cannot
    guarantee the saved choice. Require each headline part to be an actual
    skill item on this document; do not guess which words of a role to remove.
    """
    headline = normalized.get("target_title") or ""
    if not headline:
        return  # No supported skills to headline is better than a made-up line.
    skills = {
        item.casefold().strip()
        for group in normalized.get("skills") or []
        for item in group.get("items") or []
        if isinstance(item, str) and item.strip()
    }
    parts = [part.casefold().strip() for part in re.split(r"[|·,]", headline)]
    if not parts or any(part not in skills for part in parts):
        raise HTTPException(status_code=422, detail={
            "code": "skills_only_headline",
            "message": (
                "Not saved: Skills only is selected in Resume Shape, but the line under the name "
                "contains text that is not a listed skill. Replace resume.target_title with only "
                "skills from resume.skills.groups[].items, separated by ·, or leave it empty, "
                "then resubmit. The current resume for this job is unchanged."
            ),
        })


def save_agent_authored_resume(
    db: Session, user: User, job_id: str, document: dict[str, Any], *, allow_sparse: bool = False,
) -> tuple[str, bool]:
    """Import compatible structured content, preserving its words and job owner.

    This is document storage, not a model call, graph run, or trial consumption.
    A repeated identical submission returns the already linked version.

    `allow_sparse` accepts a short last page. The density floor exists to stop
    a writer dropping real content; it must not force one to invent content
    when the person's source is genuinely thin. Only the agent can know which
    case it is in, so the first refusal still asks for source-backed detail and
    the agent opts out explicitly. The verdict stays on the run either way.
    """
    job = db.get(JobRecord, job_id)
    if not job or job.user_id != user.id:
        raise HTTPException(status_code=404, detail="Job not found")
    encoded = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise HTTPException(status_code=413, detail="The resume document is too large.")
    problems = validate_final_resume(document)
    if problems:
        raise HTTPException(status_code=422, detail={"message": "Resume format is not compatible with SwiftFit's renderer.", "problems": problems})
    normalized = normalize_resume_for_latex(document)
    source = document.get("resume") if isinstance(document.get("resume"), dict) else document
    # An accepted import must not silently discard a named custom section.
    # Renderer keys are title-derived, so duplicate titles would otherwise
    # collapse to one visible band even though both rows survive storage.
    submitted_sections = [section for key in ("extra_sections", "additional_sections")
                          for section in (source.get(key) or []) if isinstance(section, dict)]
    submitted_names = [str(section.get("title") or section.get("heading") or "").strip()
                       for section in submitted_sections if section.get("items")]
    if any(not name for name in submitted_names):
        raise HTTPException(status_code=422, detail="Every populated custom section needs a title or heading.")
    visible_names = [section["title"].casefold() for section in normalized["extra_sections"]]
    visible_keys = [section["key"] for section in normalized["extra_sections"]]
    if len(visible_keys) != len(set(visible_keys)):
        raise HTTPException(status_code=422, detail="Custom section titles must be unique.")
    if any(name.casefold() not in visible_names and not (
            normalized["additional_sections"] and
            name.casefold() == normalized["additional_sections"][0]["heading"].casefold())
           for name in submitted_names):
        raise HTTPException(status_code=422, detail="A submitted section could not be rendered; check its items and heading.")
    if not normalized["name"] or not any(
        normalized.get(section) for section in ("experience", "education", "certifications", "additional_sections", "extra_sections")
    ):
        raise HTTPException(status_code=422, detail="The resume needs a name and at least one populated section.")

    shape = resume_shape.normalize(resume_shape.load(db, user.id))
    if shape["headline_mode"] == "skills_only":
        _check_skills_only_headline(normalized)
    budget = resume_shape.max_pages(shape)
    # The agent's submitted document expresses the person's original request.
    # Its explicit order wins; custom shape is only a fallback when no order was
    # supplied. A disabled section is not suppressed if the person asked the
    # agent to include it. Store the effective order so downloads and editor
    # show the same document without rewriting its content.
    explicit_order = normalized.get("section_order_raw") or []
    if explicit_order:
        section_order = resume_document.resolve_section_order(normalized)
    elif shape["mode"] == "custom":
        section_order = [section["key"] for section in shape["sections"]]
    else:
        section_order = []
    # An explicitly chosen Resume Shape is the user's layout contract. Hold its
    # four saved numbers while measuring, rendering, and later downloading the
    # import. Accounts that have never chosen a shape retain legacy auto-fit.
    pins = resume_shape.selected_layout(shape) if resume_shape.is_chosen(shape) else {}
    prefs = layout_policy.preferences({"section_order": section_order, "pins": pins})
    resolved = layout_policy.resolve(normalized, prefs, max_pages=budget)
    # ONLY A RESUME THAT FITS AT THE USER'S CHOSEN TYPOGRAPHY IS ACCEPTED.
    # `fitted` is the global, unpinned reset suggestion; it can fit when the
    # actual layout held to the user's settings does not. Refuse before storing
    # anything, with measurements at the tightest layout those settings allow.
    if not resolved["fits"]:
        raise OverPageLimit(overflow_feedback(
            normalized, max_pages=budget, section_order=prefs["section_order"] or None,
            hold=prefs["pins"],
        ))
    # An over-limit page already fails above. A sparse one must fail as well:
    # use the same rendered-PDF density oracle as the Tailor editor, at the
    # chosen typography (including pins), not a text-length guess.
    verdict = page_verdict(normalized, resolved, max_pages=budget)
    if verdict.get("measurement") != "rendered":
        raise HTTPException(status_code=422, detail="The resume's page fill could not be measured; nothing was saved.")
    if verdict.get("under_filled") and not allow_sparse:
        raise UnderPageFill(underfill_feedback(normalized, verdict, resolved, max_pages=budget))
    args = layout_policy.render_args(resolved)
    # Prove that every download can be generated before replacing the current
    # application resume. No model or editorial gate rewrites the user's text.
    try:
        text = render_resume_text(normalized, section_order=args.get("section_order"),
                                  hidden_sections=args.get("hidden_sections"))
        pdf = render_resume_pdf(normalized, **args, title=normalized["name"])
        docx = render_resume_docx(normalized, **args)
        latex = build_resume_latex(normalized, **args)
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(status_code=422, detail="The resume could not be rendered; check its section structure.") from exc
    if not text.strip() or not pdf.startswith(b"%PDF") or not docx.startswith(b"PK"):
        raise HTTPException(status_code=422, detail="The resume did not produce usable downloads.")

    fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    app = db.scalar(select(Application).where(Application.user_id == user.id, Application.job_id == job_id))
    if app is None:
        app = Application(id=uuid.uuid4().hex, user_id=user.id, job_id=job_id, status="interested")
        db.add(app)
        db.flush()
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(Application.id).where(Application.id == app.id).with_for_update())
        db.refresh(app)
    previous = db.get(AgentRun, app.tailored_run_id) if app.tailored_run_id else None
    if (previous and previous.kind == "resume_import"
            and (previous.input or {}).get("fingerprint") == fingerprint
            and (previous.input or {}).get("resume_shape") == shape):
        artifact = db.scalar(select(AgentArtifact).where(
            AgentArtifact.run_id == previous.id, AgentArtifact.name == FINAL_RESUME_ARTIFACT,
        ))
        if artifact and artifact.data == normalized and not app.manual_latex_saved:
            return previous.id, False
    if previous and previous.status in ("queued", "running"):
        raise HTTPException(status_code=409, detail="A tailoring run is underway for this job. Cancel or finish it first.")

    run_id = uuid.uuid4().hex
    run = AgentRun(
        id=run_id, user_id=user.id, kind="resume_import", status="completed",
        company=job.company[:240], role_title=job.title[:240], job_url=job.url,
        input={"job_id": job_id, "fingerprint": fingerprint, "resume_shape": shape,
               "origin": "user_agent"},
        result={"kind": "resume_import", "run_id": run_id, "origin": "user_agent",
                "layout": layout_policy.stored_layout(prefs),
                "available_sections": available_sections(normalized),
                **page_verdict(normalized, resolved, max_pages=budget)},
    )
    db.add(run)
    db.flush()  # The artifact's FK needs the run before SQLAlchemy inserts it.
    db.add(AgentArtifact(run_id=run_id, name=FINAL_RESUME_ARTIFACT, kind="json", data=normalized))
    app.tailored_run_id = run_id
    app.manual_latex_saved = False
    app.manual_latex_saved_at = None
    if app.status == "interested":
        app.status = "tailored"
    db.flush()  # The link query behind the LaTeX storage uses an autoflush-off session.
    save_application_resume_latex(db, run_id, latex)
    db.commit()
    return run_id, True
