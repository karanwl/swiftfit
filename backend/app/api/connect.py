"""The assistant connector's routes that a BROWSER calls.

Two jobs, both outside the MCP protocol itself (see `assistant_mcp`):

* THE CONSENT PAGE's API. An assistant's authorize request lands the person on
  `/connect/assistant?request=…` on the SwiftFit site. That page signs them in
  (or up) with Google as `/sign-in` does, reads which assistant is asking from
  here, and approves or declines here. Approval answers with the URL that hands
  the assistant its code.
* DOWNLOAD LINKS. A tailored resume's PDF and Word file are links the person
  opens from the chat, in a browser with no SwiftFit session in it. The link
  carries a short-lived signed token instead, scoped to one file of one run.

Plus the person's own list of connected assistants, to disconnect one.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from pathlib import Path
from app.auth import create_purpose_token, create_token, get_current_user, is_admin, read_purpose_token, verify_password
from app.core.config import get_settings
from app.db import get_db
from app.models.tables import User
from app.services.integrations import assistant_oauth

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/connect", tags=["connect"])

CONNECTOR_GUIDE = Path(__file__).with_name("assistant-connector-guide.txt")

DOWNLOAD_PURPOSE = "assistant_file"
DOWNLOAD_HOURS = 24
FORMATS = ("pdf", "docx", "txt")


def require_connector() -> None:
    if not get_settings().allow_assistant_connector:
        raise HTTPException(status_code=404, detail="Not Found")


def require_bearer_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    """The signed-in person, from the Authorization header ONLY.

    APPROVAL MUST NOT RIDE A COOKIE. Approving hands an account to whichever
    assistant registered the request — and anyone can register one and craft
    the request. If a cookie were enough, a page elsewhere could post the
    approval from the victim's browser and collect their account at its own
    redirect URI. A header is something a cross-site form cannot set, and the
    app's own client already sends it on every call.
    """

    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Sign in to connect your assistant.")
    return get_current_user(authorization=authorization, ar_session=None, db=db)


def _consent(fn, *args):
    try:
        return fn(*args)
    except assistant_oauth.ConsentError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


@router.get("/assistant/docs", dependencies=[Depends(require_connector)], response_class=PlainTextResponse)
def assistant_connector_docs() -> str:
    """Public integration guide; no account or credentials required."""

    return CONNECTOR_GUIDE.read_text(encoding="utf-8")


@router.get("/assistant/requests/{request_id}", dependencies=[Depends(require_connector)])
def describe_request(request_id: str, db: Session = Depends(get_db)) -> dict:
    # No session needed: it says which assistant is asking, so the page can say
    # so BEFORE the person signs in, and nothing in it belongs to anyone.
    return _consent(assistant_oauth.describe_request, db, request_id)


@router.post("/assistant/requests/{request_id}/approve", dependencies=[Depends(require_connector)])
def approve_request(
    request_id: str,
    user: User = Depends(require_bearer_user),
    db: Session = Depends(get_db),
) -> dict:
    redirect = _consent(assistant_oauth.approve_request, db, request_id, user)
    from app.services import runtime_config

    if runtime_config.adopt_agent_mode(db, updated_by=user.email or ""):
        db.commit()
        runtime_config.reset_cache()
    return {"redirect_url": redirect}


@router.post("/assistant/requests/{request_id}/deny", dependencies=[Depends(require_connector)])
def deny_request(request_id: str, db: Session = Depends(get_db)) -> dict:
    return {"redirect_url": _consent(assistant_oauth.deny_request, db, request_id)}


@router.get("/assistant/connections", dependencies=[Depends(require_connector)])
def list_connections(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    return {
        "connections": assistant_oauth.connections(db, user.id),
        "permissions": list(assistant_oauth.PERMISSIONS),
        # The address a person pastes into their assistant. The browser cannot
        # work it out: it talks to this API through the frontend's proxy.
        "mcp_url": f"{get_settings().public_api_url.rstrip('/')}/mcp",
    }


class ConnectionPermissions(BaseModel):
    permissions: list[str] = Field(default_factory=list)


@router.put("/assistant/connections/{connection_id}/permissions", dependencies=[Depends(require_connector)])
def update_connection_permissions(
    connection_id: str,
    payload: ConnectionPermissions,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    return {"permissions": _consent(assistant_oauth.change_permissions, db, user.id, connection_id, payload.permissions)}


@router.delete("/assistant/connections/{connection_id}", dependencies=[Depends(require_connector)])
def disconnect(
    connection_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:
    if not assistant_oauth.disconnect(db, user.id, connection_id):
        raise HTTPException(status_code=404, detail="No such connection.")
    return {"ok": True}


# ── Download links ───────────────────────────────────────────────────────────


class _Holder:
    def __init__(self, user_id: int):
        self.id = user_id


def download_token(user_id: int, token_version: int, run_id: str, fmt: str) -> str:
    """A link token for ONE file of ONE run, valid for a day.

    The person's token version is inside it, so "sign out everywhere" kills the
    links already pasted into a chat, along with the connector's own tokens.
    """

    return create_purpose_token(
        _Holder(user_id), DOWNLOAD_PURPOSE, DOWNLOAD_HOURS, fingerprint=f"{run_id}|{fmt}|{token_version}"
    )


@router.get("/files/{token}/{filename}", dependencies=[Depends(require_connector)])
@router.get("/files/{token}", dependencies=[Depends(require_connector)])
def download(token: str, filename: str = "", db: Session = Depends(get_db)) -> Response:
    from app.api.agent import _document_name, _pdf_response, _renderable_run, render_run_resume_pdf
    from app.services.resumes.tailoring.rendering.docx_render import render_resume_docx, render_resume_text
    from app.services.resumes.tailoring.rendering.filenames import content_disposition
    from app.services.resumes.download_names import role_part_for_run

    try:
        payload = read_purpose_token(token, DOWNLOAD_PURPOSE)
        run_id, fmt, version = str(payload.get("fp") or "").split("|")
        user = db.get(User, int(payload["sub"]))
    except HTTPException as exc:
        raise HTTPException(status_code=410, detail="This download link has expired. Ask your assistant for a new one.") from exc
    except Exception as exc:
        raise HTTPException(status_code=404, detail="Not Found") from exc
    if user is None or fmt not in FORMATS or int(version) != int(user.token_version or 0):
        raise HTTPException(status_code=410, detail="This download link is no longer valid.")

    # The optional basename helps clients that save by URL. It is only a hint:
    # links issued before a name edit must still work until their token expires.
    if fmt == "pdf":
        pdf, full_name, company = render_run_resume_pdf(db, user, run_id)
        return _pdf_response(pdf, full_name, company, "inline", role_part_for_run(db, user.id, run_id))
    structured, layout, company = _renderable_run(run_id, user, db)
    name = _document_name(structured)
    if fmt == "docx":
        content = render_resume_docx(structured, **layout)
        media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    else:
        content = render_resume_text(
            structured, section_order=layout.get("section_order"), hidden_sections=layout.get("hidden_sections")
        ).encode("utf-8")
        media = "text/plain; charset=utf-8"
    return Response(
        content=content,
        media_type=media,
        headers={
            "Content-Disposition": content_disposition(
                "attachment", name, company, fmt, role_part_for_run(db, user.id, run_id)
            ),
            "Cache-Control": "private, no-store",
        },
    )
