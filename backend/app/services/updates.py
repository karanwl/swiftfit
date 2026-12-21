"""Is a newer SwiftFit release out?

The app cannot update itself: the builds are not code-signed, and replacing an
unsigned app in place trips the same OS warnings as a fresh download. So it
only notices, and the person downloads the new installer.

PRIVACY. This is the one request SwiftFit makes on its own besides AI calls.
It is a plain GET of GitHub's public "latest release" document. It sends no
data about the person, only a `User-Agent: SwiftFit/<version>` header. It can
be switched off in Settings → Updates, or for good with
`SWIFTFIT_UPDATE_CHECK=0`.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

#: Forks point this at their own repository.
DEFAULT_REPO = "karanwl/swiftfit"
#: Runtime setting {"enabled": bool}; absent means enabled.
SETTING_KEY = "update_check"
#: A release is a few times a month at most; once a few hours is plenty.
CHECK_INTERVAL_SECONDS = 6 * 3600
#: A failed check is retried sooner, but not on every page load.
RETRY_AFTER_FAILURE_SECONDS = 15 * 60
TIMEOUT_SECONDS = 5.0

_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_lock = threading.Lock()
_cached: dict[str, Any] | None = None
_cached_until = 0.0


def repo() -> str:
    return (os.environ.get("SWIFTFIT_UPDATE_REPO") or DEFAULT_REPO).strip()


def disabled_by_environment() -> bool:
    return (os.environ.get("SWIFTFIT_UPDATE_CHECK") or "").strip().lower() in ("0", "false", "no", "off")


def parse_version(value: str) -> tuple[int, int, int] | None:
    """A release version as a comparable tuple; None for dev builds and pre-releases."""

    match = _VERSION.match((value or "").strip())
    return tuple(int(part) for part in match.groups()) if match else None  # type: ignore[return-value]


def reset_cache() -> None:
    global _cached, _cached_until
    with _lock:
        _cached = None
        _cached_until = 0.0


def _fetch_latest(current: str) -> dict[str, Any] | None:
    response = httpx.get(
        f"https://api.github.com/repos/{repo()}/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": f"SwiftFit/{current}"},
        timeout=TIMEOUT_SECONDS,
        follow_redirects=True,
    )
    response.raise_for_status()
    body = response.json()
    tag = str(body.get("tag_name") or "")
    if body.get("draft") or body.get("prerelease") or parse_version(tag) is None:
        return None
    return {"version": tag.lstrip("v"), "url": str(body.get("html_url") or ""),
            "published_at": body.get("published_at")}


def latest_release(current: str, *, now: float | None = None) -> dict[str, Any] | None:
    """The newest published release, cached. None when unknown (offline, rate-limited)."""

    global _cached, _cached_until
    now = time.monotonic() if now is None else now
    with _lock:
        if now < _cached_until:
            return _cached
    try:
        found = _fetch_latest(current)
        ttl = CHECK_INTERVAL_SECONDS
    except Exception as exc:  # offline, DNS, rate limit, bad JSON: never an error to the person
        logger.info("updates.check_failed error=%s", type(exc).__name__)
        found, ttl = None, RETRY_AFTER_FAILURE_SECONDS
    with _lock:
        _cached, _cached_until = found, now + ttl
    return found


def status(current: str, *, enabled: bool) -> dict[str, Any]:
    """What Settings and the update notice show."""

    result: dict[str, Any] = {
        "current": current,
        "enabled": enabled and not disabled_by_environment(),
        "locked_off": disabled_by_environment(),
        "latest": None,
        "url": f"https://github.com/{repo()}/releases/latest",
        "update_available": False,
    }
    mine = parse_version(current)
    if not result["enabled"] or mine is None:  # dev builds never nag
        return result
    latest = latest_release(current)
    if latest:
        result["latest"] = latest["version"]
        result["url"] = latest["url"] or result["url"]
        theirs = parse_version(latest["version"])
        result["update_available"] = bool(theirs and theirs > mine)
    return result
