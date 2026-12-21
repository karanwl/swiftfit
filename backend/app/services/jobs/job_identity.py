

from __future__ import annotations

import hashlib
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse


TRACKING_QUERY_KEYS = {
    "fbclid",
    "gclid",
    "ref",
    "referrer",
    "source",
}


def canonical_job_url(value: str) -> tuple[str, str]:

    value = str(value or "").strip()
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"}:
        canonical = value
    else:
        host = (parsed.hostname or "").lower()
        # Indeed click links are session-specific; the posting key is stable.
        # Do this before hashing, so a saved job and a later clean URL share
        # one identity. Short links without a key require redirect resolution
        # at the ingestion boundary and must not be guessed here.
        keys = parse_qs(parsed.query).get("jk", [])
        if (host == "indeed.com" or host.endswith(".indeed.com")) and parsed.path in {
            "/viewjob", "/m/viewjob", "/uie/clk"
        } and keys and keys[0]:
            canonical = f"https://{host}/viewjob?" + urlencode({"jk": keys[0]})
            return canonical, hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        query = [
            (key, item)
            for key, values in parse_qs(parsed.query, keep_blank_values=True).items()
            if not key.lower().startswith("utm_") and key.lower() not in TRACKING_QUERY_KEYS
            for item in values
        ]
        canonical = urlunparse(
            (
                parsed.scheme.lower(),
                parsed.netloc.lower(),
                parsed.path.rstrip("/") or "/",
                "",
                urlencode(sorted(query)),
                "",
            )
        )
    return canonical, hashlib.sha256(canonical.encode("utf-8")).hexdigest()


