

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models.tables import User
from app.services.llm import STRICT_JSON

DOCUMENT_SCHEMA = (
    '{"name":"","contact":{"email":"","phone":"","location":"","links":[""]},"summary":"",'
    '"skills_section_title":"","skills":[{"label":"","items":[""]}],'
    '"experience":[{"title":"","company":"","location":"","dates":"","subtitle":"","bullets":[""]}],'
    '"education":[{"degree":"","school":"","location":"","dates":"","bullets":[""]}],'
    '"certifications":[""],'
    '"projects":{"heading":"","items":[{"title":"","subtitle":"","dates":"","bullets":[""]}]},'
    '"extra_sections":[{"title":"","items":[{"heading":"","subheading":"","dates":"","bullets":[""]}]}],'
    '"section_order":[""]}'
)

DOCUMENT_INSTRUCTIONS = (
    "You are transcribing a resume into a structured document. Reproduce what the resume says — "
    "do not tailor, summarise, reword, reorder, or improve anything.\n"
    "name / contact: the person's name, then a contact object with four SEPARATE fields — "
    "email (the email address), phone (the phone number), location (the city or region, not the full "
    "street address), and links (any URLs: portfolio, LinkedIn, personal site). Leave any field empty "
    "rather than guessing or merging two details into one field.\n"
    "summary: the opening profile or summary paragraph if the resume has one, in its own words. Empty string if it "
    "has none — never write one.\n"
    "skills_section_title: the heading the resume gives its skills section, e.g. \"Technical Skills\". "
    "skills: the groups as the resume groups them — label is the group's name (\"Languages\"), items are its "
    "entries. One group with an empty label if the resume lists skills ungrouped.\n"
    "experience: every role, in the resume's order, with all of its bullets in the resume's own wording. "
    "location is the place of work; subtitle is any second line the entry carries (a team, a promotion track).\n"
    "education / certifications / projects: likewise, only what is there.\n"
    "extra_sections: any section that is NOT summary, skills, experience, education, certifications or projects — "
    "publications, volunteering, awards, languages, speaking. Keep the resume's own heading as title.\n"
    "section_order: the section headings in the order the resume prints them.\n"
    "Never invent a section, a date, a metric or an employer. Leave a field empty rather than guessing."
)

#: A resume long enough to be worth an LLM pass. Below this the text is a stub
#: (a failed extraction, a paste of one line) and the four flat types lose
#: nothing worth a call.
MIN_IMPORT_CHARS = 200


def parse_resume_document(text: str, config: dict[str, Any] | None = None) -> dict[str, Any]:

    from app.services.career_tools import call_json
    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    parsed = call_json(
        "ResumeDocumentAgent",
        f"""{STRICT_JSON}
{DOCUMENT_INSTRUCTIONS}
Schema:
{DOCUMENT_SCHEMA}

resume:
{text}""",
        config,
        max_tokens=30000,
        task="resume_parsing",
    )
    return normalize_resume_for_latex(parsed)


def import_document(db: Session, user: User, config: dict[str, Any] | None = None) -> dict[str, Any]:

    from app.services.resumes.normalized_storage import (
        _clean_layout,
        _document_from_parsed,
        _persist_document,
        current_resume_document,
        load_base_resume,
        load_parsed_resume,
    )

    document = current_resume_document(db, user.id)
    if document is None:
        raise ValueError("There is no resume to import yet.")
    text = (document.source_text or "").strip()
    if len(text) < MIN_IMPORT_CHARS:
        # Nothing better than the rows to read. Persist the widened rows so the
        # editor stops asking, rather than retrying a call that cannot help.
        resume = _document_from_parsed(load_parsed_resume(db, user.id))
        _persist_document(db, document, resume, _clean_layout(document.layout))
        db.commit()
        return load_base_resume(db, user.id)

    # RELEASE THE CONNECTION BEFORE THE PARSE CALL. `parse_resume_document` is a
    # model call (seconds); holding the request's pooled connection across it is
    # a connection out of the web tier's pool per waiting request. The writes
    # below re-acquire.
    from app.db import release_connection

    release_connection(db)
    resume = parse_resume_document(text, config)
    # A parse that came back with no roles AND no education has failed, whatever
    # it returned. Falling back to the rows is worse than nothing only if it
    # overwrites something better, and by definition there is nothing better.
    if not resume.get("experience") and not resume.get("education"):
        resume = _document_from_parsed(load_parsed_resume(db, user.id))
    # THE UPLOAD TEXT IS NOT REPLACED HERE. `_persist_document` re-renders
    # `source_text` from the document, and that rendering is what tailoring
    # reads from now on — which is only safe because this function's whole job
    # is making the document say everything the text said.
    _persist_document(db, document, resume, _clean_layout(document.layout))
    db.commit()
    return load_base_resume(db, user.id)
