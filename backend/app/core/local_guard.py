"""What stands in for a login on a single-user, local install.

There is no sign-in: anything that can reach the API acts as the one local
account. That is only safe while "anything that can reach the API" means
programs on this machine. Two browser attacks break that assumption, and this
middleware refuses both:

* DNS REBINDING. A web page on `evil.example` re-points its own hostname at
  127.0.0.1, and the browser treats requests to it as same-origin. Every such
  request still carries `Host: evil.example`, so a Host that is not a local
  name (or one listed in SWIFTFIT_ALLOWED_HOSTS) is refused.
* CROSS-SITE WRITES (CSRF). Any page can make the browser POST to
  `http://localhost:8000`. Browsers mark those requests (`Sec-Fetch-Site:
  cross-site`, and an `Origin` that is not ours), so state-changing requests
  carrying either mark are refused. Reads are left alone: a cross-site page
  cannot read the response anyway (CORS), and the MCP client and curl send
  neither header.

SWIFTFIT_ALLOW_REMOTE=true turns the Host check off for people who put the app
behind their own authenticating reverse proxy. It never turns off the CSRF
check.
"""

from __future__ import annotations

import ipaddress
import logging
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import get_settings

logger = logging.getLogger(__name__)

LOCAL_NAMES = {"localhost", "127.0.0.1", "::1", "[::1]"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _hostname(value: str) -> str:
    value = (value or "").strip().lower()
    if value.startswith("["):  # [::1]:8000
        return value.split("]", 1)[0] + "]"
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def is_local_host(host: str, extra: set[str]) -> bool:
    name = _hostname(host)
    if name in LOCAL_NAMES or name in extra or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name.strip("[]")).is_loopback
    except ValueError:
        return False


class LocalOnlyMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        host = headers.get("host", "")
        extra = settings.allowed_host_names

        if not settings.allow_remote and not is_local_host(host, extra):
            logger.warning("local_guard.refused_host host=%r path=%s", host, scope.get("path"))
            await JSONResponse(
                {"detail": "This SwiftFit server only answers to localhost."}, status_code=421
            )(scope, receive, send)
            return

        if scope.get("method", "GET").upper() not in SAFE_METHODS:
            origin = headers.get("origin", "")
            site = headers.get("sec-fetch-site", "")
            allowed = {o.rstrip("/").lower() for o in settings.cors_origins}
            origin_ok = (
                not origin
                or origin.rstrip("/").lower() in allowed
                or _hostname(urlsplit(origin).netloc) == _hostname(host)
            )
            if site == "cross-site" or not origin_ok:
                logger.warning(
                    "local_guard.refused_cross_site origin=%r site=%r path=%s", origin, site, scope.get("path")
                )
                await JSONResponse(
                    {"detail": "Cross-site requests are not allowed."}, status_code=403
                )(scope, receive, send)
                return

        await self.app(scope, receive, send)
