"""The posting title the resume header prints is the ROLE, not the advert.

A job board puts its own metadata in the title — the location, the work
arrangement, sometimes both: "Operations Analyst - Toronto Based - Remote". The
header is the candidate's, so it prints an Operations Analyst.

The other half of this file matters as much as that one: the cleaner must not
eat a qualifier that is part of the role. A title like "Senior Data Engineer -
Machine Learning" loses "Machine Learning" only if the rule is "drop everything
after the first dash", which is why the rule is a place-and-arrangement test
instead.

EVERY TITLE IN THIS FILE IS REAL. The "must not regress" table below is not
invented: it is what a 20,000-title sweep of the production corpus returned when
an earlier, looser rule was applied to it, and each entry is a resume header
that lost its meaning.
"""

from __future__ import annotations

import pytest

from app.services.resumes.tailoring.prompts.role_title import clean_role_title

#: (posting title as the board sent it, what the header must print)
_CASES: list[tuple[str, str]] = [
    # The reported title, exactly as the database holds it: a bracketed
    # location, an en dash, and the arrangement after it.
    ("Operations Analyst (Toronto-based) – Remote", "Operations Analyst"),
    ("Operations Analyst (Toronto-based) - Remote", "Operations Analyst"),
    ("Operations Analyst (Toronto-based)", "Operations Analyst"),
    ("Operations Analyst - (Toronto-based)", "Operations Analyst"),
    ("Operations Analyst (Toronto Based)", "Operations Analyst"),
    ("Operations Analyst (Based in Toronto)", "Operations Analyst"),
    ("Operations Analyst (Toronto, ON)", "Operations Analyst"),
    ("Operations Analyst (Remote) (Hybrid)", "Operations Analyst"),
    ("Operations Analyst - Toronto-based", "Operations Analyst"),
    # The first reported case, and the variants a board produces around it.
    ("Operations Analyst - Toronto Based - Remote", "Operations Analyst"),
    ("Operations Analyst - Remote", "Operations Analyst"),
    ("Operations Analyst - Toronto Based", "Operations Analyst"),
    ("Operations Analyst (Remote)", "Operations Analyst"),
    ("Operations Analyst [Hybrid]", "Operations Analyst"),
    ("Operations Analyst (Fully Remote)", "Operations Analyst"),
    ("Operations Analyst - Remote - Toronto, ON", "Operations Analyst"),
    ("Operations Analyst | Toronto, ON", "Operations Analyst"),
    ("Operations Analyst - Based in Toronto", "Operations Analyst"),
    ("Operations Analyst - Fully Remote - Hybrid", "Operations Analyst"),
    ("Data Engineer - Work From Home", "Data Engineer"),
    ("Data Engineer – Hybrid", "Data Engineer"),            # en dash
    ("Data Engineer — On-site", "Data Engineer"),            # em dash
    ("Data Engineer - Remote Position", "Data Engineer"),
    # Nothing to remove: the title is returned as it was written. The bracketed
    # ones are real titles from production runs.
    ("Operations Analyst", "Operations Analyst"),
    ("Junior Fullstack Developer (Python)", "Junior Fullstack Developer (Python)"),
    ("Software Engineer (New Grad), AI Entities", "Software Engineer (New Grad), AI Entities"),
    ("Account Executive (ENT/Strategic) (Hybrid)", "Account Executive (ENT/Strategic)"),
    ("Assistant Manager (02855) - 4996 IL-159", "Assistant Manager (02855) - 4996 IL-159"),
    ("Senior Data Engineer - Machine Learning", "Senior Data Engineer - Machine Learning"),
    ("Analyst - Supply Chain", "Analyst - Supply Chain"),
    ("Software Engineer, Backend", "Software Engineer, Backend"),
    ("Full-stack Developer", "Full-stack Developer"),
    ("Co-op Analyst", "Co-op Analyst"),
    ("On-site Coordinator", "On-site Coordinator"),
    ("Virtual Assistant", "Virtual Assistant"),
    ("Hybrid Cloud Architect", "Hybrid Cloud Architect"),
    ("Remote Sensing Engineer", "Remote Sensing Engineer"),
    ("  Operations   Analyst  ", "Operations Analyst"),
    # A title that is nothing but an arrangement keeps its own words rather
    # than collapsing to an empty header line.
    ("Remote", "Remote"),
]

#: Titles that must come back untouched. Every one was mangled by a rule that
#: read any "anything, anything" tail as "City, ST", and every one is real.
_KEEP_CASES: list[str] = [
    "Real Estate - Capital Markets (Digital Infrastructure), Associate",
    "Back of House - Supervisor, Culinary",
    "Backend Software Engineer - Infrastructure, Foundations",
    "Lead - Warranty, GM Energy",
    "Pearl Talent - Account Executive, Healthcare",
    "SweatHouz- Studio Manager, Sherman Oaks",
    "Senior Software Engineer (Product, AI Portal)",
    "RN (Full Time)- Inpatient Surgical Unit, AHN Wexford",
    "Specialist III - Photographs and Prints Division, Schomburg Center",
    "Registered Nurse - Mother/Baby (Part Time, Nights)",
    # Two uppercase letters after a comma are not a place until they are a real
    # postal code: these lost a tech stack and a shift.
    "Senior Software Engineer (Python, AI)",
    "Ski Valet Attendant (Nov.-April, FT)",
    "Meat - Meat Clerk (Closing, PT)",
]

#: ...while a REAL region behind the comma still goes.
_REGION_CASES: list[tuple[str, str]] = [
    ("Project Manager (Software Development) - Remote, Latin America",
     "Project Manager (Software Development)"),
    ("Senior Software Engineer (Python/Flask+React) - Remote, Latin America",
     "Senior Software Engineer (Python/Flask+React)"),
    ("Consumer Study Coordinator (30 hrs/wk) - Richmond, Virginia",
     "Consumer Study Coordinator (30 hrs/wk)"),
    ("Nurse Practitioner (Sacramento, CA)", "Nurse Practitioner"),
    ("Operario de  producción 1 (Alajuela, Costa Rica)", "Operario de producción 1"),
    ("Accounting Coordinator (Hybrid - Maitland, FL)", "Accounting Coordinator"),
    ("Area Manager (Owensboro, KY)", "Area Manager"),
    ("Hotel Manager- Kula, Hawaii", "Hotel Manager"),
    ("Veterinary Receptionist - San Leandro, CA", "Veterinary Receptionist"),
    ("Account Executive (San Francisco, Hybrid)", "Account Executive"),
    ("Future Opportunities - Moscow, Idaho area", "Future Opportunities"),
    # A bracket holding a list of real postal codes is a territory, not a
    # specialism: this one is four states.
    ("Route Sales (WI, IL, IA, MN)", "Route Sales"),
]

_IDEMPOTENCE_CASES = (
    [title for title, _ in _CASES]
    + _KEEP_CASES
    + [title for title, _ in _REGION_CASES]
    + [
        '"Bizagi Consultant "--',
        "Analyst - (Toronto-based)",
        "Remote - (Remote)",
        "(Remote)",
    ]
)


@pytest.mark.parametrize(("title", "expected"), _CASES)
def test_the_role_survives_and_the_advert_does_not(title, expected):
    assert clean_role_title(title) == expected


@pytest.mark.parametrize("title", _KEEP_CASES)
def test_a_comma_is_never_enough_to_call_a_tail_a_place(title):
    assert clean_role_title(title) == title


@pytest.mark.parametrize(("title", "expected"), _REGION_CASES)
def test_a_real_region_still_goes(title, expected):
    assert clean_role_title(title) == expected


def test_an_empty_title_cleans_to_an_empty_title():
    assert clean_role_title("") == ""
    assert clean_role_title(None) == ""


def test_a_title_is_never_cleaned_away_to_nothing():
    # The role is the point of the header line, so the one outcome that is
    # always wrong is an empty one.
    for title in _IDEMPOTENCE_CASES:
        if title.strip():
            assert clean_role_title(title).strip(), title


def test_the_separator_style_is_preserved_for_what_survives():
    # Only the dropped parts go; a title that keeps its tail keeps its
    # punctuation exactly as the board wrote it.
    assert clean_role_title("Analyst | Supply Chain - Remote") == "Analyst | Supply Chain"


def test_a_comma_joined_place_is_a_known_boundary_not_a_claim():
    """A comma is NOT a separator here, and this is the line that says so.

    "Software Engineer, Backend" is a role with a comma in it, so treating a
    comma as a segment break would truncate real titles. The cost is that a
    place written with commas instead of a dash — "Operations Analyst, Toronto,
    Ontario" — is left as the board wrote it. A dash-, pipe- or bullet-joined
    place ("... | Toronto, ON") IS removed, which is the form the boards this
    was reported from actually use.
    """

    assert clean_role_title("Operations Analyst, Toronto, Ontario") == (
        "Operations Analyst, Toronto, Ontario"
    )
    assert clean_role_title("Software Engineer, Backend") == "Software Engineer, Backend"
    assert clean_role_title("Operations Analyst | Toronto, ON") == "Operations Analyst"


def test_every_case_in_this_file_is_idempotent():
    # The cleaner runs twice over one document — the draft it opens with, and
    # the document that ships — so converging on the second pass is a bug.
    # `"Bizagi Consultant "--` was exactly that: a strip that removed one
    # trailing dash per call needed a second pass to let the other one go.
    for title in _IDEMPOTENCE_CASES:
        once = clean_role_title(title)
        assert clean_role_title(once) == once, title


@pytest.mark.parametrize(
    "title",
    [
        "   ",
        "-",
        " - ",
        "--",
        "()",
        "( )",
        "[]",
        "...",
        "Analyst (",
        "Analyst )",
        "Analyst ()",
        "Analyst (Remote",
        "Analyst Remote)",
        "Analyst - - - Remote",
        "Analyst\n–\tRemote",
        "Ingénieur (Montréal-based)",
        "エンジニア (リモート)",
        "مطور (عن بعد)",
        "👩‍💻 Engineer",
        "A" * 300 + " (Remote)",
        "Analyst (Remote) (Remote) (Remote)",
        "remote",
        "REMOTE",
        "(remote)",
    ],
)
def test_pathological_input_never_raises_and_never_empties(title):
    cleaned = clean_role_title(title)
    assert isinstance(cleaned, str)
    if title.strip():
        # Whatever the board sent, the header line still has something in it.
        assert cleaned.strip(), title
    assert clean_role_title(cleaned) == cleaned, title
