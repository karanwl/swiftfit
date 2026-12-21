

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, desc, func, inspect, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, object_session
from sqlalchemy.orm.exc import UnmappedInstanceError

from app.services.resumes.resume_render import render_resume_text
from app.models.tables import (CareerResumeRisk, ResumeDocument, ResumeEntry, ResumeEntryBullet, ResumeSkill)


def _session(row: Any) -> Session | None:
    if row is None:
        return None
    try:
        return object_session(row)
    except UnmappedInstanceError:
        return None


def load_resume_risks(profile: Any) -> list[dict[str, Any]]:
    db = _session(profile)
    if db is None:
        value = getattr(profile, "resume_risks", [])
        return list(value) if isinstance(value, list) else []
    rows = db.scalars(
        select(CareerResumeRisk)
        .where(CareerResumeRisk.user_id == profile.user_id)
        .order_by(CareerResumeRisk.sort_order, CareerResumeRisk.id)
    ).all()
    return [
        {
            "key": row.risk_key,
            "kind": row.kind,
            "label": row.label,
            "period": row.period,
            "note": row.note,
            "dismissed": row.dismissed,
        }
        for row in rows
    ]


def replace_resume_risks(profile: Any, risks: list[dict[str, Any]]) -> None:
    db = _session(profile)
    if db is None:
        profile.resume_risks = risks
        return
    db.execute(delete(CareerResumeRisk).where(CareerResumeRisk.user_id == profile.user_id))
    for index, risk in enumerate(risks):
        key = str(risk.get("key") or "").strip()
        if not key:
            continue
        db.add(
            CareerResumeRisk(
                user_id=profile.user_id,
                risk_key=key,
                kind=str(risk.get("kind") or ""),
                label=str(risk.get("label") or ""),
                period=str(risk.get("period") or ""),
                note=str(risk.get("note") or ""),
                dismissed=bool(risk.get("dismissed")),
                sort_order=index,
            )
        )


def current_resume_document(db: Session, user_id: int) -> ResumeDocument | None:

    for instance in db.identity_map.values():
        if not isinstance(instance, ResumeDocument):
            continue
        state = inspect(instance)
        if state.expired or state.deleted or state.was_deleted:
            continue
        if instance.user_id == user_id:
            return instance
    return db.scalar(
        select(ResumeDocument)
        .where(ResumeDocument.user_id == user_id)
        .limit(1)
    )


def current_resume_text(db: Session, user_id: int) -> str:
    document = current_resume_document(db, user_id)
    return document.source_text if document else ""


def save_resume_source(db: Session, user_id: int, source_text: str) -> ResumeDocument | None:

    source_text = str(source_text or "")
    current = current_resume_document(db, user_id)
    if not source_text.strip():
        return current
    if current:
        if current.source_text != source_text:
            current.source_text = source_text
            current.candidate_name = ""
            db.execute(delete(ResumeSkill).where(ResumeSkill.document_id == current.id))
            entry_ids = select(ResumeEntry.id).where(ResumeEntry.document_id == current.id)
            db.execute(delete(ResumeEntryBullet).where(ResumeEntryBullet.entry_id.in_(entry_ids)))
            db.execute(delete(ResumeEntry).where(ResumeEntry.document_id == current.id))
        return current
    current = ResumeDocument(user_id=user_id, candidate_name="", source_text=source_text)
    db.add(current)
    db.flush()
    return current


def store_parsed_resume(db: Session, user_id: int, parsed: dict[str, Any], source_text: str = "") -> ResumeDocument:
    document = save_resume_source(db, user_id, source_text)
    if document is None:
        raise ValueError("A parsed resume requires source text")
    candidate = parsed.get("candidate") if isinstance(parsed.get("candidate"), dict) else {}
    document.candidate_name = str(candidate.get("name") or "")
    # A NEW RESUME ARRIVED, so the structured document built from the old one
    # is not this person's resume any more. Leaving it would let the editor
    # resurrect the previous upload over the top of the new one.
    document.structured = None
    document.layout = None
    db.execute(delete(ResumeSkill).where(ResumeSkill.document_id == document.id))
    entry_ids = select(ResumeEntry.id).where(ResumeEntry.document_id == document.id)
    db.execute(delete(ResumeEntryBullet).where(ResumeEntryBullet.entry_id.in_(entry_ids)))
    db.execute(delete(ResumeEntry).where(ResumeEntry.document_id == document.id))
    for index, skill in enumerate(parsed.get("skills") or []):
        value = str(skill or "").strip()
        if value:
            db.add(ResumeSkill(document_id=document.id, name=value, sort_order=index))
    for index, item in enumerate(parsed.get("experience") or []):
        if not isinstance(item, dict):
            continue
        row = ResumeEntry(
            document_id=document.id,
            entry_type="experience",
            title=str(item.get("title") or ""),
            organization=str(item.get("company") or ""),
            dates=str(item.get("dates") or ""),
            sort_order=index,
        )
        db.add(row)
        db.flush()
        for order, text in enumerate(item.get("highlights") or []):
            if str(text or "").strip():
                db.add(ResumeEntryBullet(entry_id=row.id, text=str(text), sort_order=order))
    for index, item in enumerate(parsed.get("projects") or []):
        if not isinstance(item, dict):
            continue
        row = ResumeEntry(
            document_id=document.id,
            entry_type="project",
            title=str(item.get("name") or ""),
            sort_order=index,
        )
        db.add(row)
        db.flush()
        for order, text in enumerate(item.get("highlights") or []):
            if str(text or "").strip():
                db.add(ResumeEntryBullet(entry_id=row.id, text=str(text), sort_order=order))
    for index, item in enumerate(parsed.get("education") or []):
        if isinstance(item, dict):
            row = ResumeEntry(
                document_id=document.id,
                entry_type="education",
                title=str(item.get("degree") or ""),
                organization=str(item.get("school") or ""),
                dates=str(item.get("dates") or ""),
                sort_order=index,
            )
            db.add(row)
            db.flush()
            # Education bullets were dropped at this boundary — the rows were
            # written from a loop that never looked at `highlights`, so a
            # parsed resume's education details silently never reached the
            # floor the editor widens. Same write shape as experience/projects.
            for order, text in enumerate(item.get("highlights") or []):
                if str(text or "").strip():
                    db.add(ResumeEntryBullet(entry_id=row.id, text=str(text), sort_order=order))
    for index, item in enumerate(parsed.get("certifications") or []):
        name = str(item.get("name") if isinstance(item, dict) else item or "").strip()
        if name:
            db.add(
                ResumeEntry(
                    document_id=document.id,
                    entry_type="certification",
                    title=name,
                    sort_order=index,
                )
            )
    return document


def load_parsed_resume(db: Session, user_id: int) -> dict[str, Any]:
    document = current_resume_document(db, user_id)
    if not document:
        return {}
    skills = db.scalars(
        select(ResumeSkill).where(ResumeSkill.document_id == document.id).order_by(ResumeSkill.sort_order)
    ).all()
    entries = db.scalars(
        select(ResumeEntry)
        .where(ResumeEntry.document_id == document.id)
        .order_by(ResumeEntry.entry_type, ResumeEntry.sort_order)
    ).all()
    bullets = db.execute(
        select(ResumeEntryBullet.entry_id, ResumeEntryBullet.text)
        .where(ResumeEntryBullet.entry_id.in_([row.id for row in entries]))
        .order_by(ResumeEntryBullet.entry_id, ResumeEntryBullet.sort_order)
    ).all() if entries else []
    bullets_by_entry: dict[int, list[str]] = {}
    for entry_id, text_value in bullets:
        bullets_by_entry.setdefault(entry_id, []).append(text_value)
    experiences = [row for row in entries if row.entry_type == "experience"]
    projects = [row for row in entries if row.entry_type == "project"]
    education = [row for row in entries if row.entry_type == "education"]
    certifications = [row for row in entries if row.entry_type == "certification"]
    return {
        "candidate": {"name": document.candidate_name},
        "skills": [row.name for row in skills],
        "experience": [
            {
                "title": row.title,
                "company": row.organization,
                "dates": row.dates,
                "highlights": bullets_by_entry.get(row.id, []),
            }
            for row in experiences
        ],
        "projects": [
            {
                "name": row.title,
                "highlights": bullets_by_entry.get(row.id, []),
            }
            for row in projects
        ],
        "education": [
            {
                "degree": row.title,
                "school": row.organization,
                "dates": row.dates,
                "highlights": bullets_by_entry.get(row.id, []),
            }
            for row in education
        ],
        "certifications": [row.title for row in certifications],
    }


# --------------------------------------------------------------------------
# Editing the base resume section by section.
#
# Every function below keeps TWO representations in step, and that is the whole
# reason they exist rather than callers touching rows directly:
#
#   resume_entries / resume_skills -> canonical after an edit
#   resume_documents.source_text   -> regenerated from them, because it is what
#                                     tailoring sends as `base_resume`
#
# Writing rows without re-rendering the text is the silent failure: the profile
# shows the new role and every tailored resume is still built from a document
# that has never heard of it.
#
# They also deliberately do NOT go through `save_resume_source`, which deletes
# every parsed row whenever the text differs. That is right for "a new resume
# arrived" and catastrophic for "the user renamed one job title".

_SECTION_ENTRY_TYPES = {
    "experience": "experience",
    "projects": "project",
    "education": "education",
    "certifications": "certification",
}


def snapshot_resume(db: Session, user_id: int, reason: str) -> bool:

    document = current_resume_document(db, user_id)
    if document is None:
        return False
    parsed = load_parsed_resume(db, user_id)
    if not parsed:
        return False
    document.previous_snapshot = {
        "parsed": parsed,
        "source_text": document.source_text or "",
        # The document too, or undo would restore the resume MINUS everything
        # the rows cannot hold — which is exactly the content an undo is most
        # often reaching back for.
        "structured": document.structured if isinstance(document.structured, dict) else None,
        "layout": document.layout if isinstance(document.layout, dict) else None,
    }
    document.previous_snapshot_at = datetime.now(timezone.utc)
    document.previous_snapshot_reason = str(reason or "")[:80]
    return True


def restore_resume_snapshot(db: Session, user_id: int) -> dict[str, Any]:

    document = current_resume_document(db, user_id)
    if document is None or not document.previous_snapshot:
        return {}
    snapshot = document.previous_snapshot or {}
    parsed = snapshot.get("parsed") or {}
    if not parsed:
        return {}
    reason = document.previous_snapshot_reason or ""
    _write_parsed_rows(db, document, parsed)
    document.source_text = str(snapshot.get("source_text") or "") or render_resume_text(parsed)
    structured = snapshot.get("structured")
    document.structured = structured if isinstance(structured, dict) and structured else None
    layout = snapshot.get("layout")
    document.layout = layout if isinstance(layout, dict) else None
    document.previous_snapshot = None
    document.previous_snapshot_at = None
    document.previous_snapshot_reason = ""
    db.flush()
    return {"restored": True, "undone": reason, "resume": load_parsed_resume(db, user_id)}


def _write_parsed_rows(db: Session, document: ResumeDocument, parsed: dict[str, Any]) -> None:

    candidate = parsed.get("candidate") if isinstance(parsed.get("candidate"), dict) else {}
    document.candidate_name = str((candidate or {}).get("name") or "")
    db.execute(delete(ResumeSkill).where(ResumeSkill.document_id == document.id))
    entry_ids = select(ResumeEntry.id).where(ResumeEntry.document_id == document.id)
    db.execute(delete(ResumeEntryBullet).where(ResumeEntryBullet.entry_id.in_(entry_ids)))
    db.execute(delete(ResumeEntry).where(ResumeEntry.document_id == document.id))
    db.flush()
    for index, skill in enumerate(parsed.get("skills") or []):
        value = str(skill or "").strip()
        if value:
            db.add(ResumeSkill(document_id=document.id, name=value, sort_order=index))
    # TWO FLUSHES FOR THE WHOLE DOCUMENT, not one per entry.
    #
    # The bullets need their entry's id, and the obvious way to get it is to
    # flush each entry as it is built. That is what this did, and it costs far
    # more than it looks: a flush emits every pending insert for a table as ONE
    # batched statement, so flushing per entry leaves exactly one entry to batch
    # and hands the bullets written just before it their own round trip too.
    # A twelve-entry resume was ~24 round trips where two would do — on the
    # autosave path, which fires while the user is still typing.
    #
    # So every entry is built first and flushed together (ids come back for all
    # of them at once), then every bullet is built against those ids and flushed
    # together. Measured at 2.5x faster even on SQLite, whose driver cannot
    # batch RETURNING inserts at all and therefore gains only the flush cycles.
    pending: list[tuple[ResumeEntry, list[str]]] = []
    for section, entry_type in _SECTION_ENTRY_TYPES.items():
        for index, item in enumerate(parsed.get(section) or []):
            if isinstance(item, str):
                item = {"title": item}
            if not isinstance(item, dict):
                continue
            title = str(
                item.get("title") or item.get("name") or item.get("degree") or ""
            ).strip()
            organization = str(
                item.get("company") or item.get("organization") or item.get("school") or ""
            ).strip()
            if not title and not organization:
                continue
            row = ResumeEntry(
                document_id=document.id,
                entry_type=entry_type,
                title=title,
                organization=organization,
                dates=str(item.get("dates") or "").strip(),
                sort_order=index,
            )
            db.add(row)
            pending.append(
                (
                    row,
                    [
                        str(value).strip()
                        for value in (item.get("highlights") or [])
                        if str(value or "").strip()
                    ],
                )
            )
    if pending:
        db.flush()
    for row, highlights in pending:
        for order, text_value in enumerate(highlights):
            db.add(
                ResumeEntryBullet(entry_id=row.id, text=text_value, sort_order=order)
            )
    db.flush()


# ── The base resume as a structured document ─────────────────────────────────
#
# THE RESUME NOW EXISTS THREE TIMES, and exactly one of them is canonical:
#
#   resume_documents.structured   the document — every field, every section
#   resume_documents.source_text  a rendering of it, for tailoring prompts
#   resume_entries / _skills      a projection of it, for skill matching
#
# The last two were the only two, and both are lossy in ways that only showed
# up once the user could edit their own resume: neither has anywhere to put a
# summary, a contact line, a job's location, a named skill group, or a section
# that is not one of four hardcoded types.
#
# So the document is stored whole, and the other two are REWRITTEN FROM IT on
# every save. That keeps every existing reader — tailoring, local_fit, the shape
# preview, chat's own resume tools — working against the shape it already
# expects, with no reader having to learn the new one.
#
# `structured` is NULL for an account that has never edited its resume here.
# Those are served by projecting the rows up (`_document_from_parsed`), so the
# editor opens on day one; the column fills in on the first save.


def _document_from_parsed(parsed: dict[str, Any]) -> dict[str, Any]:

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    skills = [str(skill or "").strip() for skill in parsed.get("skills") or []]
    skills = [skill for skill in skills if skill]
    return normalize_resume_for_latex({
        "name": (parsed.get("candidate") or {}).get("name") or "",
        "summary": "",
        "skills": [{"label": "", "items": skills}] if skills else [],
        "experience": parsed.get("experience") or [],
        "education": parsed.get("education") or [],
        "certifications": parsed.get("certifications") or [],
        "projects": {"heading": "Projects", "items": parsed.get("projects") or []},
    })


def project_to_parsed(resume: dict[str, Any]) -> dict[str, Any]:

    skills: list[str] = []
    for group in resume.get("skills") or []:
        if not isinstance(group, dict):
            continue
        for item in group.get("items") or []:
            value = str(item or "").strip()
            if value and value not in skills:
                skills.append(value)
    projects: list[dict[str, Any]] = []
    for section in resume.get("additional_sections") or []:
        if not isinstance(section, dict):
            continue
        for item in section.get("items") or []:
            if isinstance(item, dict):
                projects.append({
                    "name": item.get("title") or "",
                    "dates": item.get("dates") or "",
                    "highlights": list(item.get("bullets") or []),
                })
    return {
        "candidate": {"name": resume.get("name") or ""},
        "skills": skills,
        "experience": [
            {
                "title": item.get("title") or "",
                "company": item.get("company") or "",
                "dates": item.get("dates") or "",
                "highlights": list(item.get("bullets") or []),
            }
            for item in resume.get("experience") or []
            if isinstance(item, dict)
        ],
        "projects": projects,
        "education": [
            {
                "degree": item.get("degree") or "",
                "school": item.get("school") or "",
                "dates": item.get("dates") or "",
                "highlights": list(item.get("bullets") or []),
            }
            for item in resume.get("education") or []
            if isinstance(item, dict)
        ],
        "certifications": [
            str(item or "").strip()
            for item in resume.get("certifications") or []
            if str(item or "").strip()
        ],
    }


def _carry_over(rich: list[dict[str, Any]], key_fields: tuple[str, ...], keep: tuple[str, ...]) -> dict[tuple, dict]:

    index: dict[tuple, dict] = {}
    for item in rich:
        if not isinstance(item, dict):
            continue
        identity = tuple(str(item.get(field) or "").strip().lower() for field in key_fields)
        if any(identity) and identity not in index:
            index[identity] = {field: item.get(field) for field in keep}
    return index


def merge_parsed_into(resume: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any]:

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    merged = dict(resume)
    merged["name"] = (parsed.get("candidate") or {}).get("name") or resume.get("name") or ""

    experience_extras = _carry_over(
        resume.get("experience") or [], ("title", "company"), ("location", "subtitle")
    )
    merged["experience"] = [
        {
            "title": item.get("title") or "",
            "company": item.get("company") or "",
            "dates": item.get("dates") or "",
            "bullets": list(item.get("highlights") or []),
            **experience_extras.get(
                (str(item.get("title") or "").strip().lower(), str(item.get("company") or "").strip().lower()),
                {},
            ),
        }
        for item in parsed.get("experience") or []
    ]

    education_extras = _carry_over(
        resume.get("education") or [], ("degree", "school"), ("location",)
    )
    merged["education"] = [
        {
            "degree": item.get("degree") or "",
            "school": item.get("school") or "",
            "dates": item.get("dates") or "",
            "bullets": list(item.get("highlights") or []),
            **education_extras.get(
                (str(item.get("degree") or "").strip().lower(), str(item.get("school") or "").strip().lower()),
                {},
            ),
        }
        for item in parsed.get("education") or []
    ]

    merged["certifications"] = list(parsed.get("certifications") or [])

    heading = "Projects"
    project_extras: dict[tuple, dict] = {}
    for section in resume.get("additional_sections") or []:
        if isinstance(section, dict) and section.get("items"):
            heading = section.get("heading") or heading
            project_extras = _carry_over(section.get("items") or [], ("title",), ("subtitle",))
            break
    project_items = [
        {
            "title": item.get("name") or "",
            "dates": item.get("dates") or "",
            "bullets": list(item.get("highlights") or []),
            **project_extras.get((str(item.get("name") or "").strip().lower(),), {}),
        }
        for item in parsed.get("projects") or []
    ]
    merged["additional_sections"] = (
        [{"heading": heading, "items": project_items}] if project_items else []
    )

    # SKILL GROUPS SURVIVE A SKILL EDIT THAT DID NOT TOUCH THEM. `set_resume_skills`
    # speaks a flat list, so the only honest reading of a flat list that differs
    # from the document's is "the grouping is gone too".
    incoming = [str(skill or "").strip() for skill in parsed.get("skills") or []]
    incoming = [skill for skill in incoming if skill]
    current = project_to_parsed(resume)["skills"]
    if incoming != current:
        merged["skills"] = [{"label": "", "items": incoming}] if incoming else []

    return normalize_resume_for_latex(merged)


def _clean_layout(layout: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "section_order": [
            str(key) for key in (layout or {}).get("section_order") or [] if str(key or "").strip()
        ],
        "hidden_sections": [
            str(key) for key in (layout or {}).get("hidden_sections") or [] if str(key or "").strip()
        ],
    }


def _persist_document(
    db: Session,
    document: ResumeDocument,
    resume: dict[str, Any],
    layout: dict[str, Any],
    previous: dict[str, Any] | None = None,
) -> None:

    from app.services.resumes.resume_render import render_document_text

    document.structured = resume
    document.layout = layout
    # THE ROWS KEEP A HIDDEN SECTION, the text does not. Hiding is a statement
    # about the DOCUMENT — "not on my resume" — and `source_text` is the
    # document as far as the writer is concerned, so a hidden section must not
    # reach it or hiding would be the silent no-op reordering used to be. The
    # rows are not the document; they are what skill matching scores on, and a
    # certification stays true about the person whether or not they print it.
    # Dropping it there would quietly narrow their matches as a side effect of
    # a layout choice.
    projected = project_to_parsed(resume)
    if previous is None or projected != project_to_parsed(previous):
        _write_parsed_rows(db, document, projected)
    else:
        # The rows are already exactly this. `candidate_name` still has to be
        # set, because `_write_parsed_rows` owns it and it is the one field of
        # the projection that lives on the document rather than in a row.
        candidate = projected.get("candidate")
        document.candidate_name = str(
            (candidate or {}).get("name") or "" if isinstance(candidate, dict) else ""
        )
    document.source_text = render_document_text(
        resume, layout.get("section_order"), layout.get("hidden_sections")
    )
    db.flush()


def load_base_resume(db: Session, user_id: int) -> dict[str, Any]:

    document = current_resume_document(db, user_id)
    if document is None:
        return {"resume": None, "layout": _clean_layout(None), "can_undo": False, "needs_import": False}
    if isinstance(document.structured, dict) and document.structured:
        resume = document.structured
        needs_import = False
    else:
        resume = _document_from_parsed(load_parsed_resume(db, user_id))
        # The rows never held a summary or a contact line, so an account that
        # has only ever uploaded still has content sitting unparsed in
        # `source_text`. Say so rather than presenting the floor as the resume.
        needs_import = bool((document.source_text or "").strip())
    return {
        "resume": resume,
        "layout": _clean_layout(document.layout),
        "can_undo": bool(document.previous_snapshot),
        "needs_import": needs_import,
    }


def _removes_content(before: dict[str, Any], after: dict[str, Any]) -> bool:

    def census(resume: dict[str, Any]) -> tuple[int, ...]:
        return (
            len(resume.get("experience") or []),
            len(resume.get("education") or []),
            len(resume.get("certifications") or []),
            len(resume.get("skills") or []),
            sum(len(section.get("items") or []) for section in resume.get("additional_sections") or []),
            len(resume.get("extra_sections") or []),
            sum(len(section.get("items") or []) for section in resume.get("extra_sections") or []),
        )

    return any(now < was for was, now in zip(census(before), census(after)))


def save_base_resume(
    db: Session,
    user_id: int,
    resume: dict[str, Any],
    layout: dict[str, Any] | None = None,
    *,
    create: bool = False,
) -> dict[str, Any]:

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    document = current_resume_document(db, user_id)
    if document is None:
        if not create:
            raise ValueError("There is no resume to edit yet.")
        document = ResumeDocument(user_id=user_id, candidate_name="", source_text="")
        db.add(document)
        db.flush()
    canonical = normalize_resume_for_latex(resume or {})
    before = load_base_resume(db, user_id)["resume"] or {}
    if _removes_content(before, canonical):
        snapshot_resume(db, user_id, "edited the resume")
    _persist_document(db, document, canonical, _clean_layout(layout), previous=before)
    return load_base_resume(db, user_id)
