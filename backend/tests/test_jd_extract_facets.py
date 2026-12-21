

import pytest

from app.services.jobs.jd_extract import extract_jd_facts


def employment(description: str, title: str = "Software Engineer") -> str:
    return extract_jd_facts(title, description)["employment_type"]


def arrangement(description: str, location: str = "") -> str:
    return extract_jd_facts("Role", description, location)["work_arrangement"]


def education(description: str) -> str:
    return extract_jd_facts("Role", description)["education"]


def clearance(description: str) -> tuple[bool, str]:
    facts = extract_jd_facts("Role", description)
    return facts["clearance_required"], facts["clearance_status"]



@pytest.mark.parametrize(
    "title",
    [
        "Software Engineer Intern",
        "2026 Summer Internship - Data Science",
        "Engineering Co-op (Fall)",
        "Marketing Interns",
    ],
)
def test_internship_from_title(title: str) -> None:
    assert employment("We are hiring.", title) == "internship"


@pytest.mark.parametrize(
    "description",
    [
        "This is a paid internship based in our Austin office.",
        "Our 2026 internship program runs for twelve weeks.",
        "You must be currently enrolled in a bachelor's degree program.",
        "Applicants must be a current student in good standing.",
        "We are looking for a rising senior to join us for the summer.",
    ],
)
def test_internship_from_description_declaring_the_role(description: str) -> None:
    assert employment(description) == "internship"


@pytest.mark.parametrize(
    "description",
    [
        # negations and exclusions — the role is explicitly not an internship
        "8 years of professional experience (excluding internships and traineeships).",
        "Typically 5+ years of professional (non-internship) experience.",
        "/COMMIT is not an internship. It's not a fellowship. It's a real job.",
        # qualifiers — interning merely counts toward the bar
        "2+ years of hands-on design experience (internships and coursework welcome).",
        "Experience in a safety or warehouse environment (internships qualify).",
        "Co-op or internship experience on an accounting team is a plus.",
        "Extensive internship experience or 1-2 years of full-time work experience.",
        # German 'intern' means internal, and appeared in 457 mislabelled rows
        "Du arbeitest intern mit deinem Team und betreust unsere Kunden bei JYSK.",
        # recruiting-adjacent roles that merely administer internships
        "Oversee internship programmes, including coordination with universities.",
        # study language in a perk or an open-ended bar, not a student role
        "Obtained or pursuing a Bachelor's Degree in psychology or a related field.",
        "Financial well-being: tuition reimbursement for those pursuing a bachelor's degree.",
    ],
)
def test_not_internship(description: str) -> None:
    assert employment(description) != "internship"


def test_internship_negation_does_not_mask_a_real_intern_title() -> None:
    assert employment(
        "Note: internships are not eligible for relocation.", "Data Science Intern"
    ) == "internship"



@pytest.mark.parametrize(
    "description",
    [
        "This is a hybrid role based in our Boston office.",
        "Hybrid work schedule: 3 days per week in the office.",
        "Work arrangement: hybrid",
        "We operate a hybrid working model.",
        "#LI-Hybrid",
        "Compensation varies by location. #LI-Hybrid #LI-ML1",
    ],
)
def test_hybrid_when_it_describes_the_work_model(description: str) -> None:
    assert arrangement(description) == "hybrid"


@pytest.mark.parametrize(
    "description",
    [
        "Significant innovations in the safety and economics of nuclear power, hybrid energy and medical applications.",
        "You will design hybrid cloud architecture across AWS and on-prem.",
        "We are looking for the perfect hybrid between precision and energy.",
        "Experience with hybrid electric vehicle powertrains is required.",
    ],
)
def test_product_noun_hybrid_is_not_an_arrangement(description: str) -> None:
    assert arrangement(description) != "hybrid"


def test_product_noun_hybrid_does_not_override_a_real_pole() -> None:
    # The old scan returned "hybrid" here; the posting plainly says remote.
    assert arrangement("Fully remote team building hybrid cloud tooling.") == "remote"


def test_hybrid_location_field_counts() -> None:
    assert arrangement("Join our team.", location="Toronto, ON (Hybrid)") == "hybrid"



def test_preferred_higher_degree_does_not_raise_the_floor() -> None:
    assert education(
        "Minimum qualifications: Bachelor's degree required. "
        "Preferred qualifications: Master's degree or MBA preferred."
    ) == "bachelor"


@pytest.mark.parametrize(
    "description,expected",
    [
        (
            "Requirements Bachelor's degree from an accredited college in a mental health "
            "related discipline OR A high school diploma or the equivalent, plus four years "
            "of related work or life experience.",
            "high_school",
        ),
        (
            "Bachelor's degree in engineering and 5-10 years of practical experience, or "
            "High school diploma and 10+ years of practical experience.",
            "high_school",
        ),
        (
            "Preferred Qualifications: Associate degree or technical training in HVAC a plus. "
            "High school diploma or GED.",
            "high_school",
        ),
        (
            "Bachelor's Degree in Law (LL.B.); a Master's Degree or additional legal "
            "qualifications is an advantage.",
            "bachelor",
        ),
        ("High School diploma (bachelor's degree preferred).", "high_school"),
    ],
)
def test_floor_is_the_lowest_level_mentioned(description: str, expected: str) -> None:
    assert education(description) == expected


def test_education_floor_is_a_lower_bound_not_the_required_degree() -> None:
    # Documented limitation, not an aspiration: "preferred" here is not
    # honoured, and closing that gap needs the summariser rather than regex.
    assert education(
        "High school diploma preferred. Bachelor's degree in Engineering is required."
    ) == "high_school"


def test_no_education_stated() -> None:
    assert education("We value curiosity and drive.") == ""



def test_obtainable_clearance() -> None:
    assert clearance(
        "Eligible to obtain and maintain an active U.S. Secret security clearance."
    ) == (True, "obtainable")


def test_active_clearance() -> None:
    assert clearance(
        "Currently possesses and is able to maintain an active U.S. Secret security clearance."
    )[1] == "active"


def test_obtainable_wins_when_the_posting_offers_both() -> None:
    assert clearance(
        "Active Top Secret, Top Secret SCI, or the ability to obtain and maintain one."
    ) == (True, "obtainable")


def test_clearance_named_without_qualifier() -> None:
    assert clearance("A security clearance is needed for this program.") == (True, "required")


def test_no_clearance() -> None:
    assert clearance("Build great software with a great team.") == (False, "")


def test_clearance_required_stays_the_union_of_every_state() -> None:
    for description in (
        "Eligible to obtain a security clearance.",
        "Must hold an active TS/SCI.",
        "Public trust position.",
    ):
        assert clearance(description)[0] is True



def test_nbsp_entities_do_not_hide_a_fact() -> None:
    assert extract_jd_facts("Role", "Minimum&nbsp;5&nbsp;years of experience.")["required_years"] == 5


def test_markdown_escaped_punctuation_does_not_hide_a_fact() -> None:
    assert employment(r"This is a full\-time role.") == "full_time"



@pytest.mark.parametrize(
    "description",
    [
        "Our final interview stage is a full-day, in-person onsite at our SF office.",
        "Enjoy our on-site fitness facility, on-site parking and free lunch.",
        "If hired you will be required to attend in person onboarding.",
        "You will build remote monitoring and remote sensing pipelines.",
        "Deploys to remote, austere environments across the region.",
    ],
)
def test_boilerplate_and_product_nouns_do_not_decide_the_arrangement(description: str) -> None:
    assert arrangement(description) == ""


def test_dei_boilerplate_naming_every_arrangement_cannot_outvote_the_role() -> None:
    # Real row. The old scan tested hybrid first, so this sentence claimed the
    # posting outright even though the role states itself one line earlier.
    assert arrangement(
        "This is a remote position open to candidates residing in the US or Canada. "
        "We want every member of our team to contribute effectively, whether they are "
        "working on-site, in a hybrid model, or fully remotely."
    ) == "remote"


@pytest.mark.parametrize(
    "description",
    [
        "This role is based in our London office, with in-person attendance expected "
        "at least 3 days per week.",
        "Roles that are based in an office are onsite Tuesday, Wednesday, and Thursday.",
        "This role requires 4-5 days per week in the office.",
    ],
)
def test_days_in_the_office_reads_as_hybrid_without_the_word(description: str) -> None:
    # None of these contain "hybrid"; all three used to read as onsite.
    assert arrangement(description) == "hybrid"


def test_a_full_week_in_the_office_is_onsite_not_hybrid() -> None:
    assert arrangement("This position requires 5 days per week in the office.") == "onsite"


def test_a_city_carve_out_does_not_make_a_remote_role_onsite() -> None:
    assert arrangement(
        "This role will be remote. Residing in New York City: this role is not "
        "eligible for remote work in New York City."
    ) == "remote"


@pytest.mark.parametrize(
    "title,expected",
    [
        ("Remote Mental Health Therapist (LICSW)", "remote"),
        ("Full Stack Developer (Remote/WFH)", "remote"),
        ("Data Analyst - Hybrid", "hybrid"),
    ],
)
def test_the_title_states_the_arrangement(title: str, expected: str) -> None:
    assert extract_jd_facts(title, "We are hiring.")["work_arrangement"] == expected


def test_li_remote_tag_is_read_like_the_hybrid_one() -> None:
    assert arrangement("Come join us. #LI-Remote") == "remote"


def test_a_labelled_field_outranks_the_prose() -> None:
    assert arrangement(
        "Work Model: Hybrid (2 days in office)\n"
        "Learn more about our fully remote employee resource groups."
    ) == "hybrid"


# --------------------------------------------------------------------------
# employment type: benefits prose describes employees, not this job
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "description",
    [
        "All full-time employees are also eligible for equity compensation.",
        "Anduril offers top-tier benefits for full-time employees, including:",
        "Highly competitive equity grants are included in the majority of full time offers.",
    ],
)
def test_benefits_prose_is_a_last_resort_not_a_statement(description: str) -> None:

    assert employment(description, title="Senior Robotics Engineer") == "full_time"


@pytest.mark.parametrize(
    "description",
    [
        "All full-time employees are also eligible for equity compensation.",
        "Anduril offers top-tier benefits for full-time employees, including:",
    ],
)
def test_benefits_prose_never_outranks_the_role_itself(description: str) -> None:

    assert employment(
        f"This is a 12-month contract position. {description}",
        title="Senior Robotics Engineer",
    ) == "contract"


def test_a_part_time_title_beats_the_benefits_table() -> None:
    # Real row: the benefits table below the posting describes full-time
    # associates, and the old scan let it overrule the title.
    assert employment(
        "Part-Time non-exempt associates are expected to work up to 30 hours per week. "
        "Full-Time non-exempt associates are expected to have open availability. "
        "401K with company matching (Full-Time Employees).",
        title="Operations Associate (Part-Time) - The Grove",
    ) == "part_time"


def test_the_role_declaring_itself_still_wins() -> None:
    assert employment(
        "This is a full-time role based in our São Paulo hub.",
        title="Head of Marketing, LATAM",
    ) == "full_time"


@pytest.mark.parametrize(
    "description",
    [
        "Experience developing Contractor Logistics Support (CLS) plans.",
        "Vendor or contractor management experience is an asset.",
        "You will be responsible for hiring and overseeing a marketing contractor.",
    ],
)
def test_managing_contractors_is_not_a_contract_role(description: str) -> None:
    assert employment(description) != "contract"


def test_a_real_contract_role_still_reads_as_one() -> None:
    assert employment("This is a 6-month contract position with possible extension.") == "contract"



def visa(description: str) -> str:
    return extract_jd_facts("Role", description)["visa_sponsorship"]


@pytest.mark.parametrize(
    "description",
    [
        "We do not sponsor employees for work authorization in Canada for this position.",
        "The company does not offer employment-based visa sponsorship for this role.",
        "Curaleaf is prohibited from offering sponsorship for any non-immigrant visas.",
        "Applicants must have work authorization that does not now or in the future "
        "require sponsorship of a visa for employment authorization.",
        "Please note the Company may not be able to employ candidates for this role who "
        "have United States work authorization related to certain U.S. visa categories, "
        "or support future H-1B sponsorship at this time.",
        "Visa Sponsorship Available: No",
    ],
)
def test_refusals_are_recognised_however_they_are_phrased(description: str) -> None:
    assert visa(description) == "not_available"


def test_sponsorship_offered_still_reads_as_available() -> None:
    assert visa("Visa sponsorship is available for this role.") == "available"


def test_export_licence_sponsorship_is_not_visa_sponsorship() -> None:
    # Cloudflare boilerplate, in every one of its postings: the thing not
    # being sponsored is an export licence.
    assert visa(
        "Any offer of employment may be conditioned on your authorization to receive "
        "technology controlled under these U.S. export laws without sponsorship for an "
        "export license."
    ) == ""


def test_an_itar_citizenship_block_is_not_a_sponsorship_statement() -> None:
    # Reading this as a refusal was measured at 18 false positives and 0 true
    # ones — the list admits refugees and asylees, and says nothing about visas.
    assert visa(
        "ITAR REQUIREMENTS: To conform to U.S. Government export regulations, applicant "
        "must be a (i) U.S. citizen or national, (ii) U.S. lawful permanent resident, "
        "(iii) Refugee under 8 U.S.C. 1157, or (iv) Asylee under 8 U.S.C. 1158."
    ) == ""



@pytest.mark.parametrize(
    "description",
    [
        "You are a master of your craft.",
        "The Personal Care Specialist is a master of our menu.",
    ],
)
def test_master_as_a_figure_of_speech_is_not_a_degree(description: str) -> None:
    assert education(description) == ""


def test_a_wholly_preferred_section_states_no_floor() -> None:
    # Distinct from the inline hedge below, which stays honoured: a heading
    # delimits a block that is optional by construction.
    assert education(
        "Requirements\nStrong communication skills in English.\n"
        "Preferred Qualifications\nBachelor's degree in Accounting or Finance."
    ) == ""


def test_a_high_school_floor_phrased_without_the_word_diploma() -> None:
    assert education("HS diploma or equivalent required; Bachelor's degree preferred.") == "high_school"



def deadline(description: str) -> str:
    return extract_jd_facts("Role", description)["application_deadline"]


@pytest.mark.parametrize(
    "description",
    [
        "Ability to manage competing priorities and work within agreed deadlines by June 2026.",
        "Proven ability to deliver under deadline pressure since 2019.",
        "Coordinate workloads to meet rigorous deadlines and milestones through Q3 2026.",
    ],
)
def test_the_soft_skill_is_not_a_closing_date(description: str) -> None:
    assert deadline(description) == ""


def test_no_fixed_deadline_is_not_mined_for_a_date() -> None:
    # Three times commoner than a real closing date.
    assert deadline(
        "Posted January 5, 2026. We accept applications on an on-going basis "
        "and there is no fixed deadline to apply."
    ) == ""


@pytest.mark.parametrize(
    "description,expected",
    [
        ("Internal application deadline: August 4, 2026", "2026-08-04"),
        ("**Application Deadline:** August 24, 2026", "2026-08-24"),
        ("Closing Date: August 7, 2026", "2026-08-07"),
        ("Applications are accepted until August 31, 2026.", "2026-08-31"),
        ("Application deadline is : 08/30/2026", "2026-08-30"),
        ("**Posted Date:** 2026-07-27 **Application Deadline:** 2026-09-30", "2026-09-30"),
    ],
)
def test_a_stated_closing_date(description: str, expected: str) -> None:
    assert deadline(description) == expected


def test_an_iso_date_is_not_read_from_its_third_character() -> None:
    # Without a digit guard the numeric branch matches "26-09-30" inside
    # "2026-09-30" and reads it as 26 September 2030.
    assert deadline("Application Deadline: 2026-09-30") == "2026-09-30"


def test_an_ambiguous_numeric_date_is_refused() -> None:
    # 06/07/2026 is June 7th or July 6th depending on the country, and this
    # corpus is too Canadian to guess US ordering.
    assert deadline("Application deadline: 06/07/2026") == ""
    assert deadline("Application deadline: 30/06/2026") == "2026-06-30"
