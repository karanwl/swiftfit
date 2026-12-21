"""The person's whole job search, as one ZIP they can open without us.

WHAT QUESTION THIS ANSWERS. "Which resume did I send for that job, what did the
posting say, and where did it stand?" `jobs.csv` is the index that answers it:
one row per job, each pointing at that job's folder, its tailored resume, the
job description the run was given, and the base resume the run started from.

THE SNAPSHOT IS THE TRUTH, NOT THE LIVE ROW. A run records the job description
and the base resume it was handed (`AgentRun.input`). The posting row is shared
and can change afterwards, and the base resume is edited all the time, so the
export reads the run's own copy and says whether the base resume has moved on
since (`base_resume_is_current`).

WHAT IS NEVER EXPORTED: password hash, provider API keys (`llm_config`),
assistant/partner/extension tokens, telemetry, auto-apply credentials.

A FILE THAT CANNOT BE RENDERED NEVER FAILS THE EXPORT. It is skipped, and the
skip is listed in README.txt and `data.json["skipped"]`, so a person can see
what is missing instead of discovering it later.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import re
import tempfile
import unicodedata
import queue
import threading
import zipfile
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.base import FINAL_RESUME_ARTIFACT
from app.models.tables import (
    AgentArtifact,
    AgentRun,
    Application,
    InterviewPrep,
    JobRecord,
    ResumeDocument,
    TailoringPromptPreset,
    User,
    UserSettings,
)
from app.services.applications.export import _iso
from app.services.resumes import resume_shape

logger = logging.getLogger(__name__)

EXPORT_VERSION = 2
#: Runs read at a time. Small on purpose: the memory a run costs is its `result`.
RUN_BATCH = 8
RENDERABLE_KINDS = ("tailoring", "tailoring_external", "resume_import")
ROOT = "swiftfit-export"

CSV_COLUMNS = [
    "ref", "company", "role", "location", "remote", "salary", "job_url", "source",
    "stage", "added_on", "tailoring_started_on", "applied_on", "applied_source",
    "tailoring_run_id", "run_status", "tailored_resume_file", "base_resume_version",
    "base_resume_is_current", "jd_file", "hand_edited", "resume_length_pages",
    "has_interview_prep", "notes",
]


# ── small helpers ────────────────────────────────────────────────────────────


def _date(value: datetime | None) -> str:
    return value.date().isoformat() if value else ""


def _slug(value: str, limit: int = 40) -> str:
    text = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text[:limit].strip("-") or "untitled"


def _text_hash(text: str) -> str:
    """Six hex characters naming one base resume's exact (trimmed) text."""

    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:6]


def _cell(value: Any) -> str:
    """A CSV cell that a spreadsheet will not run as a formula.

    Job titles and company names come from postings anybody can write, and a
    cell that starts with `=`, `+`, `-` or `@` is evaluated by Excel and Sheets.
    """

    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ")
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t") else text


def _json_bytes(data: Any) -> bytes:
    return json.dumps(data, indent=2, ensure_ascii=False, default=str).encode("utf-8")


def _salary(posting: Any) -> str:
    text = str(getattr(posting, "salary_text", "") or "").strip()
    if text:
        return text
    low, high = getattr(posting, "salary_min_annual", None), getattr(posting, "salary_max_annual", None)
    if low or high:
        currency = getattr(posting, "salary_currency", "") or ""
        span = f"{low or ''}-{high or ''}".strip("-")
        return f"{currency} {span} per year".strip()
    return ""


def _job_facts(job: JobRecord | None) -> dict[str, Any]:
    if job is None:
        return {}
    posting = job.posting
    return {
        "id": job.id,
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "url": job.url,
        "source": job.source,
        "salary": _salary(posting),
        "posted_at": _iso(job.posted_at),
        "posted_at_text": job.posted_at_text,
        "is_remote": getattr(posting, "is_remote", None),
        "work_arrangement": getattr(posting, "work_arrangement", ""),
        "employment_type": getattr(posting, "employment_type", ""),
        "ats_provider": getattr(posting, "ats_provider", ""),
        "application_deadline": _iso(getattr(posting, "application_deadline", None)),
        "description_source": job.description_source,
    }


# ── the export ───────────────────────────────────────────────────────────────


class StreamPipe:
    """An unseekable, bounded sink the ZIP is written into while a response reads
    it out the other side.

    WHY THE ZIP IS STREAMED. Building it takes minutes on the production box (177s
    measured for one account), and the proxy gives up waiting for response HEADERS
    at 120s. Reporting that as "Backend unreachable" while the server carried on
    to a finished archive nobody received is what this replaces: headers go out
    at once and the bytes follow as each job is written. `zipfile` handles an
    unseekable target by writing data descriptors, so no rewind is needed.
    """

    CHUNK = 64 * 1024

    def __init__(self) -> None:
        self._queue: queue.Queue = queue.Queue(maxsize=16)  # bounded: a slow client slows the build
        self._buffer = bytearray()
        self._sent_any = False
        self._cancelled = threading.Event()
        self.first = threading.Event()  # set on the first bytes OR on failure/finish
        self.error: BaseException | None = None

    def write(self, data) -> int:
        if self._cancelled.is_set():
            raise BrokenPipeError("the download was abandoned")
        self._buffer += data
        if len(self._buffer) >= self.CHUNK or not self._sent_any:
            self._flush()
        return len(data)

    def flush(self) -> None:
        return None

    def _flush(self) -> None:
        if not self._buffer:
            return
        block, self._buffer = bytes(self._buffer), bytearray()
        while True:
            if self._cancelled.is_set():
                raise BrokenPipeError("the download was abandoned")
            try:
                self._queue.put(block, timeout=1)
                break
            except queue.Full:
                continue
        self._sent_any = True
        self.first.set()

    def finish(self) -> None:
        self._flush()
        self._put_end(None)

    def fail(self, error: BaseException) -> None:
        self.error = error
        self._put_end(error)

    def _put_end(self, marker: BaseException | None) -> None:
        self.first.set()
        while not self._cancelled.is_set():
            try:
                self._queue.put(marker if marker is not None else _END, timeout=1)
                return
            except queue.Full:
                continue

    def cancel(self) -> None:
        self._cancelled.set()

    def chunks(self):
        while True:
            item = self._queue.get()
            if item is _END:
                return
            if isinstance(item, BaseException):
                raise item
            yield item


_END = object()


def build_export_zip(db: Session, user: User, out: Any = None) -> Any:
    """The ZIP. With no `out`, a temp file (memory only up to a few MB), rewound;
    given a sink (see `StreamPipe`), it is written there and the sink returned."""

    # LAZY: `_renderable_run` lives with the download routes, which are the one
    # place that decides what is renderable (unfinished, hand-edited, legacy).
    # Calling it keeps this export from forming a second opinion.
    from app.api.agent import _renderable_run
    from app.services.resumes.tailoring.rendering.docx_render import render_resume_docx, render_resume_text
    from app.services.resumes.tailoring.rendering.pdf_render import render_resume_pdf

    applications = db.scalars(
        select(Application).where(Application.user_id == user.id).order_by(Application.created_at.asc())
    ).all()
    job_ids = {a.job_id for a in applications if a.job_id}
    jobs = {
        j.id: j
        for j in (
            db.scalars(select(JobRecord).where(JobRecord.user_id == user.id, JobRecord.id.in_(job_ids))).all()
            if job_ids else []
        )
    }
    # LIGHT COLUMNS ONLY, FOR EVERY RUN. A run's `result` is the pipeline's whole
    # working record, hundreds of KB each, and loading them all at once took a
    # 150-job account from a 74 MB process to a 229 MB one (measured) - past what
    # the production box holds, where the process is killed and the proxy reports
    # "Backend unreachable". The heavy columns are read a few runs at a time below.
    run_rows = db.execute(
        select(
            AgentRun.id, AgentRun.kind, AgentRun.status, AgentRun.company, AgentRun.role_title,
            AgentRun.created_at, AgentRun.error,
        ).where(AgentRun.user_id == user.id)
    ).all()
    linked = {a.tailored_run_id for a in applications if a.tailored_run_id}
    wanted = [
        rid for rid in dict.fromkeys(
            a.tailored_run_id for a in applications if a.tailored_run_id and a.status != "skip"
        )
    ]
    position = {rid: i for i, rid in enumerate(wanted)}
    batch: dict[str, tuple[AgentRun, dict | None, str]] = {}

    def fetch(run_id: str) -> tuple[AgentRun | None, dict | None, str]:
        """This run with its final resume and any legacy LaTeX, loaded together
        with the next few runs and released as the walk moves past them."""

        nonlocal batch
        if run_id in batch:
            return batch[run_id]
        for old, _draft, _latex in batch.values():
            db.expunge(old)
        batch = {}
        start = position.get(run_id)
        if start is None:
            return None, None, ""
        ids = wanted[start : start + RUN_BATCH]
        found = db.scalars(select(AgentRun).where(AgentRun.user_id == user.id, AgentRun.id.in_(ids))).all()
        drafts: dict[str, dict] = {}
        latex: dict[str, str] = {}
        for art in db.scalars(
            select(AgentArtifact).where(
                AgentArtifact.run_id.in_(ids), AgentArtifact.name.in_((FINAL_RESUME_ARTIFACT, "resume_latex"))
            )
        ).all():
            if art.name == FINAL_RESUME_ARTIFACT and isinstance(art.data, dict):
                drafts[art.run_id] = art.data
            elif art.name == "resume_latex":
                latex[art.run_id] = str((art.data or {}).get("text") or "")
            db.expunge(art)
        for r in found:
            if r.kind in RENDERABLE_KINDS:
                batch[r.id] = (r, drafts.get(r.id), latex.get(r.id, ""))
            else:
                db.expunge(r)
        return batch.get(run_id, (None, None, ""))

    preps = {p.application_id: p for p in db.scalars(select(InterviewPrep).where(InterviewPrep.user_id == user.id)).all()}
    document = db.scalar(select(ResumeDocument).where(ResumeDocument.user_id == user.id))
    settings_row = db.get(UserSettings, user.id)
    presets = db.scalars(select(TailoringPromptPreset).where(TailoringPromptPreset.user_id == user.id)).all()

    current_text = (document.source_text if document else "") or ""
    current_version = _text_hash(current_text) if current_text.strip() else ""

    streaming = out is not None
    if out is None:
        out = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    skipped: list[dict[str, str]] = []
    base_versions: dict[str, dict[str, Any]] = {}
    csv_rows: list[dict[str, str]] = []
    data_apps: list[dict[str, Any]] = []
    dismissed: list[dict[str, Any]] = []

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:

        def put(path: str, content: bytes | str) -> None:
            z.writestr(f"{ROOT}/{path}", content.encode("utf-8") if isinstance(content, str) else content)

        number = 0
        for app in applications:
            job = jobs.get(app.job_id or "")
            run, draft, legacy = fetch(app.tailored_run_id) if (app.tailored_run_id and app.status != "skip") else (None, None, "")
            facts = _job_facts(job)
            if app.status == "skip":
                dismissed.append({"application_id": app.id, "job": facts, "updated_at": _iso(app.updated_at)})
                continue

            number += 1
            ref = f"{number:03d}_{_slug(facts.get('company', ''), 24)}_{_slug(facts.get('title', ''), 40)}"
            folder = f"jobs/{ref}"
            run_input = (run.input if run and isinstance(run.input, dict) else {}) or {}

            # The JD the run was given; the live posting only when no run exists.
            jd = str(run_input.get("job_description") or "").strip() or str((job.description if job else "") or "").strip()
            jd_file = ""
            if jd:
                jd_file = f"{folder}/job_description.txt"
                put(jd_file, jd)
            put(f"{folder}/job.json", _json_bytes(facts))

            base_text = str(run_input.get("base_resume") or "")
            version = ""
            if base_text.strip():
                version = f"base-{_text_hash(base_text)}"
                entry = base_versions.setdefault(version, {"version": version, "first_used": _iso(run.created_at), "text": base_text.strip(), "jobs": []})
                entry["jobs"].append(ref)

            notes = f"Stage: {app.status}\nNotes: {app.notes or ''}\nReason: {app.reason or ''}\n"
            put(f"{folder}/notes.txt", notes)

            hand_edited = bool(app.manual_latex_saved or ((run.result or {}).get("manual_latex_saved") if run else False))
            resume_file = ""
            if run is not None and run.status == "completed":
                try:
                    structured, layout, _company = _renderable_run(run.id, user, db, draft=draft)
                    name = str(structured.get("name") or "Resume")
                    put(f"{folder}/tailored_resume.pdf", render_resume_pdf(structured, **layout, title=name))
                    put(f"{folder}/tailored_resume.docx", render_resume_docx(structured, **layout))
                    put(
                        f"{folder}/tailored_resume.txt",
                        render_resume_text(
                            structured, section_order=layout.get("section_order"), hidden_sections=layout.get("hidden_sections"),
                        ),
                    )
                    put(f"{folder}/tailored_resume.json", _json_bytes({"resume": structured, "layout": layout}))
                    resume_file = f"{folder}/tailored_resume.pdf"
                except HTTPException as exc:
                    # EXPECTED, and not a failure: the download routes refuse a
                    # hand-edited run or one from before the field editor. The
                    # person gets the saved LaTeX below, and the README says why.
                    logger.info("data_export.not_renderable ref=%s reason=%s", ref, exc.detail)
                except Exception as exc:  # noqa: BLE001 - recorded, never raised
                    skipped.append({"ref": ref, "file": "tailored_resume.pdf/.docx/.txt", "reason": f"{type(exc).__name__}: {exc}"})
                    logger.warning("data_export.render_failed ref=%s", ref, exc_info=True)
            latex = app.resume_latex or legacy
            if latex.strip() and not resume_file:
                put(f"{folder}/tailored_resume.tex", latex)
                resume_file = f"{folder}/tailored_resume.tex"

            prep = preps.get(app.id)
            if prep is not None:
                put(f"{folder}/interview_prep.json", _json_bytes(prep.pack))

            pages = ""
            if run is not None:
                pages = str(resume_shape.max_pages(resume_shape.for_run(run.input, run.result)))

            csv_rows.append({
                "ref": ref,
                "company": facts.get("company", ""),
                "role": facts.get("title", ""),
                "location": facts.get("location", ""),
                "remote": "" if facts.get("is_remote") is None else ("yes" if facts.get("is_remote") else "no"),
                "salary": facts.get("salary", ""),
                "job_url": facts.get("url", ""),
                "source": facts.get("source", ""),
                "stage": app.status,
                "added_on": _date(app.created_at),
                "tailoring_started_on": _date(run.created_at) if run else "",
                # Blank means unknown. Never filled from created_at/updated_at.
                "applied_on": _date(app.submitted_at),
                "applied_source": app.submission_source or "",
                "tailoring_run_id": run.id if run else "",
                "run_status": run.status if run else "",
                "tailored_resume_file": resume_file,
                "base_resume_version": version,
                "base_resume_is_current": ("" if not version or not current_version else ("yes" if version == f"base-{current_version}" else "no")),
                "jd_file": jd_file,
                "hand_edited": "yes" if hand_edited else "no",
                "resume_length_pages": pages,
                "has_interview_prep": "yes" if prep is not None else "no",
                "notes": app.notes or "",
            })
            data_apps.append({
                "ref": ref,
                "application_id": app.id,
                "stage": app.status,
                "notes": app.notes,
                "reason": app.reason,
                "manual": app.manual,
                "created_at": _iso(app.created_at),
                "updated_at": _iso(app.updated_at),
                "submitted_at": _iso(app.submitted_at),
                "submission_source": app.submission_source,
                "job": facts,
                "job_description": jd,
                "tailoring": {
                    "run_id": run.id if run else "",
                    "status": run.status if run else "",
                    "error": (run.error if run else "") or "",
                    "started_at": _iso(run.created_at) if run else "",
                    "base_resume_version": version,
                    "resume_shape": run_input.get("resume_shape") or {},
                    "hand_edited": hand_edited,
                    "files": {"resume": resume_file, "job_description": jd_file},
                },
                "interview_prep": prep.pack if prep is not None else None,
            })

        # Base resumes: each distinct text once, referenced from the rows above.
        for version, entry in base_versions.items():
            put(f"base_resumes/{version}.txt", entry["text"])
        if current_text.strip():
            put("base_resumes/current.txt", current_text)
            put("base_resumes/current.json", _json_bytes({
                "candidate_name": document.candidate_name if document else "",
                "structured": document.structured if document else None,
                "layout": document.layout if document else None,
                "version": f"base-{current_version}",
            }))

        other_runs = [
            {"run_id": r.id, "kind": r.kind, "status": r.status, "company": r.company, "role_title": r.role_title,
             "created_at": _iso(r.created_at), "error": r.error or ""}
            for r in run_rows if r.id not in linked and r.kind in RENDERABLE_KINDS
        ]

        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in csv_rows:
            writer.writerow({k: _cell(row.get(k, "")) for k in CSV_COLUMNS})
        # The BOM is what makes Excel read the UTF-8 instead of guessing.
        put("jobs.csv", "\ufeff" + buffer.getvalue())

        exported_at = datetime.now(timezone.utc).isoformat()
        put("data.json", _json_bytes({
            "export_version": EXPORT_VERSION,
            "exported_at": exported_at,
            "account": {"email": user.email, "created_at": _iso(user.created_at)},
            "counts": {
                "jobs": len(csv_rows),
                "with_tailored_resume": sum(1 for r in csv_rows if r["tailored_resume_file"]),
                "dismissed": len(dismissed),
                "base_resume_versions": len(base_versions),
            },
            "settings": {
                "resume_shape": settings_row.resume_shape if settings_row else None,
                "tailoring_prompt": settings_row.tailoring_prompt if settings_row else "",
                "tailoring_prompt_presets": [{"name": p.name, "body": p.body} for p in presets],
            },
            "base_resume_versions": [
                {"version": v, "file": f"base_resumes/{v}.txt", "first_used": e["first_used"], "used_by": e["jobs"]}
                for v, e in base_versions.items()
            ],
            "applications": data_apps,
            "dismissed": dismissed,
            "other_runs": other_runs,
            "skipped": skipped,
        }))
        put("README.txt", _readme(len(csv_rows), skipped, exported_at))

    if not streaming:
        out.seek(0)
    return out


def _readme(jobs: int, skipped: list[dict[str, str]], exported_at: str) -> str:
    lines = [
        "SwiftFit data export",
        f"Exported {exported_at}. {jobs} job(s).",
        "",
        "START WITH jobs.csv. One row per job. Each row tells you:",
        "  - which tailored resume went with the job      (tailored_resume_file)",
        "  - the job description it was written against   (jd_file)",
        "  - the base resume it started from              (base_resume_version -> base_resumes/)",
        "  - whether that base resume has changed since   (base_resume_is_current)",
        "  - the stage, and the date you applied if known (stage, applied_on)",
        "",
        "Rows with the same base_resume_version started from the same base resume.",
        "Everything for one job is in the folder named in the `ref` column.",
        "data.json holds all of it in one structured file, plus your settings.",
        "",
        "The job description is the copy the resume was written against, which can",
        "differ from the live posting if the employer edited it afterwards.",
        "",
        "KNOWN GAPS",
        "  - Only the current stage is stored, not when it changed. applied_on is blank",
        "    when the date is unknown; it is never guessed.",
        "  - A resume you edited by hand cannot be rendered to PDF/DOCX; you get the",
        "    saved LaTeX (.tex) instead. Resumes tailored before the field editor existed",
        "    are the same.",
        "  - Jobs you dismissed are in data.json under `dismissed`, not in jobs.csv.",
        "",
        "NOT INCLUDED: passwords, API keys, sign-in tokens, usage analytics.",
    ]
    if skipped:
        lines += ["", "FILES THAT COULD NOT BE CREATED"]
        lines += [f"  - {s['ref']}: {s['file']} ({s['reason']})" for s in skipped]
    return "\n".join(lines) + "\n"
