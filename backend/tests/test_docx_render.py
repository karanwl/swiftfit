

from __future__ import annotations

import pytest

import io
import zipfile
from xml.etree import ElementTree

from app.services.resumes.resume_extract import _docx_text
from app.services.resumes.tailoring.rendering.docx_render import render_resume_docx, render_resume_text
from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

DOCUMENT = {
    "name": "Dana Okafor",
    "contact": ["dana@example.com", "Toronto"],
    "summary": "Analyst with **nine years** of supply chain work.",
    "skills_section_title": "Technical Skills",
    "skills": [{"label": "Tools", "items": ["Python", "SQL"]}],
    "experience": [
        {
            "title": "Operations Analyst",
            "company": "Northwind",
            "location": "Toronto",
            "dates": "2021 - Present",
            "subtitle": "Supply chain team",
            "bullets": [
                "Cut invoice handling from six days to two.",
                "Rebuilt the weekly forecast in Power BI.",
            ],
        }
    ],
    "education": [
        {
            "degree": "BSc Statistics",
            "school": "Toronto",
            "location": "",
            "dates": "2017",
            "bullets": [],
        }
    ],
    "certifications": ["PMP"],
    "additional_sections": [],
    "extra_sections": [],
}


def _resume():
    return normalize_resume_for_latex(dict(DOCUMENT))


def _parts(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


# ── It is a real Word file ───────────────────────────────────────────────────


def test_it_is_a_zip_holding_the_three_parts_word_requires():
    parts = _parts(render_resume_docx(_resume()))
    assert set(parts) == {"[Content_Types].xml", "_rels/.rels", "word/document.xml"}


def test_every_part_is_well_formed_xml():

    for name, content in _parts(render_resume_docx(_resume())).items():
        ElementTree.fromstring(content), name


def test_no_styles_part_is_referenced_that_does_not_exist():

    parts = _parts(render_resume_docx(_resume()))
    rels = parts["_rels/.rels"].decode()
    assert 'Target="word/document.xml"' in rels
    body = parts["word/document.xml"].decode()
    # Numbering is the classic dangling reference: a `numPr` with no numbering
    # part renders every bullet as nothing at all.
    assert "<w:numPr>" not in body
    # `docDefaults` belongs to styles.xml. Inside `<w:document>` it is invalid
    # and Word rejects the whole file.
    assert "<w:docDefaults>" not in body


def test_two_renders_of_one_document_are_the_same_bytes():

    assert render_resume_docx(_resume()) == render_resume_docx(_resume())


# ── It survives a parser that is not ours ────────────────────────────────────


def test_it_round_trips_through_the_reader_the_product_already_had():
    text = _docx_text(render_resume_docx(_resume()))
    assert "Dana Okafor" in text
    assert "Operations Analyst" in text
    assert "Supply chain team" in text  # the subtitle line, dropped by earlier editors
    for bullet in DOCUMENT["experience"][0]["bullets"]:
        assert bullet in text
    assert "Python, SQL" in text
    assert "PMP" in text


def test_word_headings_and_paragraph_gaps_follow_pdf_plan():
    from app.services.resumes.tailoring.rendering.layout_fit import (
        HELVETICA_EX_RATIO, LIST_TOPSEP_PT, PARSKIP_PT,
    )
    from app.services.resumes.tailoring.rendering.pdf_render import (
        HEADING_SPACE_AFTER_RULE_EX, HEADING_SPACE_BEFORE_EX,
    )

    body = ElementTree.fromstring(_parts(render_resume_docx(_resume()))["word/document.xml"])
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraphs = body.findall(".//w:p", ns)
    text = lambda p: "".join(node.text or "" for node in p.findall(".//w:t", ns))
    heading = next(p for p in paragraphs if text(p) == "WORK EXPERIENCE")
    heading_spacing = heading.find("./w:pPr/w:spacing", ns)
    assert heading.find("./w:pPr/w:keepNext", ns) is not None
    assert heading_spacing.attrib[w + "before"] == str(round(
        (PARSKIP_PT + HEADING_SPACE_BEFORE_EX * HELVETICA_EX_RATIO * 12) * 20
    ))
    assert heading_spacing.attrib[w + "after"] == str(round(
        HEADING_SPACE_AFTER_RULE_EX * HELVETICA_EX_RATIO * 12 * 20
    ))
    name = next(p for p in paragraphs if text(p) == "Dana Okafor")
    name_spacing = name.find("./w:pPr/w:spacing", ns)
    assert name_spacing.attrib[w + "before"] == str(round(LIST_TOPSEP_PT * 20))
    assert next(p for p in paragraphs if text(p).startswith("•")).find(
        "./w:pPr/w:spacing", ns
    ).attrib[w + "before"] == str(round((PARSKIP_PT + LIST_TOPSEP_PT) * 20))


def test_long_bullets_reflow_with_a_real_tab_and_aligned_continuation_lines():
    resume = _resume()
    resume["experience"][0]["bullets"] = ["A long editable bullet " * 25]
    body = ElementTree.fromstring(_parts(render_resume_docx(resume))["word/document.xml"])
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs = body.findall(".//w:p", ns)
    bullet = next(p for p in paragraphs if "A long editable bullet" in "".join(
        node.text or "" for node in p.findall(".//w:t", ns)
    ))
    assert len(bullet.findall("./w:r/w:tab", ns)) == 1
    assert not bullet.findall(".//w:br", ns)
    assert all("\t" not in (node.text or "") for node in bullet.findall(".//w:t", ns))
    indent = bullet.find("./w:pPr/w:ind", ns)
    stop = bullet.find("./w:pPr/w:tabs/w:tab", ns)
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    assert indent is not None and stop is not None
    assert indent.attrib[w + "left"] == stop.attrib[w + "pos"] == "300"
    assert indent.attrib[w + "hanging"] == "195"
    assert stop.attrib[w + "val"] == "left"
    # All 25 repetitions belong to a single Word paragraph, not PDF line
    # fragments; editing its beginning must be able to reflow its ending.
    assert len([p for p in paragraphs if "A long editable bullet" in "".join(
        node.text or "" for node in p.findall(".//w:t", ns)
    )]) == 1


def test_bold_markup_is_set_as_bold_rather_than_printed():

    body = _parts(render_resume_docx(_resume()))["word/document.xml"].decode()
    assert "**" not in body
    assert "nine years" in body
    assert "<w:b/>" in body


def test_the_layout_controls_reach_the_file():
    # 9.0pt -> 9.5pt (owner's rule, 2026-09-21): MIN_FONT_SIZE_PT rose to 9.5,
    # so 9.0 is now below the floor and gets clamped up before it ever reaches
    # the file — this test is about the controls reaching the file, not about
    # the clamp, so it asks for a value the clamp leaves alone.
    tight = _parts(
        render_resume_docx(_resume(), margin_vertical_in=0.3, font_size_pt=9.5)
    )["word/document.xml"].decode()
    # 0.3in of margin is 432 twips, and 9.5pt is 19 half-points.
    assert 'w:top="432"' in tight
    assert 'w:val="19"' in tight


def test_an_out_of_range_layout_is_clamped_not_honoured():

    body = _parts(render_resume_docx(_resume(), font_size_pt=400, margin_vertical_in=9))[
        "word/document.xml"
    ].decode()
    assert 'w:val="800"' not in body  # 400pt would be 800 half-points
    assert 'w:top="12960"' not in body  # 9in would be 12,960 twips


def test_a_hidden_section_is_not_in_the_file():
    text = _docx_text(render_resume_docx(_resume(), hidden_sections=["education"]))
    assert "Operations Analyst" in text
    assert "BSc Statistics" not in text


def test_an_empty_document_still_produces_a_readable_file():

    parts = _parts(render_resume_docx(normalize_resume_for_latex({})))
    ElementTree.fromstring(parts["word/document.xml"])


# ── Plain text ───────────────────────────────────────────────────────────────


def test_the_text_version_has_no_tabs_in_it():

    text = render_resume_text(_resume())
    assert "\t" not in text
    assert "Operations Analyst - Northwind — 2021 - Present" in text


def test_the_text_version_carries_every_bullet_and_no_markup():
    text = render_resume_text(_resume())
    assert "**" not in text
    for bullet in DOCUMENT["experience"][0]["bullets"]:
        assert f"- {bullet}" in text
    assert "WORK EXPERIENCE" in text


def test_the_text_version_respects_hidden_sections():
    text = render_resume_text(_resume(), hidden_sections=["education"])
    assert "BSc Statistics" not in text


# ── The routes ───────────────────────────────────────────────────────────────

