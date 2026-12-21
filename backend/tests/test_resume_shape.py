

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from app.services.resumes.tailoring.rendering.layout_fit import estimate_pages
from app.services.resumes.tailoring.prompts.prompts import shape_block
from app.services.resumes import resume_shape as rs
from app.services.resumes.tailoring.stages import findings

FIXTURE = Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"


@pytest.fixture
def resume() -> dict:
    # GROWN TO ITS NAME — Times is narrower than the Helvetica these
    # thresholds were calibrated against, so the file measures 1.25 pages
    # where it measured 1.48. See `conftest.grown_past`.
    #
    # 1.5 -> 1.28 (owner's rule, 2026-09-21, MIN_FONT_SIZE_PT 8.0 -> 9.5), then
    # 1.28 -> 1.18 (owner's rule, 2026-09-22, MIN_LINE_SPACING 0.92 -> 0.95):
    # each tightening took room out of the squeeze — the ceiling is now ~1.21x
    # the anchor — and the oversized fixture stopped landing on one page, which
    # broke the test asking whether a SECOND page lets the fitter stop shrinking
    # the type. Re-derived against the current ceiling.
    from conftest import grown_past

    return grown_past(json.loads(FIXTURE.read_text()), 1.18)


def custom(**overrides) -> dict:
    shape = rs.normalize({
        "mode": "custom",
        "max_pages": 1,
        "sections": [{"key": k, "enabled": True, "depth": "standard"} for k in rs.SECTION_KEYS],
    })
    shape.update(overrides)
    return shape


# ── The gate ─────────────────────────────────────────────────────────────────

def test_exact_bullet_contract_normalizes_valid_counts_only():
    assert rs.normalize({"exact_bullets": {"experience": 6, "projects": 2}})["exact_bullets"] == {
        "experience": 6, "projects": 2,
    }
    assert rs.normalize({"exact_bullets": {"experience": True, "projects": 8}})["exact_bullets"] == {
        "experience": None, "projects": None,
    }
    assert "exactly 6 bullets under every included experience entry" in shape_block(
        {"mode": "auto", "exact_bullets": {"experience": 6}}
    )


def test_tailoring_mode_is_frozen_and_invalid_values_fall_back_to_strict():
    assert rs.normalize({})["tailoring_mode"] == "strict"
    assert rs.normalize({"tailoring_mode": "extended"})["tailoring_mode"] == "extended"
    assert rs.normalize({"tailoring_mode": "anything"})["tailoring_mode"] == "strict"


def test_an_unset_mode_is_not_an_answer():

    assert rs.is_chosen(rs.default_shape()) is False
    assert rs.is_chosen({"mode": "auto"}) is True
    assert rs.is_chosen({"mode": "custom"}) is True
    assert rs.is_chosen({"mode": "nonsense"}) is False


def test_auto_changes_nothing_for_anyone_who_did_not_opt_in(resume):

    auto = rs.normalize({"mode": "auto"})
    assert rs.budget(auto, "experience", "role_bullets") == 7  # the rulebook, not "standard"
    assert rs.max_pages(auto) == 1
    # ...but the page budget is the user's in every mode, not a section choice.
    assert rs.max_pages(rs.normalize({"mode": "auto", "max_pages": 2})) == 2
    assert rs.max_pages(rs.normalize({"mode": "", "max_pages": 2})) == 1
    assert rs.max_pages(rs.normalize({"mode": "auto", "max_pages": 7})) == 1  # not a choice on offer
    assert rs.enabled_section_keys(auto) == []
    assert rs.hidden_section_keys(auto) == []
    assert shape_block(auto) == ""


def test_no_summary_preview_reserves_space_for_rich_skills():
    from app.services.resumes.resume_shape_preview import _sized_resume

    shape = custom()
    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = False
    parsed = {"candidate": {"name": "Example"}, "skills": [f"Tool {n}" for n in range(30)]}
    groups = _sized_resume(parsed, shape)["resume"]["skills"]["groups"]
    assert len(groups) == 5
    assert sum(len(g["items"]) for g in groups) == 30

    next(s for s in shape["sections"] if s["key"] == "summary")["enabled"] = True
    assert len(_sized_resume(parsed, shape)["resume"]["skills"]["groups"]) == 3


def test_a_bad_preference_degrades_instead_of_failing_a_run():

    for junk in ["nonsense", None, 42, {"sections": "not a list"}, {"mode": []}]:
        shape = rs.normalize(junk)
        assert shape["mode"] == ""
        assert [s["key"] for s in shape["sections"]] == rs.SECTION_KEYS


# ── Structure ────────────────────────────────────────────────────────────────

def test_work_experience_cannot_be_switched_off():

    shape = rs.normalize({
        "mode": "custom",
        "sections": [{"key": "experience", "enabled": False, "depth": "brief"}],
    })
    assert [s for s in shape["sections"] if s["key"] == "experience"][0]["enabled"] is True
    assert "experience" not in rs.hidden_section_keys(shape)


def test_a_stored_preference_gains_sections_added_later():

    shape = rs.normalize({
        "mode": "custom",
        "sections": [{"key": "experience", "enabled": True, "depth": "brief"}],
    })
    assert [s["key"] for s in shape["sections"]][0] == "experience"
    assert set(s["key"] for s in shape["sections"]) == set(rs.SECTION_KEYS)


def test_the_users_order_is_preserved_exactly():
    shape = rs.normalize({
        "mode": "custom",
        "sections": [{"key": k, "enabled": True, "depth": "standard"}
                     for k in ["education", "projects", "experience"]],
    })
    assert rs.enabled_section_keys(shape)[:3] == ["education", "projects", "experience"]


# ── It reaches the writer ────────────────────────────────────────────────────

def test_the_prompt_states_the_page_ceiling_and_the_sections_the_candidate_chose():
    """Depth is a RELATIVE preference now, not a per-role item quota.

    The block used to hand the writer hard counts ("up to 5 bullets per role")
    and claim to override the rulebook's allocation. Page-aware writing made
    that a lie about the mechanism: the page is measured after writing, and a
    count in the prompt is one more thing that fights the measurement. What
    the block still owes the writer is the ceiling, the order, and the fact
    that depth says WHERE to spend evidence rather than HOW MUCH.
    """

    block = shape_block(custom(max_pages=2))
    assert "at most 2 pages" in block
    assert "relative depth preference" in block
    assert "not as a fixed count" in block
    # The sections the candidate chose are named in their order.
    assert "1. Professional summary" in block
    assert "2. Skills" in block
    # ...and the block no longer carries a per-role item count at all.
    assert "bullets per role" not in block


def test_a_switched_off_section_is_named_as_omitted():
    shape = custom()
    shape["sections"] = [
        {**s, "enabled": s["key"] != "projects"} for s in shape["sections"]
    ]
    block = shape_block(shape)
    assert "OMIT ENTIRELY: projects" in block
    assert "do not reintroduce" in block


def test_the_prompt_never_authorizes_padding_to_fill_a_quota():

    block = shape_block(custom())
    assert "does not require a page to be full" in block
    assert "does not create fixed content quotas" in block
    assert "Truth, relevance, and the final measured page thresholds remain hard requirements" in block


# ── It reaches the linter and the page ───────────────────────────────────────

def test_lint_budgets_follow_the_chosen_depth(resume):
    from app.services.resumes.tailoring.pipeline import lint_draft_resume

    brief = custom()
    brief["sections"] = [
        {**s, "depth": "brief" if s["key"] == "experience" else s["depth"]}
        for s in brief["sections"]
    ]
    trimmed = deepcopy(resume)
    trimmed["resume"]["experience"][0]["bullets"] = trimmed["resume"]["experience"][0]["bullets"][:5]

    def allocation(findings: list[str]) -> list[str]:

        return [f for f in findings if "the candidate asked for" in f]

    assert allocation(lint_draft_resume(trimmed, {}, shape=brief)), "brief caps roles at 3"

    # The same draft under the app's own defaults is within budget.
    auto = rs.normalize({"mode": "auto"})
    assert not allocation(lint_draft_resume(trimmed, {}, shape=auto))


def test_hiding_a_section_actually_shortens_the_measured_page(resume):

    full = estimate_pages(resume)
    without = estimate_pages(resume, hidden_sections=["projects"])
    assert without < full - 0.2, (full, without)


def test_choosing_two_pages_is_the_lever_that_makes_a_long_document_fit(resume):
    """The page ceiling is the lever; the type size is not.

    This used to assert that a one-page budget produced a SMALLER font than a
    two-page one — the fitter bought the page by tightening typing. Under the
    page-conscious contract an over-long one-pager says the layout is out of
    room instead of shrinking the type below what the reader chose, and the
    second page is what actually resolves it.
    """

    from app.services.resumes.tailoring.rendering.layout_fit import fit_layout

    one = fit_layout(resume, max_pages=1)
    two = fit_layout(resume, max_pages=rs.max_pages(custom(max_pages=2)))

    assert one["fits"] is False, "this document does not fit one page at any layout"
    assert two["fits"] is True, "the second page is what holds it"
    assert one["font_size_pt"] >= rs.LAYOUT_DEFAULTS["font_size_pt"], (
        "the type stays at or above the saved size rather than being spent on the page"
    )
    assert two["font_size_pt"] >= one["font_size_pt"], (one, two)
    assert two["estimated_pages"] > 1.0, "two pages should actually use the second"


# ── The API ──────────────────────────────────────────────────────────────────

def test_the_wizard_step_is_incomplete_until_the_choice_is_made(client, register):
    headers, _ = register("shape@example.com")
    status = client.get("/api/workspace/onboarding", headers=headers).json()
    step = [s for s in status["steps"] if s["id"] == "resume_shape"][0]
    assert step["complete"] is False

    saved = client.put(
        "/api/workspace/resume-shape", headers=headers, json={"mode": "auto", "max_pages": 1, "sections": []},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["chosen"] is True

    status = client.get("/api/workspace/onboarding", headers=headers).json()
    assert [s for s in status["steps"] if s["id"] == "resume_shape"][0]["complete"] is True


def test_headline_choice_persists_independent_of_section_mode(client, register):
    headers, _ = register("headline@example.com")
    endpoint = "/api/workspace/resume-shape"
    assert client.get(endpoint, headers=headers).json()["shape"]["headline_mode"] == "written"
    empty = client.put(endpoint, headers=headers, json={
        "mode": "auto", "headline_mode": "custom", "custom_headline": "  ",
    })
    assert empty.status_code == 422
    saved = client.put(endpoint, headers=headers, json={
        "mode": "auto", "headline_mode": "custom", "custom_headline": "  Operations   specialist  ",
    })
    assert saved.status_code == 200
    assert saved.json()["shape"]["custom_headline"] == "Operations specialist"
    # Older clients that PUT only section choices must not erase the preference.
    old_client = client.put(endpoint, headers=headers, json={"mode": "custom", "sections": []})
    assert old_client.json()["shape"]["headline_mode"] == "custom"
    assert old_client.json()["shape"]["custom_headline"] == "Operations specialist"
    hidden = client.put(endpoint, headers=headers, json={
        "mode": "auto", "headline_mode": "none", "custom_headline": "Operations specialist",
    })
    assert hidden.status_code == 200
    assert rs.headline_for(hidden.json()["shape"], "Data Engineer") == ""
    skills = client.put(endpoint, headers=headers, json={"mode": "auto", "headline_mode": "skills_only"})
    assert skills.status_code == 200, skills.text
    assert client.get(endpoint, headers=headers).json()["shape"]["headline_mode"] == "skills_only"
    assert rs.headline_for(skills.json()["shape"], "Data Engineer") == ""
    assert rs.writes_name_headline(skills.json()["shape"]) is True
    # `written` falls back to the role alone when the run writes no line.
    assert rs.headline_for(rs.default_shape(), "Data Engineer") == "Data Engineer"
    assert rs.for_run({"resume_shape": saved.json()["shape"]})["custom_headline"] == "Operations specialist"


def test_saving_without_a_mode_is_refused(client, register):

    headers, _ = register("nomode@example.com")
    response = client.put(
        "/api/workspace/resume-shape", headers=headers, json={"max_pages": 1, "sections": []},
    )
    assert response.status_code == 422


def test_the_client_is_served_the_vocabulary_rather_than_duplicating_it(client, register):
    headers, _ = register("vocab@example.com")
    body = client.get("/api/workspace/resume-shape", headers=headers).json()
    assert [s["key"] for s in body["options"]["sections"]] == rs.SECTION_KEYS
    assert [d["value"] for d in body["options"]["depths"]] == list(rs.DEPTHS)
    assert body["options"]["required_sections"] == ["experience"]


def test_the_preview_measures_a_shape_without_saving_it(client, register):
    headers, _ = register("preview@example.com")
    payload = {
        "mode": "custom", "max_pages": 1,
        "sections": [{"key": k, "enabled": True, "depth": "detailed"} for k in rs.SECTION_KEYS],
    }
    full = client.post("/api/workspace/resume-shape/preview", headers=headers, json=payload).json()

    payload["sections"] = [
        {**s, "enabled": s["key"] != "projects"} for s in payload["sections"]
    ]
    fewer = client.post("/api/workspace/resume-shape/preview", headers=headers, json=payload).json()

    assert fewer["fill"] < full["fill"], "dropping a section must shrink the page"
    assert "projects" not in [b["key"] for b in fewer["bands"]]
    assert sum(b["share"] for b in full["bands"]) == pytest.approx(1.0, abs=0.01)
    # Nothing was stored by measuring.
    assert client.get("/api/workspace/resume-shape", headers=headers).json()["chosen"] is False


def test_the_preview_measures_at_the_saved_typography(client, register):
    """The diagram has to move when the reader moves a typography control.

    A preview drawn at the defaults beside controls at 14pt would show the
    reader a page nobody is going to get, which is worse than no preview.
    """

    headers, _ = register("preview-layout@example.com")
    payload = {
        "mode": "custom", "max_pages": 1,
        "sections": [{"key": k, "enabled": True, "depth": "detailed"} for k in rs.SECTION_KEYS],
        "layout": {"font_size_pt": 9.5, "margin_vertical_in": 0.5, "margin_horizontal_in": 0.5,
                   "line_spacing": 0.95},
    }
    small = client.post("/api/workspace/resume-shape/preview", headers=headers, json=payload).json()

    payload["layout"] = {"font_size_pt": 14.0, "margin_vertical_in": 0.3,
                         "margin_horizontal_in": 0.3, "line_spacing": 1.15}
    large = client.post("/api/workspace/resume-shape/preview", headers=headers, json=payload).json()

    assert large["fill"] > small["fill"], (small["fill"], large["fill"])
    assert large["font_size_pt"] == 14.0
    assert large["margin_vertical_in"] == 0.3
    assert large["line_spacing"] == 1.15
    # Stated as an illustration, not as the measured verdict the PDF gets.
    assert "Illustrative estimate" in large["reason"]


# ── A section the model returned in the other legal-looking shape ────────────

def test_projects_or_skills_as_a_bare_list_does_not_fail_the_run():

    from app.services.resumes.tailoring.pipeline import lint_draft_resume

    bullet = "Cut month-end close from 6 days to 2 in 2025."
    for resume in (
        {"name": "A", "projects": [{"name": "P", "bullets": [bullet]}],
         "experience": [{"title": "t", "company": "c", "bullets": [bullet]}]},
        {"name": "A", "skills": [{"title": "T", "items": ["SQL", "Python"]}],
         "experience": [{"title": "t", "company": "c", "bullets": [bullet]}]},
        {"name": "A", "projects": {"items": [{"name": "P", "bullets": [bullet]}]},
         "skills": {"groups": [{"title": "T", "items": ["SQL"]}]}, "experience": []},
        # and outright nonsense, which must degrade rather than raise
        {"name": "A", "projects": "nope", "skills": 42, "experience": []},
    ):
        lint_draft_resume({"resume": resume}, {"role_title": "Analyst"},
                          base_resume="source", job_description="posting")


# ── Saved typography: bounds, defaults, and the run's own snapshot ───────────

def test_the_saved_typography_controls_are_served_with_the_servers_own_bounds(client, register):
    """The slider and the clamp read one tuple.

    A range invented in the browser would let the reader pick 14.5pt and then
    silently receive 14pt, which is a control that lies about what it did.
    """

    headers, _ = register("layout-vocab@example.com")
    body = client.get("/api/workspace/resume-shape", headers=headers).json()
    served = {control["key"]: control for control in body["options"]["layout"]}

    assert set(served) == set(rs.LAYOUT_BOUNDS)
    for key, (minimum, maximum, quantum) in rs.LAYOUT_BOUNDS.items():
        assert (served[key]["min"], served[key]["max"], served[key]["step"]) == (
            minimum, maximum, quantum
        ), key
        assert served[key]["default"] == rs.LAYOUT_DEFAULTS[key], key
        assert served[key]["label"] and served[key]["suffix"], key


def test_a_layout_outside_the_bounds_is_clamped_and_a_nonfinite_one_is_dropped():

    shape = rs.normalize({
        "mode": "custom",
        "layout": {
            "font_size_pt": 99.0,
            "margin_vertical_in": -3.0,
            "margin_horizontal_in": float("inf"),
            "line_spacing": float("nan"),
            "text_size": 12.0,          # not a control at all
        },
    })

    assert shape["layout"]["font_size_pt"] == rs.LAYOUT_BOUNDS["font_size_pt"][1]
    assert shape["layout"]["margin_vertical_in"] == rs.LAYOUT_BOUNDS["margin_vertical_in"][0]
    # Infinity and NaN are not values a document can be set at, so the field is
    # absent rather than stored as something the renderer would have to guess
    # about — which means the renderer's own default, not zero.
    assert "margin_horizontal_in" not in shape["layout"]
    assert "line_spacing" not in shape["layout"]
    assert "text_size" not in shape["layout"]

    resolved = rs.selected_layout(shape)
    assert resolved["margin_horizontal_in"] == rs.LAYOUT_DEFAULTS["margin_horizontal_in"]
    assert resolved["line_spacing"] == rs.LAYOUT_DEFAULTS["line_spacing"]


def test_a_layout_value_that_is_not_a_number_is_left_at_the_default():

    for junk in (True, False, "11", None, [], {}):
        shape = rs.normalize({"mode": "custom", "layout": {"font_size_pt": junk}})
        assert "font_size_pt" not in shape["layout"], junk
        assert rs.selected_layout(shape)["font_size_pt"] == rs.LAYOUT_DEFAULTS["font_size_pt"]


def test_a_legacy_shape_with_no_layout_keeps_the_defaults():
    """Absent fields resolve the documented defaults, never a nearby guess."""

    for raw in (None, {}, {"mode": "auto"}, {"mode": "custom", "sections": []}):
        assert rs.normalize(raw)["layout"] == {}, raw
        assert rs.selected_layout(raw) == rs.LAYOUT_DEFAULTS, raw

    legacy_run = rs.for_run(None)
    assert legacy_run["layout"] == {}
    assert rs.max_pages(legacy_run) == 1


def test_saving_a_layout_outside_the_bounds_stores_the_clamped_values(client, register):
    headers, _ = register("layout-clamp@example.com")

    saved = client.put("/api/workspace/resume-shape", headers=headers, json={
        "mode": "custom", "max_pages": 1, "sections": [],
        "layout": {"font_size_pt": 40, "margin_vertical_in": 0.01, "line_spacing": 3},
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["shape"]["layout"] == {
        "font_size_pt": rs.LAYOUT_BOUNDS["font_size_pt"][1],
        "margin_vertical_in": rs.LAYOUT_BOUNDS["margin_vertical_in"][0],
        "line_spacing": rs.LAYOUT_BOUNDS["line_spacing"][1],
    }

    # The stored copy is the clamped one, not merely the reported one.
    stored = client.get("/api/workspace/resume-shape", headers=headers).json()["shape"]["layout"]
    assert stored["font_size_pt"] == rs.LAYOUT_BOUNDS["font_size_pt"][1]
    assert "margin_horizontal_in" not in stored


def test_the_required_experience_section_cannot_be_hidden_through_the_api(client, register):
    headers, _ = register("required-section@example.com")

    saved = client.put("/api/workspace/resume-shape", headers=headers, json={
        "mode": "custom", "max_pages": 1,
        "sections": [{"key": "experience", "enabled": False, "depth": "brief"}],
    })
    assert saved.status_code == 200, saved.text

    sections = {section["key"]: section for section in saved.json()["shape"]["sections"]}
    assert sections["experience"]["enabled"] is True
    # Forcing it back on is not hiding something else: a control that was never
    # asked to change stays where it was.
    assert rs.hidden_section_keys(saved.json()["shape"]) == []


# ── The run's own work order outlives later account edits ────────────────────


def _overlong_document() -> dict:
    """The corpus fixture with one role grown past the one-page budget.

    MEASURED, NOT GUESSED: at the saved defaults this resolves to one page
    tightened to 9.75pt/0.30in when the ceiling is one, and to two pages at the
    anchor when the ceiling is two. The two answers differ in the PDF page
    tree, which is what makes the document a discriminator for "whose budget is
    this?" rather than a document that looks the same either way.
    """

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    document = deepcopy(json.loads(FIXTURE.read_text()))
    body = document.get("resume", document)
    role = body["experience"][0]
    pool = list(role["bullets"])
    role["bullets"] = [pool[index % len(pool)] for index in range(12)]
    body["experience"] = body["experience"][:1]
    return normalize_resume_for_latex(body)


def _completed_shape_run(
    session, user_id, *, run_id: str = "shape-run", shape=None, page_budget=None
) -> dict:
    from app.models.tables import FINAL_RESUME_ARTIFACT, AgentArtifact, AgentRun
    from app.services.resumes.tailoring.rendering import layout_policy

    run_input = {"base_resume": "x" * 120, "job_description": "y" * 120}
    if shape is not None:
        run_input["resume_shape"] = shape
    result = {
        "kind": "tailoring",
        "run_id": run_id,
        "layout": layout_policy.stored_layout(
            {"section_order": [], "hidden_sections": [], "pins": {}}
        ),
    }
    if page_budget is not None:
        result["page_budget"] = page_budget

    document = _overlong_document()
    session.add(AgentRun(id=run_id, user_id=user_id, kind="tailoring", status="completed",
                         input=run_input, result=result))
    # THE RUN FIRST, COMMITTED. The artifact has a foreign key to it and no ORM
    # relationship to order the two inserts by, so one flush for both is a coin
    # toss the database wins.
    session.commit()
    session.add(AgentArtifact(run_id=run_id, name=FINAL_RESUME_ARTIFACT, kind="json", data=document))
    session.commit()
    return document


def _pages(pdf: bytes) -> int:
    from io import BytesIO

    from pypdf import PdfReader

    return len(PdfReader(BytesIO(pdf)).pages)


def _custom_shape(**overrides) -> dict:
    return rs.normalize({
        "mode": "custom",
        "max_pages": 1,
        "sections": [{"key": key, "enabled": True, "depth": "standard"} for key in rs.SECTION_KEYS],
        **overrides,
    })


def test_a_download_does_not_follow_a_later_settings_change(client, db_sessions, register):
    """A finished resume is not re-fit to settings chosen after it was written."""

    headers, user_id = register("stable-download@example.com")
    session = db_sessions()
    _completed_shape_run(session, user_id, shape=_custom_shape(
        max_pages=2, layout={"font_size_pt": 11.0},
    ))

    before = {
        kind: client.get(f"/api/agent/runs/shape-run/resume.{kind}", headers=headers).content
        for kind in ("pdf", "docx", "txt")
    }
    assert before["pdf"].startswith(b"%PDF-"), "the download has to be a real document"

    saved = client.put("/api/workspace/resume-shape", headers=headers, json={
        "mode": "custom", "max_pages": 1,
        "sections": [
            {"key": key, "enabled": key != "projects", "depth": "brief"}
            for key in rs.SECTION_KEYS
        ],
        "layout": {"font_size_pt": 14.0, "margin_vertical_in": 0.3, "line_spacing": 1.15},
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["shape"]["max_pages"] == 1, "the account really did change"

    after = {
        kind: client.get(f"/api/agent/runs/shape-run/resume.{kind}", headers=headers).content
        for kind in ("pdf", "docx", "txt")
    }
    assert after == before, "the run's own work order is what the download renders"


def test_a_download_uses_the_snapshots_page_budget_not_the_accounts(client, db_sessions, register):
    headers, user_id = register("snapshot-budget@example.com")
    session = db_sessions()
    _completed_shape_run(session, user_id, run_id="two-page-run", shape=_custom_shape(max_pages=2))

    # Edited to one page AFTER the run was queued for two.
    client.put("/api/workspace/resume-shape", headers=headers, json={
        "mode": "auto", "max_pages": 1, "sections": [],
    })

    pdf = client.get("/api/agent/runs/two-page-run/resume.pdf", headers=headers)
    assert pdf.status_code == 200, pdf.text
    assert _pages(pdf.content) == 2, "the run asked for two pages and the download must honour it"


def test_a_run_without_a_snapshot_keeps_its_own_recorded_budget(client, db_sessions, register):
    """A pre-snapshot run is not re-budgeted by the account either.

    It has no `input.resume_shape`, but its own result recorded the budget it
    was written to. That record is the run's; the account's later answer is not.
    """

    headers, user_id = register("legacy-budget@example.com")
    session = db_sessions()
    _completed_shape_run(session, user_id, run_id="legacy-run", page_budget=2)

    client.put("/api/workspace/resume-shape", headers=headers, json={
        "mode": "auto", "max_pages": 1, "sections": [],
    })

    pdf = client.get("/api/agent/runs/legacy-run/resume.pdf", headers=headers)
    assert pdf.status_code == 200, pdf.text
    assert _pages(pdf.content) == 2


def test_the_run_detail_verdict_agrees_with_the_download(client, db_sessions, register):
    """The API's page verdict has to be the verdict FOR the PDF beside it."""

    headers, user_id = register("snapshot-verdict@example.com")
    session = db_sessions()
    _completed_shape_run(session, user_id, run_id="verdict-run", shape=_custom_shape(max_pages=2))

    client.put("/api/workspace/resume-shape", headers=headers, json={
        "mode": "auto", "max_pages": 1, "sections": [],
    })

    detail = client.get("/api/agent/runs/verdict-run", headers=headers).json()
    assert detail["result"]["page_budget"] == 2
    assert detail["result"]["measured_page_count"] == 2
    assert detail["result"]["measurement_supported"] is True
    # The fixture's second page really is thin (31% of its height), and the
    # verdict says so instead of reporting the run as a clean success.
    assert detail["result"]["last_page_fill_ratio"] == pytest.approx(0.31, abs=0.05)
    assert detail["result"]["density_satisfied"] is False
    assert detail["result"]["under_filled"] is True

    pdf = client.get("/api/agent/runs/verdict-run/resume.pdf", headers=headers)
    assert _pages(pdf.content) == detail["result"]["measured_page_count"]


# ── Explicit per-section entry caps ─────────────────────────────────────────
#
# A DEPTH IS "how much of one entry?"; THESE ARE "how many entries?". They are
# the first control that can answer the second question, so the tests come in
# four layers: the served vocabulary, the stored/normalized value, the guarantee
# on the finished document, and the picture the reader is shown before saving.


def _capped(**caps) -> dict:
    """A custom shape whose caps are exactly the ones named."""

    return rs.normalize({
        "mode": "custom",
        "max_pages": 1,
        "sections": [
            {"key": key, "enabled": True, "depth": "standard", "max_entries": caps.get(key)}
            for key in rs.SECTION_KEYS
        ],
    })


def _role(company: str, bullets: int = 3) -> dict:
    return {
        "title": "Analyst",
        "company": company,
        "dates": "2020 - 2021",
        "bullets": [f"Moved a real number at {company}, bullet {n}." for n in range(bullets)],
    }


def _draft(*, roles: int = 4, groups: int = 5, projects: int = 3) -> dict:
    return {"resume": {
        "name": "Example Candidate",
        "contact": ["a@example.com"],
        "summary": "An honest summary of the work.",
        "skills": {"section_title": "Skills", "groups": [
            {"title": f"Group {n}", "items": ["SQL", "Python"]} for n in range(groups)
        ]},
        "experience": [_role(name) for name in ("Alpha", "Beta", "Gamma", "Delta")[:roles]],
        "projects": {"section_title": "Projects", "items": [
            {"name": f"Project {n}", "bullets": ["Built it.", "Shipped it."]} for n in range(projects)
        ]},
        "education": [],
        "certifications": [],
    }}


def test_the_entry_limit_vocabulary_is_served_with_the_servers_own_bounds(client, register):
    """One tuple serves the control and clamps the stored value."""

    headers, _ = register("entry-vocab@example.com")
    served = client.get("/api/workspace/resume-shape", headers=headers).json()["options"]["entry_limits"]

    assert [entry["key"] for entry in served] == [spec["key"] for spec in rs.ENTRY_LIMITS]
    assert all(set(entry) == {"key", "label", "min", "max"} for entry in served), served
    assert all(entry["key"] in rs.SECTION_KEYS for entry in served)
    for spec in rs.ENTRY_LIMITS:
        entry = next(e for e in served if e["key"] == spec["key"])
        assert (entry["min"], entry["max"]) == (spec["min"], spec["max"]), spec["key"]
        assert entry["label"], spec["key"]
    # The offered minimums are the promises: projects may reach zero, a work
    # history and a skills block may not be emptied by a cap.
    assert next(e for e in served if e["key"] == "projects")["min"] == 0
    assert next(e for e in served if e["key"] == "experience")["min"] == 1


def test_an_unset_shape_carries_no_caps_and_every_section_echoes_the_field():
    shaped = rs.default_shape()
    assert all(section["max_entries"] is None for section in shaped["sections"])
    # The field is present on every section so a client can render the state
    # without guessing; only the three limited keys ever carry a number.
    assert all("max_entries" in section for section in rs.normalize({"mode": "custom"})["sections"])


def test_a_cap_is_honoured_only_in_custom_mode():
    auto = rs.normalize({
        "mode": "auto",
        "sections": [{"key": "experience", "enabled": True, "depth": "standard", "max_entries": 2}],
    })
    # Stored... every section echoes it, so a switch back to custom restores it.
    assert [s["max_entries"] for s in auto["sections"] if s["key"] == "experience"] == [2]
    # ...but ignored: auto is "let the writer decide", and hidden quotas would
    # make the one mode that promises no quotas the one with quotas.
    assert rs.max_entries(auto, "experience") is None
    assert rs.max_entries(rs.default_shape(), "experience") is None
    assert rs.max_entries({"mode": "nonsense"}, "experience") is None
    assert rs.max_entries(_capped(experience=2), "experience") == 2
    assert rs.max_entries(_capped(experience=None), "experience") is None


def test_an_invalid_cap_is_ignored_and_a_numeric_out_of_range_one_is_clamped():
    """The same bargain the typography controls strike: never fail a save."""

    for junk in (True, False, "3", 3.0, 2.5, {}, [], object()):
        shape = _capped(experience=junk)
        assert rs.max_entries(shape, "experience") is None, junk

    # Clamped to the offered range, not refused.
    assert rs.max_entries(_capped(experience=99), "experience") == 8
    assert rs.max_entries(_capped(experience=0), "experience") == 1
    assert rs.max_entries(_capped(experience=-4), "experience") == 1
    assert rs.max_entries(_capped(skills=0), "skills") == 1
    assert rs.max_entries(_capped(skills=8), "skills") == 8
    assert rs.max_entries(_capped(projects=99), "projects") == 8
    assert rs.max_entries(_capped(projects=0), "projects") == 0
    assert rs.max_entries(_capped(projects=-1), "projects") == 0
    assert rs.max_entries(_capped(projects=4), "projects") == 4


def test_a_cap_on_a_section_that_has_no_limit_is_dropped():
    """A client cannot invent a fourth control by sending a key the server ignores."""

    assert rs.max_entries(_capped(education=4), "education") is None
    assert rs.max_entries(_capped(summary=2), "summary") is None

    raw = rs.normalize({
        "mode": "custom",
        "sections": [
            {"key": "skills", "enabled": True, "depth": "standard", "max_entries": 3},
            {"key": "hobbies", "enabled": True, "depth": "standard", "max_entries": 2},
        ],
    })
    assert set(s["key"] for s in raw["sections"]) == set(rs.SECTION_KEYS)
    assert "hobbies" not in [s["key"] for s in raw["sections"]]
    assert rs.max_entries(raw, "skills") == 3


def test_a_zero_project_cap_is_an_omission_not_an_empty_heading():
    shape = _capped(projects=0)
    assert rs.hidden_section_keys(shape) == ["projects"]
    assert "projects" not in rs.enabled_section_keys(shape)
    # One project is not an omission, and a project cap does not touch sections
    # the user never asked about.
    assert rs.hidden_section_keys(_capped(projects=1)) == []
    assert rs.enabled_section_keys(_capped(projects=1)) == rs.SECTION_KEYS


def test_the_api_stores_the_clamped_caps_and_echoes_them_back(client, register):
    headers, _ = register("entry-roundtrip@example.com")
    saved = client.put("/api/workspace/resume-shape", headers=headers, json={
        "mode": "custom", "max_pages": 1,
        "sections": [
            {"key": "skills", "enabled": True, "depth": "standard", "max_entries": 99},
            {"key": "experience", "enabled": True, "depth": "standard", "max_entries": "4"},
            {"key": "projects", "enabled": True, "depth": "standard", "max_entries": 0},
            {"key": "education", "enabled": True, "depth": "standard", "max_entries": 3},
        ],
    })
    assert saved.status_code == 200, saved.text
    sections = {section["key"]: section for section in saved.json()["shape"]["sections"]}
    assert sections["skills"]["max_entries"] == 8, "out of range clamps to the offered maximum"
    assert sections["experience"]["max_entries"] is None, "a string is not an answer"
    assert sections["projects"]["max_entries"] == 0
    assert sections["education"]["max_entries"] is None, "no control is offered for education"
    assert all("max_entries" in section for section in sections.values())

    # The stored copy is the clamped one, and it comes back on the next visit.
    reloaded = client.get("/api/workspace/resume-shape", headers=headers).json()
    assert reloaded["chosen"] is True
    stored = {section["key"]: section for section in reloaded["shape"]["sections"]}
    assert stored["skills"]["max_entries"] == 8
    assert stored["projects"]["max_entries"] == 0

    # Explicit null clears the cap back to dynamic; omission does the same.
    cleared = client.put("/api/workspace/resume-shape", headers=headers, json={
        "mode": "custom", "max_pages": 1,
        "sections": [
            {"key": "skills", "enabled": True, "depth": "standard", "max_entries": None},
            {"key": "projects", "enabled": True, "depth": "standard"},
        ],
    })
    assert cleared.status_code == 200, cleared.text
    # PUT echoes the same vocabulary GET serves, entry_limits included, so a
    # client may render the control after a save without a second request.
    assert cleared.json()["options"]["entry_limits"] == saved.json()["options"]["entry_limits"]
    after = {section["key"]: section for section in cleared.json()["shape"]["sections"]}
    assert after["skills"]["max_entries"] is None
    assert after["projects"]["max_entries"] is None


def test_more_roles_than_the_cap_drops_the_planners_cheapest_decisions_first():
    from app.services.resumes.tailoring.pipeline import enforce_entry_limits

    plan = {"role_plan": [
        {"employer": "Alpha", "title": "Analyst", "decision": "keep"},
        {"employer": "Beta", "title": "Analyst", "decision": "omit"},
        {"employer": "Gamma", "title": "Analyst", "decision": "keep"},
        {"employer": "Delta", "title": "Analyst", "decision": "header"},
    ]}
    draft = _draft(roles=4)
    out, cuts = enforce_entry_limits(draft, _capped(experience=2), plan)

    kept = out["resume"]["experience"]
    assert [role["company"] for role in kept] == ["Alpha", "Gamma"]
    # The omit goes before the header, and both go before a role the plan chose
    # to keep — the cap reads the plan rather than the list's tail.
    assert any("Beta" in cut for cut in cuts)
    assert any("Delta" in cut for cut in cuts)
    assert not any("Alpha" in cut or "Gamma" in cut for cut in cuts)
    # The kept roles are untouched: same bullets, same order, no re-wording.
    assert kept[0]["bullets"] == draft["resume"]["experience"][0]["bullets"]
    assert kept[1]["bullets"] == draft["resume"]["experience"][2]["bullets"]


def test_a_role_cap_never_empties_the_work_history():
    from app.services.resumes.tailoring.pipeline import enforce_entry_limits

    # Even a plan that priced every role as expendable cannot reach zero: the
    # offered minimum is 1, and the kept role is the most recent of equals.
    plan = {"role_plan": [
        {"employer": name, "title": "Analyst", "decision": "omit"}
        for name in ("Alpha", "Beta", "Gamma", "Delta")
    ]}
    out, _ = enforce_entry_limits(_draft(roles=4), _capped(experience=1), plan)
    kept = out["resume"]["experience"]
    assert len(kept) == 1
    assert kept[0]["company"] == "Alpha"


def test_skill_groups_and_projects_are_capped_from_the_tail():
    from app.services.resumes.tailoring.pipeline import enforce_entry_limits

    out, cuts = enforce_entry_limits(_draft(groups=5, projects=3), _capped(skills=3, projects=2))
    body = out["resume"]
    assert [group["title"] for group in body["skills"]["groups"]] == ["Group 0", "Group 1", "Group 2"]
    assert [item["name"] for item in body["projects"]["items"]] == ["Project 0", "Project 1"]
    assert len(cuts) == 2


def test_zero_projects_empties_the_section_and_hides_it():
    from app.services.resumes.tailoring.pipeline import _section_plan, enforce_entry_limits

    shape = _capped(projects=0)
    out, cuts = enforce_entry_limits(_draft(projects=3), shape)
    assert out["resume"]["projects"]["items"] == []
    sections, hidden = _section_plan(out["resume"], shape)
    assert "projects" in hidden
    assert "projects" not in sections
    assert any("0-project" in cut for cut in cuts)


def test_the_planners_project_plan_chooses_which_project_yields():
    from app.services.resumes.tailoring.pipeline import enforce_entry_limits

    plan = {"project_plan": [
        {"name": "Project 0", "decision": "keep"},
        {"name": "Project 1", "decision": "omit"},
        {"name": "Project 2", "decision": "keep"},
    ]}
    out, cuts = enforce_entry_limits(_draft(projects=3), _capped(projects=2), plan)
    assert [item["name"] for item in out["resume"]["projects"]["items"]] == ["Project 0", "Project 2"]
    assert any("Project 1" in cut for cut in cuts)


def test_a_project_the_planner_omitted_is_removed_even_without_a_cap():
    """The plan's selection is not a preference, so it has a deterministic half."""

    from app.services.resumes.tailoring.pipeline import enforce_plan_omissions

    draft = _draft(projects=3)
    plan = {"project_plan": [
        {"name": "Project 0", "decision": "keep"},
        {"name": "Project 1", "decision": "omit", "reason": "duplicates the roles"},
        {"name": "Project 2", "decision": "trim"},
    ]}
    # Auto mode, every cap dynamic: a `project_plan: omit` still binds, because
    # the page was told to follow the plan and a later pass can resurrect it.
    out, cuts = enforce_plan_omissions(draft, plan)
    assert [item["name"] for item in out["resume"]["projects"]["items"]] == [
        "Project 0", "Project 2",
    ]
    assert any("Project 1" in cut and "omitted" in cut for cut in cuts)

    # No plan, an empty plan, or a plan that names other projects changes nothing.
    for other in (None, {}, {"project_plan": []}, {"project_plan": [
        {"name": "Some Other Project", "decision": "omit"},
    ]}):
        assert enforce_plan_omissions(draft, other)[0] == draft, other


def test_the_lint_holds_the_project_plan_against_the_page():
    from app.services.resumes.tailoring.pipeline import lint_draft_resume

    plan = {"project_plan": [
        {"name": "Project 1", "decision": "omit", "reason": "weak for this posting"},
        {"name": "Missing Project", "decision": "keep"},
        {"name": "Project 2", "decision": "trim"},
    ]}
    findings = lint_draft_resume(
        _draft(projects=3), {}, shape=rs.normalize({"mode": "auto"}),
        base_resume="source", job_description="posting", positioning_plan=plan,
    )
    assert any("positioning plan decided OMIT" in f and "Project 1" in f for f in findings), findings
    assert any("Missing Project" in f and "not on the page" in f for f in findings), findings


def test_a_screened_skill_group_outranks_unscreened_vocabulary():
    """A cap must not delete a keyword the plan placed in Skills on purpose."""

    from app.services.resumes.tailoring.pipeline import enforce_entry_limits

    draft = _draft(groups=3)
    draft["resume"]["skills"]["groups"] = [
        {"title": "Group 0", "items": ["Excel"]},
        {"title": "Group 1", "items": ["Filing"]},
        {"title": "Group 2", "items": ["Tableau"]},
    ]
    plan = {"term_map": [
        {"term": "Tableau", "support": "direct", "print_as": "Tableau", "placement": "skills"},
    ]}
    out, _ = enforce_entry_limits(draft, _capped(skills=2), plan)
    kept = [group["title"] for group in out["resume"]["skills"]["groups"]]
    # The screened group is last in document order and survives; the unscreened
    # middle group is what goes.
    assert kept == ["Group 0", "Group 2"]


def test_auto_and_dynamic_caps_change_nothing_at_all():
    from app.services.resumes.tailoring.pipeline import enforce_entry_limits

    draft = _draft(roles=4, groups=5, projects=3)
    before = deepcopy(draft)

    for shape in (
        rs.normalize({"mode": "auto"}),
        _capped(),                              # custom, every cap dynamic
        rs.normalize({"mode": "custom"}),       # custom, fields absent
        rs.default_shape(),                     # nothing chosen yet
    ):
        out, cuts = enforce_entry_limits(draft, shape)
        assert cuts == [], shape["mode"]
        assert out == before, shape["mode"]

    # A shape that STORED caps in auto still changes nothing.
    auto_with_caps = rs.normalize({
        "mode": "auto",
        "sections": [
            {"key": key, "enabled": True, "depth": "standard", "max_entries": 1}
            for key in ("skills", "experience", "projects")
        ],
    })
    out, cuts = enforce_entry_limits(draft, auto_with_caps)
    assert cuts == []
    assert out == before


def test_a_cap_never_invents_or_refills_an_entry():
    from app.services.resumes.tailoring.pipeline import enforce_entry_limits

    draft = _draft(roles=2, groups=2, projects=1)
    out, cuts = enforce_entry_limits(draft, _capped(skills=8, experience=8, projects=8))
    body = out["resume"]
    # Fewer entries than the cap is a finished document, not a shortfall: no
    # filler project, no invented skill group, no restored role.
    assert len(body["experience"]) == 2
    assert len(body["skills"]["groups"]) == 2
    assert len(body["projects"]["items"]) == 1
    assert cuts == []


def test_the_cap_applies_to_the_inner_resume_and_leaves_the_wrapper_intact():
    from app.services.resumes.tailoring.pipeline import enforce_entry_limits

    out, _ = enforce_entry_limits(_draft(groups=5), _capped(skills=2))
    assert list(out) == ["resume"]
    assert len(out["resume"]["skills"]["groups"]) == 2

    # The other legal spelling — a bare resume with no wrapper — is capped too.
    bare = _draft(groups=5)["resume"]
    out_bare, _ = enforce_entry_limits(bare, _capped(skills=2))
    assert "resume" not in out_bare or not isinstance(out_bare.get("resume"), dict)
    assert len(out_bare["skills"]["groups"]) == 2


def test_the_lint_names_the_entries_the_cap_will_cut():
    from app.services.resumes.tailoring.pipeline import lint_draft_resume

    plan = {"role_plan": [
        {"employer": "Delta", "title": "Analyst", "decision": "omit"},
    ]}
    findings = lint_draft_resume(
        _draft(roles=4, groups=5, projects=3), {}, shape=_capped(experience=2, skills=3, projects=1),
        base_resume="source", job_description="posting", positioning_plan=plan,
    )
    cap_findings = [finding for finding in findings if "the candidate asked for" in finding
                    and ("work role" in finding or "skill group" in finding or "project" in finding)]
    assert any("at most 2 work role" in finding for finding in cap_findings), cap_findings
    assert any("at most 3 skill group" in finding for finding in cap_findings), cap_findings
    assert any("at most 1 project" in finding for finding in cap_findings), cap_findings

    # ...and nothing is said at all when the candidate did not choose a cap.
    auto_findings = lint_draft_resume(
        _draft(roles=4, groups=5, projects=3), {}, shape=rs.normalize({"mode": "auto"}),
        base_resume="source", job_description="posting", positioning_plan=plan,
    )
    assert not [f for f in auto_findings if "the candidate asked for" in f and "work role" in f]


def test_the_preview_draws_the_counts_the_reader_chose():
    from app.services.resumes.resume_shape_preview import _sized_resume

    parsed = {
        "candidate": {"name": "Example"},
        "skills": [f"Tool {n}" for n in range(30)],
        "experience": [
            {"title": f"Role {n}", "company": "Co", "dates": "2020", "highlights": ["Did a thing."]}
            for n in range(4)
        ],
        "projects": [
            {"name": f"Project {n}", "highlights": ["Built it.", "Shipped it."]} for n in range(4)
        ],
        "education": [],
        "certifications": [],
    }
    sized = _sized_resume(parsed, _capped(skills=2, experience=1, projects=1))["resume"]
    assert len(sized["skills"]["groups"]) == 2
    assert len(sized["experience"]) == 1
    assert len(sized["projects"]["items"]) == 1

    # Zero projects draws no Projects band rather than a heading over nothing.
    none = _sized_resume(parsed, _capped(projects=0))["resume"]
    assert "projects" not in none

    # No caps at all is the sketch the preview always drew.
    sketch = _sized_resume(parsed, _capped())["resume"]
    assert len(sketch["skills"]["groups"]) == 3
    assert len(sketch["experience"]) == 4
    assert len(sketch["projects"]["items"]) == 4


def test_a_saved_vocabulary_entry_limit_is_drawn_and_enforced_from_one_spec():
    """The control the browser draws cannot offer a value the store refuses."""

    for spec in rs.ENTRY_LIMITS:
        at_min = _capped(**{spec["key"]: spec["min"]})
        assert rs.max_entries(at_min, spec["key"]) == spec["min"]
        at_max = _capped(**{spec["key"]: spec["max"]})
        assert rs.max_entries(at_max, spec["key"]) == spec["max"]
        beyond = _capped(**{spec["key"]: spec["max"] + 100})
        assert rs.max_entries(beyond, spec["key"]) == spec["max"]


def test_the_run_snapshot_freezes_the_caps_it_was_queued_with():
    """A later account edit cannot re-cap a document already written."""

    raw = {
        "mode": "custom", "max_pages": 1,
        "sections": [
            {"key": "skills", "enabled": True, "depth": "standard", "max_entries": 3},
            {"key": "experience", "enabled": True, "depth": "standard", "max_entries": 2},
            {"key": "projects", "enabled": True, "depth": "standard", "max_entries": 0},
        ],
    }
    snapshot = rs.for_run({"resume_shape": raw})
    assert rs.max_entries(snapshot, "skills") == 3
    assert rs.max_entries(snapshot, "experience") == 2
    assert rs.max_entries(snapshot, "projects") == 0
    assert "projects" in rs.hidden_section_keys(snapshot)

    # A run queued before this existed has no caps to obey, only the defaults.
    legacy = rs.for_run(None)
    assert rs.max_entries(legacy, "experience") is None
    assert rs.max_entries(legacy, "projects") is None
