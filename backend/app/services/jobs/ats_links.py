from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit, urlunsplit


#: WHY THIS EXISTS.
#:
#: `canonical_job_url` hashes a URL so the same string always finds the same
#: posting. That is exactly the wrong tool for a link a PERSON pasted, because a
#: person does not paste the string the crawl stored. They paste the one their
#: browser had after a redirect, a tracking parameter, a locale segment, an
#: apply-flow step, or the older of two vendor hostnames — and every one of
#: those hashes to something the corpus has never seen.
#:
#: An ATS URL, though, names the posting outright: a board token and a job id,
#: in the path. Those are the two fields the crawl already stores as
#: `source_site` and `provider_job_id`, indexed together with `ats_provider` by
#: `ix_job_postings_provider_identity`. Reading them out of the pasted link
#: turns a string comparison into an identity comparison, which is what the
#: question "do we already hold this posting?" actually is.
#:
#: COVERAGE IS DELIBERATELY PARTIAL. Only the providers whose URL shape states
#: both fields unambiguously are here, and between them they are most of the
#: corpus. Everything else returns `None` and falls through to fetching the
#: page, which is the path that has to work anyway.


@dataclass(frozen=True)
class AtsLink:


    provider: str
    #: The board token, casefolded to match what `posting_identity` stores.
    source_site: str
    provider_job_id: str


_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_LOCALE_RE = re.compile(r"^[a-z]{2}(?:-[A-Za-z]{2,})?$")


def _parts(url: str) -> tuple[str, list[str], dict[str, list[str]]]:

    try:
        split = urlsplit(url)
    except ValueError:
        return "", [], {}
    host = (split.hostname or "").casefold()
    path = [part for part in (split.path or "").split("/") if part]
    return host, path, parse_qs(split.query or "")


def _valid(*values: str) -> bool:
    return all(bool(value) and bool(_TOKEN_RE.match(value)) for value in values)


def _greenhouse(host: str, path: list[str], query: dict[str, list[str]]) -> AtsLink | None:

    if not (host == "greenhouse.io" or host.endswith(".greenhouse.io")):
        return None
    # The embedded application form, which is what "Apply" links to and what a
    # person copying from the apply step actually has in the address bar.
    if "embed" in path:
        token = (query.get("for") or [""])[0]
        job_id = (query.get("token") or query.get("gh_jid") or [""])[0]
        return AtsLink("greenhouse", token.casefold(), job_id) if _valid(token, job_id) else None
    match = re.search(r"/([^/]+)/jobs/(\d+)", "/" + "/".join(path))
    if not match:
        return None
    token, job_id = match.group(1), match.group(2)
    return AtsLink("greenhouse", token.casefold(), job_id) if _valid(token, job_id) else None


def _lever(host: str, path: list[str], _query: dict[str, list[str]]) -> AtsLink | None:

    if host not in {"jobs.lever.co", "jobs.eu.lever.co"}:
        return None
    if len(path) < 2:
        return None
    # `/<token>/<id>/apply` and `/<token>/<id>/thanks` are the same posting.
    token, job_id = path[0], path[1]
    return AtsLink("lever", token.casefold(), job_id) if _valid(token, job_id) else None


def _ashby(host: str, path: list[str], _query: dict[str, list[str]]) -> AtsLink | None:

    if not host.endswith(".ashbyhq.com"):
        return None
    if host in {"jobs.ashbyhq.com", "app.ashbyhq.com"}:
        if len(path) < 2:
            return None
        token, job_id = path[0], path[1]
    else:
        token = host.removesuffix(".ashbyhq.com")
        if not path:
            return None
        job_id = path[0]
    if job_id in {"application", "apply"}:
        return None
    return AtsLink("ashby", token.casefold(), job_id) if _valid(token, job_id) else None


def _workable(host: str, path: list[str], _query: dict[str, list[str]]) -> AtsLink | None:

    if host == "apply.workable.com":
        if len(path) >= 3 and path[1] == "j":
            token, job_id = path[0], path[2]
        else:
            return None
    elif host.endswith(".workable.com"):
        token = host.removesuffix(".workable.com")
        if len(path) >= 2 and path[0] == "j":
            job_id = path[1]
        else:
            return None
    else:
        return None
    # Workable shortcodes are uppercase hex and the corpus stores them as the
    # board states them, so this is the one id that must NOT be casefolded.
    return AtsLink("workable", token.casefold(), job_id) if _valid(token, job_id) else None


def _smartrecruiters(host: str, path: list[str], _query: dict[str, list[str]]) -> AtsLink | None:

    if host not in {"jobs.smartrecruiters.com", "careers.smartrecruiters.com"}:
        return None
    if len(path) < 2:
        return None
    token, job_id = path[0], path[-1]
    # `/<token>/<id>-<slug>` — the numeric head is the id the API answers to.
    head = re.match(r"^(\d{6,})", job_id)
    if head:
        job_id = head.group(1)
    return AtsLink("smartrecruiters", token.casefold(), job_id) if _valid(token, job_id) else None


def _bamboohr(host: str, path: list[str], _query: dict[str, list[str]]) -> AtsLink | None:

    if not host.endswith(".bamboohr.com"):
        return None
    token = host.removesuffix(".bamboohr.com")
    if "careers" not in path:
        return None
    index = path.index("careers")
    if index + 1 >= len(path):
        return None
    job_id = path[index + 1]
    return AtsLink("bamboohr", token.casefold(), job_id) if _valid(token, job_id) else None


def _workday(host: str, path: list[str], _query: dict[str, list[str]]) -> AtsLink | None:

    # THE ONLY PROVIDER WHOSE TOKEN IS COMPOUND. `ats_fetch.workday_token_candidates`
    # builds `tenant.datacenter.site`, or `tenant.datacenter.apiTenant.site` when
    # the two tenants differ, and that string is what lands in `source_site`.
    if not host.endswith(".myworkdayjobs.com"):
        return None
    prefix = host.removesuffix(".myworkdayjobs.com").split(".")
    if len(prefix) < 2:
        return None
    tenant, datacenter = prefix[0], prefix[1]
    api_tenant = tenant
    if "cxs" in path:
        index = path.index("cxs")
        if index + 2 >= len(path):
            return None
        api_tenant, site = path[index + 1], path[index + 2]
        rest = path[index + 3:]
    else:
        remainder = [part for part in path if not _LOCALE_RE.match(part)]
        if not remainder:
            return None
        site, rest = remainder[0], remainder[1:]
    if not rest:
        return None
    # `provider_job_id` IS the externalPath, leading slash and all — that is the
    # string Workday's own payload carries and the crawl stores verbatim.
    external_path = "/" + "/".join(rest)
    token = (
        f"{tenant}.{datacenter}.{site}"
        if api_tenant.casefold() == tenant.casefold()
        else f"{tenant}.{datacenter}.{api_tenant}.{site}"
    )
    if not _valid(tenant, datacenter, api_tenant, site):
        return None
    return AtsLink("workday", token.casefold(), external_path)


_RESOLVERS = (
    _greenhouse,
    _lever,
    _ashby,
    _workable,
    _smartrecruiters,
    _bamboohr,
    _workday,
)


def is_generic_job_url(url: str) -> bool:
    """A board landing page is not a link to the advertised opening.

    Keep query-bearing links: some employers encode the posting id in a query
    rather than the path. This intentionally catches only unmistakable roots.
    """
    try:
        parsed = urlsplit(str(url or "").strip())
        path = parsed.path.rstrip("/").casefold()
        return bool(parsed.hostname) and not parsed.query and path in {
            "", "/careers", "/careers/list", "/jobs", "/openings", "/positions",
        }
    except ValueError:
        return False


def specific_posting_url(
    url: str, *, provider: str = "", site: str = "", job_id: str = ""
) -> str:
    """Do not offer a board root as an opening; recover a known BambooHR id."""
    if not is_generic_job_url(url):
        return url or ""
    try:
        host = (urlsplit(url).hostname or "").casefold()
    except ValueError:
        return ""
    if (provider == "bamboohr" and host == f"{site.casefold()}.bamboohr.com"
            and _valid(site, job_id) and job_id.isdecimal()):
        return f"https://{site.casefold()}.bamboohr.com/careers/{job_id}"
    return ""


def ats_link(url: str) -> AtsLink | None:

    host, path, query = _parts(str(url or "").strip())
    if not host:
        return None
    for resolve in _RESOLVERS:
        try:
            found = resolve(host, path, query)
        except (ValueError, IndexError):
            found = None
        if found is not None:
            return found
    return None


#: Hostnames a posting can be reached at that are NOT the one the crawl stored,
#: mapped to the one it did. Kept separate from `ats_link` because it applies to
#: the whole URL, including for providers this module cannot identify.
_HOST_ALIASES = {
    "boards.greenhouse.io": "job-boards.greenhouse.io",
    "boards.eu.greenhouse.io": "job-boards.eu.greenhouse.io",
}


def lookup_urls(url: str) -> list[str]:


    url = str(url or "").strip()
    if not url:
        return []
    try:
        split = urlsplit(url)
    except ValueError:
        return [url]
    host = (split.hostname or "").casefold()
    variants: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        if value and value not in seen:
            seen.add(value)
            variants.append(value)

    add(url)
    alias = _HOST_ALIASES.get(host)
    if alias:
        add(urlunsplit(split._replace(netloc=alias)))
    # A trailing apply/thanks step is the same posting; so is a trailing slash.
    path = (split.path or "").rstrip("/")
    for step in ("/apply", "/application", "/thanks"):
        if path.endswith(step):
            trimmed = split._replace(path=path[: -len(step)])
            add(urlunsplit(trimmed))
            if alias:
                add(urlunsplit(trimmed._replace(netloc=alias)))
    return variants
