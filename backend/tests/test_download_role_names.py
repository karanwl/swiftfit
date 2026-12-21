"""The role part of a tailored resume's filename.

Without it, 441 of 1,090 real tailored resumes shared a filename with another
of the same person's (one account had fifteen identical names for one
company). These pin the shortening rules on real long titles, and the
allocation that keeps every name unique per person.
"""

from __future__ import annotations

import pytest

from app.services.resumes.download_names import _allocate
from app.services.resumes.tailoring.rendering.filenames import (
    ROLE_MAX,
    resume_download_name,
    role_qualifier,
    short_role,
)


@pytest.mark.parametrize(
    "title, expected",
    [
        ("Program Coordinator, Analytics & Enablement, Future of Work & BMO Academy Experience", "ProgramCoordinator"),
        ("AI Solutions Developer (Full-time, 1 year contract with possibility for extension)", "AISolutionsDeveloper"),
        ("Customer Experience Lead - Lawrence & Bathurst, Toronto, ON (26.25 hours/week)", "CustomerExperienceLead"),
        ("Data Scientist / Analytics Engineer (12-month maternity leave contract)", "DataScientist"),
        ("Software Engineer – Master’s New Grad / Bachelor’s + 2–3 Years Experience", "SoftwareEngineer"),
        ("General Applications (For all roles and teams.  Drop your CV here", "GeneralApplications"),
    ],
)
def test_the_noise_around_a_role_is_dropped(title, expected):
    assert short_role(title) == expected


def test_a_long_title_is_cut_after_the_job_it_names_not_mid_phrase():
    # Ends on "Agents"; the job is "Engineer", which fits.
    assert short_role("Data Scientist and AI Engineer Autonomous AI Agents (LLMs and Deep Learning)") \
        == "DataScientistAndAIEngineer"


def test_a_title_too_long_to_keep_whole_keeps_its_head_noun():
    # Cut on length alone this lost "Specialist", the one word that says what the job is.
    assert short_role("Analytics & Process Improvement Specialist - Challenger (Cambridge)") \
        == "AnalyticsProcessSpecialist"
    assert short_role("Armstrong Graduate Development Program – Operations & Supply Chain Stream") \
        == "ArmstrongGraduateProgram"


def test_levels_stay_and_requisition_numbers_go():
    assert short_role("Software Developer 1") == "SoftwareDeveloper1"
    assert short_role("Data Engineer II") == "DataEngineerII"
    assert short_role("Data Analyst 202614 [REQ-88]") == "DataAnalyst"


def test_a_lone_generic_word_borrows_what_follows():
    assert short_role("Associate, Investment Engineering; Analytics (12-month contract)") \
        == "AssociateInvestmentEngineering"


def test_a_hyphenated_word_is_not_a_separator():
    assert short_role("Front-End Developer") == "FrontEndDeveloper"


def test_no_role_is_longer_than_the_cap():
    assert len(short_role("Principal " * 20 + "Engineer")) <= ROLE_MAX
    assert len(short_role("Supercalifragilisticexpialidociousandmore Thing")) <= ROLE_MAX


def test_nothing_usable_is_an_empty_role():
    assert short_role("") == ""
    assert short_role("(remote)") == ""


def test_the_qualifier_is_what_follows_the_role():
    assert role_qualifier("Customer Experience Associate - Bramalea & Sandalwood (22.5 hours/Week)") == "Bramalea"
    assert role_qualifier("Senior Software Engineer, Fullstack") == "Fullstack"
    assert role_qualifier("Senior Software Engineer") == ""


def test_the_role_joins_the_filename():
    assert resume_download_name("Ada Lovelace", "Acme Inc.", "pdf", "DataAnalyst") == "Resume_Ada_Acme_DataAnalyst.pdf"
    # Base resume and free editor: no company, no role, as before.
    assert resume_download_name("Ada Lovelace", "", "pdf") == "Resume_Ada.pdf"
    # A role part cannot smuggle anything into a header.
    assert resume_download_name("Ada", "Acme", "pdf", 'X"; evil=1') == "Resume_Ada_Acme_Xevil1.pdf"


def test_three_branches_of_one_role_get_three_names():
    rows = [
        ("a1", "Scotiabank", "Customer Experience Associate - Danforth & Woodbine (18.75 hours/week)"),
        ("a2", "Scotiabank", "Customer Experience Associate - Bramalea & Sandalwood (22.5 hours/Week)"),
        ("a3", "Scotiabank", "Customer Experience Associate (Part-time) - Toronto East Central District"),
    ]
    assert _allocate(rows) == {
        "a1": "CustomerExperienceAssociate",
        "a2": "CustomerExperienceAssociate_Bramalea",
        "a3": "CustomerExperienceAssociate_TorontoEast",
    }


def test_the_same_title_twice_is_versioned():
    rows = [
        ("a1", "TD Bank", "Data Engineer II"),
        ("a2", "TD Bank", "Data Engineer II"),
        ("a3", "TD Bank", "Data Engineer II"),
    ]
    assert _allocate(rows) == {"a1": "DataEngineerII", "a2": "DataEngineerII_v2", "a3": "DataEngineerII_v3"}


def test_a_new_application_never_renames_an_older_one():
    older = [("a1", "Okta", "Senior Software Engineer")]
    newer = older + [("a2", "Okta", "Senior Software Engineer, Fullstack")]
    assert _allocate(newer)["a1"] == _allocate(older)["a1"] == "SeniorSoftwareEngineer"
    assert _allocate(newer)["a2"] == "SeniorSoftwareEngineer_Fullstack"


def test_the_same_role_at_two_companies_needs_no_qualifier():
    rows = [("a1", "Acme", "Data Analyst - Team A"), ("a2", "Globex", "Data Analyst - Team B")]
    assert _allocate(rows) == {"a1": "DataAnalyst", "a2": "DataAnalyst"}


def test_company_spellings_that_shorten_alike_are_one_company():
    rows = [("a1", "Acme Inc.", "Data Analyst"), ("a2", "ACME", "Data Analyst")]
    assert _allocate(rows) == {"a1": "DataAnalyst", "a2": "DataAnalyst_v2"}
