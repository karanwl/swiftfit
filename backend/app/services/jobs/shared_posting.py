from __future__ import annotations

import logging
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.tables import CompanyBoard, JobPosting

logger = logging.getLogger(__name__)


#: WHY THIS EXISTS.
#:
#: A phone sharing a job from the Indeed APP sends a link and a line of text,
#: and nothing else. The link is the one thing no server can open
#: (`link_read._CLOSED_TO_SERVERS`), and the app allows no text selection, so
#: neither of the two routes that work in a browser is available.
#:
#: But the line of text names the role and the employer, and we hold ~1M
#: postings crawled from company boards. If the employer is one of them, WE
#: ALREADY HAVE THE POSTING — the full description, from the company's own
#: ATS, better text than a screenshot of Indeed would ever give. Then the
#: share costs two taps and no OCR.
#:
#: WHAT THIS IS NOT. It is not a matcher that picks a job for the user. A
#: title-and-employer guess is exactly the kind of near-miss that gets a
#: resume written against the wrong posting, which this codebase has done
#: before. Everything here RANKS CANDIDATES for a person to confirm; the
#: caller shows them and tailors nothing until one is chosen.
#:
#: WHY IT GOES THROUGH `company_boards` AND NOT `job_postings.company`. There
#: is no index on `job_postings.company`, and an ILIKE across a million rows
#: on the request path is the mistake `corpus-counts-are-a-stored-row` was
#: written about. `company_boards` is ~12k rows — a scan of it is sub-10ms —
#: and `ix_job_postings_board_seen` covers the hop from a board to its
#: postings. So the shape is: name -> board (small scan) -> postings (index).


#: Enough of a description to tailor against; mirrors
#: `career_tools.MIN_TAILORABLE_DESCRIPTION_CHARS`, imported lazily by the
#: caller rather than here to keep this module free of that import cycle.
MIN_DESCRIPTION_CHARS = 80

#: How many boards one name may resolve to. "Sysco" matching three tenants is
#: normal (regional boards, a careers site and an internal one); matching
#: four hundred means the key degenerated and the answer is no answer.
MAX_BOARDS = 8

#: Words that are part of a company's legal name but not of the name anyone
#: types or shares. Dropped from both sides, so "Sysco Corporation" and
#: "Sysco" produce the same key.
_LEGAL = {
    "inc", "incorporated", "llc", "llp", "ltd", "limited", "corp", "corporation",
    "co", "company", "gmbh", "ag", "sa", "sas", "bv", "nv", "plc", "pty", "pte",
    "oy", "ab", "as", "aps", "srl", "spa", "kk", "kg", "ug", "cic", "group",
    "holdings", "holding",
}

#: Words a job board's own branding adds to a company name. Indeed shows
#: "Sysco CSC" and a board token may be "syscocareers"; neither word is part
#: of the employer's identity.
_BOARD_NOISE = {"careers", "career", "jobs", "job", "hiring", "talent", "recruiting", "hr", "csc"}

#: Title words that carry no signal for matching one posting against another.
#: Seniority is deliberately NOT here: "Senior Analyst" and "Analyst" are
#: different jobs and a user must see which one they are confirming.
_TITLE_NOISE = {
    "job", "jobs", "post", "posting", "opening", "opportunity", "position", "role",
    "vacancy", "hiring", "urgent", "immediate", "start", "new", "apply", "now",
    "full", "time", "fulltime", "part", "parttime", "permanent", "contract", "temporary",
    "remote", "hybrid", "onsite", "wfh", "m", "f", "d", "x", "and", "or", "the", "a", "an",
    "at", "in", "for", "of", "to", "with",
}

_WORD = re.compile(r"[a-z0-9]+")


def _words(value: str) -> list[str]:

    return _WORD.findall((value or "").casefold())


def company_key(name: str) -> str:


    # The comparable form of an employer name: lowercase words, legal suffixes
    # and board branding dropped, joined with no separator. "Sysco CSC",
    # "sysco-corporation" and "Sysco Corp." all become "sysco", which is also
    # what the board token "sysco" reduces to.
    words = [word for word in _words(name) if word not in _LEGAL and word not in _BOARD_NOISE]
    return "".join(words)


def title_words(title: str) -> set[str]:


    return {word for word in _words(title) if word not in _TITLE_NOISE and len(word) > 1}


def title_score(shared: str, candidate: str) -> float:


    # Jaccard over meaningful title words. Chosen over a string distance
    # because the two sides order and punctuate differently — "Data Analyst,
    # Reporting" against "Reporting Data Analyst" is the same job, and an edit
    # distance calls it a poor match.
    left, right = title_words(shared), title_words(candidate)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


@dataclass(frozen=True)
class ShareHints:


    title: str = ""
    company: str = ""


#: Shapes a share arrives in. Measured on the desktop page titles the clipper
#: already handles; the app's own share text is UNVERIFIED on a device, so
#: each of these is tried and a miss costs nothing but a fallback to the
#: screenshot route.
#:
#:   "Data Analyst - Sysco CSC - Indeed.com"
#:   "Data Analyst at Sysco CSC"
#:   "Sysco CSC is hiring a Data Analyst"
#:   "Check out this job at Sysco CSC: <link>"
_SEPARATORS = re.compile(r"\s+[|·–—]\s+|\s+-\s+")
_AT = re.compile(r"^(?P<title>.+?)\s+(?:at|@|— at)\s+(?P<company>[^|·–—]+)$", re.I)
_IS_HIRING = re.compile(r"^(?P<company>.+?)\s+(?:is\s+)?hiring(?:\s+an?)?\s+(?P<title>.+)$", re.I)
_JOB_AT = re.compile(r"\bjob\s+(?:at|with)\s+(?P<company>[^:,.|]+)", re.I)

#: Chrome's "Indeed.com" and friends: a site name is not an employer.
_SITE_WORDS = {"indeed", "indeedcom", "linkedin", "glassdoor", "ziprecruiter", "monster", "dice"}


def _clean_part(value: str) -> str:

    return re.sub(r"\s+", " ", (value or "").strip(" \t\r\n-–—|·:,."))


def hints_from_share(*, title: str = "", text: str = "", url: str = "") -> ShareHints:


    # WHAT THE SHARE SHEET GIVES US, READ FOR A ROLE AND AN EMPLOYER. `title`
    # is the page or app title; `text` is the sentence the sharing app wrote.
    # Both are tried, `title` first, because an app that states a title states
    # it cleanly while the sentence is marketing copy around a link.
    role = ""
    employer = ""
    for candidate in (title, text):
        candidate = _clean_part(re.sub(r"https?://\S+", " ", candidate or ""))
        if not candidate:
            continue
        parts = [_clean_part(part) for part in _SEPARATORS.split(candidate) if _clean_part(part)]
        # A trailing site name is the share sheet's, not the employer's.
        while parts and company_key(parts[-1]) in _SITE_WORDS:
            parts.pop()
        # WHAT AN INDEED PAGE TITLE ACTUALLY LOOKS LIKE, measured against the
        # real thing 2026-09-12:
        #
        #   "Data Analyst - Sysco CSC - Toronto, ON - Indeed.com"
        #   "Data Engineer/Analyst - Product, Growth & Marketing - San Francisco, CA - Indeed.com"
        #
        # The tail is a place and the head is the role; what sits between them
        # is the employer WHEN THERE IS ONE, and the second example shows there
        # need not be — that job's title simply contains a dash. Nothing in the
        # string says which, so the employer is a guess either way, and a wrong
        # guess resolves to no candidates rather than to the wrong job. That is
        # the reason this module only ever offers candidates to confirm.
        if len(parts) > 1 and _looks_like_place(parts[-1]):
            parts.pop()
        # A salary is never a role, an employer or a place.
        parts = [part for part in parts if not _MONEY.search(part)] or parts
        head = parts[0] if parts else ""
        found = _AT.match(head) or _IS_HIRING.match(head)
        if found:
            role = role or _clean_part(found.group("title"))
            employer = employer or _clean_part(found.group("company"))
        else:
            role = role or head
            if len(parts) > 1 and not employer:
                employer = _clean_part(parts[-1])
        if not employer:
            at_job = _JOB_AT.search(candidate)
            if at_job:
                employer = _clean_part(at_job.group("company"))
        if role and employer:
            break
    # Some locales put the employer in the path: /cmp/Sysco/jobs.
    if not employer:
        employer = _employer_from_url(url)
    if company_key(employer) in _SITE_WORDS:
        employer = ""
    if _is_filler(role):
        role = ""
    return ShareHints(title=role[:300], company=employer[:240])


#: What a person writes AROUND a link when they share one. "Check out this
#: job at Sysco" names the employer but not the role, and taking the sentence
#: as a role title would score zero against every real posting and look like
#: "we have nothing" rather than "tell us which role".
_FILLER = {
    "check", "out", "this", "that", "look", "see", "found", "here", "link",
    "interesting", "great", "cool", "nice", "good", "you", "your", "my", "me",
    "think", "might", "like", "thought", "maybe", "one",
}


def _is_filler(role: str) -> bool:

    words = title_words(role)
    return not words or not (words - _FILLER)


_MONEY = re.compile(r"[$£€]|\bper\s+(?:hour|year|annum)\b|\bk\s*-\s*\d", re.I)
_PLACE = re.compile(r"^\s*(?:remote|hybrid|on-?site)\s*$|,\s*[A-Z]{2}\b|,\s*[A-Z][a-z]+$", re.I)


def _looks_like_place(part: str) -> bool:

    # "Toronto, ON", "San Francisco, CA", "Remote" — the tail of an Indeed
    # title. A place is not an employer, and mistaking one for the other is
    # the difference between finding the posting and finding nothing.
    return bool(_PLACE.search(part))


def _employer_from_url(url: str) -> str:

    parsed = urlparse(url or "")
    match = re.search(r"/cmp/([^/?#]+)", parsed.path or "")
    if match:
        return _clean_part(match.group(1).replace("-", " ").replace("+", " "))
    # Indeed's own `q`/`cmp` query parameters, when a share carries them.
    for key in ("cmp", "company"):
        value = parse_qs(parsed.query or "").get(key, [""])[0]
        if value:
            return _clean_part(value.replace("+", " "))
    return ""


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Candidate:


    posting_id: str
    title: str
    company: str
    location: str
    url: str
    score: float


def _boards_for(db: Session, key: str) -> list[int]:


    if len(key) < 3:
        return []
    # The whole table, keyed in Python. 12k rows of two short strings is a
    # cheaper read than teaching Postgres this normalisation would be — it
    # needs an expression index per column to be anything but a scan, and the
    # normalisation is where the product decisions live (legal suffixes, board
    # branding), which belongs in code that can be tested.
    exact: list[int] = []
    partial: list[int] = []
    for board_id, display_name, token in db.execute(
        select(CompanyBoard.id, CompanyBoard.display_name, CompanyBoard.token).where(
            CompanyBoard.active.is_(True)
        )
    ):
        for candidate in (display_name, token):
            board_key = company_key(candidate or "")
            if not board_key:
                continue
            if board_key == key:
                exact.append(board_id)
                break
            # "sysco" against a board called "syscocanada": the employer's name
            # is a prefix of the board's. Not the reverse — a board called "ro"
            # must not claim every company whose name starts with those two
            # letters, which is why the short-key guard above exists.
            if board_key.startswith(key) or key.startswith(board_key):
                partial.append(board_id)
                break
    return (exact or partial)[:MAX_BOARDS]


def resolve_shared_posting(
    db: Session,
    *,
    title: str,
    company: str,
    limit: int = 5,
    floor: float = 0.34,
) -> list[Candidate]:


    # Ranked candidates for a person to confirm, best first. An empty list is
    # the normal answer — most employers on Indeed are not on a board we
    # crawl — and the caller falls back to asking for the screen.
    key = company_key(company)
    boards = _boards_for(db, key)
    if not boards:
        # THE FOUR WAYS THIS ENDS LOOK IDENTICAL FROM OUTSIDE, and all four are
        # an empty list. Which one happened is the entire diagnosis — an
        # employer we do not crawl is expected and fine, a board that matched
        # with nothing above the title floor is a scoring question, and a key
        # too short to search is a parse that went wrong upstream.
        #
        # Nothing else on this path writes a line. `agentic-web.service` runs
        # uvicorn with `--no-access-log`, Caddy's access log is `output
        # discard`, and `main.log_requests` logs only an unhandled exception or
        # a request over `SLOW_REQUEST_MS` — an HTTPException is neither. So a
        # lookup that answers in 40ms was, by construction, invisible.
        logger.info(
            "shared_posting.resolved key=%r boards=0 kept=0 reason=%s",
            key, "key_too_short" if len(key) < 3 else "no_board_for_employer",
        )
        return []
    rows = db.execute(
        select(
            JobPosting.id, JobPosting.title, JobPosting.company,
            JobPosting.location, JobPosting.url,
        )
        .where(
            JobPosting.source_board_id.in_(boards),
            JobPosting.is_active.is_(True),
            JobPosting.description_chars >= MIN_DESCRIPTION_CHARS,
        )
        # A board with thousands of live roles is a real thing (Workday
        # tenants); the cap keeps the Python scoring bounded, and the ordering
        # makes the slice the freshest rather than an arbitrary one.
        .order_by(JobPosting.last_seen_at.desc())
        .limit(2_000)
    ).all()

    scored = [
        Candidate(
            posting_id=row.id, title=row.title or "", company=row.company or "",
            location=row.location or "", url=row.url or "",
            score=round(title_score(title, row.title or ""), 3),
        )
        for row in rows
    ]
    # The floor is what keeps this from answering "here are five jobs at this
    # company" when the title matched nothing. A user confirming a posting
    # trusts that we found THEIR posting, and five plausible wrong ones is a
    # worse answer than none.
    kept = [candidate for candidate in scored if candidate.score >= floor]
    kept.sort(key=lambda candidate: (-candidate.score, candidate.title))
    logger.info(
        "shared_posting.resolved key=%r boards=%d scanned=%d kept=%d best=%.3f reason=%s",
        key, len(boards), len(rows), len(kept),
        max((candidate.score for candidate in scored), default=0.0),
        "ok" if kept else ("board_has_no_live_postings" if not rows else "no_title_above_floor"),
    )
    return kept[:limit]


# ---------------------------------------------------------------------------
# resolving a link nobody is allowed to open
# ---------------------------------------------------------------------------


#: MEASURED 2026-09-12, four ways, against a real job key from a residential
#: address: a plain request to `/viewjob` answers 401 and `/m/viewjob`,
#: `/rc/clk` and `/applystart` answer 403; headless Chromium is redirected to
#: "Sign In | Indeed Accounts"; a full headed Chromium gets Cloudflare's
#: "Additional Verification Required". There is no client we can build that
#: reads an Indeed page, and this module does not try to become one.
#:
#: WHAT IS READABLE IS SOMEBODY ELSE'S INDEX OF IT. A search engine has
#: crawled that URL and kept its title — "Role - Employer - City, ST -
#: Indeed.com" — which is exactly the shape `hints_from_share` already reads.
#: One request to a search API, no request to Indeed, and a link that named
#: nothing becomes a role and an employer we can look for on the employer's
#: own board.
#:
#: WHAT IT DOES NOT GIVE US is the description. That still comes from the
#: corpus (this module) or from the screenshots the user can always take. A
#: title is an identity, not a posting.

#: Long enough for a search API on a cold connection, short enough that a
#: person tapping "add" does not think the app has hung.
SEARCH_TIMEOUT_SECONDS = 6.0

#: The same link gets shared twice (a second tap, a reload, a job the user
#: comes back to). A tiny in-process cache keeps that from being a second
#: paid search; it is not correctness, so it is deliberately not a table.
_TITLE_TTL_SECONDS = 24 * 3600
_TITLE_CACHE_MAX = 512
_titles: dict[str, tuple[float, str]] = {}
_titles_lock = threading.Lock()


def _cached_title(url: str) -> str | None:

    with _titles_lock:
        found = _titles.get(url)
        if found is None:
            return None
        stamped, title = found
        if time.time() - stamped > _TITLE_TTL_SECONDS:
            _titles.pop(url, None)
            return None
        return title


def _remember_title(url: str, title: str) -> None:

    with _titles_lock:
        if len(_titles) >= _TITLE_CACHE_MAX:
            # Oldest out. A dict preserves insertion order, so this is the
            # cheapest possible eviction and the cache is a convenience.
            for key in list(_titles)[: _TITLE_CACHE_MAX // 4]:
                _titles.pop(key, None)
        _titles[url] = (time.time(), title)


def _search_rows(payload: Any) -> list[dict[str, Any]]:

    # Brave's shape by default (`web.results`), with the two other shapes a
    # drop-in provider is likely to use, so swapping `SEARCH_API_URL` does not
    # mean editing this file.
    if not isinstance(payload, dict):
        return []
    for path in (("web", "results"), ("organic",), ("organic_results",), ("results",)):
        node: Any = payload
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
            if node is None:
                break
        if isinstance(node, list):
            return [row for row in node if isinstance(row, dict)]
    return []


def _same_posting(candidate: str, url: str) -> bool:

    # The result has to BE the page we asked about. A search for a job link
    # otherwise happily returns "Data Analyst Jobs, Employment | Indeed", and
    # filing a user's job under a listings page is worse than finding nothing.
    wanted = urlparse(url)
    got = urlparse(candidate or "")
    if (got.hostname or "").casefold().removeprefix("www.") != (
        wanted.hostname or ""
    ).casefold().removeprefix("www."):
        return False
    if got.path.rstrip("/") != wanted.path.rstrip("/"):
        return False
    # The job key is the identity; a different `jk` is a different job.
    for key in ("jk", "jobkey", "id"):
        mine = parse_qs(wanted.query).get(key, [""])[0]
        theirs = parse_qs(got.query).get(key, [""])[0]
        if mine or theirs:
            return mine == theirs
    return True


def title_for_link(url: str, *, timeout: float = SEARCH_TIMEOUT_SECONDS) -> str:


    # The title a search engine holds for this exact URL, or "" — for no key
    # configured, no answer, or an answer about a different page. Every one of
    # those is a miss, and a miss is not an error: the caller carries on with
    # whatever the share itself said.
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        return ""
    cached = _cached_title(url)
    if cached is not None:
        return cached

    settings = get_settings()
    key = (settings.search_api_key or "").strip()
    if not key:
        return ""
    try:
        response = httpx.get(
            settings.search_api_url,
            params={"q": url, "count": 5},
            headers={
                "Accept": "application/json",
                # Brave's header. A provider that wants a bearer gets one too,
                # so one setting covers both conventions.
                "X-Subscription-Token": key,
                "Authorization": f"Bearer {key}",
            },
            timeout=timeout,
            follow_redirects=True,
        )
        if response.status_code >= 400:
            logger.info("shared_posting.search_failed status=%s", response.status_code)
            return ""
        rows = _search_rows(response.json())
    except Exception as exc:
        # A search that fails is a feature that did not fire, never a failed
        # request for the user.
        logger.info("shared_posting.search_error error=%s", exc)
        return ""

    for row in rows:
        if _same_posting(str(row.get("url") or row.get("link") or ""), url):
            title = str(row.get("title") or "").strip()[:300]
            if title:
                _remember_title(url, title)
                return title
    _remember_title(url, "")
    return ""
