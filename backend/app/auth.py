from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Cookie, Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db import get_db
from app.models.tables import User
from app.services.metering.usage import bind_usage_owner


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 260_000)
    return f"pbkdf2_sha256${salt}${digest.hex()}"


def verify_password(password: str, password_hash: str) -> bool:
    try:
        algorithm, salt, expected = password_hash.split("$", 2)
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 260_000).hex()
    return hmac.compare_digest(digest, expected)


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


def create_token(user: User) -> str:

    settings = get_settings()
    payload = {
        "sub": str(user.id),
        "email": user.email,
        # `getattr` so the mint side reads a missing version exactly the way
        # `get_current_user` reads a missing claim: as 0. The two have to agree,
        # and this direction fails closed — a token minted at 0 for an account
        # actually at 3 is refused, never accepted.
        "ver": int(getattr(user, "token_version", 0) or 0),
        "exp": int((datetime.now(timezone.utc) + timedelta(hours=settings.auth_token_hours)).timestamp()),
    }
    body = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(settings.auth_secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return body + "." + _b64encode(signature)


def read_token(token: str) -> dict:

    settings = get_settings()
    try:
        body, signature = token.split(".", 1)
        expected = hmac.new(settings.auth_secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64encode(expected), signature):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
        payload = json.loads(_b64decode(body))
        if not isinstance(payload, dict):
            raise ValueError("token payload is not an object")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token") from exc
    if int(payload.get("exp", 0)) < int(datetime.now(timezone.utc).timestamp()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token expired")
    return payload


def read_session_token(token: str) -> dict:

    payload = read_token(token)
    if payload.get("purpose"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token"
        )
    return payload


VERIFY_EMAIL_PURPOSE = "verify_email"
RESET_PASSWORD_PURPOSE = "reset_password"


def create_purpose_token(user: User, purpose: str, hours: int, fingerprint: str = "") -> str:

    settings = get_settings()
    payload = {
        "sub": str(user.id),
        "purpose": purpose,
        "fp": fingerprint,
        "exp": int((datetime.now(timezone.utc) + timedelta(hours=hours)).timestamp()),
    }
    body = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(settings.auth_secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return body + "." + _b64encode(signature)


def read_purpose_token(token: str, expected_purpose: str) -> dict:

    payload = read_token(token)
    if payload.get("purpose") != expected_purpose:
        raise HTTPException(status_code=400, detail="This link is not valid for that action.")
    return payload


def password_fingerprint(user: User) -> str:

    return hashlib.sha256((user.password_hash or "").encode("utf-8")).hexdigest()[:16]


#: The one account a local install has. Created at startup (and on first use).
LOCAL_EMAIL = "local@localhost"


def ensure_local_user(db: Session) -> User:
    """The local account, created if this is a fresh data folder.

    A database carried over from elsewhere may hold other users (a restored
    export, a test); the local account is always the one with LOCAL_EMAIL."""

    user = db.scalars(select(User).where(User.email == LOCAL_EMAIL).limit(1)).first()
    if user is None:
        user = User(email=LOCAL_EMAIL, password_hash="", email_verified=True)
        db.add(user)
        try:
            db.commit()
        except IntegrityError:  # two first requests at once; the other one won
            db.rollback()
            return db.scalars(select(User).where(User.email == LOCAL_EMAIL).limit(1)).one()
        db.refresh(user)
    return user


def _user_from_token(token: str, db: Session) -> User:
    payload = read_session_token(token)
    user = db.get(User, int(payload["sub"]))
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    if int(payload.get("ver", 0)) != int(user.token_version or 0):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Session ended. Please sign in again."
        )
    return user


def get_current_user(
    authorization: str | None = Header(default=None),
    ar_session: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> User:
    """The caller's account.

    NO TOKEN MEANS THE LOCAL ACCOUNT. There is no sign-in on a local install;
    what keeps strangers out is that the server answers only to localhost and
    refuses cross-site writes (app/core/local_guard.py). A token, when one is
    sent, is still checked in full: the assistant connector and the test suite
    use them, and a bad one is an error, not a fallback to the local account.
    """

    if authorization and authorization.lower().startswith("bearer"):
        # A caller that sends a bearer header means to be someone in
        # particular; an empty or broken one is refused, never local.
        token = authorization.split(" ", 1)[1].strip() if " " in authorization else ""
        if not token:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
        user = _user_from_token(token, db)
    elif ar_session:
        user = _user_from_token(ar_session, db)
    else:
        user = ensure_local_user(db)
    bind_usage_owner(user.id)
    return user


def get_optional_user(
    authorization: str | None = Header(default=None),
    ar_session: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> User | None:

    try:
        return get_current_user(authorization=authorization, ar_session=ar_session, db=db)
    except HTTPException:
        return None


def require_verified_user(user: User = Depends(get_current_user)) -> User:
    """Kept as a name for the routes that used it; every local account is verified."""

    return user


def revoke_sessions(db: Session, user: User) -> int:

    user.token_version = int(user.token_version or 0) + 1
    return user.token_version


def admin_emails() -> set[str]:

    raw = (get_settings().admin_emails or "").replace(";", ",")
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def is_admin(user: User) -> bool:
    """The local account configures its own providers and models."""

    email = (user.email or "").strip().lower()
    return email == LOCAL_EMAIL or email in admin_emails()


def require_admin(user: User = Depends(get_current_user)) -> User:

    if not is_admin(user):
        raise HTTPException(status_code=404, detail="Not found")
    return user
