"""Keys for the HTTP tool API (`/api/v1`).

An agent that does not speak MCP (a script, an OpenAI or LangChain agent, n8n)
calls SwiftFit's tools over plain HTTP with one of these keys. A key acts as
the person who created it, limited to the tool permissions chosen at creation:
the same permission names the MCP connector's consent page uses.

The key is `sfk_` followed by 40 random URL-safe characters. Only its SHA-256
is stored, so a lost key cannot be shown again; the person creates a new one.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tables import AgentApiKey, User
from app.services.integrations.assistant_oauth import PERMISSIONS

KEY_PREFIX = "sfk_"
#: Characters of the key Settings shows, so keys can be told apart.
SHOWN_CHARS = 10
MAX_KEYS = 25
#: `last_used_at` is written at most this often, so a busy agent does not turn
#: every call into a write.
LAST_USED_RESOLUTION = timedelta(minutes=1)


class KeyError_(ValueError):
    """A refused key operation, worded for the person."""


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _row(key: AgentApiKey) -> dict[str, Any]:
    return {
        "id": key.id,
        "name": key.name,
        "prefix": key.prefix,
        "permissions": [p for p in PERMISSIONS if p in (key.permissions or [])],
        "created_at": _aware(key.created_at).isoformat() if key.created_at else None,
        "last_used_at": _aware(key.last_used_at).isoformat() if key.last_used_at else None,
    }


def list_keys(db: Session, user_id: int) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(AgentApiKey)
        .where(AgentApiKey.user_id == user_id, AgentApiKey.revoked_at.is_(None))
        .order_by(AgentApiKey.created_at.desc())
    ).all()
    return [_row(row) for row in rows]


def create_key(db: Session, user_id: int, name: str, permissions: list[str] | None = None) -> dict[str, Any]:
    """Create a key and return it ONCE, with its stored description."""

    name = " ".join((name or "").split())[:120]
    if not name:
        raise KeyError_("Give the key a name, such as the agent that will use it.")
    chosen = list(PERMISSIONS) if permissions is None else permissions
    if not chosen:
        raise KeyError_("Choose at least one permission.")
    if len(chosen) != len(set(chosen)) or any(p not in PERMISSIONS for p in chosen):
        raise KeyError_("Choose only the available permissions, without duplicates.")
    if len(list_keys(db, user_id)) >= MAX_KEYS:
        raise KeyError_(f"You have {MAX_KEYS} keys already. Revoke one you no longer use first.")
    key = KEY_PREFIX + secrets.token_urlsafe(30)
    row = AgentApiKey(
        id=uuid.uuid4().hex,
        user_id=user_id,
        name=name,
        prefix=key[: len(KEY_PREFIX) + SHOWN_CHARS],
        token_hash=_hash(key),
        permissions=[p for p in PERMISSIONS if p in chosen],
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {**_row(row), "key": key}


def revoke_key(db: Session, user_id: int, key_id: str) -> None:
    row = db.get(AgentApiKey, key_id)
    if row is None or row.user_id != user_id or row.revoked_at is not None:
        raise KeyError_("No such key.")
    row.revoked_at = _now()
    db.commit()


def authenticate(db: Session, key: str) -> tuple[User, AgentApiKey] | None:
    """The user and key a presented key belongs to, or None."""

    if not key.startswith(KEY_PREFIX):
        return None
    row = db.scalar(select(AgentApiKey).where(AgentApiKey.token_hash == _hash(key)))
    if row is None or row.revoked_at is not None:
        return None
    user = db.get(User, row.user_id)
    if user is None:
        return None
    last = _aware(row.last_used_at)
    if last is None or _now() - last > LAST_USED_RESOLUTION:
        row.last_used_at = _now()
        db.commit()
    return user, row
