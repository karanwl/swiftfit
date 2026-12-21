import pytest

from app.services.jobs.jd_extract import extract_jd_facts


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Requires 5+ years of professional experience.", 5),
        ("At least five years of relevant experience is required.", 5),
        ("Minimum of five (5) years' experience in operations.", 5),
        ("Candidates need 5 (five) years of experience.", 5),
        ("Three to five years of hands-on experience with Python.", 3),
        ("3–5+ years working with distributed systems.", 3),
        ("You bring 4 yrs. of progressive experience in analytics.", 4),
        ("4 yrs. of relevant product experience.", 4),
        ("Relevant exp. of 4 years is required.", 4),
        ("Qualifications: 6+ years building production software.", 6),
        ("Minimum 10 years in software engineering.", 10),
        ("Seven years leading cross-functional programs.", 7),
        ("Experience: 8 years minimum.", 8),
        ("5 years of engineering experience, including 2 years managing teams.", 5),
        ("3 years of experience required, 5 years preferred.", 3),
        ("3 years required or 5 years preferred.", 3),
        ("Five years preferred, but three years of experience is required.", 3),
        ("Required: 2 years working with SQL. Preferred: 7 years in analytics.", 2),
        ("Twenty-one years of relevant industry experience.", 21),
    ],
)
def test_extracts_required_years_from_common_jd_phrasing(description, expected):
    assert extract_jd_facts("Role", description)["required_years"] == expected


@pytest.mark.parametrize(
    "description",
    [
        "Applicants must be at least 18 years old.",
        "The company was founded 12 years ago.",
        "Includes a 5-year warranty and a 2-year service plan.",
        "A four-year degree is required.",
        "Complete the certification within 3 years.",
        "Our firm has 20 years of history in the market.",
        "Five years of experience is preferred but not required.",
        "The role is a 2-year contract.",
    ],
)
def test_does_not_turn_non_required_time_spans_into_experience(description):
    assert extract_jd_facts("Role", description)["required_years"] is None


def test_does_not_borrow_experience_context_from_neighboring_sentence():
    description = "Our team has deep industry experience. The product launched 7 years ago."
    assert extract_jd_facts("Role", description)["required_years"] is None
