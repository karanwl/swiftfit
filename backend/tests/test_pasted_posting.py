from __future__ import annotations

from pathlib import Path

from app.services.jobs.pasted_posting import parse_pasted_posting

PAGE = (Path(__file__).parent / "fixtures" / "indeed_page_copy.txt").read_text()


# The page fixture is a select-all copy of an Indeed job page as the layout has
# stood for years — nav, header, "Profile insights", "Job details", the
# description, and the "Similar jobs" tail — around a real description taken
# from a live posting on 2026-09-11. Indeed refuses servers (robots.txt:
# `Disallow: /viewjob?`), so a copy from a browser is the ONLY way its text
# reaches this service, and it arrives with all of that attached.


def test_an_indeed_page_is_cut_down_to_the_posting():

    found = parse_pasted_posting(PAGE, "https://ca.indeed.com/viewjob?jk=abc")

    assert found.layout == "indeed"
    assert found.description.startswith("Sysco is the global leader")
    assert found.description.endswith("Aucun déplacement requis (0 %).")
    # Neither the chrome before nor the tail after.
    assert "Skip to main content" not in found.description
    assert "Profile insights" not in found.description
    assert "Pulled from the full job description" not in found.description
    assert "Similar jobs" not in found.description
    assert "Get job updates" not in found.description


def test_the_header_gives_up_the_role_the_employer_and_the_place():

    found = parse_pasted_posting(PAGE, "https://ca.indeed.com/viewjob?jk=abc")

    assert found.title == "Analyst, Data Governance (6 month contract)"
    assert found.company == "Sysco CSC"
    assert found.location == "Toronto, ON"


def test_the_layout_is_recognised_without_the_url():

    # A paste into the job's own description box carries no Indeed link; the
    # page copy is recognised from its own anchors.
    found = parse_pasted_posting(PAGE)

    assert found.layout == "indeed"
    assert found.title == "Analyst, Data Governance (6 month contract)"


def test_a_header_without_a_rating_still_reads_correctly():

    page = PAGE.replace("3.4\n3.4 out of 5 stars\n", "")

    found = parse_pasted_posting(page, "https://www.indeed.com/viewjob?jk=abc")

    assert (found.title, found.company, found.location) == (
        "Analyst, Data Governance (6 month contract)", "Sysco CSC", "Toronto, ON",
    )


def test_a_remote_posting_finds_its_place_in_the_details_panel():

    # No place in the header at all — the panel's "Location" label carries it.
    page = PAGE.replace("Sysco CSC\n3.4\n3.4 out of 5 stars\nToronto, ON\nApply now", "Sysco CSC\nApply now")
    page = page.replace("Location\nToronto, ON", "Location\nRemote")

    found = parse_pasted_posting(page, "https://www.indeed.com/viewjob?jk=abc")

    assert found.title == "Analyst, Data Governance (6 month contract)"
    assert found.company == "Sysco CSC"
    assert found.location == "Remote"


def test_a_copy_that_starts_at_the_description_has_no_header_and_says_so():

    page = PAGE[PAGE.index("Full job description"):]

    found = parse_pasted_posting(page, "https://www.indeed.com/viewjob?jk=abc")

    assert found.layout == "indeed"
    assert found.description.startswith("Sysco is the global leader")
    assert (found.title, found.company, found.location) == ("", "", "")


def test_a_plain_description_passes_through_untouched():

    text = "We need a data analyst who can do many things well. " * 6

    found = parse_pasted_posting(text.strip(), "https://careers.example.com/x")

    assert found.layout == ""
    assert found.description == text.strip()


def test_an_indeed_link_with_a_plain_paste_is_still_taken_as_given():

    # The user copied only the description. The URL says Indeed, the text has
    # no anchors — trimming would find nothing and must not shorten it.
    text = "We need a data analyst who can do many things well. " * 6

    found = parse_pasted_posting(text.strip(), "https://ca.indeed.com/viewjob?jk=abc")

    assert found.description == text.strip()


def test_a_misread_layout_never_returns_less_than_a_paragraph():

    # Anchors present, nothing between them: the whole paste is the safer
    # thing to keep than an empty "posting".
    page = "Full job description\nReport job\n" + ("filler line " * 20)

    found = parse_pasted_posting(page, "https://ca.indeed.com/viewjob?jk=abc")

    assert found.layout == ""
    assert found.description == page.strip()


def test_a_signed_in_linkedin_page_is_cut_to_about_the_job():

    body = "We need a data analyst who can do many things well. " * 4
    page = (
        "Jobs\nMy network\nMessaging\nData Analyst\nAcme · Toronto · 2 days ago\n"
        f"About the job\n{body}\nSet alert for similar jobs\nPeople also viewed\nX\n"
    )

    found = parse_pasted_posting(page, "https://www.linkedin.com/jobs/view/123")

    assert found.layout == "linkedin"
    assert found.description == body.strip()
