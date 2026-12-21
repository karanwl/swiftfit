"""Serve the built UI (the frontend's static export) from this process.

One program, one port: the browser loads the pages and calls `/api` on the
same origin, so there is no proxy, no CORS and no Node at runtime. The export
is a folder of HTML and assets (`frontend/out`); every route is a file, so a
lookup is a path join, never a rewrite table.

The API, the MCP endpoint and the OAuth routes are registered before this and
keep precedence: this only answers GETs nothing else claimed.

Security headers live here too, because a static export cannot carry Next's
`headers()`.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger(__name__)

#: Paths that belong to the API side. A miss under one of these is a JSON 404,
#: never the UI's 404 page, so a client calling a wrong endpoint is told so.
API_PREFIXES = ("api/", "mcp", ".well-known/", "authorize", "token", "register", "revoke", "_health", "docs", "openapi.json")

#: `unsafe-inline` scripts: the static export's hydration bootstrap is inline
#: and has no server to stamp a nonce on it. `wasm-unsafe-eval` is the
#: screenshot reader (tesseract, served from this origin); it permits
#: WebAssembly only, not `eval` of JavaScript. `blob:` objects are the PDF
#: preview, which is drawn from a Blob URL.
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval' blob:",
        "worker-src 'self' blob:",
        "style-src 'self' 'unsafe-inline'",
        "font-src 'self' data:",
        "img-src 'self' data: blob:",
        "connect-src 'self' blob: data:",
        "object-src 'self' blob:",
        "frame-src 'self' blob:",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
    )
)

SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}


def ui_directory() -> Path | None:
    """Where the built UI is, or None when there is none to serve.

    In order: an explicit `SWIFTFIT_UI_DIR`; the copy bundled into a desktop
    build; the frontend's export in a source checkout.
    """

    explicit = os.environ.get("SWIFTFIT_UI_DIR")
    candidates = [Path(explicit)] if explicit else []
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidates.append(Path(bundle) / "ui")
    candidates.append(Path(__file__).resolve().parents[3] / "frontend" / "out")
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate.resolve()
    return None


def _resolve(root: Path, path: str) -> Path | None:
    clean = path.strip("/")
    for relative in (clean, f"{clean}/index.html", f"{clean}.html") if clean else ("index.html",):
        target = (root / relative).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            # `..` out of the folder: not a file we serve, whatever exists there.
            return None
        if target.is_file():
            return target
    return None


def _cache_control(root: Path, target: Path) -> str:
    relative = target.relative_to(root).as_posix()
    if relative.startswith("_next/static/"):
        # Content-hashed names: a new build is a new URL.
        return "public, max-age=31536000, immutable"
    return "no-cache"


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response


def install(app: FastAPI, root: Path | None = None) -> Path | None:
    """Mount the UI catch-all. Call after every API router is included.

    `SWIFTFIT_SERVE_UI=0` turns it off (the test suite, or an API-only run
    beside `npm run dev`)."""

    if root is None and os.environ.get("SWIFTFIT_SERVE_UI", "1") == "0":
        return None
    root = root or ui_directory()
    if root is None:
        logger.info("static_ui.absent: no built UI found; serving the API only (use `npm run dev` for the UI)")
        return None

    not_found = root / "404.html"

    @app.get("/{path:path}", include_in_schema=False)
    def serve_ui(path: str) -> Response:
        if path.startswith(API_PREFIXES):
            raise HTTPException(status_code=404, detail="Not Found")
        target = _resolve(root, path)
        if target is None:
            if not_found.is_file():
                return FileResponse(not_found, status_code=404, headers={"Cache-Control": "no-cache"})
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(target, headers={"Cache-Control": _cache_control(root, target)})

    logger.info("static_ui.mounted root=%s", root)
    return root
