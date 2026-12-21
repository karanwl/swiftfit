from __future__ import annotations
import logging
import concurrent.futures
import hashlib
import math
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any
from fastapi import HTTPException
from sqlalchemy import delete, desc, func, select
from sqlalchemy.orm import Session, joinedload, load_only, object_session, undefer
from app.services.runs import work_queue
from app.core.secrets import (
    decrypt_config_secrets,
    encrypt_config_secrets,
    unmask_config_secrets,
)
from app.db import SessionLocal
from app.models.tables import (AgentRun, Application, CareerProfile, JobPosting, JobRecord, User, UserSettings)
from app.services.resumes.resume_risks import (
    detect_resume_risks,
    merge_resume_risks,
    resume_risk_notes_text,
    save_resume_risk_note,
    unexplained_resume_risks,
)
from app.services.resumes.normalized_storage import load_resume_risks, replace_resume_risks, store_parsed_resume
from app.services.llm import STRICT_JSON
from app.services.llm_config import call_json, clean_llm_config, merged_llm_config, trace_debug
from app.services.applications.tailoring import (JobLinkUnreadable, _job_semantic_match, _read_the_page, hydrate_agent_result, start_tailoring_for_job, start_tailoring_for_jobs, start_tailoring_for_link, start_tailoring_for_manual_jd)

logger = logging.getLogger(__name__)

RESUME_PARSE_SCHEMA = (
    '{"candidate":{"name":""},'
    '"skills":[""],'
    '"experience":[{"title":"","company":"","dates":"","highlights":[]}],'
    '"projects":[{"name":"","highlights":[]}],'
    '"education":[{"degree":"","school":"","dates":""}],'
    '"certifications":[]}'
)

RESUME_PARSE_INSTRUCTIONS = (
    "You are a resume parser. Extract facts from the resume exactly as it states them; do not tailor, improve, or embellish.\n"
    "skills: the resume's explicit or clearly demonstrated hard skills, tools, and technologies, as plain strings, max 30.\n"
    "experience: every role, in the resume's own order. highlights: 2-4 short factual lines per role in the resume's own "
    "wording (condensed is fine, never strengthened), keeping its real numbers.\n"
    "projects: only projects actually in the resume, max 2 highlights each.\n"
    "certifications: real certifications/licenses only, as named in the resume.\n"
    "Never invent tools, metrics, dates, or outcomes. Keep every string short; never copy long paragraphs."
)


def structured_profile_data(profile: CareerProfile | None) -> dict[str, Any] | None:
    if not profile:
        return None
    # Read once and reused by both keys below.
    resume_risks = load_resume_risks(profile)
    return {
        "resume_risks": resume_risks,
        "resume_risks_to_explain": unexplained_resume_risks(resume_risks),
        "updated_at": profile.updated_at.isoformat() if profile.updated_at else "",
    }

def serialize_profile(profile: CareerProfile | None) -> dict[str, Any] | None:

    return structured_profile_data(profile)

def parse_resume(db: Session, user: User, resume_text: str, config: dict[str, Any]) -> dict[str, Any]:

    if not resume_text or len(resume_text.strip()) < 80:
        raise HTTPException(status_code=400, detail="Paste or upload a resume with enough detail first.")
    trace_debug("career.parse_resume.start user_id=%s resume_chars=%s", user.id, len(resume_text or ""))
    parsed = call_json(
        "ResumeParserAgent",
        f"""{STRICT_JSON}
{RESUME_PARSE_INSTRUCTIONS}
Schema:
{RESUME_PARSE_SCHEMA}

resume:
{resume_text}""",
        config,
        max_tokens=30000,
        task="resume_parsing",
    )
    settings = db.get(UserSettings, user.id)
    if not settings:
        settings = UserSettings(user_id=user.id, llm_config=encrypt_config_secrets(clean_llm_config(config)))
        db.add(settings)
    else:
        if config:
            existing_plain = decrypt_config_secrets(settings.llm_config or {})
            incoming = clean_llm_config(unmask_config_secrets(config, existing_plain))
            settings.llm_config = encrypt_config_secrets({**existing_plain, **incoming})

    profile = db.get(CareerProfile, user.id)
    if not profile:
        profile = CareerProfile(user_id=user.id)
        db.add(profile)
    store_parsed_resume(db, user.id, parsed, resume_text)
    profile.resume_parsed_at = datetime.now(timezone.utc)
    risks = merge_resume_risks(load_resume_risks(profile), detect_resume_risks(parsed))
    replace_resume_risks(profile, risks)
    db.commit()
    trace_debug("career.parse_resume.done user_id=%s", user.id)
    return {
        "profile": serialize_profile(profile),
        "resume_risks_to_explain": unexplained_resume_risks(load_resume_risks(profile)),
    }


def _job_fit_fp(job: Any) -> str:
    return str(getattr(job, "fit_fp", "") or "")


def _score_sort_key(job: JobRecord) -> float:
    score = _job_semantic_match(job)
    return score if score is not None else -1.0


