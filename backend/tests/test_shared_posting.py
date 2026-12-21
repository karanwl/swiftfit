from __future__ import annotations

import pytest

from app.services.jobs.shared_posting import (
    company_key,
    hints_from_share,
    resolve_shared_posting,
    title_score,
)


# THE INDEED APP'S ROUTE IN. Its share sheet sends a link no server may open
# plus one line of text. These tests hold the line: what we can read out of
# that text, and that a guess is only ever offered for confirmation.


@pytest.mark.parametrize(
    "name, key",
    [
        ("Sysco CSC", "sysco"),
        ("Sysco Corporation", "sysco"),
        ("sysco-canada-careers", "syscocanada"),
        ("Example Inc.", "example"),
        ("Example Holdings Ltd", "example"),
        ("Ro", "ro"),
        ("", ""),
    ],
)
def test_a_company_name_reduces_to_one_comparable_key(name, key):

    assert company_key(name) == key


@pytest.mark.parametrize(
    "title, text, role, employer",
    [
        # Chrome's page title on the desktop site, which is also what the app
        # sends on some builds.
        ("Data Analyst - Sysco CSC - Indeed.com", "", "Data Analyst", "Sysco CSC"),
        ("Data Analyst at Sysco CSC", "", "Data Analyst", "Sysco CSC"),
        ("Sysco CSC is hiring a Data Analyst", "", "Data Analyst", "Sysco CSC"),
        # A sentence written around the link: the employer is in it, the role
        # is not, and pretending otherwise scores zero against every posting.
        ("", "Check out this job at Sysco CSC: https://ca.indeed.com/viewjob?jk=a", "", "Sysco CSC"),
        # The other two things Indeed puts after the dash. Neither is an
        # employer, and taking them for one resolves to nothing at all.
        ("Data Analyst - Toronto, ON - Indeed.com", "", "Data Analyst", ""),
        ("Data Analyst - $90,000 a year - Indeed.com", "", "Data Analyst", ""),
        # The site is never the employer, however it arrives.
        ("Data Analyst - Indeed.com", "", "Data Analyst", ""),
        ("", "", "", ""),
    ],
)
def test_what_a_share_states_is_read_off_it(title, text, role, employer):

    hints = hints_from_share(title=title, text=text)

    assert (hints.title, hints.company) == (role, employer)


def test_an_employer_in_the_path_is_used_when_the_text_has_none():

    hints = hints_from_share(title="Data Analyst", url="https://ca.indeed.com/cmp/Sysco-CSC/jobs?jk=a")

    assert hints.company == "Sysco CSC"


def test_word_order_and_punctuation_do_not_decide_a_title_match():

    # The same job, written two ways by two systems.
    assert title_score("Data Analyst, Reporting", "Reporting Data Analyst") == 1.0
    # Seniority is a real difference and must not be normalised away: a user
    # confirming a candidate has to be able to see that it is the wrong level.
    assert title_score("Senior Data Analyst", "Data Analyst") < 1.0
    assert title_score("Data Analyst", "Line Cook") == 0.0


def _board(session, *, token, display_name="", active=True):

    from app.models.tables import CompanyBoard

    board = CompanyBoard(provider="greenhouse", token=token, display_name=display_name, active=active)
    session.add(board)
    session.commit()
    session.refresh(board)
    return board


def _posting(session, *, posting_id, title, board_id, company="Sysco", active=True, description=None):

    from app.models.tables import JobPosting

    text = "Own reporting across the business. " * 8 if description is None else description
    session.add(
        JobPosting(
            id=posting_id, identity_key=f"url:{posting_id}", title=title, company=company,
            location="Toronto, ON", url=f"https://boards.example/{posting_id}",
            # `description_chars` is a GENERATED column — it counts the text
            # above, which is what `resolve_shared_posting` filters on.
            description=text, is_active=active,
            source_board_id=board_id,
        )
    )
    session.commit()


def test_a_shared_role_resolves_to_the_posting_we_already_hold(db_sessions):

    session = db_sessions()
    board = _board(session, token="sysco", display_name="Sysco")
    _posting(session, posting_id="p-right", title="Data Analyst, Reporting", board_id=board.id)
    _posting(session, posting_id="p-wrong", title="Line Cook", board_id=board.id)

    found = resolve_shared_posting(session, title="Data Analyst", company="Sysco CSC")

    # The cook is below the floor, so it is not offered at all.
    assert [candidate.posting_id for candidate in found] == ["p-right"]


def test_the_board_token_resolves_a_company_with_no_display_name(db_sessions):

    # Most of what discovery finds states no name; the token is the only name
    # in evidence, and it is what an employer name normalises toward.
    session = db_sessions()
    board = _board(session, token="sysco", display_name="")
    _posting(session, posting_id="p-1", title="Data Analyst", board_id=board.id)

    found = resolve_shared_posting(session, title="Data Analyst", company="Sysco Corporation")

    assert [candidate.posting_id for candidate in found] == ["p-1"]


def test_an_employer_we_do_not_crawl_resolves_to_nothing(db_sessions):

    session = db_sessions()
    board = _board(session, token="sysco", display_name="Sysco")
    _posting(session, posting_id="p-1", title="Data Analyst", board_id=board.id)

    assert resolve_shared_posting(session, title="Data Analyst", company="Weyland-Yutani") == []


def test_a_title_that_matches_nothing_offers_nothing(db_sessions):

    # The failure mode this floor exists for: five plausible jobs at the right
    # company, none of them the one the user is looking at.
    session = db_sessions()
    board = _board(session, token="sysco", display_name="Sysco")
    for index, title in enumerate(("Line Cook", "Delivery Driver", "Warehouse Selector")):
        _posting(session, posting_id=f"p-{index}", title=title, board_id=board.id)

    assert resolve_shared_posting(session, title="Data Analyst", company="Sysco") == []


def test_a_two_letter_company_key_is_not_a_prefix_search(db_sessions):

    # "Ro" must not claim every board whose token starts with those letters.
    session = db_sessions()
    board = _board(session, token="robinhood", display_name="Robinhood")
    _posting(session, posting_id="p-1", title="Data Analyst", board_id=board.id)

    assert resolve_shared_posting(session, title="Data Analyst", company="Ro") == []


def test_closed_postings_and_thin_ones_are_not_offered(db_sessions):

    session = db_sessions()
    board = _board(session, token="sysco", display_name="Sysco")
    _posting(session, posting_id="p-closed", title="Data Analyst", board_id=board.id, active=False)
    _posting(session, posting_id="p-thin", title="Data Analyst", board_id=board.id, description="Apply.")

    assert resolve_shared_posting(session, title="Data Analyst", company="Sysco") == []


def test_an_inactive_board_is_not_searched(db_sessions):

    session = db_sessions()
    board = _board(session, token="sysco", display_name="Sysco", active=False)
    _posting(session, posting_id="p-1", title="Data Analyst", board_id=board.id)

    assert resolve_shared_posting(session, title="Data Analyst", company="Sysco") == []


def test_the_route_reads_a_share_and_offers_candidates(client, register, db_sessions):

    headers, _user_id = register("shared@example.com")
    with db_sessions() as session:
        board = _board(session, token="sysco", display_name="Sysco")
        _posting(session, posting_id="p-right", title="Data Analyst", board_id=board.id)

    response = client.post(
        "/api/workspace/jobs/resolve-shared",
        json={
            "url": "https://ca.indeed.com/viewjob?jk=abc",
            "title": "Data Analyst - Sysco CSC - Indeed.com",
        },
        headers=headers,
    )

    assert response.status_code == 200
    body = response.json()
    # What we read is echoed back, because a wrong employer name is the
    # difference between no candidates and the right one, and the user is the
    # only one who can see the page and fix it.
    assert body["read"] == {"title": "Data Analyst", "company": "Sysco CSC"}
    assert [row["posting_id"] for row in body["candidates"]] == ["p-right"]


def test_the_route_starts_nothing(client, register, db_sessions):

    # A LOOKUP, NOT THE PAID ACTION. Nothing may be tailored by a guess; the
    # client sends the user's confirmation to /matches/{id}/save and
    # /jobs/{id}/tailor, which are gated and metered for exactly that.
    from app.models.tables import AgentRun, JobRecord

    headers, _user_id = register("nothing@example.com")
    with db_sessions() as session:
        board = _board(session, token="sysco", display_name="Sysco")
        _posting(session, posting_id="p-right", title="Data Analyst", board_id=board.id)

    client.post(
        "/api/workspace/jobs/resolve-shared",
        json={"title": "Data Analyst at Sysco"},
        headers=headers,
    )

    with db_sessions() as session:
        assert session.query(JobRecord).count() == 0
        assert session.query(AgentRun).count() == 0


# ── The lookup is observable ─────────────────────────────────────────────────
#
# NOTHING ELSE ON THIS PATH WRITES A LINE: uvicorn runs with `--no-access-log`,
# Caddy's access log is `output discard`, and `main.log_requests` logs only an
# unhandled exception or a request slower than `SLOW_REQUEST_MS`. A lookup that
# answers in 40ms produced no evidence it had ever run — and all four of its
# outcomes are the same empty list to the caller.


def _reason(caplog) -> str:
    lines = [r for r in caplog.records if r.msg.startswith("shared_posting.resolved")]
    assert len(lines) == 1, f"expected exactly one line, got {[r.getMessage() for r in lines]}"
    return lines[0].getMessage()


def test_an_employer_we_do_not_crawl_says_so_in_the_log(db_sessions, caplog):
    session = db_sessions()
    _board(session, token="sysco", display_name="Sysco Canada")

    with caplog.at_level("INFO", logger="app.services.jobs.shared_posting"):
        assert resolve_shared_posting(session, title="Data Analyst", company="Weyland-Yutani") == []

    assert "reason=no_board_for_employer" in _reason(caplog)


def test_a_key_too_short_to_search_is_not_reported_as_an_unknown_employer(db_sessions, caplog):
    session = db_sessions()
    _board(session, token="sysco", display_name="Sysco Canada")

    with caplog.at_level("INFO", logger="app.services.jobs.shared_posting"):
        assert resolve_shared_posting(session, title="Data Analyst", company="Ro") == []

    # A parse that went wrong upstream, not an employer we do not hold.
    assert "reason=key_too_short" in _reason(caplog)


def test_a_board_that_matched_but_scored_nothing_is_distinguishable(db_sessions, caplog):
    session = db_sessions()
    board = _board(session, token="sysco", display_name="Sysco Canada")
    _posting(session, posting_id="p1", title="Line Cook", board_id=board.id)

    with caplog.at_level("INFO", logger="app.services.jobs.shared_posting"):
        assert resolve_shared_posting(session, title="Data Analyst", company="Sysco") == []

    message = _reason(caplog)
    assert "reason=no_title_above_floor" in message
    assert "boards=1" in message and "scanned=1" in message


def test_a_board_with_no_live_postings_is_its_own_reason(db_sessions, caplog):
    session = db_sessions()
    board = _board(session, token="sysco", display_name="Sysco Canada")
    _posting(session, posting_id="p1", title="Data Analyst", board_id=board.id, active=False)

    with caplog.at_level("INFO", logger="app.services.jobs.shared_posting"):
        assert resolve_shared_posting(session, title="Data Analyst", company="Sysco") == []

    assert "reason=board_has_no_live_postings" in _reason(caplog)


def test_a_successful_lookup_records_what_it_found(db_sessions, caplog):
    session = db_sessions()
    board = _board(session, token="sysco", display_name="Sysco Canada")
    _posting(session, posting_id="p1", title="Data Analyst", board_id=board.id)

    with caplog.at_level("INFO", logger="app.services.jobs.shared_posting"):
        found = resolve_shared_posting(session, title="Data Analyst", company="Sysco CSC")

    assert found
    message = _reason(caplog)
    assert "reason=ok" in message
    assert "kept=1" in message


# ---------------------------------------------------------------------------
# resolving the link itself
# ---------------------------------------------------------------------------
#
# Indeed refuses every automated client — measured four ways, see
# `shared_posting`. What can be read is a search engine's index of the page,
# whose title states the role and the employer. These tests hold that: the
# request goes to the search API and never to Indeed, and an answer about a
# DIFFERENT page is thrown away.


class _Response:

    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


def _brave(rows):
    return {"web": {"results": rows}}


@pytest.fixture
def searching(monkeypatch):

    from app.services.jobs import shared_posting

    shared_posting._titles.clear()
    calls: list[dict] = []

    def _install(payload, status_code=200):
        def _get(url, params=None, headers=None, timeout=None, follow_redirects=None):
            calls.append({"url": url, "params": params or {}, "headers": headers or {}})
            return _Response(payload, status_code)

        monkeypatch.setattr(shared_posting.httpx, "get", _get)
        monkeypatch.setattr(
            shared_posting, "get_settings",
            lambda: type("S", (), {
                "search_api_key": "test-key",
                "search_api_url": "https://search.example/v1",
            })(),
        )
        return calls

    return _install


def test_a_bare_link_is_resolved_to_a_role_and_an_employer(searching):

    from app.services.jobs.shared_posting import hints_from_share, title_for_link

    url = "https://www.indeed.com/viewjob?jk=289b51d6a1e51c9c"
    calls = searching(_brave([
        {"url": url, "title": "Data Analyst - Sysco CSC - Toronto, ON - Indeed.com"},
    ]))

    title = title_for_link(url)

    assert title == "Data Analyst - Sysco CSC - Toronto, ON - Indeed.com"
    # The search engine was asked about the link; Indeed was not asked anything.
    assert calls[0]["url"] == "https://search.example/v1"
    assert calls[0]["params"]["q"] == url
    hints = hints_from_share(title=title, url=url)
    assert (hints.title, hints.company) == ("Data Analyst", "Sysco CSC")


def test_a_result_about_a_different_job_is_refused(searching):

    from app.services.jobs.shared_posting import title_for_link

    # Searching a job link happily returns Indeed's own listings pages and
    # other postings. Filing a user's job under one of those is worse than
    # finding nothing at all.
    searching(_brave([
        {"url": "https://www.indeed.com/q-data-analyst-jobs.html", "title": "Data Analyst Jobs | Indeed"},
        {"url": "https://www.indeed.com/viewjob?jk=zzzzzzzzzzzz", "title": "Line Cook - Acme - Indeed.com"},
    ]))

    assert title_for_link("https://www.indeed.com/viewjob?jk=abc") == ""


def test_the_same_url_is_only_searched_once(searching):

    from app.services.jobs.shared_posting import title_for_link

    url = "https://www.indeed.com/viewjob?jk=abc"
    calls = searching(_brave([{"url": url, "title": "Data Analyst - Sysco - Indeed.com"}]))

    assert title_for_link(url) == "Data Analyst - Sysco - Indeed.com"
    assert title_for_link(url) == "Data Analyst - Sysco - Indeed.com"

    # A second share of the same job is not a second paid search.
    assert len(calls) == 1


def test_a_search_that_fails_is_a_miss_not_an_error(searching, monkeypatch):

    from app.services.jobs import shared_posting
    from app.services.jobs.shared_posting import title_for_link

    searching({}, status_code=503)
    assert title_for_link("https://www.indeed.com/viewjob?jk=a1") == ""

    shared_posting._titles.clear()

    def _boom(*_args, **_kwargs):
        raise RuntimeError("network is down")

    monkeypatch.setattr(shared_posting.httpx, "get", _boom)
    assert title_for_link("https://www.indeed.com/viewjob?jk=a2") == ""


def test_without_a_key_nothing_is_requested(monkeypatch):

    from app.services.jobs import shared_posting
    from app.services.jobs.shared_posting import title_for_link

    shared_posting._titles.clear()

    def _never(*_args, **_kwargs):
        raise AssertionError("no key means no request")

    monkeypatch.setattr(shared_posting.httpx, "get", _never)
    monkeypatch.setattr(
        shared_posting, "get_settings",
        lambda: type("S", (), {"search_api_key": None, "search_api_url": "https://search.example/v1"})(),
    )

    assert title_for_link("https://www.indeed.com/viewjob?jk=abc") == ""


def test_the_route_resolves_a_bare_link_and_says_where_it_came_from(
    client, register, db_sessions, searching
):

    headers, _user_id = register("bare@example.com")
    with db_sessions() as session:
        board = _board(session, token="sysco", display_name="Sysco")
        _posting(session, posting_id="p-right", title="Data Analyst", board_id=board.id)
    url = "https://ca.indeed.com/viewjob?jk=abc"
    searching(_brave([{"url": url, "title": "Data Analyst - Sysco CSC - Toronto, ON - Indeed.com"}]))

    # A share from the Indeed app: a link, and nothing else.
    response = client.post("/api/workspace/jobs/resolve-shared", json={"url": url}, headers=headers)

    body = response.json()
    assert body["read"] == {"title": "Data Analyst", "company": "Sysco CSC"}
    assert body["source"] == "link"
    assert [row["posting_id"] for row in body["candidates"]] == ["p-right"]


def test_a_share_that_already_names_the_employer_is_not_searched(
    client, register, db_sessions, searching
):

    # The search costs a key and a round trip; the share had the answer.
    headers, _user_id = register("named@example.com")
    with db_sessions() as session:
        board = _board(session, token="sysco", display_name="Sysco")
        _posting(session, posting_id="p-right", title="Data Analyst", board_id=board.id)
    calls = searching(_brave([]))

    response = client.post(
        "/api/workspace/jobs/resolve-shared",
        json={"url": "https://ca.indeed.com/viewjob?jk=abc", "title": "Data Analyst at Sysco"},
        headers=headers,
    )

    assert calls == []
    assert response.json()["source"] == "share"
    assert [row["posting_id"] for row in response.json()["candidates"]] == ["p-right"]
