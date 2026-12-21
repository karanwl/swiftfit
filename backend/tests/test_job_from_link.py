
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

import pytest  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.services.resumes.normalized_storage import save_resume_source  # noqa: E402
from app.models.tables import (  # noqa: E402
    AgentRun,
    Application,
    JobPosting,
    JobRecord,
)
from app.services.jobs.job_identity import canonical_job_url

LONG_JD = ("We need a data analyst who can do many things well. " * 6).strip()
CORPUS_URL = "https://job-boards.greenhouse.io/acme/jobs/4242"
NEW_URL = "https://careers.example.com/roles/staff-engineer"

LINK = "/api/workspace/jobs/from-link"

def _prepared_user(register, db_sessions, email="link@example.com"):

    headers, user_id = register(email)
    with db_sessions() as session:
        save_resume_source(session, user_id, "Sam Rivera - Operations Coordinator. " * 20)
        session.commit()
    return headers, user_id

def _corpus_posting(db_sessions, *, url=CORPUS_URL, description=LONG_JD, is_active=True):

    canonical, url_hash = canonical_job_url(url)
    with db_sessions() as session:
        session.add(JobPosting(
            id="corpus-1",
            identity_key=f"url:{url_hash}",
            title="Senior Data Analyst",
            company="Acme Corporation",
            location="Toronto, ON",
            url=canonical,
            url_hash=url_hash,
            source="greenhouse",
            description=description,
            is_active=is_active,
        ))
        session.commit()
    return "corpus-1"

def _tailoring_runs(session, user_id):

    return session.scalars(
        select(AgentRun).where(AgentRun.user_id == user_id, AgentRun.kind == "tailoring")
    ).all()

def test_indeed_click_links_use_the_posting_key_for_saved_identity(client, register, db_sessions):
    headers, user_id = _prepared_user(register, db_sessions, "indeed-canonical@example.com")
    dirty = "https://ca.indeed.com/uie/clk?jk=abc123&from=tracking"
    response = client.post(LINK, headers=headers, json={
        "url": dirty, "description": LONG_JD, "title": "Analyst", "company": "Example",
    })
    assert response.status_code == 200, response.text
    with db_sessions() as session:
        job = session.get(JobRecord, response.json()["job"]["id"])
        assert job.posting.url == "https://ca.indeed.com/viewjob?jk=abc123"
        assert job.posting.url_hash == canonical_job_url(dirty)[1]

def test_indeed_short_redirect_is_resolved_before_save(client, register, db_sessions, monkeypatch):
    from app.services import career_tools
    from app.services.profile import career_profile
    headers, user_id = _prepared_user(register, db_sessions, "indeed-short@example.com")
    _corpus_posting(db_sessions, url="https://www.indeed.com/viewjob?jk=abc123")

    class StubClient:
        def __init__(self, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def head(self, url):
            class Response:
                is_redirect = True
                headers = {"location": "https://www.indeed.com/uie/clk?jk=abc123&from=tracking"}
            return Response()

    monkeypatch.setattr(career_tools.httpx, "Client", StubClient)
    response = client.post(LINK, headers=headers, json={
        "url": "https://to.indeed.com/short",
        "title": "Analyst", "company": "Example",
    })
    assert response.status_code == 200, response.text
    with db_sessions() as session:
        job = session.get(JobRecord, response.json()["job"]["id"])
        assert job.posting.url == "https://www.indeed.com/viewjob?jk=abc123"

def test_indeed_short_link_with_posting_text_never_contacts_indeed(
    client, register, db_sessions, monkeypatch
):
    from app.services import career_tools
    from app.services.profile import career_profile

    headers, _ = _prepared_user(register, db_sessions, "indeed-text-backed@example.com")
    short = "https://to.indeed.com/aah9zj7h8pv4"

    def forbidden_client(**kwargs):
        raise AssertionError("text-backed posting must not resolve the short link")

    monkeypatch.setattr(career_tools.httpx, "Client", forbidden_client)
    response = client.post(LINK, headers=headers, json={
        "url": short, "description": LONG_JD, "title": "Analyst", "company": "Example",
    })
    assert response.status_code == 200, response.text
    with db_sessions() as session:
        job = session.get(JobRecord, response.json()["job"]["id"])
        assert job.posting.url == short
        assert job.description == LONG_JD

def test_saving_indeed_short_link_needs_no_resume(
    client, register, db_sessions, monkeypatch
):
    from app.api import workspace

    headers, _ = register("indeed-save-only@example.com")
    response = client.post("/api/workspace/jobs/save-link", headers=headers, json={
        "url": "https://to.indeed.com/aah9zj7h8pv4",
        "title": "Analyst", "company": "Example",
    })
    assert response.status_code == 200, response.text
    with db_sessions() as session:
        job = session.get(JobRecord, response.json()["job"]["id"])
        assert job.posting.url == "https://to.indeed.com/aah9zj7h8pv4"
        assert session.scalars(select(AgentRun).where(AgentRun.kind == "tailoring")).all() == []

def test_unresolved_indeed_short_link_without_posting_text_is_actionable_error(
    client, register, db_sessions, monkeypatch
):
    from app.services import career_tools
    from app.services.profile import career_profile
    import httpx

    headers, _ = _prepared_user(register, db_sessions, "indeed-no-text@example.com")

    class RefusedClient:
        def __init__(self, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def head(self, url):
            raise httpx.ConnectError("Indeed refused HEAD")

    monkeypatch.setattr(career_tools.httpx, "Client", RefusedClient)
    response = client.post(LINK, headers=headers, json={
        "url": "https://to.indeed.com/aah9zj7h8pv4",
    })
    assert response.status_code == 422
    assert "posting text" in response.json()["detail"]

def test_save_only_link_reads_missing_facts_without_starting_a_run(
    client, register, db_sessions, monkeypatch,
):
    from app.services.applications import tailoring

    headers, user_id = register("save-only-fetch@example.com")  # no resume or tailoring entitlement
    monkeypatch.setattr(tailoring, "_read_the_page", lambda url: (
        LONG_JD, {"title": "Staff Engineer", "company": "Example Inc", "location": "Toronto"},
    ))
    response = client.post(f"{LINK}/save", headers=headers, json={"url": NEW_URL})
    assert response.status_code == 200, response.text
    assert response.json()["saved"] is True
    assert response.json()["description_source"] == "fetched"
    assert response.json()["applications"]
    with db_sessions() as session:
        job = session.get(JobRecord, response.json()["job"]["id"])
        assert (job.title, job.company, job.description, job.location) == (
            "Staff Engineer", "Example Inc", LONG_JD, "Toronto",
        )
        assert session.scalar(select(Application).where(Application.job_id == job.id)).status == "interested"
        assert _tailoring_runs(session, user_id) == []
    repeated = client.post(f"{LINK}/save", headers=headers, json={"url": NEW_URL})
    assert repeated.status_code == 200 and repeated.json()["job"]["id"] == response.json()["job"]["id"]


def test_save_only_link_reuses_corpus_without_changing_posting_or_status(
    client, register, db_sessions, monkeypatch,
):
    from app.services.applications import tailoring

    headers, user_id = register("save-only-corpus@example.com")
    _corpus_posting(db_sessions)
    monkeypatch.setattr(tailoring, "_read_the_page", lambda url: (_ for _ in ()).throw(
        AssertionError("known posting must not be fetched")
    ))
    response = client.post(f"{LINK}/save", headers=headers, json={
        "url": CORPUS_URL, "title": "Other title", "company": "Other employer",
        "description": "Unverified text " * 20,
    })
    assert response.status_code == 200, response.text
    assert response.json()["known"] is True
    with db_sessions() as session:
        job = session.get(JobRecord, response.json()["job"]["id"])
        assert (job.title, job.company, job.description) == ("Senior Data Analyst", "Acme Corporation", LONG_JD)
        assert session.scalar(select(Application).where(Application.job_id == job.id)).status == "interested"
        assert _tailoring_runs(session, user_id) == []


def test_save_only_link_reports_unreadable_page_and_missing_facts(
    client, register, db_sessions, monkeypatch,
):
    from app.services.applications import tailoring

    headers, user_id = register("save-only-unreadable@example.com")
    monkeypatch.setattr(tailoring, "_read_the_page", lambda url: (_ for _ in ()).throw(
        tailoring.JobLinkUnreadable("site blocks access", site="Indeed")
    ))
    refused = client.post(f"{LINK}/save", headers=headers, json={"url": NEW_URL})
    assert refused.status_code == 422
    assert refused.json()["detail"]["can_paste"] is True
    assert refused.json()["detail"]["site"] == "Indeed"
    missing = client.post(f"{LINK}/save", headers=headers, json={
        "url": NEW_URL, "description": LONG_JD,
    })
    assert missing.status_code == 422
    assert missing.json()["detail"]["can_paste"] is True
    named = client.post(f"{LINK}/save", headers=headers, json={
        "url": NEW_URL, "title": "Staff Engineer", "company": "Example Inc",
    })
    assert named.status_code == 200, named.text
    assert named.json()["job"]["title"] == "Staff Engineer"
    assert named.json()["job"]["description"] == ""
    invalid = client.post(f"{LINK}/save", headers=headers, json={"url": "http://example.com/jobs/1"})
    assert invalid.status_code == 400
    with db_sessions() as session:
        assert _tailoring_runs(session, user_id) == []
        assert len(session.scalars(select(JobRecord).where(JobRecord.user_id == user_id)).all()) == 1


# --------------------------------------------------------------------------
# a link we already hold
# --------------------------------------------------------------------------

def test_a_link_we_already_crawled_is_adopted_with_its_crawled_facts(
    client, register, db_sessions
):
    headers, _ = _prepared_user(register, db_sessions)
    _corpus_posting(db_sessions)

    response = client.post(LINK, headers=headers, json={"url": CORPUS_URL})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["known"] is True
    assert body["run_id"]
    # The crawled row's real facts, not a name derived from the URL slug.
    assert body["job"]["company"] == "Acme Corporation"
    assert body["job"]["title"] == "Senior Data Analyst"

def test_adopting_a_crawled_link_never_rewrites_the_shared_posting(
    client, register, db_sessions
):

    headers, _ = _prepared_user(register, db_sessions)
    _corpus_posting(db_sessions)

    client.post(LINK, headers=headers, json={"url": CORPUS_URL})

    with db_sessions() as session:
        posting = session.get(JobPosting, "corpus-1")
        assert posting.title == "Senior Data Analyst"
        assert posting.company == "Acme Corporation"
        assert posting.source == "greenhouse"
        assert posting.description == LONG_JD

def test_a_retired_posting_is_still_accepted_from_its_own_link(
    client, register, db_sessions
):

    headers, _ = _prepared_user(register, db_sessions)
    _corpus_posting(db_sessions, is_active=False)

    response = client.post(LINK, headers=headers, json={"url": CORPUS_URL})

    assert response.status_code == 200, response.text

def test_a_crawled_row_with_no_description_still_needs_the_text(
    client, register, db_sessions
):

    headers, _ = _prepared_user(register, db_sessions)
    _corpus_posting(db_sessions, description="")

    refused = client.post(LINK, headers=headers, json={"url": CORPUS_URL})
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["can_paste"] is True

    accepted = client.post(
        LINK, headers=headers, json={"url": CORPUS_URL, "description": LONG_JD}
    )
    assert accepted.status_code == 200, accepted.text

    with db_sessions() as session:
        posting = session.get(JobPosting, "corpus-1")
        assert posting.description == LONG_JD
        # Filled, not overwritten: the crawled name still stands.
        assert posting.company == "Acme Corporation"

# --------------------------------------------------------------------------
# a link we do not hold
# --------------------------------------------------------------------------

def test_an_unknown_link_asks_for_a_paste_and_leaves_nothing_behind(
    client, register, db_sessions
):
    headers, user_id = _prepared_user(register, db_sessions)

    response = client.post(LINK, headers=headers, json={"url": NEW_URL})

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    # The FLAG is what the client keys on: FastAPI's own 422 for a malformed
    # body is the same status and is not answered by pasting.
    assert detail["can_paste"] is True

    with db_sessions() as session:
        assert session.scalar(select(JobRecord).where(JobRecord.user_id == user_id)) is None
        assert not _tailoring_runs(session, user_id)

def test_a_pasted_posting_is_saved_with_the_name_the_user_gave_it(
    client, register, db_sessions
):
    headers, user_id = _prepared_user(register, db_sessions)

    response = client.post(LINK, headers=headers, json={
        "url": NEW_URL,
        "description": LONG_JD,
        "title": "Staff Engineer",
        "company": "Example Inc",
    })

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["known"] is False
    assert body["job"]["title"] == "Staff Engineer"
    assert body["job"]["company"] == "Example Inc"

    with db_sessions() as session:
        job = session.scalar(select(JobRecord).where(JobRecord.user_id == user_id))
        assert job.source == "manual"
        assert job.description_source == "manual"
        assert job.description == LONG_JD
        app = session.scalar(select(Application).where(Application.user_id == user_id))
        assert app.manual is True

def test_a_pasted_posting_with_no_name_still_saves(client, register, db_sessions):

    headers, user_id = _prepared_user(register, db_sessions)

    response = client.post(LINK, headers=headers, json={"url": NEW_URL, "description": LONG_JD})

    assert response.status_code == 200, response.text
    with db_sessions() as session:
        job = session.scalar(select(JobRecord).where(JobRecord.user_id == user_id))
        assert job.title and job.company  # placeholders, not blanks

def test_a_pasted_jd_run_carries_the_user_s_base_resume(client, register, db_sessions):

    headers, user_id = _prepared_user(register, db_sessions)

    response = client.post(
        LINK, headers=headers, json={"url": NEW_URL, "description": LONG_JD}
    )

    assert response.status_code == 200, response.text
    with db_sessions() as session:
        run = session.scalar(
            select(AgentRun).where(
                AgentRun.user_id == user_id, AgentRun.kind == "tailoring"
            )
        )
        assert run is not None
        stored = (run.input or {}).get("base_resume") or ""
        assert len(stored.strip()) >= 80, (
            "the queued run carries no base resume, so the worker will tailor "
            f"against an empty string (got {stored!r})"
        )

def test_a_pasted_jd_without_a_base_resume_is_refused_before_it_queues(
    client, register, db_sessions
):

    headers, _user_id = register("no-resume@example.com")  # no base resume saved

    response = client.post(
        LINK, headers=headers, json={"url": NEW_URL, "description": LONG_JD}
    )

    assert response.status_code == 400, response.text
    assert "resume" in str(response.json().get("detail", "")).lower()

def test_a_description_too_thin_to_tailor_against_is_refused(
    client, register, db_sessions
):
    headers, _ = _prepared_user(register, db_sessions)

    response = client.post(LINK, headers=headers, json={"url": NEW_URL, "description": "Hiring!"})

    assert response.status_code == 422, response.text
    assert response.json()["detail"]["can_paste"] is True

# --------------------------------------------------------------------------
# shared contracts
# --------------------------------------------------------------------------

@pytest.mark.parametrize("url", ["", "not a url", "ftp://example.com/job", "javascript:alert(1)"])
def test_something_that_is_not_a_link_is_refused_before_anything_happens(
    client, register, db_sessions, url
):
    headers, _ = _prepared_user(register, db_sessions)

    response = client.post(LINK, headers=headers, json={"url": url})

    assert response.status_code == 400, response.text

def test_both_branches_file_the_entry_under_the_same_stage(
    client, register, db_sessions
):

    headers, user_id = _prepared_user(register, db_sessions)
    _corpus_posting(db_sessions)

    client.post(LINK, headers=headers, json={"url": CORPUS_URL})
    client.post(LINK, headers=headers, json={"url": NEW_URL, "description": LONG_JD})

    with db_sessions() as session:
        stages = {
            app.status
            for app in session.scalars(
                select(Application).where(Application.user_id == user_id)
            )
        }
    assert stages == {"tailored"}, stages

def test_dropping_a_link_never_drags_an_entry_backwards(client, register, db_sessions):

    headers, user_id = _prepared_user(register, db_sessions)
    _corpus_posting(db_sessions)
    client.post(LINK, headers=headers, json={"url": CORPUS_URL})

    with db_sessions() as session:
        job_id = session.scalar(select(JobRecord.id).where(JobRecord.user_id == user_id))
    client.post(f"/api/workspace/jobs/{job_id}/select", headers=headers, json={"status": "interview"})

    client.post(LINK, headers=headers, json={"url": CORPUS_URL})

    with db_sessions() as session:
        app = session.scalar(select(Application).where(Application.user_id == user_id))
        assert app.status == "interview"

def test_dropping_the_same_link_twice_reuses_the_run_in_flight(
    client, register, db_sessions
):

    headers, user_id = _prepared_user(register, db_sessions)
    _corpus_posting(db_sessions)

    first = client.post(LINK, headers=headers, json={"url": CORPUS_URL})
    second = client.post(LINK, headers=headers, json={"url": CORPUS_URL})

    assert first.status_code == 200 and second.status_code == 200, second.text
    assert first.json()["run_id"] == second.json()["run_id"]
    assert second.json()["started"] is False
    with db_sessions() as session:
        runs = _tailoring_runs(session, user_id)
        assert len(runs) == 1, [r.id for r in runs]
        jobs = session.scalars(select(JobRecord).where(JobRecord.user_id == user_id)).all()
        assert len(jobs) == 1

def test_the_saved_job_appears_in_the_register_the_page_renders(
    client, register, db_sessions
):

    headers, _ = _prepared_user(register, db_sessions)
    _corpus_posting(db_sessions)

    body = client.post(LINK, headers=headers, json={"url": CORPUS_URL}).json()

    listed = client.get("/api/workspace/applications", headers=headers).json()["applications"]
    assert [a["job"]["title"] for a in listed] == ["Senior Data Analyst"]
    assert [a["id"] for a in body["applications"]] == [a["id"] for a in listed]

# --------------------------------------------------------------------------
# a link we hold under a different spelling
# --------------------------------------------------------------------------

def _identified_posting(db_sessions, *, url, provider, site, job_id, description=LONG_JD):

    canonical, url_hash = canonical_job_url(url)
    with db_sessions() as session:
        session.add(JobPosting(
            id="corpus-2",
            identity_key=f"provider:{provider}:{site}:{job_id}",
            title="Senior Data Analyst",
            company="Acme Corporation",
            location="Toronto, ON",
            url=canonical,
            url_hash=url_hash,
            source=provider,
            ats_provider=provider,
            source_site=site,
            provider_job_id=job_id,
            description=description,
            is_active=True,
        ))
        session.commit()
    return "corpus-2"

def test_a_link_we_hold_is_found_through_a_different_hostname(
    client, register, db_sessions
):

    # The crawl stored the job-boards spelling. The user pastes what their
    # browser had: the older hostname, with a tracking parameter on it. Those
    # are different strings and therefore different hashes — and the same job.
    headers, _ = _prepared_user(register, db_sessions)
    _identified_posting(
        db_sessions,
        url="https://job-boards.greenhouse.io/acme/jobs/4242",
        provider="greenhouse", site="acme", job_id="4242",
    )

    response = client.post(LINK, headers=headers, json={
        "url": "https://boards.greenhouse.io/acme/jobs/4242?gh_src=tracking"
    })

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["known"] is True
    assert body["description_source"] == "corpus"
    assert body["job"]["company"] == "Acme Corporation"

def test_a_link_we_hold_is_found_from_its_apply_step(client, register, db_sessions):

    headers, _ = _prepared_user(register, db_sessions)
    _identified_posting(
        db_sessions,
        url="https://jobs.lever.co/acme/2a1b-3c4d",
        provider="lever", site="acme", job_id="2a1b-3c4d",
    )

    response = client.post(
        LINK, headers=headers, json={"url": "https://jobs.lever.co/acme/2a1b-3c4d/apply"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["known"] is True

def test_finding_a_held_posting_by_identity_does_not_fetch_the_page(
    client, register, db_sessions, readable_page
):

    headers, _ = _prepared_user(register, db_sessions)
    _identified_posting(
        db_sessions,
        url="https://job-boards.greenhouse.io/acme/jobs/4242",
        provider="greenhouse", site="acme", job_id="4242",
    )
    fetched = readable_page(LONG_JD)

    client.post(LINK, headers=headers, json={
        "url": "https://boards.greenhouse.io/acme/jobs/4242"
    })

    assert fetched == [], "a posting we already hold was fetched again"

# --------------------------------------------------------------------------
# a link we do not hold, whose page we can read
# --------------------------------------------------------------------------

def test_an_unknown_link_is_read_rather_than_handed_back_to_the_user(
    client, register, db_sessions, readable_page
):

    # THE WHOLE POINT. Before this, every link outside the corpus came back
    # "paste the description" — which is the user doing by hand what one request
    # does in under a second, on a page they already have open.
    headers, user_id = _prepared_user(register, db_sessions)
    readable_page(LONG_JD, title="Staff Engineer", company="Example Inc", location="Remote")

    response = client.post(LINK, headers=headers, json={"url": NEW_URL})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["known"] is False
    assert body["description_source"] == "fetched"
    assert body["job"]["title"] == "Staff Engineer"
    assert body["job"]["company"] == "Example Inc"
    with db_sessions() as session:
        job = session.scalar(select(JobRecord).where(JobRecord.user_id == user_id))
        assert job.description == LONG_JD
        # Not "manual": the text came off the posting's own page, and the card
        # says which so a user can tell what the resume was written against.
        assert job.description_source == "fetched"
        assert job.location == "Remote"

def test_what_the_user_typed_outranks_what_the_page_said(
    client, register, db_sessions, readable_page
):

    headers, _ = _prepared_user(register, db_sessions)
    readable_page(LONG_JD, title="Staff Engineer", company="Example Inc")

    response = client.post(LINK, headers=headers, json={
        "url": NEW_URL, "title": "Principal Engineer", "company": "Real Name Ltd"
    })

    assert response.status_code == 200, response.text
    assert response.json()["job"]["title"] == "Principal Engineer"
    assert response.json()["job"]["company"] == "Real Name Ltd"

def test_a_place_read_off_the_page_by_the_clipper_reaches_the_row(
    client, register, db_sessions, readable_page
):

    # The bookmarklet has always read a location off the job page; nothing
    # carried it past the browser, so a posting it had otherwise identified in
    # full was filed with a blank place — and the register, the filters and the
    # facets all key on that field.
    headers, user_id = _prepared_user(register, db_sessions)
    readable_page(LONG_JD, title="Staff Engineer", company="Example Inc")

    response = client.post(LINK, headers=headers, json={
        "url": NEW_URL,
        "description": LONG_JD,
        "title": "Staff Engineer",
        "company": "Example Inc",
        "location": "Toronto, ON",
        "via": "clip",
    })

    assert response.status_code == 200, response.text
    with db_sessions() as session:
        job = session.scalar(select(JobRecord).where(JobRecord.user_id == user_id))
        assert job.location == "Toronto, ON"

def test_a_posting_minted_from_a_link_records_the_identity_the_link_stated(
    client, register, db_sessions, readable_page
):

    # Without this the next person to paste the same job from the other
    # hostname mints a SECOND posting for it, and the crawl a third.
    headers, _ = _prepared_user(register, db_sessions)
    readable_page(LONG_JD, title="Staff Engineer", company="Example Inc")

    client.post(LINK, headers=headers, json={
        "url": "https://boards.greenhouse.io/acme/jobs/4242"
    })

    with db_sessions() as session:
        posting = session.scalars(select(JobPosting)).one()
        assert posting.ats_provider == "greenhouse"
        assert posting.source_site == "acme"
        assert posting.provider_job_id == "4242"

def test_a_thin_corpus_row_is_filled_by_reading_the_page(
    client, register, db_sessions, readable_page
):

    headers, _ = _prepared_user(register, db_sessions)
    _corpus_posting(db_sessions, description="")
    readable_page(LONG_JD)

    response = client.post(LINK, headers=headers, json={"url": CORPUS_URL})

    assert response.status_code == 200, response.text
    assert response.json()["description_source"] == "fetched"
    with db_sessions() as session:
        posting = session.get(JobPosting, "corpus-1")
        assert posting.description == LONG_JD
        # The crawled name still stands — only the empty field was filled.
        assert posting.company == "Acme Corporation"

def test_a_paste_too_thin_to_use_is_rescued_by_the_page(
    client, register, db_sessions, readable_page
):

    headers, _ = _prepared_user(register, db_sessions)
    readable_page(LONG_JD, title="Staff Engineer")

    response = client.post(
        LINK, headers=headers, json={"url": NEW_URL, "description": "Hiring!"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["description_source"] == "fetched"

def test_a_full_paste_is_taken_as_given_and_the_page_is_left_alone(
    client, register, db_sessions, readable_page
):

    headers, _ = _prepared_user(register, db_sessions)
    fetched = readable_page("something else entirely " * 20)

    response = client.post(
        LINK, headers=headers, json={"url": NEW_URL, "description": LONG_JD}
    )

    assert response.status_code == 200, response.text
    assert response.json()["description_source"] == "manual"
    assert fetched == [], "a description the user supplied was second-guessed"

# --------------------------------------------------------------------------
# a link we cannot read
# --------------------------------------------------------------------------

def test_a_page_we_cannot_read_says_why_before_asking_for_a_paste(
    client, register, db_sessions, monkeypatch
):

    from app.services.jobs import link_read

    def _gone(url, **_kwargs):
        raise link_read.JobPageUnreadable("the posting returned HTTP 404")

    monkeypatch.setattr(link_read, "fetch_job_posting", _gone)
    headers, _ = _prepared_user(register, db_sessions)

    response = client.post(LINK, headers=headers, json={"url": NEW_URL})

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["can_paste"] is True
    # "We couldn't read that page" with no reason reads as us being broken. A
    # 404 tells the user the link is dead, which is a different thing to do.
    assert detail["reason"] == "the posting returned HTTP 404"
    assert "404" in detail["message"]

def test_a_fetcher_that_raises_is_still_a_paste_prompt_not_a_502(
    client, register, db_sessions, monkeypatch
):

    from app.services.jobs import link_read

    def _explode(url, **_kwargs):
        raise RuntimeError("regex blew up on some page's markup")

    monkeypatch.setattr(link_read, "fetch_job_posting", _explode)
    headers, _ = _prepared_user(register, db_sessions)

    response = client.post(LINK, headers=headers, json={"url": NEW_URL})

    assert response.status_code == 422, response.text
    assert response.json()["detail"]["can_paste"] is True

def test_a_minted_posting_carries_the_key_the_crawl_will_look_it_up_by(
    client, register, db_sessions, readable_page
):

    # url_hash and identity_key are the two things corpus ingest matches on. A
    # row carrying neither of the crawl's spellings becomes a duplicate the
    # first time the crawl reaches that board.
    headers, _ = _prepared_user(register, db_sessions)
    readable_page(LONG_JD, title="Staff Engineer", company="Example Inc")

    client.post(LINK, headers=headers, json={
        "url": "https://boards.greenhouse.io/acme/jobs/4242?gh_src=x"
    })

    with db_sessions() as session:
        posting = session.scalars(select(JobPosting)).one()
        assert posting.identity_key == "provider:greenhouse:acme:4242"

def test_a_second_user_pasting_the_same_new_link_reuses_the_one_posting(
    client, register, db_sessions, readable_page
):

    readable_page(LONG_JD, title="Staff Engineer", company="Example Inc")
    first, _ = _prepared_user(register, db_sessions, email="one@example.com")
    second, _ = _prepared_user(register, db_sessions, email="two@example.com")

    # The same job, from the two hostnames it is reachable at.
    a = client.post(LINK, headers=first, json={
        "url": "https://boards.greenhouse.io/acme/jobs/4242"
    })
    b = client.post(LINK, headers=second, json={
        "url": "https://job-boards.greenhouse.io/acme/jobs/4242"
    })

    assert a.status_code == 200 and b.status_code == 200, b.text
    with db_sessions() as session:
        assert len(session.scalars(select(JobPosting)).all()) == 1
    # And the second user did not pay for a read of a page we had just read.
    assert b.json()["known"] is True

def test_a_link_whose_identity_is_already_taken_still_tailors(
    client, register, db_sessions, readable_page
):

    # The identity is an optimisation for a crawl that has not happened yet.
    # Losing the race for it must not cost the user their run.
    headers, _ = _prepared_user(register, db_sessions)
    with db_sessions() as session:
        session.add(JobPosting(
            id="squatter",
            identity_key="provider:greenhouse:acme:4242",
            title="Something else", company="Someone else",
            url="https://elsewhere.example/x", url_hash="a-different-hash",
            source="greenhouse", description="", is_active=True,
        ))
        session.commit()
    readable_page(LONG_JD, title="Staff Engineer")

    response = client.post(LINK, headers=headers, json={
        "url": "https://boards.greenhouse.io/acme/jobs/4242"
    })

    assert response.status_code == 200, response.text
    with db_sessions() as session:
        assert session.get(JobPosting, "squatter").title == "Something else"

# --------------------------------------------------------------------------
# a site that refuses servers: the page comes from the browser instead
# --------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

INDEED_PAGE = (Path(__file__).parent / "fixtures" / "indeed_page_copy.txt").read_text()
INDEED_URL = "https://ca.indeed.com/viewjob?jk=8f0e9a1b2c3d4e5f"

def test_a_closed_site_is_named_so_the_client_can_ask_for_the_page(
    client, register, db_sessions, monkeypatch
):

    from app.services.jobs import link_read

    def _closed(url, **_kwargs):
        raise link_read.SiteClosedToServers("Indeed")

    monkeypatch.setattr(link_read, "fetch_job_posting", _closed)
    headers, _ = _prepared_user(register, db_sessions)

    response = client.post(LINK, headers=headers, json={"url": INDEED_URL})

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["can_paste"] is True
    assert detail["site"] == "Indeed"
    assert detail["reason"] == "Indeed does not let us open its pages"

def test_a_whole_indeed_page_pasted_in_is_cut_down_to_the_posting(
    client, register, db_sessions
):

    # THE INDEED PATH, END TO END. The server cannot open the page; the user
    # selects all in their browser and pastes it. What gets stored — and what
    # the resume is written against — is the posting, with the name the page
    # gave it, not the nav and the "Similar jobs" tail.
    headers, user_id = _prepared_user(register, db_sessions)

    response = client.post(
        LINK, headers=headers, json={"url": INDEED_URL, "description": INDEED_PAGE}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["job"]["title"] == "Analyst, Data Governance (6 month contract)"
    assert body["job"]["company"] == "Sysco CSC"
    with db_sessions() as session:
        job = session.scalar(select(JobRecord).where(JobRecord.user_id == user_id))
        assert job.description.startswith("Sysco is the global leader")
        assert "Skip to main content" not in job.description
        assert "Similar jobs" not in job.description
        assert job.location == "Toronto, ON"
        assert job.description_source == "manual"

def test_a_name_the_user_typed_beats_the_one_read_off_the_page(
    client, register, db_sessions
):

    headers, _ = _prepared_user(register, db_sessions)

    response = client.post(LINK, headers=headers, json={
        "url": INDEED_URL, "description": INDEED_PAGE, "company": "Sysco Canada",
    })

    assert response.status_code == 200, response.text
    assert response.json()["job"]["company"] == "Sysco Canada"
    assert response.json()["job"]["title"] == "Analyst, Data Governance (6 month contract)"

def test_the_description_box_on_a_saved_job_gets_the_same_trim(
    client, register, db_sessions
):

    # The second paste surface: a corpus row we hold with no text. A user who
    # found it on Indeed pastes the page there instead.
    headers, user_id = _prepared_user(register, db_sessions)
    _corpus_posting(db_sessions, description="", is_active=True)
    client.post(LINK, headers=headers, json={"url": CORPUS_URL, "description": LONG_JD})
    with db_sessions() as session:
        job_id = session.scalar(select(JobRecord.id).where(JobRecord.user_id == user_id))

    response = client.post(
        f"/api/workspace/jobs/{job_id}/description", headers=headers,
        json={"description": INDEED_PAGE},
    )

    assert response.status_code == 200, response.text
    with db_sessions() as session:
        job = session.get(JobRecord, job_id)
        assert job.description.startswith("Sysco is the global leader")
        assert "Similar jobs" not in job.description
        # Filled, not overwritten: the crawled name still stands.
        assert job.company == "Acme Corporation"

# --------------------------------------------------------------------------
# text with no link at all — what a phone can share off an Indeed page
# --------------------------------------------------------------------------

def test_a_posting_shared_as_text_with_no_link_is_still_tailored(
    client, register, db_sessions
):

    # Indeed's share button sends a link the server cannot open; a text
    # selection shared from the page sends words and no link. The words are
    # the thing the resume needs.
    headers, user_id = _prepared_user(register, db_sessions)

    response = client.post(LINK, headers=headers, json={"url": "", "description": INDEED_PAGE})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["run_id"]
    assert body["job"]["title"] == "Analyst, Data Governance (6 month contract)"
    assert body["job"]["company"] == "Sysco CSC"
    with db_sessions() as session:
        job = session.scalar(select(JobRecord).where(JobRecord.user_id == user_id))
        assert job.description.startswith("Sysco is the global leader")
        assert job.url.startswith("agent://manual-jd/")

def test_no_link_and_no_text_is_still_refused(client, register, db_sessions):

    headers, _ = _prepared_user(register, db_sessions)

    response = client.post(LINK, headers=headers, json={"url": "", "description": "Hiring!"})

    assert response.status_code == 400, response.text
