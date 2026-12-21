

from __future__ import annotations

import pytest

from app.services.resumes.tailoring.pipeline import (
    _certification_findings,
    _source_certifications,
    lint_draft_resume,
)
from app.services.resumes.tailoring.prompts.prompts import CORE_TAILORING_RULES, build_simple_polish_prompt
from app.services.resumes.tailoring.stages import findings

BASE_RESUME = """Jane Doe
Operations Analyst | jane@example.com

EXPERIENCE
Acme Corp - Operations Analyst   2020-2024
- Rebuilt the month-end reconciliation and cut close from 6 days to 2

CERTIFICATIONS
Certified Public Accountant (CPA), 2019
Six Sigma Green Belt
Open Water Scuba Diver

EDUCATION
BSc Accounting, University of Toronto
"""

ACCOUNTING_JD = (
    "Senior Accountant. You will own month-end close, reconciliations and audit support. "
    "A CPA designation is required and experience with revenue recognition is an asset."
)


def _draft(*certifications: str) -> dict:
    return {"resume": {"summary": "Operations analyst.", "certifications": list(certifications)}}


def test_source_certifications_reads_the_block_and_stops_at_the_next_section():
    assert _source_certifications(BASE_RESUME) == [
        "Certified Public Accountant (CPA), 2019",
        "Six Sigma Green Belt",
        "Open Water Scuba Diver",
    ]


def test_an_entry_that_starts_with_certified_is_not_read_as_the_heading():

    assert _source_certifications("SKILLS\nCertified Scrum Master\nPython\n") == []


def test_keeping_only_the_certificate_the_posting_names_is_clean():
    assert _certification_findings(
        _draft("Certified Public Accountant (CPA), 2019"), BASE_RESUME, ACCOUNTING_JD
    ) == []


def test_a_certificate_the_posting_has_no_use_for_is_questioned():
    findings = _certification_findings(
        _draft("Certified Public Accountant (CPA), 2019", "Open Water Scuba Diver"),
        BASE_RESUME,
        ACCOUNTING_JD,
    )
    assert any("Open Water Scuba Diver" in f and "earns its line" in f for f in findings)
    assert not any("Certified Public Accountant" in f for f in findings)


def test_dropping_the_certificate_the_posting_asks_for_is_the_loud_failure():

    findings = _certification_findings(_draft("Six Sigma Green Belt"), BASE_RESUME, ACCOUNTING_JD)
    assert any("the posting asks for" in f and "CPA" in f for f in findings)


def test_a_certificate_the_original_never_states_is_fabrication_not_selection():
    findings = _certification_findings(
        _draft("Certified Information Systems Security Professional (CISSP)"),
        BASE_RESUME,
        ACCOUNTING_JD,
    )
    assert any("not in the original resume" in f for f in findings)


def test_checks_that_lack_their_inputs_do_not_guess():

    assert _certification_findings(_draft("Open Water Scuba Diver"), "", "") == []
    assert not [
        f for f in lint_draft_resume(_draft("Open Water Scuba Diver"), {}) if "certification" in f
    ]


def test_the_linter_carries_certification_findings_to_the_polisher():
    findings = lint_draft_resume(
        _draft("Open Water Scuba Diver"),
        {"role_title": "Senior Accountant"},
        base_resume=BASE_RESUME,
        job_description=ACCOUNTING_JD,
    )
    assert any("Open Water Scuba Diver" in f for f in findings)
    stable_prefix, variable_suffix = build_simple_polish_prompt(
        BASE_RESUME, ACCOUNTING_JD, _draft("Open Water Scuba Diver"), lint_findings=findings
    )
    assert "Open Water Scuba Diver" in variable_suffix


def test_the_rulebook_permits_selection_and_still_forbids_invention():
    # Re-pinned 2026-09-14 to the adopted rulebook.
    #
    # THE DEFAULT FLIPPED, DELIBERATELY. The old rule was "THE DEFAULT IS TO
    # DROP", justified by measurement: every certificate error the writer made
    # was keeping one the posting had no use for, and it never once dropped a
    # required one. The adopted rulebook retains direct matches by default
    # instead. That is a product decision and this test no longer argues with
    # it — but the INVENTION guard below is not part of that decision and is
    # unchanged.
    assert "Retain direct matches by default" in CORE_TAILORING_RULES
    assert "Do not select from memory or stop after finding a few matches" in CORE_TAILORING_RULES

    # A KEEP RULE MUST NAME THE SOURCE AS ITS SUBJECT. An earlier wording told
    # the writer to keep whatever the posting named, and it went on to read the
    # posting's requirements and write one in - a resume with no driver's
    # licence acquired "Valid Driver's Licence" because the posting demanded
    # one, and an operations director acquired a millwright ticket. Baseline
    # fabricated zero. Every keep clause is anchored to what the resume states.
    assert "the ORIGINAL RESUME states covers a subject this posting raises" in CORE_TAILORING_RULES
    assert CORE_TAILORING_RULES.count("the ORIGINAL RESUME states") >= 4, (
        "every KEEP clause must take the source as its grammatical subject, "
        "not the posting - that is the difference that fabricated credentials"
    )
    # And the non-admission is stated outright, not left to be inferred.
    assert "does not state does not exist" in CORE_TAILORING_RULES

    # The field is the POSTING's, never the candidate's: "the recognized
    # standard in this field" was read as the candidate's field and kept a
    # supply-chain designation on a millwright posting three runs running.
    assert "recognized qualification for the target work" in CORE_TAILORING_RULES
    # Transcription is not a judgement call.
    assert "Preserve names, issuers, and dates exactly" in CORE_TAILORING_RULES

    stable_prefix, _ = build_simple_polish_prompt(BASE_RESUME, ACCOUNTING_JD, _draft())
    assert "DROPPING a certification this posting gives no reason to keep is a permitted edit" in stable_prefix


# ── The certificate's own wording reaches the page ───────────────────────────

def test_a_certificate_object_keeps_its_issuer_and_date():

    from app.services.resumes.tailoring.rendering.rendering import certification_text

    assert certification_text({"name": "CompTIA Security+", "issuer": "CompTIA", "date": "2023"}) == (
        "CompTIA Security+, 2023"
    )
    assert certification_text({"name": "SHRM-CP", "issuer": "SHRM", "date": "2021"}) == "SHRM-CP, 2021"
    assert certification_text({"title": "Lean Six Sigma Green Belt", "year": 2022}) == (
        "Lean Six Sigma Green Belt, 2022"
    )
    assert certification_text("CompTIA Security+ (2023)") == "CompTIA Security+ (2023)"
    assert certification_text({"name": "CPHIMS", "date": "- In Progress"}) == "CPHIMS, In Progress"


def test_a_licence_written_in_the_education_shape_is_not_lost():

    from app.services.resumes.tailoring.rendering.rendering import build_resume_latex, certification_text

    licence = {
        "degree": "Registered Nurse, Maryland Board of Nursing, License #R216554",
        "school": "", "location": "", "dates": "active through 2027",
    }
    assert certification_text(licence) == (
        "Registered Nurse, Maryland Board of Nursing, License #R216554, active through 2027"
    )
    data = {"resume": {"name": "A", "certifications": [licence],
                       "experience": [{"title": "t", "company": "c", "bullets": ["b"]}]}}
    assert "R216554" in build_resume_latex(data)


def test_a_certifications_section_with_nothing_printable_draws_no_heading():

    from app.services.resumes.tailoring.rendering.rendering import build_resume_latex

    data = {"resume": {"name": "A", "certifications": [{"unrecognised": ""}],
                       "experience": [{"title": "t", "company": "c", "bullets": ["b"]}]}}
    assert "CERTIFICATIONS" not in build_resume_latex(data)


# ── The fill pass may not re-open the decision ───────────────────────────────

def test_the_filler_cannot_restore_a_certificate_the_polisher_cut():
    from app.services.resumes.tailoring.pipeline import _freeze_certifications

    decided = {"resume": {"name": "A", "certifications": ["433A Industrial Mechanic Millwright licence"]}}
    filled = {"resume": {"name": "A", "certifications": [
        "433A Industrial Mechanic Millwright licence", "Forklift certification",
    ]}}
    assert _freeze_certifications(filled, decided)["resume"]["certifications"] == [
        "433A Industrial Mechanic Millwright licence"
    ]


def test_an_empty_decision_survives_the_fill_pass():
    # Measured: the filler put back three DeepLearning.AI courses onto a
    # construction-software coordinator whose polished draft had none. An
    # empty list is a decision, not a gap to fill.
    from app.services.resumes.tailoring.pipeline import _freeze_certifications

    filled = _freeze_certifications(
        {"resume": {"certifications": ["Retrieval Augmented Generation - DeepLearning.AI"]}},
        {"resume": {"certifications": []}},
    )
    assert filled["resume"]["certifications"] == []


def test_the_freeze_touches_nothing_else_the_filler_added():
    from app.services.resumes.tailoring.pipeline import _freeze_certifications

    decided = {"resume": {"certifications": ["CPA"], "experience": [{"bullets": ["one"]}]}}
    filled = {"resume": {"certifications": [], "experience": [{"bullets": ["one", "two restored"]}]}}
    out = _freeze_certifications(filled, decided)
    assert out["resume"]["certifications"] == ["CPA"]
    assert out["resume"]["experience"][0]["bullets"] == ["one", "two restored"]


@pytest.mark.parametrize("filled,decided", [
    ({}, {}),
    ({"resume": {}}, {"resume": {}}),
    ("not a dict", {"resume": {"certifications": ["CPA"]}}),
    ({"resume": {"certifications": ["CPA"]}}, "not a dict"),
])
def test_the_freeze_never_raises_on_a_malformed_draft(filled, decided):
    from app.services.resumes.tailoring.pipeline import _freeze_certifications

    _freeze_certifications(filled, decided)


def test_a_flat_document_is_frozen_too():
    # The writer returns {"resume": {...}}; a repaired response can arrive flat.
    from app.services.resumes.tailoring.pipeline import _freeze_certifications

    out = _freeze_certifications({"certifications": ["Forklift"]}, {"certifications": []})
    assert out["certifications"] == []


# ── The cluster, not the individual certificate, 2026-09-08 ──────────────────
#
# Every rule above judges ONE certificate against the posting. The reported
# defect was a shipped page carrying unrelated certificate data, which the
# per-item rules pass by construction: each entry was real, supported, and
# arguably adjacent to something. What was missing is the question about the
# SET — restored from a972a53, which was reverted whole in ee3a84b and whose
# restore commit deliberately kept only four other parts.


def test_the_page_is_checked_for_where_its_credentials_point():

    from app.services.resumes.tailoring.prompts.prompts import CORE_TAILORING_RULES as rules

    # WEAKENED 2026-09-14, and the weakening is the point of this comment.
    # The old rulebook ran a page-level intent check - "DOES THIS PERSON WANT
    # THIS JOB" - which cut a CLUSTER of true, supported credentials pointing
    # away from the work being hired for, on the reasoning that three
    # certificates in a field this posting does not hire for is a statement of
    # intent where one is a demonstration of aptitude.
    #
    # The adopted rulebook keeps only the clause, and subordinates it: an
    # intent check may remove tangential credentials but may not override a
    # direct match. So the cluster case is no longer handled.
    assert "An intent check may remove tangential credentials" in rules
    assert "must not override a direct match" in rules
    # What survives of the cluster reasoning is the generic-connection cut.
    assert 'Omit credentials with only a generic "technical" or "professional" connection' in rules
