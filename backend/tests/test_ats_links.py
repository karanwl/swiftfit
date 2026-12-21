from __future__ import annotations

import pytest

from app.services.jobs.ats_links import ats_link, is_generic_job_url, lookup_urls, specific_posting_url


# Every row here is a shape a person's address bar actually holds: the older
# Greenhouse hostname, the embedded apply form, a Lever link copied from the
# apply step, a SmartRecruiters id with the slug still on it, a Workday URL with
# and without its locale segment.
@pytest.mark.parametrize(
    "url,provider,site,job_id",
    [
        ("https://boards.greenhouse.io/acme/jobs/4242", "greenhouse", "acme", "4242"),
        ("https://job-boards.greenhouse.io/Acme/jobs/4242?gh_src=x", "greenhouse", "acme", "4242"),
        ("https://boards.greenhouse.io/embed/job_app?for=acme&token=4242", "greenhouse", "acme", "4242"),
        ("https://job-boards.eu.greenhouse.io/acme/jobs/4242", "greenhouse", "acme", "4242"),
        ("https://jobs.lever.co/acme/2a1b-3c4d", "lever", "acme", "2a1b-3c4d"),
        ("https://jobs.lever.co/acme/2a1b-3c4d/apply", "lever", "acme", "2a1b-3c4d"),
        ("https://jobs.ashbyhq.com/acme/9f8e", "ashby", "acme", "9f8e"),
        ("https://acme.ashbyhq.com/9f8e", "ashby", "acme", "9f8e"),
        ("https://apply.workable.com/acme/j/A1B2C3D4E5/", "workable", "acme", "A1B2C3D4E5"),
        ("https://acme.workable.com/j/A1B2C3D4E5", "workable", "acme", "A1B2C3D4E5"),
        (
            "https://jobs.smartrecruiters.com/Acme/744000012345678-senior-analyst",
            "smartrecruiters", "acme", "744000012345678",
        ),
        ("https://acme.bamboohr.com/careers/1234", "bamboohr", "acme", "1234"),
        (
            "https://acme.wd3.myworkdayjobs.com/en-US/Careers/job/Toronto/Analyst_R-1",
            "workday", "acme.wd3.careers", "/job/Toronto/Analyst_R-1",
        ),
        (
            "https://acme.wd3.myworkdayjobs.com/Careers/job/Toronto/Analyst_R-1",
            "workday", "acme.wd3.careers", "/job/Toronto/Analyst_R-1",
        ),
        (
            "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/Careers/job/Toronto/Analyst_R-1",
            "workday", "acme.wd3.careers", "/job/Toronto/Analyst_R-1",
        ),
    ],
)
def test_a_link_states_the_posting_it_points_at(url, provider, site, job_id):

    link = ats_link(url)
    assert link is not None, url
    assert (link.provider, link.source_site, link.provider_job_id) == (provider, site, job_id)


def test_the_same_posting_on_two_hostnames_resolves_to_one_identity():

    # This IS the bug: two strings, two hashes, one job.
    old = ats_link("https://boards.greenhouse.io/acme/jobs/4242")
    new = ats_link("https://job-boards.greenhouse.io/acme/jobs/4242?utm_source=x")
    assert old == new


@pytest.mark.parametrize(
    "url",
    [
        "",
        "not a url",
        "https://careers.example.com/roles/staff-engineer",
        "https://www.linkedin.com/jobs/view/analyst-at-acme-4182736451",
        "https://boards.greenhouse.io/acme",
        "https://jobs.lever.co/acme",
        "https://acme.wd3.myworkdayjobs.com/en-US/Careers",
    ],
)
def test_a_link_that_does_not_name_a_posting_resolves_to_nothing(url):

    # Returning a WRONG identity is worse than returning none: it would adopt
    # some other employer's posting under this user's link.
    assert ats_link(url) is None


@pytest.mark.parametrize("url, generic", [
    ("https://odellhvac.bamboohr.com/careers", True),
    ("https://odellhvac.bamboohr.com/careers/", True),
    ("https://odellhvac.bamboohr.com/careers/list", True),
    ("https://example.com/jobs", True),
    ("https://example.com/jobs?jobId=42", False),
    ("https://odellhvac.bamboohr.com/careers/42", False),
    ("https://example.com/jobs/software-engineer", False),
])
def test_generic_board_roots_are_not_posting_links(url, generic):
    assert is_generic_job_url(url) is generic


def test_known_bamboohr_identity_repairs_an_existing_board_root():
    root = "https://odellhvac.bamboohr.com/careers"
    assert specific_posting_url(root, provider="bamboohr", site="odellhvac", job_id="123") == (
        "https://odellhvac.bamboohr.com/careers/123"
    )
    assert specific_posting_url(root, provider="jobspy", site="indeed", job_id="123") == ""
    assert specific_posting_url(root, provider="bamboohr", site="other", job_id="123") == ""
    assert specific_posting_url(root, provider="bamboohr", site="odellhvac", job_id="bad/id") == ""


def test_lookup_urls_offers_the_stored_spelling_as_well_as_the_pasted_one():

    variants = lookup_urls("https://boards.greenhouse.io/acme/jobs/4242/apply")

    assert variants[0] == "https://boards.greenhouse.io/acme/jobs/4242/apply"
    assert "https://job-boards.greenhouse.io/acme/jobs/4242" in variants
    assert len(variants) == len(set(variants))
