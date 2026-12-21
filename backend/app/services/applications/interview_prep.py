

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.services.resumes.normalized_storage import current_resume_text

from app.db import SessionLocal
from app.services.resumes.normalized_storage import load_resume_risks
from app.services.runs import run_lanes
from app.models.tables import (FINAL_RESUME_ARTIFACT, AgentArtifact, AgentRun, Application, InterviewPrep, JobRecord, User)

logger = logging.getLogger(__name__)

INTERVIEW_PREP_KIND = "interview_prep"

INTERVIEW_PREP_SCHEMA = (
    '{"prep":{'
    '"summary":"",'
    '"pitch":{"text":"","beats":[""]},'
    '"flash_cards":[{"front":"","back":"","kind":""}],'
    '"likely_questions":[{"question":"","why_expect":"","answer_outline":""}],'
    '"star_stories":[{"title":"","prompt_examples":[""],"situation":"","task":"","action":"","result":""}],'
    '"gaps_to_defend":[{"gap":"","question":"","strategy":""}],'
    '"technical_topics":[{"topic":"","why":"","review_points":[""]}],'
    '"quiz":[{"question":"","options":[""],"answer_index":0,"explanation":""}],'
    '"questions_to_ask":[{"question":"","why":""}]'
    "}}"
)

FLASH_CARD_KINDS = {"behavioral", "resume", "technical", "role"}

_PACK_LIST_CAPS = {
    "flash_cards": 20,
    "likely_questions": 12,
    "star_stories": 6,
    "gaps_to_defend": 6,
    "technical_topics": 10,
    "quiz": 10,
    "questions_to_ask": 8,
}


def build_interview_prep_prompt(
    resume_text: str,
    job_description: str,
    company: str = "",
    role_title: str = "",
    fit_reason: str = "",
    risk_notes: str = "",
) -> tuple[str, str]:

    fit_block = f"\nfit_assessment (an earlier screen's view of this match — context, not gospel):\n{fit_reason.strip()}\n" if fit_reason.strip() else ""
    risk_block = (
        "\ncandidate_history_notes (the candidate's own explanations for gaps/short stints — use them verbatim as the "
        f"honest basis for any related answer):\n{risk_notes.strip()}\n"
        if risk_notes.strip()
        else ""
    )
    stable_prefix = f"""You are an elite interview coach preparing ONE candidate for ONE specific interview. The resume below is the exact document the interviewer is holding; the job description follows. Build a thorough, practical preparation pack.

RULES:
- GROUNDED: every suggested answer, story, and card is built ONLY from what the resume actually states. Never invent projects, tools, metrics, employers, or responsibilities. Prep that coaches the candidate into claims their resume can't back gets them caught in the interview.
- SPECIFIC: name the real systems, numbers, and situations from the resume — a card that says "discuss your automation experience" is filler; "Walk through how you automated the fleet-utilization reports and what the 4-hours-saved figure came from" is prep.
- READ THE FORMAT FIRST (silently): from the posting, infer what this interview will actually test — a deep technical screen, a behavioral loop, a case/analytical exercise, or a mix — and weight every module toward that. A hands-on SQL role gets more technical drills; a stakeholder-heavy role gets more behavioral and STAR weight.
- INTERVIEWER'S CHAIR: derive likely_questions from what THIS posting emphasizes and what a skeptical interviewer would probe on this exact resume. Order them by how likely they are to be asked; make the LAST TWO the hardest fair questions this candidate could face (the ones they'd rather not get), each still with a grounded plan.
- EVERY NUMBER GETS PROBED: for each metric the resume claims, include one flash card drilling exactly where that number came from and how it was measured — interviewers test claimed numbers first.
- GAPS ARE DEFENDED, NOT DENIED: where the posting demands something the resume doesn't show, create a gaps_to_defend entry with the honest bridge (adjacent experience, learning plan, transferable evidence) — never a fabricated claim.
- pitch: the 60-90 second answer to "tell me about yourself", written to be SPOKEN, first person, natural: identity in the posting's frame, the one or two proof points most relevant here with their real numbers, and why this role is the logical next step. beats lists its 3-4 building blocks so the candidate can rebuild it in their own words. No resume-speak, no "I am a results-driven...".
- flash_cards (12-16): front = a question or prompt to drill; back = the strong, specific answer in 2-4 sentences. kind labels each card "behavioral", "resume", "technical", or "role" (company/role-specific) — cover all four kinds.
- likely_questions (8-10): each with why_expect (one line tying it to the posting or resume) and answer_outline (3-5 beats that NAME the exact resume item to anchor on — "lead with the fleet-utilization automation", not "mention relevant experience").
- star_stories (4-6): mine the resume's strongest bullets into full STAR stories; the result beat lands the bullet's own metric; prompt_examples lists 2-3 behavioral questions each story answers.
- technical_topics (5-8): concepts/tools THIS posting will test, each with why it matters here and 3-5 concrete review_points a candidate can check themselves against.
- quiz (6-8): multiple-choice self-checks on the role's technical/domain substance (4 options each, answer_index 0-based, one-line explanation). Distractors must be plausible answers a shaky candidate would pick — never joke options, never "all of the above". Test understanding, not trivia.
- questions_to_ask (4-6): sharp questions that show research and seniority; why explains the signal each sends.
- summary: 2-3 sentences on what this interview will center on and the candidate's strongest line of attack.
- Plain, natural language throughout; no em-dashes; no filler.

Return ONLY this JSON, nothing else:
{INTERVIEW_PREP_SCHEMA}

resume (the final tailored version the interviewer has):
{resume_text or "(not provided)"}
{risk_block}"""
    variable_suffix = f"""

job_context:
Company: {company or "(not provided)"}
Role: {role_title or "(not provided)"}
{fit_block}
job_description:
{job_description or "(not provided)"}"""
    return stable_prefix, variable_suffix


def _run_artifact(db: Session, run_id: str, name: str) -> dict[str, Any] | None:
    artifact = db.scalar(
        select(AgentArtifact).where(AgentArtifact.run_id == run_id, AgentArtifact.name == name)
    )
    return artifact.data if artifact and isinstance(artifact.data, dict) else None


def _resume_text_for_prep(db: Session, user_id: int, application: Application) -> tuple[str, str]:

    canonical_latex = str(application.resume_latex or "")
    if len(canonical_latex.strip()) >= 80:
        return canonical_latex, "tailored_edited" if application.manual_latex_saved else "tailored"
    if application.tailored_run_id:
        run = db.get(AgentRun, application.tailored_run_id)
        result = run.result if run and isinstance(run.result, dict) else {}
        if application.manual_latex_saved:
            latex_artifact = _run_artifact(db, application.tailored_run_id, "resume_latex") or {}
            latex = str(latex_artifact.get("text") or result.get("latex") or "")
            if len(latex.strip()) >= 80:
                return latex, "tailored_edited"
        final_artifact = _run_artifact(db, application.tailored_run_id, FINAL_RESUME_ARTIFACT)
        if final_artifact:
            return json.dumps(final_artifact, separators=(",", ":")), "tailored"
        resume = result.get("resume")
        if isinstance(resume, dict) and resume:
            return json.dumps(resume, separators=(",", ":")), "tailored"
        latex = str(result.get("latex") or "")
        if len(latex.strip()) >= 80:
            return latex, "tailored"
    return current_resume_text(db, user_id), "base"


def _clean_str(value: Any, cap: int = 2000) -> str:
    return str(value or "").strip()[:cap]


def _normalize_pack(raw: Any) -> dict[str, Any] | None:

    prep = raw.get("prep") if isinstance(raw, dict) else None
    if not isinstance(prep, dict):
        prep = raw if isinstance(raw, dict) else None
    if not isinstance(prep, dict):
        return None
    pack: dict[str, Any] = {"summary": _clean_str(prep.get("summary"), 600)}

    def rows(key: str, fields: dict[str, int], required: tuple[str, ...]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in (prep.get(key) or [])[: _PACK_LIST_CAPS[key]]:
            if not isinstance(item, dict):
                continue
            row = {name: _clean_str(item.get(name), cap) for name, cap in fields.items()}
            if all(row.get(name) for name in required):
                out.append(row)
        return out

    pitch = prep.get("pitch") if isinstance(prep.get("pitch"), dict) else {}
    pitch_text = _clean_str(pitch.get("text"), 1600)
    if pitch_text:
        pack["pitch"] = {
            "text": pitch_text,
            "beats": [_clean_str(b, 300) for b in (pitch.get("beats") or []) if _clean_str(b, 300)][:6],
        }
    cards = []
    for item in (prep.get("flash_cards") or [])[: _PACK_LIST_CAPS["flash_cards"]]:
        if not isinstance(item, dict):
            continue
        card = {"front": _clean_str(item.get("front"), 400), "back": _clean_str(item.get("back"), 1200)}
        kind = _clean_str(item.get("kind"), 20).lower()
        card["kind"] = kind if kind in FLASH_CARD_KINDS else ""
        if card["front"] and card["back"]:
            cards.append(card)
    pack["flash_cards"] = cards
    pack["likely_questions"] = rows(
        "likely_questions", {"question": 400, "why_expect": 400, "answer_outline": 1600}, ("question", "answer_outline")
    )
    stories = []
    for item in (prep.get("star_stories") or [])[: _PACK_LIST_CAPS["star_stories"]]:
        if not isinstance(item, dict):
            continue
        story = {name: _clean_str(item.get(name), 900) for name in ("title", "situation", "task", "action", "result")}
        story["prompt_examples"] = [
            _clean_str(p, 300) for p in (item.get("prompt_examples") or []) if _clean_str(p, 300)
        ][:4]
        if story["title"] and story["action"] and story["result"]:
            stories.append(story)
    pack["star_stories"] = stories
    pack["gaps_to_defend"] = rows(
        "gaps_to_defend", {"gap": 400, "question": 400, "strategy": 1200}, ("gap", "strategy")
    )
    topics = []
    for item in (prep.get("technical_topics") or [])[: _PACK_LIST_CAPS["technical_topics"]]:
        if not isinstance(item, dict):
            continue
        topic = {"topic": _clean_str(item.get("topic"), 300), "why": _clean_str(item.get("why"), 500)}
        topic["review_points"] = [
            _clean_str(p, 400) for p in (item.get("review_points") or []) if _clean_str(p, 400)
        ][:6]
        if topic["topic"]:
            topics.append(topic)
    pack["technical_topics"] = topics
    quiz = []
    for item in (prep.get("quiz") or [])[: _PACK_LIST_CAPS["quiz"]]:
        if not isinstance(item, dict):
            continue
        options = [_clean_str(o, 300) for o in (item.get("options") or []) if _clean_str(o, 300)][:6]
        try:
            answer_index = int(item.get("answer_index"))
        except (TypeError, ValueError):
            continue
        question = _clean_str(item.get("question"), 500)
        if question and len(options) >= 2 and 0 <= answer_index < len(options):
            quiz.append(
                {
                    "question": question,
                    "options": options,
                    "answer_index": answer_index,
                    "explanation": _clean_str(item.get("explanation"), 600),
                }
            )
    pack["quiz"] = quiz
    pack["questions_to_ask"] = rows("questions_to_ask", {"question": 400, "why": 500}, ("question",))

    if not pack["flash_cards"] and not pack["likely_questions"]:
        return None
    return pack


def save_prep_progress(db: Session, user: User, application_id: str, progress: dict[str, Any]) -> dict[str, Any]:

    prep = get_interview_prep(db, user, application_id)
    if not prep or not isinstance(prep.pack, dict):
        raise HTTPException(status_code=404, detail="No preparation pack to save progress against.")
    pack = dict(prep.pack)
    quiz = pack.get("quiz") or []
    cards = pack.get("flash_cards") or []

    stored: dict[str, Any] = dict(pack.get("study_progress") or {})
    incoming_quiz = progress.get("quiz") if isinstance(progress.get("quiz"), dict) else {}
    quiz_state: dict[str, Any] = dict(stored.get("quiz") or {})
    for key, entry in incoming_quiz.items():
        try:
            question_index = int(key)
            picked = int(entry.get("picked"))
        except (TypeError, ValueError, AttributeError):
            continue
        if not (0 <= question_index < len(quiz)):
            continue
        options = quiz[question_index].get("options") or []
        if not (0 <= picked < len(options)):
            continue
        quiz_state[str(question_index)] = {
            "picked": picked,
            "correct": picked == quiz[question_index].get("answer_index"),
        }
    known_cards = stored.get("known_cards") or []
    if isinstance(progress.get("known_cards"), list):
        known_cards = sorted(
            {
                int(index)
                for index in progress["known_cards"]
                if isinstance(index, (int, float, str)) and str(index).lstrip("-").isdigit()
                and 0 <= int(index) < len(cards)
            }
        )
    pack["study_progress"] = {
        "quiz": quiz_state,
        "known_cards": known_cards,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    prep.pack = pack
    db.commit()
    return pack["study_progress"]


def get_interview_prep(db: Session, user: User, application_id: str) -> InterviewPrep | None:

    return db.scalar(
        select(InterviewPrep).where(
            InterviewPrep.user_id == user.id, InterviewPrep.application_id == application_id
        )
    )


def interview_prep_application_ids(db: Session, user_id: int, application_ids: list[str]) -> set[str]:

    if not application_ids:
        return set()
    return set(
        db.scalars(
            select(InterviewPrep.application_id).where(
                InterviewPrep.user_id == user_id, InterviewPrep.application_id.in_(application_ids)
            )
        ).all()
    )


def start_interview_prep(db: Session, user: User, application_id: str, config: dict[str, Any]) -> dict[str, Any]:

    application = db.get(Application, application_id)
    if not application or application.user_id != user.id:
        raise HTTPException(status_code=404, detail="Application not found")
    job = db.get(JobRecord, application.job_id) if application.job_id else None
    if not job or len((job.description or "").strip()) < 80:
        raise HTTPException(
            status_code=400,
            detail="This job has no stored description to prepare from — fetch or paste its JD first.",
        )

    existing = db.scalars(
        select(AgentRun).where(
            AgentRun.user_id == user.id,
            AgentRun.kind == INTERVIEW_PREP_KIND,
            AgentRun.status.in_(["queued", "running"]),
        )
    ).all()
    for run in existing:
        if (run.input or {}).get("application_id") == application_id:
            return {"prep_started": False, "run_id": run.id, "message": "Preparation is already being generated."}

    run = AgentRun(
        id=uuid.uuid4().hex,
        user_id=user.id,
        status="queued",
        kind=INTERVIEW_PREP_KIND,
        company=job.company or "",
        role_title=job.title or "Interview preparation",
        job_url=job.url or "",
        input={"kind": INTERVIEW_PREP_KIND, "application_id": application_id, "job_id": job.id},
        deadline_at=run_lanes.deadline_at_for(INTERVIEW_PREP_KIND),
        # One live prep per application, enforced by the database: the check
        # above is a read followed by a write with a multi-second gap, and two
        # tabs land in it routinely. The unique index on (user_id, key) makes
        # the second insert fail here instead of minting a duplicate run that
        # then fails on the InterviewPrep unique constraint mid-handler.
        idempotency_key=f"interview_prep:{application_id}",
    )
    db.add(run)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(AgentRun).where(
                AgentRun.user_id == user.id,
                AgentRun.kind == INTERVIEW_PREP_KIND,
                AgentRun.idempotency_key == f"interview_prep:{application_id}",
            )
        )
        if existing is None:
            raise
        logger.info("interview_prep.raced user_id=%s run_id=%s", user.id, existing.id)
        return {"prep_started": False, "run_id": existing.id, "message": "Preparation is already being generated."}
    # A queued row, not a thread. A worker claims it (app/worker.py); the
    # frontend polls the same status endpoint either way, so nothing about the
    # client contract changes except that "queued" is now a status it can see.
    return {"prep_started": True, "run_id": run.id}


def _set_run(run_id: str, *, status: str | None = None, result: dict[str, Any] | None = None, error: str | None = None) -> None:
    with SessionLocal() as session:
        run = session.get(AgentRun, run_id)
        if not run:
            return
        if status is not None:
            run.status = status
        if result is not None:
            run.result = result
        if error is not None:
            run.error = error
        session.commit()


def run_interview_prep_in_background(run_id: str, user_id: int, application_id: str, config: dict[str, Any]) -> None:

    from app.services.career_tools import call_json, extract_signal_text, resume_risk_notes_text
    from app.models.tables import CareerProfile

    db = SessionLocal()
    try:
        if db.scalar(select(AgentRun.status).where(AgentRun.id == run_id)) == "cancelled":
            return
        _set_run(run_id, status="running")
        application = db.get(Application, application_id)
        job = db.get(JobRecord, application.job_id) if application and application.job_id else None
        if not application or not job:
            _set_run(run_id, status="failed", error="Application or job no longer exists.")
            return
        resume_text, resume_source = _resume_text_for_prep(db, user_id, application)
        if len(resume_text.strip()) < 80:
            _set_run(run_id, status="failed", error="No resume on file to prepare from — save a base resume first.")
            return
        profile = db.get(CareerProfile, user_id)
        risk_notes = resume_risk_notes_text(load_resume_risks(profile)) if profile else ""
        stable_prefix, variable_suffix = build_interview_prep_prompt(
            resume_text,
            extract_signal_text(job.description or "", max_chars=20000),
            job.company or "",
            job.title or "",
            fit_reason=(job.fit_reason or "") if job.fit else "",
            risk_notes=risk_notes,
        )
        raw = call_json(
            "InterviewCoach",
            config=config,
            max_tokens=20000,
            task="interview_prep",
            stable_prefix=stable_prefix,
            variable_suffix=variable_suffix,
            cache_key=f"interview-prep-{user_id}",
        )
        pack = _normalize_pack(raw)
        if not pack:
            _set_run(run_id, status="failed", error="The model returned an unusable pack — try again.")
            return
        pack["resume_source"] = resume_source
        pack["generated_at"] = datetime.now(timezone.utc).isoformat()

        prep = db.scalar(select(InterviewPrep).where(InterviewPrep.application_id == application_id))
        if not prep:
            prep = InterviewPrep(user_id=user_id, application_id=application_id, job_id=job.id)
            db.add(prep)
        prep.job_id = job.id
        prep.pack = pack
        db.commit()
        module_counts = {key: len(pack.get(key) or []) for key in _PACK_LIST_CAPS}
        _set_run(run_id, status="completed", result={"kind": INTERVIEW_PREP_KIND, "application_id": application_id, "modules": module_counts})
        logger.info("interview_prep.completed user_id=%s application_id=%s modules=%s", user_id, application_id, module_counts)
    except Exception as exc:
        logger.exception("interview_prep.failed run_id=%s", run_id)
        _set_run(run_id, status="failed", error=str(exc) or "Interview prep generation failed")
    finally:
        try:
            db.close()
        except Exception:
            logger.warning("interview_prep.db_close_failed run_id=%s")
