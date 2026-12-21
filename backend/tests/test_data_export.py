from __future__ import annotations

import csv
import io
import json
import pathlib
import zipfile

import pytest

from app.models.base import FINAL_RESUME_ARTIFACT
from app.models.tables import (
    AgentArtifact, AgentRun, Application, InterviewPrep, JobPosting, JobRecord, User, UserSettings,
)
from app.services.resumes.normalized_storage import save_resume_source

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"
RESUME = json.loads(FIXTURE.read_text())
RESUME = RESUME.get("resume", RESUME)

BASE_A = "Alex Doe. Operations. Built the thing. " * 5
BASE_B = "Alex Doe. Operations. Built the thing, then a second thing. " * 5


def _job(s, uid, key, *, title, company, description="live posting text"):
    s.add(JobPosting(
        id=f"p-{key}", identity_key=f"url:{key}", title=title, company=company, location="Toronto, ON",
        url=f"https://ex.com/{key}", source="greenhouse", description=description,
    ))
    s.add(JobRecord(id=f"j-{key}", user_id=uid, posting_id=f"p-{key}", status="interested"))


def _run(s, uid, key, *, base, jd, status="completed", structured=True, manual=False):
    s.add(AgentRun(
        id=f"r-{key}", user_id=uid, kind="tailoring", status=status, company="Acme", role_title="Analyst",
        input={"job_description": jd, "base_resume": base, "resume_shape": {}},
        result={"layout": {}, "manual_latex_saved": manual} if status == "completed" else None,
    ))
    s.flush()
    if structured:
        s.add(AgentArtifact(run_id=f"r-{key}", name=FINAL_RESUME_ARTIFACT, data=RESUME))


def _app(s, uid, key, *, status="tailored", run=None, **extra):
    s.add(Application(
        id=f"a-{key}", user_id=uid, job_id=f"j-{key}", status=status,
        tailored_run_id=f"r-{run}" if run else None, **extra,
    ))


def _seed(db_sessions, uid):
    s = db_sessions()
    save_resume_source(s, uid, BASE_B)  # the base resume has moved on since "one"
    s.commit()
    # one: tailored from BASE_A (now stale); two: tailored from the current base
    _job(s, uid, "one", title="Analyst", company="Acme", description="CHANGED LATER")
    _job(s, uid, "two", title="=HYPERLINK(\"x\")", company="Beta")
    _job(s, uid, "three", title="Hand", company="Gamma")
    _job(s, uid, "four", title="Untouched", company="Delta", description="only the posting")
    _job(s, uid, "five", title="Dismissed", company="Eps")
    s.flush()
    _run(s, uid, "one", base=BASE_A, jd="THE JD AS TAILORED")
    _run(s, uid, "two", base=BASE_B, jd="second jd")
    _run(s, uid, "three", base=BASE_B, jd="third jd", structured=False, manual=True)
    s.flush()
    _app(s, uid, "one", run="one")
    _app(s, uid, "two", status="applied", run="two", notes="phoned them")
    _app(s, uid, "three", run="three", resume_latex="\\documentclass{article} hand edited", manual_latex_saved=True)
    _app(s, uid, "four", status="interested")
    _app(s, uid, "five", status="skip")
    s.add(InterviewPrep(user_id=uid, application_id="a-one", job_id="j-one", pack={"questions": ["why us?"]}))
    s.add(UserSettings(user_id=uid, llm_config={"apiKey": "sk-SECRET-KEY"}, tailoring_prompt="be terse"))
    s.commit()
    s.close()


def _download(client, headers):
    response = client.get("/api/workspace/export.zip", headers=headers)
    assert response.status_code == 200, response.text
    return response, zipfile.ZipFile(io.BytesIO(response.content))


def _rows(z):
    text = z.read("swiftfit-export/jobs.csv").decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def test_the_index_ties_each_job_to_its_resume_jd_and_base_resume(client, register, db_sessions):
    headers, uid = register("export@example.com")
    _seed(db_sessions, uid)
    response, z = _download(client, headers)

    assert response.headers["content-type"] == "application/zip"
    assert "swiftfit-export-" in response.headers["content-disposition"]
    names = set(z.namelist())
    rows = {r["company"]: r for r in _rows(z)}
    assert set(rows) == {"Acme", "Beta", "Gamma", "Delta"}  # the dismissed job is not an index row

    one = rows["Acme"]
    assert f"swiftfit-export/{one['tailored_resume_file']}" in names and one["tailored_resume_file"].endswith(".pdf")
    assert z.read(f"swiftfit-export/{one['jd_file']}").decode() == "THE JD AS TAILORED"  # run snapshot, not the live row
    assert one["base_resume_is_current"] == "no"
    two = rows["Beta"]
    assert two["base_resume_is_current"] == "yes"
    assert two["stage"] == "applied" and two["notes"] == "phoned them"
    assert one["base_resume_version"] != two["base_resume_version"]
    assert f"swiftfit-export/base_resumes/{one['base_resume_version']}.txt" in names
    assert z.read(f"swiftfit-export/base_resumes/{two['base_resume_version']}.txt").decode() == BASE_B.strip()
    folder = f"swiftfit-export/jobs/{one['ref']}"
    for part in ("tailored_resume.pdf", "tailored_resume.docx", "tailored_resume.txt", "tailored_resume.json", "job.json", "interview_prep.json"):
        assert f"{folder}/{part}" in names
    assert z.read(f"{folder}/tailored_resume.pdf").startswith(b"%PDF")


def test_hand_edited_and_untailored_jobs_still_export_what_exists(client, register, db_sessions):
    headers, uid = register("edge@example.com")
    _seed(db_sessions, uid)
    _, z = _download(client, headers)
    rows = {r["company"]: r for r in _rows(z)}

    hand = rows["Gamma"]
    assert hand["hand_edited"] == "yes" and hand["tailored_resume_file"].endswith(".tex")
    assert z.read(f"swiftfit-export/{hand['tailored_resume_file']}").decode().startswith("\\documentclass")
    assert not any(n.endswith(f"{hand['ref']}/tailored_resume.pdf") for n in z.namelist())

    untouched = rows["Delta"]
    assert untouched["tailored_resume_file"] == "" and untouched["run_status"] == ""
    assert z.read(f"swiftfit-export/{untouched['jd_file']}").decode() == "only the posting"  # falls back to the posting

    data = json.loads(z.read("swiftfit-export/data.json"))
    assert data["export_version"] == 2
    assert [d["job"]["company"] for d in data["dismissed"]] == ["Eps"]
    assert data["skipped"] == []  # hand-edited is a known gap, not a failure


def test_a_spreadsheet_formula_in_a_posting_is_defused(client, register, db_sessions):
    headers, uid = register("formula@example.com")
    _seed(db_sessions, uid)
    _, z = _download(client, headers)
    role = next(r["role"] for r in _rows(z) if r["company"] == "Beta")
    assert role.startswith("'=")


def test_nothing_secret_and_nobody_elses_data_is_exported(client, register, db_sessions):
    headers, uid = register("mine@example.com")
    _seed(db_sessions, uid)
    other_headers, other_uid = register("theirs@example.com")
    s = db_sessions()
    _job(s, other_uid, "theirs", title="Not Yours", company="OtherCo")
    s.flush()
    _app(s, other_uid, "theirs")
    s.commit()
    s.close()

    _, z = _download(client, headers)
    blob = b"".join(z.read(n) for n in z.namelist())
    assert b"sk-SECRET-KEY" not in blob
    assert b"password_hash" not in blob
    assert b"OtherCo" not in blob and b"Not Yours" not in blob
    # Settings that ARE the person's own are included.
    assert json.loads(z.read("swiftfit-export/data.json"))["settings"]["tailoring_prompt"] == "be terse"


def test_one_render_failure_does_not_fail_the_export(client, register, db_sessions, monkeypatch):
    headers, uid = register("boom@example.com")
    _seed(db_sessions, uid)
    import app.services.resumes.tailoring.rendering.pdf_render as pdf_render

    real = pdf_render.render_resume_pdf
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("renderer fell over")
        return real(*args, **kwargs)

    monkeypatch.setattr(pdf_render, "render_resume_pdf", flaky)
    _, z = _download(client, headers)

    data = json.loads(z.read("swiftfit-export/data.json"))
    assert len(data["skipped"]) == 1 and "renderer fell over" in data["skipped"][0]["reason"]
    assert "renderer fell over" in z.read("swiftfit-export/README.txt").decode()
    assert len(_rows(z)) == 4  # every job is still indexed


def test_an_account_with_nothing_still_gets_a_valid_zip(client, register):
    headers, _ = register("empty@example.com")
    _, z = _download(client, headers)
    assert _rows(z) == []
    assert "swiftfit-export/README.txt" in z.namelist()
