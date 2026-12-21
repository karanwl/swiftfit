

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from app.core.secrets import decrypt_secret, encrypt_secret
from app.models.tables import AdminSetting

logger = logging.getLogger(__name__)

ROUTES_KEY = "llm_routes"
PROVIDER_KEYS_KEY = "provider_keys"
PROVIDER_BASE_URLS_KEY = "provider_base_urls"
DEFAULT_ROUTE_KEY = "llm_default_route"
#: The person's own pick in Settings → AI provider: one provider, a fast model
#: for small jobs and a strong one for writing. {provider, fast_model, strong_model}
AI_CHOICE_KEY = "ai_choice"
#: "agent" when the person's own AI agent does the model work (over MCP or the
#: HTTP tool API) and SwiftFit needs no key; "provider" when SwiftFit calls the
#: provider in `ai_choice`. Unset on a fresh install.
AI_MODE_KEY = "ai_mode"
AI_MODES = ("agent", "provider")


EMBEDDINGS_KEY_SLOT = "embeddings"


CACHE_TTL_SECONDS = 30

_cache: dict[str, Any] = {}
_cache_expires_at: float = 0.0
_lock = threading.Lock()
_load_lock = threading.Lock()


def reset_cache() -> None:

    global _cache_expires_at
    with _lock:
        _cache.clear()
        _cache_expires_at = 0.0


def _load() -> dict[str, Any]:

    global _cache_expires_at
    now = time.monotonic()
    with _lock:
        if now < _cache_expires_at:
            return dict(_cache)
    with _load_lock:
        now = time.monotonic()
        with _lock:
            if now < _cache_expires_at:
                return dict(_cache)
        return _load_uncached()


def _load_uncached() -> dict[str, Any]:

    global _cache_expires_at
    loaded: dict[str, Any] = {}
    try:
        from app.db import SessionLocal

        db = SessionLocal()
        try:
            for row in db.query(AdminSetting).all():
                loaded[row.key] = row.value or {}
        finally:
            db.close()
    except Exception:
        logger.exception("runtime_config.load_failed")
        loaded = {}
    with _lock:
        _cache.clear()
        _cache.update(loaded)
        _cache_expires_at = time.monotonic() + CACHE_TTL_SECONDS
    return dict(loaded)


def route_override(tier: str, task: str) -> tuple[str, str] | None:

    routes = _load().get(ROUTES_KEY) or {}
    tier_routes = routes.get(tier) if isinstance(routes.get(tier), dict) else {}
    entry = tier_routes.get(task) or tier_routes.get("_default")
    if not isinstance(entry, dict):
        return None
    provider = str(entry.get("provider") or "").strip()
    model = str(entry.get("model") or "").strip()
    return (provider, model) if provider and model else None


def default_route_override() -> tuple[str, str] | None:

    entry = _load().get(DEFAULT_ROUTE_KEY) or {}
    if not isinstance(entry, dict):
        return None
    provider = str(entry.get("provider") or "").strip()
    model = str(entry.get("model") or "").strip()
    return (provider, model) if provider and model else None


def ai_choice() -> dict[str, str] | None:

    entry = _load().get(AI_CHOICE_KEY) or {}
    if not isinstance(entry, dict):
        return None
    provider = str(entry.get("provider") or "").strip().lower()
    fast = str(entry.get("fast_model") or "").strip()
    strong = str(entry.get("strong_model") or "").strip() or fast
    if not provider or not (fast or strong):
        return None
    return {"provider": provider, "fast_model": fast or strong, "strong_model": strong}


def ai_mode() -> str:
    """The person's choice of who does the model work: "agent", "provider" or ""."""

    mode = str(_load().get(AI_MODE_KEY) or "").strip().lower()
    return mode if mode in AI_MODES else ""


def adopt_agent_mode(db, *, updated_by: str) -> bool:
    """Connecting an agent answers "who does the model work?" when nobody has.

    Called when the person approves an MCP connection or creates an API key.
    Leaves an explicit choice, or a working provider, alone. The caller commits.
    """

    from app.services.metering.pricing import ai_ready

    if ai_mode() or ai_ready():
        return False
    write_setting(db, AI_MODE_KEY, "agent", updated_by=updated_by)
    return True


def default_reasoning_override() -> bool | None:

    entry = _load().get(DEFAULT_ROUTE_KEY) or {}
    if not isinstance(entry, dict) or entry.get("reasoning") is None:
        return None
    return bool(entry.get("reasoning"))


def reasoning_override(tier: str, task: str) -> bool | None:

    routes = _load().get(ROUTES_KEY) or {}
    tier_routes = routes.get(tier) if isinstance(routes.get(tier), dict) else {}
    entry = tier_routes.get(task) or tier_routes.get("_default")
    if not isinstance(entry, dict) or entry.get("reasoning") is None:
        return None
    return bool(entry.get("reasoning"))


def api_key_override(provider: str) -> str | None:

    keys = _load().get(PROVIDER_KEYS_KEY) or {}
    stored = keys.get((provider or "").lower())
    if not stored:
        return None
    try:
        return decrypt_secret(str(stored)) or None
    except Exception:
        logger.exception("runtime_config.key_decrypt_failed provider=%s", provider)
        return None




def base_url_override(provider: str) -> str | None:

    urls = _load().get(PROVIDER_BASE_URLS_KEY) or {}
    stored = urls.get((provider or "").lower())
    return str(stored).strip() or None if stored else None




def read_settings(db) -> dict[str, Any]:

    return {row.key: (row.value or {}) for row in db.query(AdminSetting).all()}


def write_setting(db, key: str, value: dict[str, Any], *, updated_by: str) -> AdminSetting:

    row = db.get(AdminSetting, key)
    if row is None:
        row = AdminSetting(key=key, value=value, updated_by=updated_by)
        db.add(row)
    else:
        row.value = value
        row.updated_by = updated_by
    db.flush()
    reset_cache()
    return row


def encrypt_provider_keys(keys: dict[str, str]) -> dict[str, str]:

    out: dict[str, str] = {}
    for provider, value in (keys or {}).items():
        text = str(value or "").strip()
        if text:
            out[provider.lower()] = encrypt_secret(text)
    return out
