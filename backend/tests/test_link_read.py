from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

import httpx  # noqa: E402
import pytest  # noqa: E402

from app.services.jobs import link_read  # noqa: E402
from app.services.jobs.link_read import JobPageUnreadable, fetch_job_posting  # noqa: E402

LONG = "We are hiring a data analyst to own reporting across the business. " * 4


@pytest.fixture
def serve(monkeypatch):


    def _install(routes: dict[str, httpx.Response]):

        asked: list[str] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            asked.append(str(request.url))
            for prefix, response in routes.items():
                if str(request.url).startswith(prefix):
                    return response
            return httpx.Response(404, text="nothing here")

        clients = {
            kind: httpx.Client(transport=httpx.MockTransport(_handler), follow_redirects=False)
            for kind in ("html", "json")
        }
        monkeypatch.setattr(link_read, "_shared_client", lambda kind: clients[kind])
        # The guard has its own tests below; resolving fixture hostnames here
        # would make every one of these a real DNS lookup.
        monkeypatch.setattr(link_read, "assert_public_http_url", lambda url: None)
        return asked

    return _install


# --------------------------------------------------------------------------
# the guard, which runs before every single request
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://localhost/admin",
        "http://127.0.0.1:5432/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://10.0.0.5/internal",
    ],
)
def test_a_link_into_our_own_network_is_never_opened(url):

    # "Paste a job link" hands a stranger the ability to make this server issue
    # a request. Without this it is a request-forgery primitive with a UI.
    with pytest.raises(JobPageUnreadable):
        link_read.assert_public_http_url(url)


def test_a_port_we_have_no_business_on_is_refused():

    with pytest.raises(JobPageUnreadable):
        link_read.assert_public_http_url("http://example.com:5432/jobs/1")


# --------------------------------------------------------------------------
# the provider APIs
# --------------------------------------------------------------------------


def test_a_greenhouse_link_is_read_from_greenhouses_own_api(serve):

    asked = serve({
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs/4242": httpx.Response(
            200,
            json={
                "title": "Senior Data Analyst",
                "company_name": "Acme Corporation",
                "location": {"name": "Toronto, ON"},
                "content": f"&lt;p&gt;{LONG}&lt;/p&gt;",
            },
        )
    })

    found = fetch_job_posting("https://boards.greenhouse.io/acme/jobs/4242")

    assert found.title == "Senior Data Analyst"
    assert found.company == "Acme Corporation"
    assert found.location == "Toronto, ON"
    assert "data analyst" in found.description
    # The API, not the page: one JSON request, no megabyte of application shell.
    assert len(asked) == 1 and "boards-api" in asked[0]


def test_a_lever_link_keeps_the_sections_the_posting_is_written_in(serve):

    serve({
        "https://api.lever.co/v0/postings/acme/2a1b": httpx.Response(
            200,
            json={
                "text": "Staff Engineer",
                "categories": {"location": "Remote"},
                "description": f"<p>{LONG}</p>",
                "lists": [{"text": "What you'll do", "content": "<li>Ship things</li>"}],
                "additional": "<p>We offer equity.</p>",
            },
        )
    })

    found = fetch_job_posting("https://jobs.lever.co/acme/2a1b/apply")

    assert found.title == "Staff Engineer"
    assert found.location == "Remote"
    assert "What you'll do" in found.description
    assert "Ship things" in found.description


def test_a_workday_link_is_read_from_its_cxs_endpoint(serve):

    serve({
        "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/Careers/job/Toronto/Analyst_R-1":
            httpx.Response(200, json={
                "jobPostingInfo": {
                    "title": "Analyst",
                    "location": "Toronto",
                    "jobDescription": f"<p>{LONG}</p>",
                },
                "hiringOrganization": {"name": "Acme Corporation"},
            })
    })

    found = fetch_job_posting(
        "https://acme.wd3.myworkdayjobs.com/en-US/Careers/job/Toronto/Analyst_R-1"
    )

    assert found.title == "Analyst"
    assert found.company == "Acme Corporation"
    assert found.tailorable


def test_a_provider_api_that_fails_falls_through_to_the_page(serve):

    serve({
        "https://boards-api.greenhouse.io": httpx.Response(500, text="upstream is sad"),
        "https://job-boards.greenhouse.io/acme/jobs/4242": httpx.Response(
            200,
            text=(
                '<html><head><title>Senior Data Analyst | Acme Corporation</title></head>'
                f'<body><div class="job__description">{LONG}</div></body></html>'
            ),
        ),
    })

    found = fetch_job_posting("https://boards.greenhouse.io/acme/jobs/4242")

    assert found.tailorable
    assert found.title == "Senior Data Analyst"
    assert found.company == "Acme Corporation"


# --------------------------------------------------------------------------
# the page, for everybody else
# --------------------------------------------------------------------------


def test_a_plain_careers_page_is_read_from_its_schema_org_block(serve):

    serve({
        "https://careers.example.com/roles/analyst": httpx.Response(
            200,
            text=(
                '<html><head><script type="application/ld+json">'
                '{"@context":"https://schema.org","@type":"JobPosting",'
                '"title":"Data Analyst","hiringOrganization":{"name":"Example Inc"},'
                '"jobLocation":{"address":{"addressLocality":"Toronto","addressRegion":"ON"}},'
                f'"description":"<p>{LONG}</p>"' + "}"
                '</script></head><body>an application shell</body></html>'
            ),
        )
    })

    found = fetch_job_posting("https://careers.example.com/roles/analyst")

    assert found.title == "Data Analyst"
    assert found.company == "Example Inc"
    assert found.location == "Toronto, ON"
    assert "data analyst" in found.description.casefold()


def test_a_schema_block_nested_in_a_graph_is_still_found(serve):

    serve({
        "https://careers.example.com/x": httpx.Response(
            200,
            text=(
                '<script type="application/ld+json">{"@graph":[{"@type":"Organization"},'
                '{"@type":["JobPosting"],"title":"Analyst",'
                f'"description":"{LONG}"' + "}]}"
                "</script>"
            ),
        )
    })

    assert fetch_job_posting("https://careers.example.com/x").title == "Analyst"


def test_a_page_that_says_nothing_readable_is_refused_rather_than_half_used(serve):

    serve({
        "https://careers.example.com/x": httpx.Response(
            200, text="<html><body><div id='root'></div></body></html>"
        )
    })

    with pytest.raises(JobPageUnreadable):
        fetch_job_posting("https://careers.example.com/x")


def test_a_teaser_too_short_to_tailor_against_is_not_passed_off_as_the_posting(serve):

    # og:description is a one-line summary. Tailoring a resume against it would
    # produce a document written for a sentence.
    serve({
        "https://careers.example.com/x": httpx.Response(
            200,
            text='<meta property="og:description" content="Join our team as an analyst!">',
        )
    })

    with pytest.raises(JobPageUnreadable):
        fetch_job_posting("https://careers.example.com/x")


def test_a_dead_posting_reports_its_status_rather_than_a_blank_refusal(serve):

    serve({"https://careers.example.com/x": httpx.Response(404, text="gone")})

    with pytest.raises(JobPageUnreadable) as caught:
        fetch_job_posting("https://careers.example.com/x")
    assert "404" in str(caught.value)


def test_a_redirect_is_followed_to_the_posting_it_names(serve):

    serve({
        "https://example.com/apply/1": httpx.Response(
            302, headers={"Location": "https://careers.example.com/roles/analyst"}
        ),
        "https://careers.example.com/roles/analyst": httpx.Response(
            200, text=f'<div class="job-description">{LONG}</div>'
        ),
    })

    assert fetch_job_posting("https://example.com/apply/1").tailorable


def test_scripts_and_styles_are_not_mistaken_for_the_job_description():

    text = link_read.html_to_text(
        "<div><script>var jobs = 'hiring now';</script>"
        "<style>.job{color:red}</style><p>Real text.</p></div>"
    )

    assert text == "Real text."


def test_the_page_title_gives_up_the_role_and_the_employer():

    found = link_read._meta_posting(
        "<title>Senior Data Analyst - Analytics - Acme Corporation</title>"
    )

    assert found.title == "Senior Data Analyst"
    assert found.company == "Acme Corporation"


def test_a_title_whose_tail_is_only_the_word_careers_names_no_employer():

    found = link_read._meta_posting("<title>Senior Data Analyst | Careers</title>")

    assert found.title == "Senior Data Analyst"
    assert found.company == ""


def test_a_hyphenated_role_is_not_cut_in_half():

    assert link_read._meta_posting("<title>Full-Stack Engineer</title>").title == (
        "Full-Stack Engineer"
    )


def test_workday_names_the_supervisory_org_and_we_publish_the_brand(serve):

    # Measured live: NVIDIA's postings say "2100 NVIDIA USA" and Salesforce's
    # say "100 Salesforce, Inc.". That code is an internal cost centre.
    serve({
        "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/Careers/job/T/Analyst_R-1":
            httpx.Response(200, json={
                "jobPostingInfo": {"title": "Analyst", "jobDescription": f"<p>{LONG}</p>"},
                "hiringOrganization": {"name": "2100 ACME USA (US10)"},
            })
    })

    found = fetch_job_posting(
        "https://acme.wd3.myworkdayjobs.com/en-US/Careers/job/T/Analyst_R-1"
    )

    assert found.company == "ACME USA"


@pytest.mark.parametrize(
    "stated,published",
    [
        ("2100 NVIDIA USA", "NVIDIA USA"),
        ("IQVIA INC (US10)", "IQVIA INC"),
        # The rule that would clean these up also decapitates real names, so
        # they are deliberately left ugly rather than made wrong.
        ("GE Vernova", "GE Vernova"),
        ("PVH Brands", "PVH Brands"),
        ("UPS Inc (Ohio)", "UPS Inc (Ohio)"),
    ],
)
def test_only_a_code_is_stripped_from_a_workday_employer(stated, published):

    assert link_read._clean_workday_organisation(stated) == published


def test_lever_and_ashby_state_no_employer_so_the_board_token_stands_in(serve):

    # Measured against both live APIs: neither payload carries a company field.
    # The token is not a shortcut past a real name here — there is no real name.
    serve({
        "https://api.lever.co/v0/postings/acme-labs/2a1b": httpx.Response(
            200, json={"text": "Staff Engineer", "description": f"<p>{LONG}</p>"}
        )
    })

    found = fetch_job_posting("https://jobs.lever.co/acme-labs/2a1b")

    assert found.company == "Acme Labs"


def test_a_provider_that_states_its_employer_is_never_overwritten_by_a_token(serve):

    serve({
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs/1": httpx.Response(
            200, json={"title": "Analyst", "company_name": "Acme Corporation",
                       "content": f"<p>{LONG}</p>"}
        )
    })

    assert fetch_job_posting("https://boards.greenhouse.io/acme/jobs/1").company == (
        "Acme Corporation"
    )


# --------------------------------------------------------------------------
# the two links people actually paste that are not ATS links
# --------------------------------------------------------------------------

LINKEDIN_GUEST = (
    '<h2 class="top-card-layout__title topcard__title">Enrolled Nurse</h2>'
    '<div class="topcard__flavor-row"><span class="topcard__flavor">'
    '<a class="topcard__org-name-link topcard__flavor--black-link" href="/company/x">'
    'Northern NSW Local Health District</a></span>'
    '<span class="topcard__flavor topcard__flavor--bullet">Maclean, New South Wales</span>'
    "</div>"
    f'<div class="show-more-less-html__markup">{LONG}</div>'
)


def test_a_linkedin_link_is_read_through_the_guest_fragment(serve):

    asked = serve({
        "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/3982716455":
            httpx.Response(200, text=LINKEDIN_GUEST)
    })

    found = fetch_job_posting(
        "https://www.linkedin.com/jobs/view/enrolled-nurse-at-x-3982716455"
    )

    # Not just the description: a posting with no name is filed under "Custom
    # job description at Manual posting" and the register cannot identify it.
    assert found.title == "Enrolled Nurse"
    assert found.company == "Northern NSW Local Health District"
    assert found.location == "Maclean, New South Wales"
    assert found.tailorable
    assert any("jobs-guest" in url for url in asked)


def test_the_employer_link_is_not_read_back_as_the_location():

    # `topcard__flavor` is a SUBSTRING of both `topcard__flavor-row` (the whole
    # row) and `topcard__flavor--black-link` (the org link inside it), so a
    # substring match returns the company and calls it a place.
    found = link_read._linkedin_topcard(LINKEDIN_GUEST)

    assert found.location == "Maclean, New South Wales"
    assert found.location != found.company


@pytest.mark.parametrize(
    "url,named",
    [
        ("https://to.indeed.com/aar4ymkl8fzr", "Indeed"),
        ("https://ca.indeed.com/viewjob?jk=abc", "Indeed"),
        ("https://www.glassdoor.com/job-listing/x.htm", "Glassdoor"),
        ("https://www.ziprecruiter.com/c/x/Job/y", "ZipRecruiter"),
    ],
)
def test_a_site_that_refuses_servers_is_named_rather_than_numbered(serve, url, named):

    # Measured live: Indeed answers 403 on its short links and 401 on /viewjob,
    # whatever a server sends. Naming it is the honest outcome — this product
    # does not get past a site's bot protection, and "HTTP 403" tells a user
    # nothing they can act on.
    serve({"https://": httpx.Response(403, text="denied")})

    with pytest.raises(JobPageUnreadable) as caught:
        fetch_job_posting(url)
    assert str(caught.value) == f"{named} does not let us open its pages"


def test_an_ordinary_forbidden_page_still_says_something_a_person_can_act_on(serve):

    serve({"https://": httpx.Response(403, text="denied")})

    with pytest.raises(JobPageUnreadable) as caught:
        fetch_job_posting("https://careers.example.com/roles/analyst")
    assert "does not let us open its pages" in str(caught.value)


def test_a_taken_down_posting_says_so(serve):

    serve({"https://": httpx.Response(404, text="gone")})

    with pytest.raises(JobPageUnreadable) as caught:
        fetch_job_posting("https://careers.example.com/roles/analyst")
    assert "taken down" in str(caught.value)


def test_which_reader_worked_survives_being_merged_with_another(serve):

    # `via` is the log's only account of which extractor produced a description.
    # `filled_from` dropped it, so every page read logged a blank reader.
    serve({
        "https://careers.example.com/x": httpx.Response(
            200,
            text=f'<div class="job-description">{LONG}</div>'
                 '<meta property="og:site_name" content="Example Inc">',
        )
    })

    found = fetch_job_posting("https://careers.example.com/x")

    assert found.via == "page"
    assert found.company == "Example Inc"


# --------------------------------------------------------------------------
# picking the posting out of a page that names several candidates
# --------------------------------------------------------------------------


def test_a_container_named_by_its_id_is_read(serve):

    # `jobDescriptionText`, `jobdescription` and `jobDesc` are IDs on the pages
    # they were listed for, and the extractor only ever looked at `class` — so
    # three of the six markers in `_PAGE_SECTIONS` had never matched anything
    # and the list read as coverage that was not there.
    serve({
        "https://careers.example.com/x": httpx.Response(
            200, text=f'<html><body><div id="jobDescriptionText"><p>{LONG}</p></div></body></html>'
        )
    })

    found = fetch_job_posting("https://careers.example.com/x")

    assert "data analyst" in found.description
    assert found.via == "indeed"


def test_a_workday_page_names_its_container_in_a_data_attribute(serve):

    serve({
        "https://careers.example.com/x": httpx.Response(
            200,
            text=(
                '<html><body><div data-automation-id="jobPostingDescription">'
                f"<p>{LONG}</p></div></body></html>"
            ),
        )
    })

    assert "data analyst" in fetch_job_posting("https://careers.example.com/x").description


def test_the_posting_wins_over_a_teaser_wearing_the_same_class(serve):

    # THE DEFECT THIS REPLACED. `_read_page` walked the marker list and took
    # the first section over 80 characters, so a summary carrying a marker
    # earlier in the tuple beat the advert further down the page.
    serve({
        "https://careers.example.com/x": httpx.Response(
            200,
            text=(
                "<html><body>"
                '<div class="job-description">A short summary of the role, eighty characters of it at least, honestly.</div>'
                f'<div id="jobDescriptionText"><p>{LONG}</p></div>'
                "</body></html>"
            ),
        )
    })

    found = fetch_job_posting("https://careers.example.com/x")

    assert "data analyst" in found.description
    assert "short summary" not in found.description


def test_a_second_element_of_the_same_class_is_not_invisible(serve):

    # The extractor stopped at the first element carrying the marker. A page
    # that opens with an empty container of that class — a skeleton the client
    # fills, or a hidden print copy — made the posting below it unreachable.
    serve({
        "https://careers.example.com/x": httpx.Response(
            200,
            text=(
                "<html><body>"
                '<div class="job-description"></div>'
                f'<div class="job-description"><p>{LONG}</p></div>'
                "</body></html>"
            ),
        )
    })

    assert "data analyst" in fetch_job_posting("https://careers.example.com/x").description


def test_a_schema_block_that_only_summarises_loses_to_the_advert_on_the_page(serve):

    # A JSON-LD `description` of two sentences beside a container holding the
    # whole advert is a summary, and the resume is written against whichever
    # one we keep.
    import json

    block = json.dumps({
        "@type": "JobPosting",
        "title": "Data Analyst",
        "description": "<p>Join our team as an analyst. We offer a competitive salary and benefits.</p>",
    })
    serve({
        "https://careers.example.com/x": httpx.Response(
            200,
            text=(
                "<html><body>"
                f'<script type="application/ld+json">{block}</script>'
                f'<div id="jobDescriptionText"><p>{LONG}</p></div>'
                "</body></html>"
            ),
        )
    })

    found = fetch_job_posting("https://careers.example.com/x")

    assert "data analyst" in found.description
    assert "competitive salary" not in found.description
    # The name the block stated is still the name: only the body was replaced.
    assert found.title == "Data Analyst"


def test_a_full_schema_block_is_not_thrown_over_for_a_page_section(serve):

    import json

    block = json.dumps({"@type": "JobPosting", "title": "Data Analyst", "description": f"<p>{LONG}</p>"})
    serve({
        "https://careers.example.com/x": httpx.Response(
            200,
            text=(
                "<html><body>"
                f'<script type="application/ld+json">{block}</script>'
                '<div class="job-description">A shorter copy of the advert that is still over the floor, easily.</div>'
                "</body></html>"
            ),
        )
    })

    assert fetch_job_posting("https://careers.example.com/x").via == "schema.org"
