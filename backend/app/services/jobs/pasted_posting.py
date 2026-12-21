from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse


#: WHY THIS EXISTS.
#:
#: Indeed's `robots.txt` says `User-agent: * / Disallow: /viewjob?`, and its
#: edge answers any server with 401 or 403. There is no honest way for this
#: service to read an Indeed posting, and this module is not an attempt to
#: find one. The page IS readable from exactly one place — the browser the
#: user is looking at it in — and the cheapest way to get it from there to
#: here is select-all, copy, paste. That lands the whole page: the nav, the
#: "Job details" panel, the profile-insight questions, the description, and
#: the "Similar jobs" tail. Tailoring a resume against the nav is worse than
#: not tailoring it, so this picks the posting out of the page.
#:
#: Built against the page layouts as they have stood for years; every anchor
#: below is a line of copy Indeed has not changed in that time ("Full job
#: description", "Job details", "Report job"). A page that carries none of them
#: passes through untouched — a paste that is already just the posting must not
#: come out shorter than it went in.

MIN_TRIMMED_CHARS = 80


@dataclass(frozen=True)
class PastedPosting:


    description: str
    title: str = ""
    company: str = ""
    location: str = ""
    #: Which page layout was recognised — "indeed", "linkedin", or "" for a
    #: paste taken as given. Only ever logged.
    layout: str = ""


# ---------------------------------------------------------------------------
# Indeed
# ---------------------------------------------------------------------------

#: The line the description starts after. One string, and the single most
#: stable piece of copy on the page.
_INDEED_START = re.compile(r"^full job description$", re.I)

#: Lines that mean the description is over. The FIRST of these after the start
#: wins, so an employer whose own text says "Apply now" mid-description loses
#: its tail — accepted, because the alternative is shipping "Similar jobs" as
#: the last paragraph of every posting.
_INDEED_END = re.compile(
    r"^(?:report job|report this job|job activity|hiring insights|similar jobs"
    r"|jobs at [^\n]{1,80}|get job updates from [^\n]{1,80}|let employers find you"
    r"|upload your resume|return to search result|apply now|apply on company site"
    r"|you can find a job|new jobs are added|company reviews)$",
    re.I,
)

#: The header sits between the nav and the "Job details" panel. Within it the
#: "Apply" button is the anchor, and the lines going BACKWARDS from it are the
#: place, the rating, the employer, and the role.
_INDEED_APPLY = re.compile(r"^apply (?:now|on company site)$", re.I)
_INDEED_PANEL = re.compile(r"^(?:job details|profile insights|benefits)$", re.I)
_INDEED_HEADER_NOISE = re.compile(
    r"^(?:save|not interested|report job|share|\d(?:\.\d)?|\d(?:\.\d)? out of 5 stars"
    r"|\d+ reviews?|start of main content|skip to main content)$",
    re.I,
)
_INDEED_LOCATION_LABEL = re.compile(r"^location$", re.I)
#: The screen-reader heading that separates the site nav from the posting.
#: Present in every copy since the page gained it; when it is, the header is
#: everything between it and the Apply button, and no nav line can be mistaken
#: for a title.
_INDEED_MAIN = re.compile(r"^start of main content$", re.I)
_INDEED_NAV = re.compile(
    r"^(?:home|company reviews|find salaries|salaries|sign in|messages|notifications"
    r"|employers(?: / post job)?|post job|indeed|find jobs|my jobs)$",
    re.I,
)

_INDEED_HOST = re.compile(r"(?:^|\.)indeed\.com$", re.I)


def _lines(text: str) -> list[str]:
    return [line.strip() for line in (text or "").replace("\r", "").split("\n")]


def _looks_like_indeed(lines: list[str], url: str) -> bool:

    host = (urlparse(url).hostname or "").casefold() if url else ""
    if host and _INDEED_HOST.search(host):
        return True
    return any(_INDEED_START.match(line) for line in lines)


def _indeed(lines: list[str]) -> PastedPosting | None:

    start = next((i for i, line in enumerate(lines) if _INDEED_START.match(line)), None)
    if start is None:
        return None
    body: list[str] = []
    for line in lines[start + 1:]:
        if _INDEED_END.match(line):
            break
        body.append(line)
    description = _collapse(body)

    # THE HEADER. Everything before the first panel heading, read backwards
    # from the Apply button. A page copied from further down (the user scrolled
    # and selected from the description) has no header, and that is fine: the
    # fields stay blank and the form's optional boxes stand in.
    panel = next((i for i, line in enumerate(lines[:start]) if _INDEED_PANEL.match(line)), start)
    header = lines[:panel]
    apply_at = next((i for i, line in enumerate(header) if _INDEED_APPLY.match(line)), None)
    title = company = location = ""
    if apply_at is not None:
        above = header[:apply_at]
        main = next((i for i, line in enumerate(above) if _INDEED_MAIN.match(line)), None)
        if main is not None:
            above = above[main + 1:]
        facts = [
            line for line in above
            if line and not _INDEED_HEADER_NOISE.match(line) and not _INDEED_NAV.match(line)
        ][-3:]
        # [role, employer, place] when all three are present. With two, the
        # place is the one most often missing (a remote posting states it in
        # the panel instead), so the pair is read as role and employer.
        if len(facts) == 3:
            title, company, location = facts
        elif len(facts) == 2:
            title, company = facts
        elif facts:
            title = facts[0]
    if not location:
        # The "Job details" panel repeats the place under its own label.
        for i, line in enumerate(lines[panel:start]):
            if _INDEED_LOCATION_LABEL.match(line):
                nxt = next((l for l in lines[panel + i + 1:start] if l), "")
                if nxt and not _INDEED_PANEL.match(nxt):
                    location = nxt
                break
    return PastedPosting(
        description=description,
        title=title[:300],
        company=company[:240],
        location=location[:240],
        layout="indeed",
    )


# ---------------------------------------------------------------------------
# LinkedIn, signed in — the public page is read by `link_read` directly, but a
# person on the logged-in page will paste that one.
# ---------------------------------------------------------------------------

_LINKEDIN_START = re.compile(r"^about the job$", re.I)
_LINKEDIN_END = re.compile(
    r"^(?:set alert for similar jobs|similar jobs|people also viewed|about the company"
    r"|show more|show less|featured benefits|how you match|premium)$",
    re.I,
)


def _linkedin(lines: list[str]) -> PastedPosting | None:

    start = next((i for i, line in enumerate(lines) if _LINKEDIN_START.match(line)), None)
    if start is None:
        return None
    body: list[str] = []
    for line in lines[start + 1:]:
        if _LINKEDIN_END.match(line):
            break
        body.append(line)
    return PastedPosting(description=_collapse(body), layout="linkedin")


# ---------------------------------------------------------------------------


def _collapse(lines: list[str]) -> str:

    out: list[str] = []
    for line in lines:
        if line:
            out.append(line)
        elif out and out[-1] != "":
            out.append("")
    return "\n".join(out).strip()


def parse_pasted_posting(text: str, url: str = "") -> PastedPosting:


    text = (text or "").strip()
    lines = _lines(text)
    found: PastedPosting | None = None
    if _looks_like_indeed(lines, url):
        found = _indeed(lines)
    if found is None and any(_LINKEDIN_START.match(line) for line in lines):
        found = _linkedin(lines)
    # A recognised layout whose trimmed body is too thin to tailor against is
    # a page the anchors misread; the whole paste is the safer thing to keep.
    if found is None or len(found.description) < MIN_TRIMMED_CHARS:
        return PastedPosting(description=text)
    return found
