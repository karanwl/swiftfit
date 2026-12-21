

from __future__ import annotations

import base64
import hashlib
import logging
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings

logger = logging.getLogger(__name__)

ENC_PREFIX = "enc:v1:"

MASK_SENTINEL = "__saved__"

_SECRET_KEY_NAMES = {"apikey", "embeddingsapikey"}
_SECRET_CONTAINER_NAMES = {"apikeys"}


def _is_secret_key(key: str) -> bool:
    return key.strip().lower() in _SECRET_KEY_NAMES


def _is_secret_container(key: str) -> bool:

    return key.strip().lower() in _SECRET_CONTAINER_NAMES


def _fernet() -> Fernet:
    settings = get_settings()
    raw = (getattr(settings, "secrets_key", "") or "").strip()
    if raw:
        try:
            return Fernet(raw.encode("ascii"))
        except (ValueError, TypeError):
            pass
        material = raw
    else:
        material = settings.auth_secret
    digest = hashlib.sha256(f"agentic-resume.llm-config.v1:{material}".encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(value: str) -> str:

    if not value or not isinstance(value, str):
        return value
    if value.startswith(ENC_PREFIX) or value == MASK_SENTINEL:
        return value
    return ENC_PREFIX + _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(value: str) -> str:

    if not value or not isinstance(value, str):
        return value
    if not value.startswith(ENC_PREFIX):
        return value
    token = value[len(ENC_PREFIX) :].encode("ascii", errors="ignore")
    try:
        return _fernet().decrypt(token).decode("utf-8")
    except (InvalidToken, ValueError):
        logger.warning("secrets.decrypt_failed reason=unopenable_token")
        return ""


def _walk(config: Any, transform, *, in_container: bool = False) -> Any:

    if isinstance(config, dict):
        out: dict[str, Any] = {}
        for key, value in config.items():
            if _is_secret_key(key) and isinstance(value, str):
                out[key] = transform(value)
            elif _is_secret_container(key) and isinstance(value, dict):
                out[key] = _walk(value, transform, in_container=True)
            elif in_container and isinstance(value, str):
                out[key] = transform(value)
            else:
                out[key] = _walk(value, transform)
        return out
    if isinstance(config, list):
        return [_walk(item, transform) for item in config]
    return config


def encrypt_config_secrets(config: dict[str, Any] | None) -> dict[str, Any]:

    return _walk(dict(config or {}), encrypt_secret)


def decrypt_config_secrets(config: dict[str, Any] | None) -> dict[str, Any]:

    return _walk(dict(config or {}), decrypt_secret)


def mask_config_secrets(config: dict[str, Any] | None) -> dict[str, Any]:

    return _walk(dict(config or {}), lambda value: MASK_SENTINEL if value else "")


def strip_masked_secrets(config: dict[str, Any] | None) -> dict[str, Any]:


    def drop(node: Any, *, in_container: bool = False) -> Any:
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            for key, value in node.items():
                is_secret = _is_secret_key(key) or (in_container and isinstance(value, str))
                if is_secret and value == MASK_SENTINEL:
                    continue
                if _is_secret_container(key) and isinstance(value, dict):
                    out[key] = drop(value, in_container=True)
                else:
                    out[key] = drop(value)
            return out
        if isinstance(node, list):
            return [drop(item) for item in node]
        return node

    return drop(dict(config or {}))


def unmask_config_secrets(incoming: dict[str, Any] | None, stored: dict[str, Any] | None) -> dict[str, Any]:

    stored = stored or {}

    def resolve(node: Any, saved: Any, *, in_container: bool = False) -> Any:
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            saved_dict = saved if isinstance(saved, dict) else {}
            for key, value in node.items():
                saved_value = saved_dict.get(key)
                if (_is_secret_key(key) or in_container) and isinstance(value, str):
                    out[key] = saved_value if value == MASK_SENTINEL else value
                elif _is_secret_container(key) and isinstance(value, dict):
                    out[key] = resolve(value, saved_value, in_container=True)
                else:
                    out[key] = resolve(value, saved_value)
            return out
        if isinstance(node, list):
            return [resolve(item, None) for item in node]
        return node

    resolved = resolve(dict(incoming or {}), stored)
    return {key: value for key, value in resolved.items() if value is not None}
