"""Stateless, account-bound confirmation for a coordinated onboarding update.

The preview token contains only hashes, not a resume or role description. A
second request must carry the same changes and the account must still match
what the person reviewed; otherwise the agent must show a new preview.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time
from typing import Any

from fastapi import HTTPException

from app.core.config import get_settings

PREVIEW_SECONDS = 15 * 60


def digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


SETUP_PURPOSE = "onboarding-review"
_SETUP_STALE = "The setup preview changed or expired. Review it again before saving."


def sign_preview(user_id: int, changes: Any, state: Any, *, purpose: str = SETUP_PURPOSE) -> str:
    """`purpose` is in the MAC, so a token for one kind of preview cannot be
    replayed against another kind's apply route."""

    data = {"user": user_id, "changes": digest(changes), "state": digest(state),
            "expires": int(time.time()) + PREVIEW_SECONDS}
    body = _encode(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    mac = hmac.new(get_settings().auth_secret.encode("utf-8"),
                   (purpose + ":" + body).encode("ascii"), hashlib.sha256).digest()
    return body + "." + _encode(mac)


def verify_preview(token: str, user_id: int, changes: Any, state: Any, *,
                   purpose: str = SETUP_PURPOSE, stale_detail: str = _SETUP_STALE) -> None:
    try:
        if len(token) > 1024:
            raise ValueError("token too long")
        body, mac = token.split(".", 1)
        expected = hmac.new(get_settings().auth_secret.encode("utf-8"),
                            (purpose + ":" + body).encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(mac, _encode(expected)):
            raise ValueError("invalid signature")
        data = json.loads(_decode(body))
        if (data.get("user") != user_id or data.get("changes") != digest(changes)
                or data.get("state") != digest(state) or int(data.get("expires", 0)) < time.time()):
            raise ValueError("outdated preview")
    except (ValueError, TypeError, KeyError, UnicodeDecodeError, binascii.Error) as exc:
        raise HTTPException(status_code=409, detail=stale_detail) from exc
