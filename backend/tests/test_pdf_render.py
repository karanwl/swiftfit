
from __future__ import annotations

import io
import json
import pathlib

import pytest
from pypdf import PdfReader

from app.services.resumes.tailoring.rendering import document, layout_fit, pdf_render
from app.services.resumes.tailoring.rendering.pdf_render import _Cursor
from app.services.resumes.tailoring.rendering.pdf_writer import PdfDocument, _escape

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json"

LAYOUTS = [
    (10.0, 0.55, 1.0),
    (9.0, 0.55, 1.0),
    (9.0, 0.30, 1.0),
    (8.0, 0.55, 1.0),
    (9.0, 0.55, 0.9),
    (10.0, 1.00, 1.2),
    (8.5, 0.40, 1.1),
    (12.0, 0.55, 1.0),
]

@pytest.fixture(scope="module")
def resume() -> dict:

    data = json.loads(FIXTURE.read_text())
    return data.get("resume", data)

def _read(pdf: bytes) -> PdfReader:
    return PdfReader(io.BytesIO(pdf))

def _text(pdf: bytes) -> str:
    return "\n".join(page.extract_text() for page in _read(pdf).pages)

def _drawn_height(data: dict, font: float, margin: float, spacing: float) -> float:

    doc = PdfDocument(layout_fit.PAGE_WIDTH_PT, 1e7)
    plan = layout_fit._plan_for(data, None, None)
    cursor = _Cursor(
        doc,
        left_pt=margin * 72,
        top_pt=margin * 72,
        column_pt=layout_fit._column_pt(margin),
        usable_pt=1e7,
        # A one-page-per-1e7pt-tall-page probe still has to name its right edge;
        # `_Cursor` records horizontal overflow against the literal margin, and
        # this harness only ever reads `cursor.y`.
        right_margin_pt=margin * 72,
    )
    pdf_render._draw_header(cursor, plan["header"], font, spacing)
    for section in document.visible_sections(plan):
        pdf_render._draw_heading(cursor, section["title"], spacing)
        first = True
        for group in document.printable_groups(section):
            for block in document.printable_blocks(group):
                if not first:
                    cursor.advance(layout_fit.PARSKIP_PT)
                pdf_render._draw_block(cursor, block, font, spacing)
                first = False
    return cursor.y

# ── The invariant ────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("font", "margin", "spacing"), LAYOUTS)
def test_drawn_height_equals_the_model_exactly(resume, font, margin, spacing):

    drawn = _drawn_height(resume, font, margin, spacing)
    model = layout_fit.estimate_body_height_pt(
        resume, font_size_pt=font, margin_horizontal_in=margin, line_spacing=spacing
    )
    assert drawn == pytest.approx(model, abs=0.001)

def test_wrap_runs_preserves_every_word():
    runs = document.rich_runs(
        "Led a team of **seven** across supply-chain, pricing and forecasting"
    )
    lines = layout_fit.wrap_runs(runs, 150.0, 10.0)
    rebuilt = " ".join("".join(text for text, _ in line) for line in lines).split()
    original = "".join(str(run.get("text") or "") for run in runs).split()
    assert rebuilt == original

def test_wrap_runs_agrees_with_the_count_it_replaced():

    for column in (80.0, 150.0, 300.0, 470.0):
        runs = document.rich_runs("alpha beta **gamma delta** epsilon zeta eta theta iota")
        assert layout_fit.runs_line_count(runs, column, 10.0) == len(
            layout_fit.wrap_runs(runs, column, 10.0)
        )

def test_wrap_runs_keeps_bold_attribution_across_a_break():
    runs = document.rich_runs("aaa bbb ccc **ddd eee fff** ggg hhh")
    lines = layout_fit.wrap_runs(runs, 60.0, 10.0)
    bolded = {
        text.strip()
        for line in lines
        for text, bold in line
        if bold and text.strip()
    }
    assert bolded and all(word in {"ddd", "eee", "fff"} for word in " ".join(bolded).split())

def test_no_drawn_line_overflows_its_column():

    runs = document.rich_runs(
        "Implemented a daily scheduled pipeline that filters target postings and stages resumes"
    )
    column = 200.0
    for line in layout_fit.wrap_runs(runs, column, 10.0):
        pieces = [(t, b) for t, b in line]
        while pieces and not pieces[-1][0].strip():
            pieces.pop()
        if pieces:
            pieces[-1] = (pieces[-1][0].rstrip(), pieces[-1][1])
        width = sum(layout_fit.text_width_pt(t, 10.0, bold=b) for t, b in pieces)
        if len([t for t, _ in pieces if t.strip()]) > 1:
            assert width <= column + 0.01

# ── The document that comes out ──────────────────────────────────────────────

def test_renders_a_readable_pdf(resume):
    pdf = pdf_render.render_resume_pdf(resume, title="Resume")
    reader = _read(pdf)
    assert pdf.startswith(b"%PDF-1.4")
    assert pdf.rstrip().endswith(b"%%EOF")
    assert len(reader.pages) >= 1
    text = _text(pdf)
    assert resume["name"] in text
    assert "PROFESSIONAL SUMMARY" in text

def test_the_pdf_is_small_because_nothing_is_embedded(resume):

    pdf = pdf_render.render_resume_pdf(resume)
    assert len(pdf) < 200_000

def test_entry_dates_are_right_aligned_not_stringified(resume):

    pdf = pdf_render.render_resume_pdf(resume)
    text = _text(pdf)
    assert "'placeholder'" not in text
    assert "'ref':" not in text

def test_hidden_sections_are_not_drawn(resume):
    everything = _text(pdf_render.render_resume_pdf(resume))
    assert "SKILLS" in everything
    without = _text(pdf_render.render_resume_pdf(resume, hidden_sections=["skills"]))
    assert "SKILLS" not in without

def test_section_order_is_honoured(resume):
    order = ["education", "summary"]
    text = _text(pdf_render.render_resume_pdf(resume, section_order=order))
    assert text.index("EDUCATION") < text.index("PROFESSIONAL SUMMARY")

def test_a_longer_document_paginates(resume):

    one = _read(pdf_render.render_resume_pdf(resume, font_size_pt=8.0))
    many = _read(pdf_render.render_resume_pdf(resume, font_size_pt=14.0))
    assert len(many.pages) > len(one.pages)
    for page in many.pages:
        assert float(page.mediabox.height) == pytest.approx(layout_fit.PAGE_HEIGHT_PT)

def test_page_count_matches_what_the_renderer_emitted(resume):
    for font, margin, spacing in LAYOUTS:
        pdf = pdf_render.render_resume_pdf(
            resume, font_size_pt=font, margin_horizontal_in=margin,
            margin_vertical_in=margin, line_spacing=spacing,
        )
        counted = pdf_render.rendered_page_count(
            resume, font_size_pt=font, margin_horizontal_in=margin,
            margin_vertical_in=margin, line_spacing=spacing,
        )
        assert counted == len(_read(pdf).pages)

def test_layout_arguments_are_clamped_like_the_latex_path(resume):

    absurd = pdf_render.render_resume_pdf(
        resume, font_size_pt=900.0, margin_horizontal_in=-5.0, line_spacing=99.0
    )
    clamped = pdf_render.render_resume_pdf(
        resume,
        font_size_pt=layout_fit.MAX_FONT_SIZE_PT,
        margin_horizontal_in=layout_fit.MIN_MARGIN_IN,
        line_spacing=layout_fit.MAX_LINE_SPACING,
    )
    assert absurd == clamped

def test_an_empty_resume_still_produces_a_page():
    pdf = pdf_render.render_resume_pdf({})
    assert len(_read(pdf).pages) == 1

# ── Escaping and encoding ────────────────────────────────────────────────────

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("(remote)", rb"\(remote\)"),
        (r"back\slash", rb"back\\slash"),
        ("plain", b"plain"),
    ],
)
def test_pdf_strings_are_escaped(raw, expected):

    assert _escape(raw) == expected

def test_typographic_punctuation_survives_as_winansi():

    assert _escape("•") == rb"\225"
    assert _escape("é") == rb"\351"

def test_unrepresentable_characters_are_dropped_not_mangled():

    assert _escape("ab中cd") == b"abcd"

def test_a_resume_containing_pdf_syntax_still_renders():
    data = {
        "name": "Ada (Lovelace)",
        "contact": "ada@example.com",
        "summary": r"Built a parser for \(escaped\) input (really)",
    }
    text = _text(pdf_render.render_resume_pdf(data))
    assert "Ada (Lovelace)" in text
    assert "(really)" in text

# ── The endpoint ─────────────────────────────────────────────────────────────

def _run_with_resume(db_sessions, user_id: int, resume: dict, **result_extra):

    from app.models.tables import AgentArtifact, AgentRun

    session = db_sessions()
    try:
        session.add(
            AgentRun(
                id="r1", user_id=user_id, kind="tailoring", status="succeeded",
                result={"kind": "tailoring", "latex": "x", **result_extra},
            )
        )
        session.commit()
        session.add(AgentArtifact(run_id="r1", name="final_resume", data=resume))
        session.commit()
    finally:
        session.close()

def test_the_endpoint_returns_a_pdf(client, db_sessions, register, resume):
    headers, user_id = register("owner@example.com")
    _run_with_resume(db_sessions, user_id, resume)

    response = client.get("/api/agent/runs/r1/resume.pdf", headers=headers)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF-1.4")
    assert "inline" in response.headers["content-disposition"]
    assert resume["name"] in _text(response.content)

def test_the_pdf_is_never_cached_by_a_proxy(client, db_sessions, register, resume):

    headers, user_id = register("owner@example.com")
    _run_with_resume(db_sessions, user_id, resume)

    response = client.get("/api/agent/runs/r1/resume.pdf", headers=headers)

    assert "private" in response.headers["cache-control"]
    assert "no-store" in response.headers["cache-control"]

def test_a_hand_edited_resume_is_refused_rather_than_silently_wrong(
    client, db_sessions, register, resume
):

    headers, user_id = register("owner@example.com")
    _run_with_resume(db_sessions, user_id, resume, manual_latex_saved=True)

    response = client.get("/api/agent/runs/r1/resume.pdf", headers=headers)

    assert response.status_code == 409
    assert "browser" in response.json()["detail"]

def test_a_run_with_no_structured_draft_says_so(client, db_sessions, register):

    from app.models.tables import AgentRun

    headers, user_id = register("owner@example.com")
    session = db_sessions()
    try:
        session.add(
            AgentRun(id="r1", user_id=user_id, kind="tailoring", status="succeeded",
                     result={"kind": "tailoring", "latex": "x"})
        )
        session.commit()
    finally:
        session.close()

    response = client.get("/api/agent/runs/r1/resume.pdf", headers=headers)

    assert response.status_code == 400
    assert "re-tailor" in response.json()["detail"].lower()

def test_another_users_resume_is_not_reachable(client, db_sessions, register, resume):

    _, owner_id = register("owner@example.com")
    _run_with_resume(db_sessions, owner_id, resume)
    intruder_headers, _ = register("intruder@example.com")

    response = client.get("/api/agent/runs/r1/resume.pdf", headers=intruder_headers)

    assert response.status_code == 404

def test_the_stored_layout_is_applied(client, db_sessions, register, resume):

    headers, user_id = register("owner@example.com")
    _run_with_resume(
        db_sessions, user_id, resume,
        layout={"hidden_sections": ["skills"], "font_size_pt": 9.0, "margin_horizontal_in": 0.4},
    )

    text = _text(client.get("/api/agent/runs/r1/resume.pdf", headers=headers).content)

    assert "SKILLS" not in text
    assert "PROFESSIONAL SUMMARY" in text

def test_a_long_entry_title_wraps_instead_of_colliding_with_its_dates(resume):

    from app.services.resumes.tailoring.rendering import document
    from app.services.resumes.tailoring.rendering.layout_fit import entry_title_column_pt, text_width_pt, wrap_runs

    block = {
        "kind": "entry",
        "parts": [{"text": "Mathematics Teacher - Whetstone High School, Columbus City Schools"}],
        "right": {"text": "August 2016 - June 2025"},
    }
    column, font = 500.0, 10.0
    reserved = entry_title_column_pt(block, column, font)
    assert reserved < column

    lines = wrap_runs(
        [{"text": document.join_parts(block["parts"]), "bold": True}], reserved, font
    )
    widest = max(
        sum(text_width_pt(chunk, font, bold=bold) for chunk, bold in line) for line in lines
    )
    dates = text_width_pt(block["right"]["text"], font)
    assert widest + dates <= column, "title and dates must not share the same points"

def test_an_entry_with_no_dates_keeps_the_whole_column(resume):
    from app.services.resumes.tailoring.rendering.layout_fit import entry_title_column_pt

    block = {"kind": "entry", "parts": [{"text": "Some Role"}], "right": {"text": ""}}
    assert entry_title_column_pt(block, 500.0, 10.0) == 500.0

def test_the_layout_the_fitter_chooses_actually_renders_within_budget(resume):

    from app.services.resumes.tailoring.rendering.layout_fit import fit_layout
    from app.services.resumes.tailoring.rendering.pdf_render import rendered_page_count

    for budget, relax in ((1, False), (2, False), (1, True), (2, True)):
        fit = fit_layout(resume, max_pages=budget, relax=relax)
        drawn = rendered_page_count(
            resume,
            margin_vertical_in=fit["margin_vertical_in"],
            margin_horizontal_in=fit["margin_horizontal_in"],
            font_size_pt=fit["font_size_pt"],
            line_spacing=fit["line_spacing"],
        )
        if fit["fits"]:
            assert drawn <= budget, (
                f"fitter promised {budget} page(s) at {fit['font_size_pt']}pt "
                f"({fit['estimated_pages']:.3f} estimated) and the renderer drew {drawn}"
            )

def test_a_relaxed_sparse_page_still_draws_as_one_page(resume):
    """THE ROOMY HALF PACKS TOWARD A FULL PAGE, which is the direction that
    spills. `estimate_pages` compares one total height while `pdf_render`
    breaks per BLOCK, so a layout opened to 0.98 estimated is exactly where a
    block-sized rounding error becomes a second sheet carrying two lines."""

    from copy import deepcopy

    from app.services.resumes.tailoring.rendering.layout_fit import fit_layout
    from app.services.resumes.tailoring.rendering.pdf_render import rendered_page_count

    data = deepcopy(resume)
    roles = data["resume"]["experience"] if "resume" in data else data["experience"]
    for trim in range(1, 9):
        for role in roles:
            if len(role.get("bullets") or []) > 1:
                role["bullets"].pop()
        fit = fit_layout(data, max_pages=1, relax=True)
        if not fit["fits"]:
            continue
        drawn = rendered_page_count(
            data,
            margin_vertical_in=fit["margin_vertical_in"],
            margin_horizontal_in=fit["margin_horizontal_in"],
            font_size_pt=fit["font_size_pt"],
            line_spacing=fit["line_spacing"],
        )
        assert drawn == 1, (
            f"trim {trim}: fitter opened to {fit['estimated_pages']:.3f} pages at "
            f"{fit['margin_horizontal_in']}in/{fit['line_spacing']} and the renderer drew {drawn}"
        )

# ── The same run, as a Word file ─────────────────────────────────────────────
#
# The .docx route shares every refusal with the PDF one — they are properties of
# the RUN, not of the format — so what is tested here is that the sharing is
# real rather than re-implemented, plus the two things that differ.

def test_the_run_downloads_as_a_word_file(client, db_sessions, register, resume):
    from app.services.resumes.resume_extract import _docx_text

    headers, user_id = register("owner@example.com")
    _run_with_resume(db_sessions, user_id, resume)

    response = client.get("/api/agent/runs/r1/resume.docx", headers=headers)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    # ATTACHMENT, not inline: there is no preview here to be honest about, and
    # a browser asked to render a .docx inline downloads it anyway or shows a
    # blank tab.
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "private, no-store"
    assert resume["name"] in _docx_text(response.content)

def test_the_word_file_is_somebody_elses_business_too(client, db_sessions, register, resume):
    _, owner_id = register("owner@example.com")
    _run_with_resume(db_sessions, owner_id, resume)
    intruder_headers, _ = register("intruder@example.com")

    assert client.get("/api/agent/runs/r1/resume.docx", headers=intruder_headers).status_code == 404
    assert client.get("/api/agent/runs/r1/resume.docx").status_code == 404  # the local account does not own it

def test_a_hand_edited_resume_refuses_every_format(client, db_sessions, register, resume):

    headers, user_id = register("owner@example.com")
    _run_with_resume(db_sessions, user_id, resume, manual_latex_saved=True)

    for path in ("resume.pdf", "resume.docx", "resume.txt"):
        assert client.get(f"/api/agent/runs/r1/{path}", headers=headers).status_code == 409, path

def test_the_stored_layout_reaches_the_word_file(client, db_sessions, register, resume):
    from app.services.resumes.resume_extract import _docx_text

    headers, user_id = register("owner@example.com")
    _run_with_resume(
        db_sessions, user_id, resume, layout={"hidden_sections": ["skills"]},
    )

    text = _docx_text(client.get("/api/agent/runs/r1/resume.docx", headers=headers).content)

    assert "Technical Skills" not in text
    assert "PROFESSIONAL SUMMARY" in text

# ── The same run, as plain text ──────────────────────────────────────────────
#
# The last step of an application is often a TEXTAREA rather than an upload,
# and the only way to fill one used to be drag-selecting the PDF. Same run,
# same document plan, same refusals — see `test_a_hand_edited_resume_refuses_
# every_format`, which this format is now part of.

def test_the_run_downloads_as_plain_text(client, db_sessions, register, resume):
    headers, user_id = register("owner@example.com")
    _run_with_resume(db_sessions, user_id, resume)

    response = client.get("/api/agent/runs/r1/resume.txt", headers=headers)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["cache-control"] == "private, no-store"
    body = response.content.decode("utf-8")
    assert resume["name"] in body

def test_the_text_is_the_same_document_the_word_file_is(client, db_sessions, register, resume):
    """Not a fourth opinion about the resume — the same plan, flattened.

    The formats drifted apart once already. What keeps them together is that
    both walk the document plan rather than the stored fields.
    """

    from app.services.resumes.resume_extract import _docx_text

    headers, user_id = register("owner@example.com")
    _run_with_resume(db_sessions, user_id, resume)

    text = client.get("/api/agent/runs/r1/resume.txt", headers=headers).content.decode("utf-8")
    docx = _docx_text(client.get("/api/agent/runs/r1/resume.docx", headers=headers).content)

    for line in (resume["name"], "Professional Summary".upper()):
        assert line.lower() in text.lower(), line
    # Every role title in the Word file is in the text file, in the same order.
    titles = [role["title"] for role in resume["experience"] if role.get("title")]
    positions = [text.find(title) for title in titles]
    assert all(position >= 0 for position in positions), (
        f"a role the .docx sets is missing from the text: {titles}"
    )
    assert positions == sorted(positions), "the text file reordered the roles"
    for title in titles:
        assert title in docx

def test_the_stored_layout_reaches_the_text_file(client, db_sessions, register, resume):
    """A section the reader hid is hidden in the paste, too."""

    headers, user_id = register("owner@example.com")
    _run_with_resume(db_sessions, user_id, resume, layout={"hidden_sections": ["skills"]})

    text = client.get("/api/agent/runs/r1/resume.txt", headers=headers).content.decode("utf-8")

    assert "TECHNICAL SKILLS" not in text.upper()
    assert "PROFESSIONAL SUMMARY" in text.upper()

def test_the_text_file_is_somebody_elses_business_too(client, db_sessions, register, resume):
    _, owner_id = register("owner@example.com")
    _run_with_resume(db_sessions, owner_id, resume)
    intruder_headers, _ = register("intruder@example.com")

    assert client.get("/api/agent/runs/r1/resume.txt", headers=intruder_headers).status_code == 404
    assert client.get("/api/agent/runs/r1/resume.txt").status_code == 404  # the local account does not own it

def test_the_text_carries_no_tab_characters(client, db_sessions, register, resume):
    """A tab in a textarea moves focus and submits the form.

    `render_resume_text` uses an em dash between an entry and its dates for
    exactly this reason; this is the guard that keeps it that way.
    """

    headers, user_id = register("owner@example.com")
    _run_with_resume(db_sessions, user_id, resume)

    body = client.get("/api/agent/runs/r1/resume.txt", headers=headers).content.decode("utf-8")
    assert "\t" not in body
