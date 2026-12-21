
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

from unittest.mock import patch

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from app.services.career_tools import hydrate_agent_result  # noqa: E402
from app.models.tables import AgentArtifact, AgentRun, Application, JobPosting, JobRecord, User  # noqa: E402
from app.services.resumes.tailoring.rendering.rendering import (  # noqa: E402
    DEFAULT_FONT_SIZE_PT,
    DEFAULT_LINE_SPACING,
    DEFAULT_MARGIN_IN,
    available_sections,
    build_resume_latex,
    normalize_resume_for_latex,
)
from app.services.resumes.tailoring.revision import revise_resume, save_latex_edits, save_resume_content  # noqa: E402

def _resume(**overrides):
    resume = {
        "name": "Sam Rivera",
        "contact": ["sam@example.com", "Toronto, ON"],
        "summary": "Operations coordinator with a data bent.",
        "skills": [{"label": "Tools", "items": ["SQL", "Python"]}],
        "experience": [
            {
                "title": "Operations Coordinator",
                "company": "Northgate Building",
                "location": "Toronto, ON",
                "dates": "2024-2026",
                "bullets": ["Coordinated transportation and warehouse operations."],
            }
        ],
        "education": [],
        "certifications": [],
    }
    resume.update(overrides)
    return resume

def _two_page_resume():
    """Long enough to run past one page at the layout ceilings (0.5in margins,
    14pt, 1.15 leading) - `_long_resume` stops at 0.92 pages there."""

    base = _long_resume()
    base["experience"] = base["experience"] + [
        {**role, "title": f"{role['title']} (earlier)"} for role in base["experience"]
    ]
    return base

def _long_resume():

    return _resume(
        summary=(
            "Operations coordinator with a data bent, six years across transportation, "
            "warehousing and vendor management, and a habit of turning a manual weekly "
            "report into something that runs itself."
        ),
        skills=[
            {"label": "Tools", "items": ["SQL", "Python", "Excel", "Power BI", "Tableau", "dbt"]},
            {"label": "Operations", "items": ["Scheduling", "Vendor management", "Forecasting", "Dispatch"]},
        ],
        experience=[
            {
                "title": "Operations Coordinator",
                "company": "Northgate Building Supplies",
                "location": "Toronto, ON",
                "dates": "2024-2026",
                "bullets": [
                    "Coordinated transportation and warehouse operations across three sites, "
                    "moving roughly 400 orders a week through a single dispatch queue.",
                    "Rebuilt the weekly fulfilment report in SQL, cutting the manual "
                    "compilation from four hours to about twenty minutes.",
                    "Renegotiated two carrier contracts after modelling the actual lane "
                    "costs, reducing freight spend 12% year over year.",
                    "Trained six new coordinators on the dispatch system and wrote the "
                    "runbook the team still onboards from.",
                    "Cleared a standing backlog of 1,200 unreconciled delivery records.",
                ],
            },
            {
                "title": "Logistics Analyst",
                "company": "Northwind Freight",
                "location": "Mississauga, ON",
                "dates": "2021-2024",
                "bullets": [
                    "Built the demand forecast the planning team used to size weekly capacity.",
                    "Automated the carrier scorecard, replacing a spreadsheet three people "
                    "maintained by hand every Monday morning.",
                    "Investigated a recurring shortfall in scanned pallets and traced it to "
                    "a barcode format the receiving app silently dropped.",
                    "Reported weekly on-time delivery to operations leadership.",
                ],
            },
        ],
        education=[{"degree": "B.A. Economics", "school": "York University", "dates": "2017-2021"}],
    )

def _completed_run(session, user_id, *, run_id="r1", job_id="j1", resume=None):

    resume = resume or _resume()
    normalized = normalize_resume_for_latex(resume)
    latex = build_resume_latex(normalized)
    layout = {
        "section_order": available_sections(normalized),
        "hidden_sections": [],
        "margin_vertical_in": DEFAULT_MARGIN_IN,
        "margin_horizontal_in": DEFAULT_MARGIN_IN,
        "font_size_pt": DEFAULT_FONT_SIZE_PT,
        "line_spacing": DEFAULT_LINE_SPACING,
    }
    session.add(JobPosting(
        id=f"p-{job_id}", identity_key=f"url:{job_id}", title="Data Analyst",
        company="Acme", url=f"https://ex.com/{job_id}", source="manual",
    ))
    session.add(JobRecord(id=job_id, user_id=user_id, posting_id=f"p-{job_id}", status="tailored"))
    session.commit()
    run = AgentRun(
        id=run_id, user_id=user_id, kind="tailoring", status="completed",
        input={"base_resume": "x" * 100, "job_description": "y" * 100},
        result={"kind": "tailoring", "run_id": run_id, "layout": layout, "available_sections": layout["section_order"]},
    )
    session.add(run)
    session.commit()
    session.add(AgentArtifact(run_id=run_id, name="final_resume", kind="json", data=normalized))
    session.add(Application(
        id=f"app-{run_id}", user_id=user_id, job_id=job_id, status="tailored",
        tailored_run_id=run_id, resume_latex=latex,
    ))
    session.commit()
    return run

def test_a_structured_edit_rebuilds_latex_deterministically(db_sessions, register):
    _, user_id = register("builder@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id)

    edited = _resume(summary="Operations leader who ships.")
    result = save_resume_content(session, user, "r1", edited)

    assert "Operations leader who ships" in result["latex"]
    assert result["resume"]["summary"] == "Operations leader who ships."

    application = session.scalar(
        __import__("sqlalchemy").select(Application).where(Application.tailored_run_id == "r1")
    )
    assert "Operations leader who ships" in application.resume_latex

def test_a_structured_edit_preserves_a_pinned_margin(db_sessions, register):

    _, user_id = register("builder@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    run = _completed_run(session, user_id)
    run.result = {**run.result, "layout": {**run.result["layout"], "pins": {"margin_vertical_in": 0.4}}}
    session.commit()

    result = save_resume_content(session, user, "r1", _resume(summary="New summary."))

    assert r"top=0.4in" in result["latex"]

def test_a_legacy_manual_layout_is_read_as_pins(db_sessions, register):

    _, user_id = register("builder@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    run = _completed_run(session, user_id)
    run.result = {
        **run.result,
        "layout": {**run.result["layout"], "margin_vertical_in": 0.4, "source": "manual"},
    }
    session.commit()

    result = save_resume_content(session, user, "r1", _resume(summary="New summary."))

    assert r"top=0.4in" in result["latex"]

def test_a_legacy_fitted_layout_is_rederived_not_reused(db_sessions, register):

    _, user_id = register("builder@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    run = _completed_run(session, user_id)
    run.result = {
        **run.result,
        "layout": {
            **run.result["layout"],
            "margin_vertical_in": 1.0,
            "margin_horizontal_in": 1.0,
            "font_size_pt": 12.5,
            "line_spacing": 1.25,
            "source": "fitted",
        },
    }
    session.commit()

    result = save_resume_content(session, user, "r1", _resume(summary="New summary."))

    assert "top=1.0in" not in result["latex"]
    assert "12.50pt" not in result["latex"]

def test_the_builder_is_disabled_after_a_direct_latex_edit(db_sessions, register):

    _, user_id = register("builder@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id)

    save_latex_edits(session, user, "r1", r"\documentclass{article}\begin{document}Hand-edited\end{document}" + "x" * 40)

    with pytest.raises(HTTPException) as excinfo:
        save_resume_content(session, user, "r1", _resume())
    assert excinfo.value.status_code == 409

def test_an_empty_resume_is_refused(db_sessions, register):
    _, user_id = register("builder@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id)

    with pytest.raises(HTTPException) as excinfo:
        save_resume_content(session, user, "r1", {"name": "", "experience": []})
    assert excinfo.value.status_code == 400

def test_a_run_belonging_to_someone_else_is_not_found(db_sessions, register):
    _, owner_id = register("owner@example.com")
    _, other_id = register("other@example.com")
    session = db_sessions()
    _completed_run(session, owner_id)
    other = session.get(User, other_id)

    with pytest.raises(HTTPException) as excinfo:
        save_resume_content(session, other, "r1", _resume())
    assert excinfo.value.status_code == 404

def test_hydrate_agent_result_exposes_the_structured_resume(db_sessions, register):
    _, user_id = register("builder@example.com")
    session = db_sessions()
    _completed_run(session, user_id)

    hydrated = hydrate_agent_result(session, user_id, {"kind": "tailoring", "run_id": "r1"})

    assert hydrated["resume"]["name"] == "Sam Rivera"

def test_hydrate_agent_result_omits_resume_for_a_run_from_before_this_existed(db_sessions, register):

    _, user_id = register("builder@example.com")
    session = db_sessions()
    _completed_run(session, user_id)
    session.query(AgentArtifact).filter(AgentArtifact.name == "final_resume").delete()
    session.commit()

    hydrated = hydrate_agent_result(session, user_id, {"kind": "tailoring", "run_id": "r1"})

    assert "resume" not in hydrated
    assert hydrated["latex"]  # the LaTeX itself must still be there

def test_a_revision_updates_the_structured_resume_too(db_sessions, register):

    _, user_id = register("builder@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id)

    revised_json = _resume(summary="Rewritten by the reviser.")
    config = {"provider": "anthropic", "apiKey": "test-key-not-real"}
    with patch("app.services.resumes.tailoring.revision.generate_text", return_value="{}"), \
         patch("app.services.resumes.tailoring.revision.extract_json", return_value=revised_json):
        result = revise_resume(session, user, "r1", "Make the summary punchier", config)

    assert result["resume"]["summary"] == "Rewritten by the reviser."
    artifact = session.scalar(
        __import__("sqlalchemy").select(AgentArtifact).where(
            AgentArtifact.run_id == "r1", AgentArtifact.name == "final_resume"
        )
    )
    assert artifact.data["summary"] == "Rewritten by the reviser."

@pytest.mark.parametrize("headline_mode,headline", [
    ("custom", "Operations specialist"), ("none", ""),
])
def test_revision_keeps_the_run_frozen_headline_preference(db_sessions, register, headline_mode, headline):
    from app.services.resumes import resume_shape

    _, user_id = register("revision-headline@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    # A completed run's document already carries the headline its frozen shape
    # resolved to; the pipeline writes it there before the run completes.
    run = _completed_run(session, user_id, resume=_resume(target_title=headline))
    run.input = {**run.input, "resume_shape": resume_shape.normalize({
        "mode": "auto", "headline_mode": headline_mode, "custom_headline": headline,
    })}
    session.commit()
    revised_json = _resume(summary="Rewritten by the reviser.", target_title="Invented role")
    config = {"provider": "anthropic", "apiKey": "test-key-not-real"}
    with patch("app.services.resumes.tailoring.revision.generate_text", return_value="{}"), \
         patch("app.services.resumes.tailoring.revision.extract_json", return_value=revised_json):
        result = revise_resume(session, user, "r1", "Improve summary", config)
    assert result["resume"]["target_title"] == headline
    if headline:
        assert headline in result["latex"]
    else:
        assert "Invented role" not in result["latex"]

def _revise_with(session, user, revised_json, feedback="Improve summary"):
    config = {"provider": "anthropic", "apiKey": "test-key-not-real"}
    with patch("app.services.resumes.tailoring.revision.generate_text", return_value="{}"), \
         patch("app.services.resumes.tailoring.revision.extract_json", return_value=revised_json):
        return revise_resume(session, user, "r1", feedback, config)

def test_a_revision_keeps_headlines_the_user_added_while_tailoring(db_sessions, register):
    # The revision schema carries no `target_title` and no `subtitle`, so the
    # model returns a document without them; the user's lines must survive.
    _, user_id = register("revision-keeps-headlines@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id)
    edited = _resume(target_title="Supply chain analyst")
    edited["experience"][0]["subtitle"] = "Led the dispatch desk"
    edited["projects"] = {"section_title": "Projects", "items": [
        {"name": "Route planner", "subtitle": "Open-source logistics tool", "bullets": ["Built it."]},
    ]}
    save_resume_content(session, user, "r1", edited)

    revised = _resume(summary="Rewritten by the reviser.")
    revised["projects"] = {"section_title": "Projects", "items": [{"name": "Route planner", "bullets": ["Built it fast."]}]}
    result = _revise_with(session, user, revised)

    assert result["resume"]["summary"] == "Rewritten by the reviser."
    assert result["resume"]["target_title"] == "Supply chain analyst"
    assert result["resume"]["experience"][0]["subtitle"] == "Led the dispatch desk"
    assert result["resume"]["additional_sections"][0]["items"][0]["subtitle"] == "Open-source logistics tool"
    for line in ("Supply chain analyst", "Led the dispatch desk", "Open-source logistics tool"):
        assert line in result["latex"]

def test_a_revision_keeps_a_headline_the_model_rewrote(db_sessions, register):
    _, user_id = register("revision-rewrites-headline@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    edited = _resume()
    edited["experience"][0]["subtitle"] = "Dispatch desk"
    _completed_run(session, user_id, resume=edited)

    revised = _resume()
    revised["experience"][0]["subtitle"] = "Dispatch and routing desk"
    result = _revise_with(session, user, revised, "Say routing too")

    assert result["resume"]["experience"][0]["subtitle"] == "Dispatch and routing desk"

def test_keep_headlines_matches_entries_that_moved_or_were_renamed():
    from app.services.resumes.tailoring.revision import keep_headlines

    previous = _resume()
    previous["experience"] = [
        {"title": "Coordinator", "company": "A", "subtitle": "Line A", "bullets": ["x"]},
        {"title": "Clerk", "company": "B", "subtitle": "Line B", "bullets": ["y"]},
    ]
    reordered = _resume()
    reordered["experience"] = [
        {"title": "Clerk", "company": "B", "bullets": ["y"]},
        {"title": "Coordinator", "company": "A", "bullets": ["x"]},
    ]
    assert [e["subtitle"] for e in keep_headlines(reordered, previous)["experience"]] == ["Line B", "Line A"]

    renamed = _resume()
    renamed["experience"] = [
        {"title": "Operations Coordinator", "company": "A", "bullets": ["x"]},
        {"title": "Clerk", "company": "B", "bullets": ["y"]},
    ]
    assert [e["subtitle"] for e in keep_headlines(renamed, previous)["experience"]] == ["Line A", "Line B"]

    dropped = _resume()
    dropped["experience"] = [{"title": "Senior Clerk", "company": "B", "bullets": ["y"]}]
    assert keep_headlines(dropped, previous)["experience"][0]["subtitle"] == ""

def test_the_save_endpoint_is_wired_and_returns_the_hydrated_run(client, db_sessions, register):
    headers, user_id = register("builder-http@example.com")
    session = db_sessions()
    _completed_run(session, user_id)
    session.close()

    response = client.post(
        "/api/agent/runs/r1/resume",
        headers=headers,
        json={"resume": _resume(summary="Edited through the HTTP endpoint.")},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert "Edited through the HTTP endpoint" in body["result"]["latex"]
    assert body["result"]["resume"]["summary"] == "Edited through the HTTP endpoint."

def test_the_save_endpoint_requires_owning_the_run(client, db_sessions, register):
    _, owner_id = register("owner-http@example.com")
    other_headers, _ = register("other-http@example.com")
    session = db_sessions()
    _completed_run(session, owner_id)
    session.close()

    response = client.post(
        "/api/agent/runs/r1/resume", headers=other_headers, json={"resume": _resume()}
    )

    assert response.status_code == 404

from app.services.resumes.tailoring.revision import relayout_resume  # noqa: E402
from app.services.resumes.tailoring.stages import layout

def test_hiding_a_section_actually_removes_it_from_the_latex(db_sessions, register):

    _, user_id = register("layout@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id, resume=_resume(certifications=["AWS Certified"]))

    result = relayout_resume(
        session, user, "r1",
        section_order=None, hidden_sections=["certifications"],
        margin_vertical_in=None, margin_horizontal_in=None, font_size_pt=None, line_spacing=None,
    )

    assert "AWS Certified" not in result["latex"]
    assert "certifications" in result["layout"]["hidden_sections"]

def test_reordering_sections_actually_reorders_the_latex(db_sessions, register):
    _, user_id = register("layout@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id)

    result = relayout_resume(
        session, user, "r1",
        section_order=["experience", "summary", "skills"], hidden_sections=[],
        margin_vertical_in=None, margin_horizontal_in=None, font_size_pt=None, line_spacing=None,
    )

    latex = result["latex"]
    assert latex.index("WORK EXPERIENCE") < latex.index("PROFESSIONAL SUMMARY")

def test_a_margin_only_change_still_uses_the_fast_patch_path(db_sessions, register):

    _, user_id = register("layout@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id)

    result = relayout_resume(
        session, user, "r1",
        section_order=None, hidden_sections=[],
        margin_vertical_in=0.4, margin_horizontal_in=None, font_size_pt=None, line_spacing=None,
    )

    assert "top=0.4in" in result["latex"]

def test_structural_layout_changes_are_still_blocked_after_a_manual_latex_edit(db_sessions, register):
    _, user_id = register("layout@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id)
    save_latex_edits(session, user, "r1", r"\documentclass{article}\begin{document}Hand-edited\end{document}" + "x" * 40)

    with pytest.raises(HTTPException) as excinfo:
        relayout_resume(
            session, user, "r1",
            section_order=["skills", "experience"], hidden_sections=[],
            margin_vertical_in=None, margin_horizontal_in=None, font_size_pt=None, line_spacing=None,
        )
    assert excinfo.value.status_code == 409

def test_margin_changes_still_work_after_a_manual_latex_edit(db_sessions, register):

    _, user_id = register("layout@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id)
    save_latex_edits(session, user, "r1", r"\documentclass{article}\begin{document}Hand-edited\end{document}" + "x" * 40)

    result = relayout_resume(
        session, user, "r1",
        section_order=None, hidden_sections=[],
        margin_vertical_in=0.4, margin_horizontal_in=None, font_size_pt=None, line_spacing=None,
    )

    assert "Hand-edited" in result["latex"]
    assert "top=0.4in" in result["latex"]

# ── Editing must not quietly rewrite the document ────────────────────────────

def test_normalizing_a_normalized_resume_changes_nothing():

    import json
    from pathlib import Path

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    fixture = Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"
    resume = json.loads(fixture.read_text())

    once = normalize_resume_for_latex(resume)
    twice = normalize_resume_for_latex(once)
    assert twice == once, "normalization must be a fixed point after the first pass"
    assert normalize_resume_for_latex(twice) == once

def test_a_structured_edit_rebuilds_the_same_document():

    import json
    from pathlib import Path

    from app.services.resumes.tailoring.rendering.rendering import build_resume_latex, normalize_resume_for_latex

    fixture = Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"
    resume = json.loads(fixture.read_text())

    as_tailored = build_resume_latex(resume)
    after_edit = build_resume_latex(normalize_resume_for_latex(resume))

    assert "PROJECTS" in as_tailored
    assert "PROJECTS" in after_edit, "an edit must not delete the Projects section"
    assert after_edit == as_tailored, "an edit that changed nothing must render identically"

def test_every_output_key_survives_a_round_trip():

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    source = {
        "resume": {
            "name": "A Candidate",
            "contact": ["a@example.com"],
            "summary": "A summary.",
            "skills": {"section_title": "Tooling", "groups": [{"title": "G", "items": ["x", "y"]}]},
            "projects": {"section_title": "Selected Work", "items": [
                {"name": "P", "bullets": ["Shipped the thing, cutting load by 30%."]},
            ]},
            "experience": [{"title": "T", "company": "C", "dates": "2024", "bullets": ["Did it."]}],
            "education": [{"degree": "D", "school": "S", "dates": "2020"}],
            "certifications": ["Cert"],
            "section_order": ["projects", "summary", "experience"],
        }
    }
    once = normalize_resume_for_latex(source)
    twice = normalize_resume_for_latex(once)

    assert twice["skills_section_title"] == "Tooling"
    assert twice["additional_sections"][0]["heading"] == "Selected Work"
    assert twice["additional_sections"][0]["items"][0]["title"] == "P"
    assert twice["section_order_raw"] == ["projects", "summary", "experience"]
    assert twice == once

# ── The page budget: a layout the reader set may not silently break it ───────
#
# THE CASE THIS SECTION EXISTS FOR, from the corpus. Across every completed
# tailoring run, `fit_layout` has NEVER overshot — the fitted layouts measured
# 0.822, 0.948, 0.994, 0.994. Both resumes that came out longer than their
# budget got there through the Layout panel: one at 1.043 pages, and one where
# dragging the left/right margin from 0.54in to 1.05in took a 0.989-page resume
# to 1.134 — two pages, for a user whose preference says one.
#
# Nothing was broken in the measurement. `relayout_resume` recomputed the
# verdict and stored `estimated_page_count: 2` correctly. What was missing was
# any comparison to what the user had ASKED for, so the panel printed "2 pages"
# in the same neutral caption it uses for "Fits one page", and offered no way
# back short of guessing at four sliders.

def test_the_verdict_reports_against_the_users_own_budget(db_sessions, register):
    _, user_id = register("budget@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id, resume=_two_page_resume())

    result = relayout_resume(
        session, user, "r1",
        section_order=None, hidden_sections=[],
        # The real overshoot, reproduced: wide sides, narrow top and bottom.
        margin_vertical_in=0.35, margin_horizontal_in=0.45, font_size_pt=14.0, line_spacing=1.1,
    )

    run = session.get(AgentRun, "r1")
    assert run.result["page_budget"] == 1
    assert run.result["estimated_page_count"] > 1
    assert run.result["over_budget"] is True, (
        "a hand-set layout that runs past the page the user asked for has to SAY so"
    )
    # The four numbers the reader dragged are PINS now: per-field, so the ones
    # they did not touch keep adapting, and no longer a whole-document latch
    # that a section reorder could set by accident.
    assert result["layout"]["pins"] == {
        "margin_vertical_in": 0.35,
        "margin_horizontal_in": 0.45,
        "font_size_pt": 14.0,
        "line_spacing": 1.1,
    }

def test_a_layout_inside_the_budget_is_not_flagged(db_sessions, register):
    _, user_id = register("budget@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id)

    relayout_resume(
        session, user, "r1",
        section_order=None, hidden_sections=[],
        margin_vertical_in=0.5, margin_horizontal_in=0.5, font_size_pt=10.0, line_spacing=1.0,
    )

    run = session.get(AgentRun, "r1")
    assert run.result["over_budget"] is False

def test_fit_takes_the_page_back_under_the_budget(db_sessions, register):

    _, user_id = register("budget@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id, resume=_two_page_resume())

    relayout_resume(
        session, user, "r1",
        section_order=None, hidden_sections=[],
        margin_vertical_in=0.35, margin_horizontal_in=0.45, font_size_pt=14.0, line_spacing=1.15,
    )
    assert session.get(AgentRun, "r1").result["over_budget"] is True

    result = relayout_resume(
        session, user, "r1",
        section_order=None, hidden_sections=[],
        # The sliders still read the broken values; `fit` must ignore them.
        margin_vertical_in=0.35, margin_horizontal_in=0.45, font_size_pt=14.0, line_spacing=1.15,
        fit=True,
    )

    run = session.get(AgentRun, "r1")
    assert run.result["over_budget"] is False
    assert run.result["estimated_page_count"] == 1
    assert result["layout"]["margin_horizontal_in"] != 0.45, "the sliders must not have won"
    assert result["layout"]["pins"] == {}, (
        "fitting is the reader handing the choice back, so a later revision may re-fit"
    )

def test_fit_keeps_the_readers_section_choices(db_sessions, register):

    _, user_id = register("budget@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id, resume=_resume(certifications=["AWS Certified"]))

    result = relayout_resume(
        session, user, "r1",
        section_order=None, hidden_sections=["certifications"],
        margin_vertical_in=None, margin_horizontal_in=None, font_size_pt=None, line_spacing=None,
        fit=True,
    )

    assert "certifications" in result["layout"]["hidden_sections"]
    assert "AWS Certified" not in result["latex"]

def test_an_edit_to_a_replaced_run_is_refused_not_crashed(db_sessions, register):
    """Production 2026-09-16: a user re-tailored a job, then saved an edit on
    the OLD run's page. `Application.tailored_run_id` had moved to the new
    run, the LaTeX write had nowhere to go, and the autosave got a 500 with
    no reason — twice. Every door answers 409 now, before it writes or spends
    a model call, and the current run's resume is left alone."""

    from app.services.resumes.resume_storage import RUN_NOT_LINKED_DETAIL

    _, user_id = register("builder@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id, run_id="old")
    # The second start for the same job moves the pointer; the old run stays.
    application = session.scalar(
        __import__("sqlalchemy").select(Application).where(Application.tailored_run_id == "old")
    )
    session.add(AgentRun(
        id="new", user_id=user_id, kind="tailoring", status="completed",
        input={"base_resume": "x" * 100, "job_description": "y" * 100},
        result={"kind": "tailoring", "run_id": "new"},
    ))
    application.tailored_run_id = "new"
    before = application.resume_latex
    session.commit()

    with pytest.raises(HTTPException) as structured:
        save_resume_content(session, user, "old", _resume(summary="Edited on the stale page."))
    with pytest.raises(HTTPException) as latex:
        save_latex_edits(session, user, "old", before.replace("Sam", "Edited"))
    with patch("app.services.resumes.tailoring.revision.generate_text") as llm:
        with pytest.raises(HTTPException) as revised:
            revise_resume(session, user, "old", "make it shorter", {})

    for door in (structured, latex, revised):
        assert door.value.status_code == 409
        assert door.value.detail == RUN_NOT_LINKED_DETAIL
    llm.assert_not_called()
    session.expire_all()
    assert session.get(Application, application.id).resume_latex == before
    assert "Edited" not in session.get(Application, application.id).resume_latex

def test_a_saved_entry_cap_reloads_and_does_not_rewrite_the_readers_own_edit(db_sessions, register):
    """A cap governs the writer of a NEW page; an edit is the reader's.

    `complete_run_node` enforces the caps on the document a run produces. This
    pins the other half of that boundary: the saved preference must survive a
    reload, and it must not reach back into a document the reader is editing —
    a structured edit that keeps a project has to keep it, or the panel would
    delete work the person just asked for.
    """

    from app.models.tables import UserSettings
    from app.services.resumes import resume_shape

    _, user_id = register("builder-entry-caps@example.com")
    session = db_sessions()
    user = session.get(User, user_id)
    _completed_run(session, user_id)

    settings = session.get(UserSettings, user_id)
    if settings is None:
        settings = UserSettings(user_id=user_id, llm_config={}, tailoring_prompt="")
        session.add(settings)
    settings.resume_shape = resume_shape.normalize({
        "mode": "custom", "max_pages": 1,
        "sections": [
            {"key": "experience", "enabled": True, "depth": "standard", "max_entries": 2},
            {"key": "projects", "enabled": True, "depth": "standard", "max_entries": 0},
        ],
    })
    session.commit()

    reloaded = resume_shape.load(session, user_id)
    assert resume_shape.max_entries(reloaded, "experience") == 2
    assert "projects" in resume_shape.hidden_section_keys(reloaded)

    revised_json = _resume(projects=[
        {"name": "Kept project", "bullets": ["Built a thing that shipped."]},
    ])
    config = {"provider": "anthropic", "apiKey": "test-key-not-real"}
    with patch("app.services.resumes.tailoring.revision.generate_text", return_value="{}"), \
         patch("app.services.resumes.tailoring.revision.extract_json", return_value=revised_json):
        result = revise_resume(session, user, "r1", "Keep the project I added", config)

    titles = [
        item.get("title")
        for section in result["resume"]["additional_sections"]
        for item in section.get("items") or []
    ]
    assert "Kept project" in titles, "the reader's own edit is not re-capped"
    assert "projects" in available_sections(result["resume"])
    # ...and the saved preference itself is untouched by the edit.
    assert resume_shape.max_entries(resume_shape.load(session, user_id), "experience") == 2
