from __future__ import annotations

import html
import ipaddress
import json
import logging
import re
import socket
import threading
import time
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import urlparse, urlsplit, urlunsplit

import httpx

from app.services.jobs.ats_links import ats_link

logger = logging.getLogger(__name__)


#: WHY THIS LIVES IN THE USER SERVICE AT ALL.
#:
#: The crawl reads postings' own pages, and for a long time it was the ONLY
#: thing that did — `upsert_manual_jd_job` still carries the comment saying so.
#: That was a defensible line for the corpus, where a page is one of a million
#: and nobody is waiting. It was the wrong line for a link a signed-in person
#: has just pasted and is watching a spinner for: refusing to look at a page the
#: user is looking at, and asking them to copy its text over by hand, is the
#: product failing at the one moment it was asked to do something.
#:
#: So this is the same machinery as `Admin/app/career_agent/jd_fetch.py`,
#: differing in exactly two ways, both forced by being on a request thread:
#:
#:   * IT RETURNS THE POSTING, NOT JUST ITS TEXT. The crawl already knows the
#:     title and employer of everything it fetches. Here the link IS the whole
#:     input, so a description without a title tailors a resume for "Custom job
#:     description" at "Manual posting".
#:   * IT RUNS ON A BUDGET. A person gets one bounded wait, not three attempts
#:     against each of several candidates at twenty seconds apiece.

FETCH_BUDGET_SECONDS = 12.0
CONNECT_TIMEOUT_SECONDS = 4.0
MAX_RESPONSE_BYTES = 2_000_000
MIN_DESCRIPTION_CHARS = 80
MAX_REDIRECTS = 5

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


class JobPageUnreadable(Exception):


    pass


class SiteClosedToServers(JobPageUnreadable):


    #: The page is fine; the site refuses servers on principle (robots.txt
    #: disallows it, the edge answers 401/403). The user can still read it in
    #: their browser, so the API turns this into a 422 that names the site and
    #: asks for the page rather than for "the description".
    def __init__(self, site: str) -> None:
        super().__init__(f"{site} does not let us open its pages")
        self.site = site


@dataclass(frozen=True)
class FetchedPosting:


    description: str = ""
    title: str = ""
    company: str = ""
    location: str = ""
    #: Which reader produced this, for the log line that says why a host is
    #: failing. Never shown to the user.
    via: str = ""

    @property
    def tailorable(self) -> bool:
        return len(self.description.strip()) >= MIN_DESCRIPTION_CHARS

    def filled_from(self, other: "FetchedPosting") -> "FetchedPosting":

        return replace(
            self,
            description=self.description or other.description,
            title=self.title or other.title,
            company=self.company or other.company,
            location=self.location or other.location,
            via=self.via or other.via,
        )


class _Budget:


    def __init__(self, seconds: float) -> None:
        self.deadline = time.monotonic() + max(1.0, seconds)

    @property
    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    @property
    def spent(self) -> bool:
        return self.remaining <= 0.5

    def timeout(self) -> httpx.Timeout:

        left = max(1.0, min(self.remaining, FETCH_BUDGET_SECONDS))
        return httpx.Timeout(left, connect=min(CONNECT_TIMEOUT_SECONDS, left))


# ---------------------------------------------------------------------------
# HTML → text
# ---------------------------------------------------------------------------


class _TextExtractor(HTMLParser):


    _BLOCK_TAGS = {"p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section"}
    _DROP_TAGS = {"script", "style", "noscript", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._suppressed = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._DROP_TAGS:
            self._suppressed += 1
            return
        if tag == "br" or tag in self._BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._DROP_TAGS:
            self._suppressed = max(0, self._suppressed - 1)
            return
        if tag in self._BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._suppressed:
            self.parts.append(data)

    def text(self) -> str:
        raw = "".join(self.parts)
        collapsed: list[str] = []
        for line in (line.strip() for line in raw.splitlines()):
            if line:
                collapsed.append(line)
            elif collapsed and collapsed[-1] != "":
                collapsed.append("")
        return "\n".join(collapsed).strip()


def html_to_text(fragment: str) -> str:

    parser = _TextExtractor()
    try:
        parser.feed(fragment or "")
    except Exception:  # a malformed fragment is a thin description, not a 500
        return ""
    return parser.text()


_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img",
    "input", "link", "meta", "param", "source", "track", "wbr",
})


class _ClassSectionExtractor(HTMLParser):


    #: THE ATTRIBUTES A PAGE NAMES ITS DESCRIPTION CONTAINER IN. `class` was
    #: the only one read for a long time, and three of the markers in
    #: `_PAGE_SECTIONS` — Indeed's `jobDescriptionText`, SuccessFactors'
    #: `jobdescription`, HRM Direct's `jobDesc` — are IDs on those pages. They
    #: had therefore never matched anything: the list read as coverage we did
    #: not have. Workday states its container in `data-automation-id` and was
    #: not listed at all.
    _MARKED_ATTRS = ("class", "id", "data-automation-id", "data-ui", "data-qa", "data-test")

    def __init__(self, markers: tuple[tuple[str, str], ...], *, exact: bool = False) -> None:
        super().__init__(convert_charrefs=False)
        #: (marker, name) pairs, tried IN ORDER against every element — one
        #: pass over the page for the whole list. Order matters where one
        #: marker is a substring of another (`jobDesc` inside
        #: `jobDescriptionText`): the first to hit names the section, so the
        #: specific ones are listed first.
        self.markers = markers
        # SUBSTRING BY DEFAULT, because a description container is usually the
        # only thing on the page carrying a word like "job__description".
        # A topcard is not: `topcard__flavor` is a substring of both
        # `topcard__flavor-row` (the whole row, org name included) and
        # `topcard__flavor--black-link` (the link inside it), so reading the
        # employer's name that way returns the row and calls it a company.
        self.exact = exact
        self.depth = 0
        self.chunks: list[str] = []
        self.opened = ""
        #: EVERY MATCH, NOT THE FIRST, as (name of the marker that opened it,
        #: html). This used to stop at the first element carrying the marker,
        #: which on a page whose posting sits below a teaser of the same class
        #: meant reading the teaser and calling it the description.
        self.sections: list[tuple[str, str]] = []

    def _flush(self) -> None:
        if self.chunks:
            self.sections.append((self.opened, "".join(self.chunks)))
        self.chunks = []
        self.opened = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.depth:
            self.chunks.append(self.get_starttag_text() or "")
            if tag not in _VOID_TAGS:
                self.depth += 1
            return
        found = dict(attrs)
        for marker, name in self.markers:
            for attribute in self._MARKED_ATTRS:
                value = found.get(attribute) or ""
                if not value:
                    continue
                # `id` and the data-* attributes hold ONE value, so an exact
                # match is the whole string; `class` holds a list, and
                # exactness there means one of its members.
                hit = (
                    (marker in value.split() or marker == value)
                    if self.exact
                    else marker in value
                )
                if hit:
                    self.depth = 1
                    self.opened = name
                    return

    def handle_endtag(self, tag: str) -> None:
        if not self.depth:
            return
        self.depth -= 1
        if self.depth == 0:
            self._flush()
        else:
            self.chunks.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self.depth:
            self.chunks.append(data)

    def handle_entityref(self, name: str) -> None:
        if self.depth:
            self.chunks.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self.depth:
            self.chunks.append(f"&#{name};")

    def finish(self) -> list[tuple[str, str]]:
        # An unclosed container — which is most of the web — leaves its text in
        # `chunks` with no end tag to flush it.
        self._flush()
        return self.sections


def _sections(
    page_html: str, markers: tuple[tuple[str, str], ...], *, exact: bool = False
) -> list[tuple[str, str]]:

    extractor = _ClassSectionExtractor(markers, exact=exact)
    try:
        extractor.feed(page_html)
    except Exception:
        return []
    found = [(name, html_to_text(section)) for name, section in extractor.finish()]
    return [(name, text) for name, text in found if text]


def _section_text(page_html: str, class_marker: str, *, exact: bool = False) -> str:

    # THE FIRST MATCH, WHICH IS WHAT A HEADER FIELD WANTS. LinkedIn's topcard
    # has two `topcard__flavor--bullet` spans — the place and "2 weeks ago" —
    # and anything cleverer than "the first one" files a remote job in the week
    # it was posted. Descriptions go through `_best_section` instead, which is
    # the opposite question.
    found = _sections(page_html, ((class_marker, class_marker),), exact=exact)
    return found[0][1] if found else ""


def _best_section(page_html: str) -> tuple[str, str]:

    # THE LONGEST READABLE SECTION ON THE PAGE, in one pass over it. A page
    # carries one posting and several elements shaped like its container — a
    # teaser, a sidebar, a skeleton the client fills — so the body of the
    # advert is the long one. Reading it per marker meant re-parsing up to two
    # megabytes of HTML seventeen times on a request thread somebody is
    # watching a spinner for.
    best_name, best_text = "", ""
    for name, text in _sections(page_html, _PAGE_SECTIONS):
        if len(text) > len(best_text):
            best_name, best_text = name, text
    return best_name, best_text


# ---------------------------------------------------------------------------
# the network
# ---------------------------------------------------------------------------


_BLOCKED_PORTS = frozenset({22, 23, 25, 445, 3306, 5432, 6379, 9200, 11211, 27017})


def assert_public_http_url(url: str) -> None:

    # EVERY URL ON THIS PATH CAME FROM A USER, so the guard is not a formality.
    # A link is fetched by a server that sits inside a private network with a
    # database and a metadata service on it; without this, "paste a job link" is
    # a request forgery primitive with a UI.
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise JobPageUnreadable("only http and https links can be opened")
    if parsed.port in _BLOCKED_PORTS:
        raise JobPageUnreadable("that link points at a port we do not open")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, None)
    except OSError as exc:
        raise JobPageUnreadable("the link's host could not be resolved") from exc
    for _family, _type, _proto, _canon, sockaddr in addresses:
        try:
            candidate = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            raise JobPageUnreadable("the link's host could not be resolved")
        if not candidate.is_global:
            raise JobPageUnreadable("the link points at a non-public address")


_CLIENT_LIMITS = httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=30.0)
_clients: dict[str, httpx.Client] = {}
_clients_lock = threading.Lock()


def _shared_client(kind: str) -> httpx.Client:

    client = _clients.get(kind)
    if client is not None and not client.is_closed:
        return client
    with _clients_lock:
        client = _clients.get(kind)
        if client is not None and not client.is_closed:
            return client
        headers = dict(REQUEST_HEADERS)
        if kind == "json":
            headers["Accept"] = "application/json, text/plain;q=0.9, */*;q=0.5"
        client = httpx.Client(
            headers=headers,
            timeout=httpx.Timeout(FETCH_BUDGET_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
            follow_redirects=False,
            limits=_CLIENT_LIMITS,
        )
        _clients[kind] = client
        return client


def _get(kind: str, url: str, budget: _Budget) -> httpx.Response:


    if budget.spent:
        raise JobPageUnreadable("the page took too long to answer")
    client = _shared_client(kind)
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        assert_public_http_url(current)
        try:
            response = client.get(current, timeout=budget.timeout())
        except httpx.HTTPError as exc:
            raise JobPageUnreadable("the page could not be reached") from exc
        if response.is_redirect and response.next_request is not None:
            current = str(response.next_request.url)
            if budget.spent:
                raise JobPageUnreadable("the page took too long to answer")
            continue
        return response
    raise JobPageUnreadable("the link redirected too many times")


def _get_json(url: str, budget: _Budget) -> Any:

    response = _get("json", url, budget)
    if response.status_code >= 400:
        raise JobPageUnreadable(_refused_message(url, response.status_code))
    try:
        return response.json()
    except (json.JSONDecodeError, ValueError) as exc:
        raise JobPageUnreadable("the posting's data could not be read") from exc


# ---------------------------------------------------------------------------
# provider APIs — the ones that state the posting outright
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    return str(value or "").strip()


def _first_text(node: Any, *keys: str) -> str:

    if not isinstance(node, dict):
        return ""
    for key in keys:
        value = node.get(key)
        if isinstance(value, dict):
            value = value.get("name") or value.get("text") or value.get("value")
        if isinstance(value, list):
            value = next((item for item in value if item), None)
            if isinstance(value, dict):
                value = value.get("name") or value.get("text")
        text = _text(value)
        if text:
            return text
    return ""


def _greenhouse(link: Any, budget: _Budget) -> FetchedPosting:

    board = _get_json(
        f"https://boards-api.greenhouse.io/v1/boards/{link.source_site}"
        f"/jobs/{link.provider_job_id}?content=true",
        budget,
    )
    if not isinstance(board, dict):
        raise JobPageUnreadable("the Greenhouse board answered with no posting")
    return FetchedPosting(
        description=html_to_text(html.unescape(_text(board.get("content")))),
        title=_text(board.get("title")),
        company=_first_text(board, "company_name"),
        location=_first_text(board, "location"),
        via="greenhouse",
    )


def _lever(link: Any, budget: _Budget) -> FetchedPosting:

    payload = _get_json(
        f"https://api.lever.co/v0/postings/{link.source_site}/{link.provider_job_id}", budget
    )
    if not isinstance(payload, dict):
        raise JobPageUnreadable("the Lever board answered with no posting")
    categories = payload.get("categories") if isinstance(payload.get("categories"), dict) else {}
    parts = [html_to_text(_text(payload.get("description")))]
    for section in payload.get("lists") or []:
        if not isinstance(section, dict):
            continue
        heading = html_to_text(_text(section.get("text")))
        body = html_to_text(_text(section.get("content")))
        parts.append("\n".join(part for part in (heading, body) if part))
    parts.append(html_to_text(_text(payload.get("additional"))))
    return FetchedPosting(
        description="\n\n".join(part for part in parts if part.strip()).strip(),
        title=_text(payload.get("text")),
        location=_first_text(categories, "location", "allLocations"),
        via="lever",
    )


def _ashby(link: Any, budget: _Budget) -> FetchedPosting:

    payload = _get_json(
        f"https://api.ashbyhq.com/posting-api/job-board/{link.source_site}", budget
    )
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list):
        raise JobPageUnreadable("the Ashby board answered with no postings")
    wanted = link.provider_job_id.casefold()
    for job in jobs:
        if not isinstance(job, dict):
            continue
        if _text(job.get("id")).casefold() != wanted and wanted not in _text(job.get("jobUrl")).casefold():
            continue
        description = _text(job.get("descriptionPlain")) or html_to_text(
            _text(job.get("descriptionHtml") or job.get("description"))
        )
        return FetchedPosting(
            description=description,
            title=_text(job.get("title")),
            company=_first_text(payload, "name") if isinstance(payload, dict) else "",
            location=_first_text(job, "location", "locationName"),
            via="ashby",
        )
    raise JobPageUnreadable("that posting is no longer on its Ashby board")


def _workable(link: Any, budget: _Budget) -> FetchedPosting:

    payload = _get_json(
        f"https://apply.workable.com/api/v1/widget/accounts/{link.source_site}"
        f"?details=true&job={link.provider_job_id}",
        budget,
    )
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    wanted = link.provider_job_id.casefold()
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        if _text(job.get("shortcode")).casefold() != wanted:
            continue
        return FetchedPosting(
            description=html_to_text(_text(job.get("description")) + _text(job.get("requirements"))),
            title=_text(job.get("title")),
            company=_first_text(payload, "name") if isinstance(payload, dict) else "",
            location=_first_text(job, "location", "city"),
            via="workable",
        )
    raise JobPageUnreadable("that posting is no longer on its Workable board")


def _smartrecruiters(link: Any, budget: _Budget) -> FetchedPosting:

    payload = _get_json(
        f"https://api.smartrecruiters.com/v1/companies/{link.source_site}"
        f"/postings/{link.provider_job_id}",
        budget,
    )
    if not isinstance(payload, dict):
        raise JobPageUnreadable("the SmartRecruiters board answered with no posting")
    ad = payload.get("jobAd") if isinstance(payload.get("jobAd"), dict) else {}
    sections = ad.get("sections") if isinstance(ad.get("sections"), dict) else {}
    parts = []
    for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
        section = sections.get(key)
        if isinstance(section, dict) and section.get("text"):
            parts.append(html_to_text(_text(section["text"])))
    location = payload.get("location") if isinstance(payload.get("location"), dict) else {}
    return FetchedPosting(
        description="\n\n".join(part for part in parts if part).strip(),
        title=_text(payload.get("name")),
        company=_first_text(payload, "company"),
        location=", ".join(
            part for part in (_text(location.get("city")), _text(location.get("region"))) if part
        ),
        via="smartrecruiters",
    )


_LOCALE_SEGMENT_RE = re.compile(r"^[a-z]{2}(?:-[A-Za-z]{2,})?$")

#: WORKDAY NAMES THE SUPERVISORY ORG, NOT THE BRAND: "2100 NVIDIA USA",
#: "100 Salesforce, Inc.", "IQVIA INC (US10)". Both patterns are taken verbatim
#: from the crawl's `clean_workday_organisation`, including the reasoning: the
#: leading code must CONTAIN A DIGIT and carry no lowercase, because the wider
#: "strip a short all-caps prefix" rule also eats the "GE" in "GE Vernova".
_WORKDAY_ORG_CODE = re.compile(r"^(?=[^a-z\s]*\d)[A-Z0-9][A-Z0-9_\-]*\s+")
_WORKDAY_SITE_CODE = re.compile(r"\s*\((?=[^)]*\d)[A-Z0-9_\-]+\)\s*$")


def _clean_workday_organisation(name: str) -> str:

    text = _WORKDAY_ORG_CODE.sub("", _text(name), count=1)
    return _WORKDAY_SITE_CODE.sub("", text).strip()


def _workday(link: Any, budget: _Budget, url: str) -> FetchedPosting:

    # BUILT FROM THE URL, NOT FROM `link.source_site`. The board token is
    # casefolded so it matches what the corpus stored, and Workday's cxs path is
    # case-sensitive: `/wday/cxs/acme/Careers/...` is the posting and
    # `/wday/cxs/acme/careers/...` is a 404.
    parsed = urlsplit(url)
    host = (parsed.hostname or "").casefold()
    segments = [part for part in (parsed.path or "").split("/") if part]
    if "cxs" in segments:
        index = segments.index("cxs")
        tenant, site = segments[index + 1], segments[index + 2]
        rest = segments[index + 3:]
    else:
        tenant = host.split(".")[0]
        remainder = [part for part in segments if not _LOCALE_SEGMENT_RE.match(part)]
        if not remainder:
            raise JobPageUnreadable("that Workday link does not name a job site")
        site, rest = remainder[0], remainder[1:]
    if not rest:
        raise JobPageUnreadable("that Workday link does not name a posting")
    payload = _get_json(
        f"https://{host}/wday/cxs/{tenant}/{site}/" + "/".join(rest), budget
    )
    if not isinstance(payload, dict):
        raise JobPageUnreadable("the Workday site answered with no posting")
    info = payload.get("jobPostingInfo")
    info = info if isinstance(info, dict) else payload
    organisation = payload.get("hiringOrganization")
    organisation = organisation if isinstance(organisation, dict) else {}
    return FetchedPosting(
        description=html_to_text(_text(info.get("jobDescription") or info.get("description"))),
        title=_text(info.get("title")),
        company=_clean_workday_organisation(_first_text(organisation, "name")),
        location=_first_text(info, "location", "jobRequisitionLocation"),
        via="workday",
    )


def _bamboohr(link: Any, budget: _Budget) -> FetchedPosting:

    payload = _get_json(
        f"https://{link.source_site}.bamboohr.com/careers/{link.provider_job_id}/detail", budget
    )
    result = payload.get("result") if isinstance(payload, dict) else None
    result = result if isinstance(result, dict) else (payload if isinstance(payload, dict) else {})
    opening = result.get("jobOpening") if isinstance(result.get("jobOpening"), dict) else result
    location = opening.get("location") if isinstance(opening.get("location"), dict) else {}
    return FetchedPosting(
        description=html_to_text(_text(opening.get("description"))),
        title=_first_text(opening, "jobOpeningName", "title"),
        company=_first_text(result, "companyName") or _first_text(opening, "companyName"),
        location=", ".join(
            part for part in (_text(location.get("city")), _text(location.get("state"))) if part
        ),
        via="bamboohr",
    )


_PROVIDER_READERS: dict[str, Callable[..., FetchedPosting]] = {
    "greenhouse": _greenhouse,
    "lever": _lever,
    "ashby": _ashby,
    "workable": _workable,
    "smartrecruiters": _smartrecruiters,
    "bamboohr": _bamboohr,
}


# ---------------------------------------------------------------------------
# the page itself
# ---------------------------------------------------------------------------


_JSON_LD_RE = re.compile(
    r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", re.I | re.S
)
_META_RE = re.compile(
    r"<meta[^>]+(?:property|name)=[\"'](og:title|og:description|og:site_name|description)[\"']"
    r"[^>]*content=[\"'](.*?)[\"']",
    re.I | re.S,
)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_LINKEDIN_JOB_ID_RE = re.compile(r"(?:jobs/view/(?:[^/?#]*-)?|currentJobId=)(\d{6,})", re.I)


def _json_ld_posting(page_html: str) -> FetchedPosting:

    def find(node: Any) -> dict[str, Any] | None:
        if isinstance(node, dict):
            declared = node.get("@type")
            types = declared if isinstance(declared, list) else [declared]
            if any(_text(item).casefold() == "jobposting" for item in types if item):
                return node
            return find(node.get("@graph"))
        if isinstance(node, list):
            for item in node:
                found = find(item)
                if found:
                    return found
        return None

    for match in _JSON_LD_RE.finditer(page_html):
        try:
            data = json.loads(html.unescape(match.group(1)).strip())
        except (json.JSONDecodeError, ValueError):
            continue
        posting = find(data)
        if not posting:
            continue
        place = posting.get("jobLocation")
        place = place[0] if isinstance(place, list) and place else place
        address = place.get("address") if isinstance(place, dict) else {}
        address = address if isinstance(address, dict) else {}
        location = ", ".join(
            part
            for part in (
                _text(address.get("addressLocality")),
                _text(address.get("addressRegion")),
                _text(address.get("addressCountry")) if isinstance(address.get("addressCountry"), str) else "",
            )
            if part
        )
        return FetchedPosting(
            description=html_to_text(_text(posting.get("description"))),
            title=_text(posting.get("title")),
            company=_first_text(posting, "hiringOrganization"),
            location=location,
            via="schema.org",
        )
    return FetchedPosting()


#: "Senior Analyst - Acme Corp | Careers" — the head is the role and whatever
#: follows the first separator is the site naming itself. Splitting on a bare
#: hyphen would cut "Full-Stack" in half, so only a SPACED one counts.
_TITLE_SEPARATOR_RE = re.compile(r"\s+[|·–—•]\s+|\s+-\s+")


def _meta_posting(page_html: str) -> FetchedPosting:

    found = {key.casefold(): html.unescape(value) for key, value in _META_RE.findall(page_html)}
    description = html_to_text(found.get("og:description") or found.get("description") or "")
    heading = html_to_text(found.get("og:title") or "")
    if not heading:
        match = _TITLE_RE.search(page_html)
        heading = html_to_text(html.unescape(match.group(1))) if match else ""
    segments = [part.strip() for part in _TITLE_SEPARATOR_RE.split(heading) if part.strip()]
    title = segments[0] if segments else ""
    company = html_to_text(found.get("og:site_name") or "")
    if not company and len(segments) > 1:
        # The LAST segment is the employer far more often than the middle one:
        # "Role - Team - Acme". A segment that is only a generic word is the
        # page saying "Careers", not the company.
        tail = segments[-1]
        company = "" if tail.casefold() in _GENERIC_TITLE_TAILS else tail
    return FetchedPosting(
        # og:description is a teaser and is regularly just over the floor, so it
        # only ever fills a description nothing better produced.
        description=description if len(description) >= 200 else "",
        title=title,
        company=company,
        via="meta",
    )


_GENERIC_TITLE_TAILS = frozenset({
    "careers", "career", "jobs", "job", "job posting", "job details", "job description",
    "apply", "apply now", "openings", "open positions", "current openings",
    "work with us", "join us", "hiring", "vacancies", "employment",
})


def _linkedin_topcard(page_html: str) -> FetchedPosting:


    # The guest fragment carries a real topcard — the role, the employer, and
    # the place — and none of it is in a JSON-LD block. Without this a LinkedIn
    # link produced a description with no name attached, which is filed under
    # "Custom job description at Manual posting" and tailors against a job the
    # register cannot identify.
    if "topcard__" not in page_html:
        return FetchedPosting()
    return FetchedPosting(
        title=_section_text(page_html, "topcard__title", exact=True),
        company=_section_text(page_html, "topcard__org-name-link", exact=True),
        # `topcard__flavor` alone is the span WRAPPING the employer link, so
        # reading it returns the company again under the heading "location".
        # The bulleted flavour is the place.
        location=_section_text(page_html, "topcard__flavor--bullet", exact=True),
        via="linkedin",
    )


#: MARKERS, NOT AN ORDER OF PREFERENCE. Every one is tried and the longest
#: readable result wins — see `_read_page`. Matched against `class`, `id` and
#: the data-* attributes an ATS names its container in, which is what makes the
#: id-only markers here (Indeed's, SuccessFactors', HRM Direct's) match at all.
_PAGE_SECTIONS = (
    ("show-more-less-html__markup", "linkedin-guest"),
    ("jobs-description__content", "linkedin"),
    ("jobs-box__html-content", "linkedin"),
    ("job-details", "linkedin"),
    ("jobPostingDescription", "workday"),
    ("job__description", "greenhouse-page"),
    ("job-sections", "smartrecruiters-page"),
    ("posting-requirements", "lever-page"),
    ("jobDescriptionText", "indeed"),
    ("jobDescriptionContent", "page"),
    ("jobdescription", "successfactors"),
    # A SUBSTRING OF BOTH MARKERS ABOVE, so it is tried after them: the
    # sections tie on length and the first to claim one keeps it, which is how
    # an Indeed page came back labelled "hrmdirect". Only the log line reads
    # this, and a log line that names the wrong reader is worse than none.
    ("jobDesc", "hrmdirect"),
    ("job-description", "page"),
    ("job_description", "page"),
    ("ats-description", "page"),
    ("job-post-description", "page"),
    ("posting-description", "page"),
)


def _canonical_page_url(url: str) -> str:

    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.netloc.casefold() == "boards.greenhouse.io":
        return urlunsplit(parts._replace(netloc="job-boards.greenhouse.io"))
    host = (parts.hostname or "").casefold()
    if host.endswith(".icims.com") and "in_iframe" not in (parts.query or ""):
        query = f"{parts.query}&in_iframe=1" if parts.query else "in_iframe=1"
        return urlunsplit(parts._replace(query=query))
    return url


def _linkedin_guest_url(url: str) -> str:

    if "linkedin.com" not in url.casefold():
        return ""
    match = _LINKEDIN_JOB_ID_RE.search(url)
    return (
        f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{match.group(1)}"
        if match
        else ""
    )


#: Aggregators that answer a server with 401/403 no matter what it sends.
#: Measured 2026-09-11: indeed.com returns 403 on its short links and 401 on
#: `/viewjob`. They are named here to produce a SENTENCE rather than a status
#: code — not to be worked around. Getting past a site's bot protection is not
#: something this product should do, and an honest "paste it instead" costs the
#: user one copy where a defeated block would cost them a blocked account.
_CLOSED_TO_SERVERS = {
    "indeed.com": "Indeed",
    "glassdoor.com": "Glassdoor",
    "ziprecruiter.com": "ZipRecruiter",
    "monster.com": "Monster",
    "dice.com": "Dice",
}


def closed_site(url: str) -> str:

    host = (urlparse(url).hostname or "").casefold()
    for domain, name in _CLOSED_TO_SERVERS.items():
        if host == domain or host.endswith(f".{domain}"):
            return name
    return ""


def _refused_message(url: str, status: int) -> str:

    site = closed_site(url)
    if site:
        raise SiteClosedToServers(site)
    if status in {401, 403}:
        return "that site does not let us open its pages"
    if status == 404:
        return "the posting returned HTTP 404 — it may already be taken down"
    return f"the page returned HTTP {status}"


def _read_page(url: str, budget: _Budget) -> FetchedPosting:

    response = _get("html", url, budget)
    if response.status_code >= 400:
        raise JobPageUnreadable(_refused_message(url, response.status_code))
    page_html = response.text[:MAX_RESPONSE_BYTES]

    found = _json_ld_posting(page_html)
    # THE LONGEST READABLE SECTION, NOT THE FIRST MARKER THAT CLEARED THE
    # FLOOR. The floor is 80 characters; a teaser, a "job details" sidebar and
    # a one-line summary all clear it, and taking whichever of them happened to
    # be earlier in this tuple meant tailoring against a paragraph while the
    # posting sat further down the same page.
    #
    # JSON-LD STILL LEADS, because a page that states its posting in
    # schema.org is stating it rather than being scraped — but only when it
    # states enough of it. A `description` of a couple of sentences beside a
    # container holding the whole advert is a summary, and the advert wins.
    section_via, section = (
        _best_section(page_html)
        if not found.tailorable or len(found.description) < 1_200
        else ("", "")
    )
    if len(section) >= MIN_DESCRIPTION_CHARS and (
        not found.tailorable or len(section) > len(found.description) * 1.5
    ):
        # Only the BODY is replaced. A schema.org block that summarises the
        # advert still states its title and employer correctly, and those are
        # the fields the page itself is worst at.
        found = replace(found, description=section, via=section_via or found.via)
    # Meta tags fill the NAME even when the body came from somewhere better —
    # a JSON-LD block with no `hiringOrganization` is common, and og:site_name
    # is sitting right there. LinkedIn's topcard goes first because it states
    # the employer outright where og:site_name would only say "LinkedIn".
    return found.filled_from(_linkedin_topcard(page_html)).filled_from(
        _meta_posting(page_html)
    )


# ---------------------------------------------------------------------------
# the one function the rest of the service calls
# ---------------------------------------------------------------------------


def _employer_from_board(link: Any) -> FetchedPosting:


    # THE LAST RESORT, AND ONLY FOR THE TWO PROVIDERS THAT HAVE NOTHING BETTER.
    # Greenhouse, SmartRecruiters, Workable and Workday each state the employer
    # outright and the readers above take it from them; a slug would be a worse
    # name that we chose over a real one, which is a mistake this codebase has
    # made before. Lever and Ashby genuinely publish no company field at all, so
    # for those the board token is not a shortcut past a real name — it is the
    # only name in evidence, and "Ro" beats the "Manual posting" placeholder a
    # link outside the corpus would otherwise be filed under.
    if link is None or link.provider not in {"lever", "ashby"}:
        return FetchedPosting()
    words = [part for part in re.split(r"[-_]+", link.source_site) if part]
    return FetchedPosting(company=" ".join(word[:1].upper() + word[1:] for word in words))


def fetch_job_posting(url: str, *, budget_seconds: float = FETCH_BUDGET_SECONDS) -> FetchedPosting:


    url = _canonical_page_url(str(url or "").strip())
    if not url.startswith(("http://", "https://")):
        raise JobPageUnreadable("only http and https links can be opened")
    budget = _Budget(budget_seconds)
    found = FetchedPosting()
    failure: JobPageUnreadable | None = None

    # THE PROVIDER'S OWN API FIRST, always. It is one request against a JSON
    # endpoint that states the posting, where the page is a megabyte of
    # application shell that may not contain the description at all.
    link = ats_link(url)
    reader = _PROVIDER_READERS.get(link.provider) if link else None
    if link and link.provider == "workday":
        try:
            found = _workday(link, budget, url)
        except JobPageUnreadable as exc:
            failure = exc
    elif link and reader:
        try:
            found = reader(link, budget)
        except JobPageUnreadable as exc:
            failure = exc
    if found.tailorable:
        return found.filled_from(_employer_from_board(link))

    for candidate in [value for value in (_linkedin_guest_url(url), url) if value]:
        if budget.spent:
            break
        try:
            found = found.filled_from(_read_page(candidate, budget))
        except JobPageUnreadable as exc:
            failure = failure or exc
        if found.tailorable:
            return found

    logger.info(
        "link_read.unreadable host=%s provider=%s reason=%s chars=%s",
        (urlparse(url).hostname or ""),
        link.provider if link else "",
        failure or "no readable description on the page",
        len(found.description.strip()),
    )
    raise JobPageUnreadable(
        str(failure) if failure else "the page states no job description we can read"
    )


def fetch_job_description(url: str, *, budget_seconds: float = FETCH_BUDGET_SECONDS) -> str:

    return fetch_job_posting(url, budget_seconds=budget_seconds).description
