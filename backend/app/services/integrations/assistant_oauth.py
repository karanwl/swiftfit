"""The OAuth 2.1 authorization server behind the assistant connector.

WHAT THIS IS. Claude, ChatGPT and other MCP hosts connect to `/mcp` on behalf
of a person. The MCP spec has them find out how to sign in through OAuth
metadata, register themselves (Dynamic Client Registration), send the person to
an authorize URL, and trade the code they get back — with PKCE — for a bearer
token. The SDK (`mcp.server.auth`) implements every one of those HTTP
endpoints and its own checks: PKCE, redirect URI, expiry, scope. This module is
the storage it calls into, and the one step it cannot do: deciding WHO the
person is.

WHO THE PERSON IS IS DECIDED BY THE ORDINARY SIGN-IN. `authorize` sends the
browser to `/connect/assistant` on the SwiftFit site, which signs the person in
(or up) with Google exactly as `/sign-in` does, shows which assistant is asking,
and on approval calls `approve_request` with the person's own session. No second
identity system, no password and no email code exists here, and an account made
this way is an account made any other way.

THE TOKENS ARE NOT SESSIONS. An access token is opaque, lives an hour, and only
reaches `/mcp`; the tools then act as the user through the app's own routes. Only
hashes are stored. `token_version` binds every token to the user's version at
approval, so "sign out everywhere" signs the assistants out too.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from contextlib import AbstractContextManager
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import urlencode

import anyio
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.tables import AssistantClient, AssistantToken, User

logger = logging.getLogger(__name__)

#: OAuth's transport scope stays stable for existing MCP clients. The account
#: owner's finer tool permissions live on the approval family, not in OAuth's
#: client-requested scopes (which a client could ask to widen on refresh).
SCOPE = "swiftfit"
PERMISSIONS = (
    "profile:read", "profile:write", "jobs:read", "jobs:write",
    "resumes:read", "resumes:write", "applications:read", "applications:write",
)


def family_permissions(db: Session, family: str, user_id: int) -> list[str] | None:
    code = db.scalar(select(AssistantToken).where(
        AssistantToken.family == family, AssistantToken.user_id == user_id,
        AssistantToken.kind == "code",
    ).limit(1))
    if code is None or code.revoked_at is not None:
        return None
    # Pre-existing approvals have no permissions field: preserve their access
    # until the owner changes it, rather than silently disabling connections.
    saved = (code.data or {}).get("permissions", list(PERMISSIONS))
    return [permission for permission in PERMISSIONS if permission in saved]


def change_permissions(db: Session, user_id: int, family: str, permissions: list[str]) -> list[str]:
    if len(permissions) != len(set(permissions)) or any(p not in PERMISSIONS for p in permissions):
        raise ConsentError(400, "Choose only the available permissions, without duplicates.")
    code = db.scalar(select(AssistantToken).where(
        AssistantToken.family == family, AssistantToken.user_id == user_id,
        AssistantToken.kind == "code", AssistantToken.revoked_at.is_(None),
    ).limit(1))
    if code is None or not connections_for_family(db, user_id, family):
        raise ConsentError(404, "No such connection.")
    code.data = {**(code.data or {}), "permissions": list(permissions)}
    db.commit()
    return [p for p in PERMISSIONS if p in permissions]


def connections_for_family(db: Session, user_id: int, family: str) -> bool:
    return db.scalar(select(AssistantToken.id).where(
        AssistantToken.family == family, AssistantToken.user_id == user_id,
        AssistantToken.kind == "refresh", AssistantToken.revoked_at.is_(None),
        AssistantToken.used_at.is_(None), AssistantToken.expires_at > _now(),
    ).limit(1)) is not None

REQUEST_TTL = timedelta(minutes=15)
CODE_TTL = timedelta(minutes=5)
ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=60)

#: Visible prefixes, so a leaked token is recognisable in a log or a paste.
ACCESS_PREFIX = "sfa_"
REFRESH_PREFIX = "sfr_"
CODE_PREFIX = "sfc_"

#: How stale `last_used_at` may get before a request rewrites it. Every tool
#: call verifies the token; writing a timestamp on each would put an UPDATE on
#: the hot path for a field only the Settings list reads.
LAST_USED_RESOLUTION = timedelta(minutes=5)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; comparisons here must not explode."""

    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _hash(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def _new_secret(prefix: str) -> str:
    # 256 bits — the SDK asks for at least 160 on a code.
    return prefix + secrets.token_urlsafe(32)


def consent_url(request_id: str) -> str:
    """Where `authorize` sends the person's browser: the SwiftFit site, not this API."""

    base = get_settings().public_base_url.rstrip("/")
    return f"{base}/connect/assistant?{urlencode({'request': request_id})}"


class ConsentError(Exception):
    """A consent-page call that cannot proceed. `status` is the HTTP answer."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# ── Clients ──────────────────────────────────────────────────────────────────


def get_client(db: Session, client_id: str) -> OAuthClientInformationFull | None:
    row = db.get(AssistantClient, client_id)
    if row is None:
        return None
    return OAuthClientInformationFull.model_validate(row.client_info)


def register_client(db: Session, client: OAuthClientInformationFull) -> None:
    db.add(
        AssistantClient(
            client_id=client.client_id,
            client_info=client.model_dump(mode="json", exclude_none=True),
        )
    )
    db.commit()
    logger.info(
        "assistant.client_registered client_id=%s name=%r",
        client.client_id, client.client_name or "",
    )


def client_label(info: dict[str, Any] | None) -> str:
    """The name to show a person for a registered host.

    A host names itself at registration and nothing verifies that name, so the
    consent page shows it beside the address the code will be sent to — which IS
    checked — rather than trusting the name alone.
    """

    info = info or {}
    return str(info.get("client_name") or "").strip()[:120] or "An AI assistant"


# ── The consent round trip ───────────────────────────────────────────────────


def create_request(db: Session, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
    request_id = secrets.token_urlsafe(24)
    db.add(
        AssistantToken(
            id=request_id,
            kind="request",
            token_hash=None,
            family=uuid.uuid4().hex,
            client_id=client.client_id,
            user_id=None,
            scopes=list(params.scopes or [SCOPE]),
            data={
                "redirect_uri": str(params.redirect_uri),
                "redirect_uri_provided_explicitly": bool(params.redirect_uri_provided_explicitly),
                "code_challenge": params.code_challenge,
                "state": params.state,
                "resource": params.resource,
            },
            expires_at=_now() + REQUEST_TTL,
        )
    )
    db.commit()
    return request_id


def _open_request(db: Session, request_id: str) -> AssistantToken:
    row = db.get(AssistantToken, str(request_id or "")[:64])
    if row is None or row.kind != "request":
        raise ConsentError(404, "This sign-in link is not valid. Start connecting again from your assistant.")
    if row.used_at is not None or row.revoked_at is not None:
        raise ConsentError(409, "This sign-in link has already been used. Start connecting again from your assistant.")
    if _aware(row.expires_at) < _now():
        raise ConsentError(410, "This sign-in link has expired. Start connecting again from your assistant.")
    return row


def describe_request(db: Session, request_id: str) -> dict[str, Any]:
    row = _open_request(db, request_id)
    client = db.get(AssistantClient, row.client_id)
    info = client.client_info if client else {}
    redirect = str(row.data.get("redirect_uri") or "")
    from urllib.parse import urlparse

    return {
        "client_name": client_label(info),
        "client_uri": str(info.get("client_uri") or ""),
        # The host the code will be delivered to. This is the part a person can
        # actually check — "claude.ai", "chatgpt.com" — since the name is not.
        "redirect_host": urlparse(redirect).netloc,
        "scopes": list(row.scopes or []),
    }


def approve_request(db: Session, request_id: str, user: User) -> str:
    """Bind a pending request to the signed-in person and return the redirect.

    The returned URL carries a one-use code to the host's registered redirect
    URI. Nothing else ever learns the code, which is why the request id in the
    consent URL can be a plain lookup key.
    """

    row = _open_request(db, request_id)
    code = _new_secret(CODE_PREFIX)
    row.used_at = _now()
    row.user_id = user.id
    db.add(
        AssistantToken(
            id=uuid.uuid4().hex,
            kind="code",
            token_hash=_hash(code),
            family=row.family,
            client_id=row.client_id,
            user_id=user.id,
            scopes=list(row.scopes or [SCOPE]),
            data=dict(row.data or {}),
            token_version=int(user.token_version or 0),
            expires_at=_now() + CODE_TTL,
        )
    )
    db.commit()
    logger.info("assistant.approved user_id=%s client_id=%s", user.id, row.client_id)
    return construct_redirect_uri(str(row.data["redirect_uri"]), code=code, state=row.data.get("state"))


def deny_request(db: Session, request_id: str) -> str:
    row = _open_request(db, request_id)
    row.used_at = _now()
    row.revoked_at = _now()
    db.commit()
    return construct_redirect_uri(
        str(row.data["redirect_uri"]),
        error="access_denied",
        error_description="The person declined to connect SwiftFit.",
        state=row.data.get("state"),
    )


# ── Codes and tokens ─────────────────────────────────────────────────────────


def _by_secret(db: Session, kind: str, plaintext: str) -> AssistantToken | None:
    if not plaintext:
        return None
    row = db.scalar(select(AssistantToken).where(AssistantToken.token_hash == _hash(plaintext)))
    return row if row is not None and row.kind == kind else None


def _revoke_family(db: Session, family: str) -> None:
    db.execute(
        update(AssistantToken)
        .where(AssistantToken.family == family, AssistantToken.revoked_at.is_(None))
        .values(revoked_at=_now())
    )


def load_code(db: Session, client_id: str, code: str) -> AuthorizationCode | None:
    row = _by_secret(db, "code", code)
    if row is None or row.client_id != client_id or row.revoked_at is not None:
        return None
    if row.used_at is not None:
        # A CODE PRESENTED TWICE MEANS SOMEBODY ELSE HAS IT. RFC 6749 §4.1.2:
        # revoke what the first exchange issued, rather than merely refusing.
        _revoke_family(db, row.family)
        db.commit()
        logger.warning("assistant.code_replayed client_id=%s family=%s", client_id, row.family)
        return None
    data = row.data or {}
    return AuthorizationCode(
        code=code,
        scopes=list(row.scopes or []),
        expires_at=_aware(row.expires_at).timestamp(),
        client_id=row.client_id,
        code_challenge=str(data.get("code_challenge") or ""),
        redirect_uri=str(data.get("redirect_uri") or ""),
        redirect_uri_provided_explicitly=bool(data.get("redirect_uri_provided_explicitly")),
        resource=data.get("resource"),
        subject=str(row.user_id),
    )


def _issue(db: Session, parent: AssistantToken, scopes: list[str]) -> OAuthToken:
    access = _new_secret(ACCESS_PREFIX)
    refresh = _new_secret(REFRESH_PREFIX)
    for kind, secret, ttl in (("access", access, ACCESS_TTL), ("refresh", refresh, REFRESH_TTL)):
        db.add(
            AssistantToken(
                id=uuid.uuid4().hex,
                kind=kind,
                token_hash=_hash(secret),
                family=parent.family,
                client_id=parent.client_id,
                user_id=parent.user_id,
                scopes=list(scopes),
                data={"resource": (parent.data or {}).get("resource")},
                token_version=parent.token_version,
                expires_at=_now() + ttl,
            )
        )
    db.commit()
    return OAuthToken(
        access_token=access,
        token_type="Bearer",
        expires_in=int(ACCESS_TTL.total_seconds()),
        refresh_token=refresh,
        scope=" ".join(scopes),
    )


def exchange_code(db: Session, client_id: str, code: str) -> OAuthToken:
    row = _by_secret(db, "code", code)
    if row is None or row.client_id != client_id or row.used_at is not None or row.revoked_at is not None:
        raise TokenError("invalid_grant", "authorization code does not exist")
    row.used_at = _now()
    return _issue(db, row, list(row.scopes or [SCOPE]))


def load_refresh(db: Session, client_id: str, token: str) -> RefreshToken | None:
    row = _by_secret(db, "refresh", token)
    if row is None or row.client_id != client_id or row.revoked_at is not None:
        return None
    if row.used_at is not None:
        # A ROTATED REFRESH TOKEN COMING BACK is the theft signal OAuth 2.1
        # names (§4.3.1): the legitimate host already holds its successor.
        _revoke_family(db, row.family)
        db.commit()
        logger.warning("assistant.refresh_replayed client_id=%s family=%s", client_id, row.family)
        return None
    return RefreshToken(
        token=token,
        client_id=row.client_id,
        scopes=list(row.scopes or []),
        expires_at=int(_aware(row.expires_at).timestamp()),
        subject=str(row.user_id),
    )


def exchange_refresh(db: Session, client_id: str, token: str, scopes: list[str]) -> OAuthToken:
    row = _by_secret(db, "refresh", token)
    if row is None or row.client_id != client_id or row.used_at is not None or row.revoked_at is not None:
        raise TokenError("invalid_grant", "refresh token does not exist")
    user = db.get(User, row.user_id) if row.user_id else None
    if user is None or int(user.token_version or 0) != int(row.token_version or 0):
        _revoke_family(db, row.family)
        db.commit()
        raise TokenError("invalid_grant", "the person has signed out; connect again")
    row.used_at = _now()
    return _issue(db, row, scopes or list(row.scopes or [SCOPE]))


def load_access(db: Session, token: str) -> AccessToken | None:
    row = _by_secret(db, "access", token)
    if row is None or row.revoked_at is not None or _aware(row.expires_at) < _now():
        return None
    user = db.get(User, row.user_id) if row.user_id else None
    if user is None or int(user.token_version or 0) != int(row.token_version or 0):
        return None
    permissions = family_permissions(db, row.family, int(user.id))
    if permissions is None:
        return None
    last = _aware(row.last_used_at)
    if last is None or _now() - last > LAST_USED_RESOLUTION:
        row.last_used_at = _now()
        db.commit()
    return AccessToken(
        token=token,
        client_id=row.client_id,
        scopes=list(row.scopes or []),
        expires_at=int(_aware(row.expires_at).timestamp()),
        resource=(row.data or {}).get("resource"),
        subject=str(row.user_id),
        # Identity fields let tools act as this person; permissions come from
        # the current family grant on every request, never a stale issued token.
        claims={"family": row.family, "email": user.email, "ver": int(user.token_version or 0), "permissions": permissions},
    )


def revoke(db: Session, token: str) -> None:
    for kind in ("access", "refresh"):
        row = _by_secret(db, kind, token)
        if row is not None:
            _revoke_family(db, row.family)
            db.commit()
            return


# ── What Settings shows ──────────────────────────────────────────────────────


def connections(db: Session, user_id: int) -> list[dict[str, Any]]:
    """One row per approval still able to act: the host, when, and last use."""

    rows = db.scalars(
        select(AssistantToken).where(
            AssistantToken.user_id == user_id,
            AssistantToken.kind == "refresh",
            AssistantToken.revoked_at.is_(None),
            AssistantToken.used_at.is_(None),
        )
    ).all()
    families: dict[str, dict[str, Any]] = {}
    for row in rows:
        if _aware(row.expires_at) < _now():
            continue
        client = db.get(AssistantClient, row.client_id)
        families[row.family] = {
            "id": row.family,
            "client_name": client_label(client.client_info if client else {}),
            "permissions": family_permissions(db, row.family, user_id) or [],
        }
    if not families:
        return []
    for row in db.scalars(
        select(AssistantToken).where(AssistantToken.family.in_(list(families)))
    ).all():
        entry = families[row.family]
        created, used = _aware(row.created_at), _aware(row.last_used_at)
        if row.kind == "code" and created:
            entry["connected_at"] = created.isoformat()
        if used and used.isoformat() > str(entry.get("last_used_at") or ""):
            entry["last_used_at"] = used.isoformat()
    return sorted(families.values(), key=lambda item: str(item.get("connected_at") or ""), reverse=True)


def disconnect(db: Session, user_id: int, family: str) -> bool:
    owned = db.scalar(
        select(AssistantToken.id).where(AssistantToken.family == family, AssistantToken.user_id == user_id).limit(1)
    )
    if owned is None:
        return False
    _revoke_family(db, family)
    db.commit()
    logger.info("assistant.disconnected user_id=%s family=%s", user_id, family)
    return True


# ── The SDK's provider protocol ──────────────────────────────────────────────


class SwiftFitOAuthProvider:
    """`OAuthAuthorizationServerProvider`, backed by the functions above.

    Every method is a thin hop onto a worker thread: the SDK calls these from
    the event loop and the database layer is synchronous.
    """

    def __init__(self, open_db: Callable[[], AbstractContextManager[Session]]):
        self._open_db = open_db

    async def _run(self, fn: Callable[..., Any], *args: Any) -> Any:
        def call() -> Any:
            with self._open_db() as db:
                return fn(db, *args)

        return await anyio.to_thread.run_sync(call)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return await self._run(get_client, client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        await self._run(register_client, client_info)

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        request_id = await self._run(create_request, client, params)
        return consent_url(request_id)

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        return await self._run(load_code, client.client_id, authorization_code)

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        return await self._run(exchange_code, client.client_id, authorization_code.code)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        return await self._run(load_refresh, client.client_id, refresh_token)

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        return await self._run(exchange_refresh, client.client_id, refresh_token.token, scopes)

    async def load_access_token(self, token: str) -> AccessToken | None:
        return await self._run(load_access, token)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        await self._run(revoke, token.token)
