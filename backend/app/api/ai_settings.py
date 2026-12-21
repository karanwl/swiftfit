"""Settings → AI: who does the model work.

TWO MODES. In "agent" mode the person's own AI agent (Claude Code, Claude
Desktop, ChatGPT, a script using the HTTP tool API) does every model step
through SwiftFit's tools, and SwiftFit needs no key at all. In "provider" mode
SwiftFit calls a provider itself, with the person's own key or local model.

SwiftFit ships with no key of its own. Every model call goes to the provider
chosen here, paid for by (or running on) the person using it. This is the one
place that choice is made; the operator-shaped routing table in
`admin_panel.py` stays for anyone who wants per-task control.

Keys are encrypted at rest with the generated `SECRETS_KEY`
(`app/core/secrets.py`) and are never returned once saved.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.db import get_db
from app.models.tables import User
from app.services import runtime_config
from app.services.metering import pricing

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings/ai", tags=["settings"])

#: Shown in this order. `selfhost` is any OpenAI-compatible server: Ollama,
#: LM Studio, llama.cpp, vLLM.
PROVIDERS: tuple[dict[str, Any], ...] = (
    {"id": "anthropic", "label": "Anthropic (Claude)", "key_url": "https://console.anthropic.com/settings/keys"},
    {"id": "openai", "label": "OpenAI", "key_url": "https://platform.openai.com/api-keys"},
    {"id": "openrouter", "label": "OpenRouter", "key_url": "https://openrouter.ai/keys"},
    {"id": "deepseek", "label": "DeepSeek", "key_url": "https://platform.deepseek.com/api_keys"},
    {"id": "groq", "label": "Groq", "key_url": "https://console.groq.com/keys"},
    {"id": "deepinfra", "label": "DeepInfra", "key_url": "https://deepinfra.com/dash/api_keys"},
    {"id": "selfhost", "label": "Local model (Ollama, LM Studio…)", "key_url": ""},
)
PROVIDER_IDS = tuple(p["id"] for p in PROVIDERS)

#: Where the common local servers listen. Offered as a placeholder, never saved
#: on the person's behalf.
LOCAL_BASE_URL_HINT = "http://localhost:11434/v1"


class AiModePayload(BaseModel):
    mode: str


class AiChoicePayload(BaseModel):
    provider: str
    api_key: str | None = Field(default=None, description="Blank keeps the saved key.")
    base_url: str | None = None
    fast_model: str | None = None
    strong_model: str | None = None


def _status(db: Session) -> dict[str, Any]:
    stored = runtime_config.read_settings(db)
    choice = stored.get(runtime_config.AI_CHOICE_KEY) or {}
    ready = pricing.ai_ready()
    provider, model = pricing.route_for("resume_tailoring")
    fast_provider, fast_model = pricing.route_for("resume_parsing")
    mode = runtime_config.ai_mode() or ("provider" if ready else "")
    return {
        "mode": mode,
        "ready": ready,
        "active": (
            {"provider": provider, "strong_model": model, "fast_model": fast_model if fast_provider == provider else ""}
            if ready
            else None
        ),
        "choice": {
            "provider": choice.get("provider") or "",
            "fast_model": choice.get("fast_model") or "",
            "strong_model": choice.get("strong_model") or "",
        },
        "providers": [
            {
                **entry,
                "has_key": bool(pricing.server_key_for(entry["id"])),
                "needs_key": entry["id"] != "selfhost",
                "needs_base_url": entry["id"] in pricing.BASE_URL_REQUIRED_PROVIDERS,
                "base_url": pricing.server_base_url_for(entry["id"]) or "",
                "default_models": pricing.PROVIDER_MODELS.get(entry["id"]) or {},
            }
            for entry in PROVIDERS
        ],
        "local_base_url_hint": LOCAL_BASE_URL_HINT,
    }


@router.get("")
def get_ai_settings(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    return _status(db)


@router.put("")
def put_ai_settings(
    payload: AiChoicePayload, user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:
    provider = payload.provider.strip().lower()
    if provider not in PROVIDER_IDS:
        raise HTTPException(status_code=400, detail=f"Unknown provider: {provider}")

    stored = runtime_config.read_settings(db)
    key = (payload.api_key or "").strip()
    if key:
        keys = dict(stored.get(runtime_config.PROVIDER_KEYS_KEY) or {})
        keys.update(runtime_config.encrypt_provider_keys({provider: key}))
        runtime_config.write_setting(db, runtime_config.PROVIDER_KEYS_KEY, keys, updated_by=user.email)

    if provider in pricing.BASE_URL_REQUIRED_PROVIDERS:
        base_url = (payload.base_url or "").strip().rstrip("/")
        if not base_url:
            raise HTTPException(status_code=400, detail=f"Give your local server's address, such as {LOCAL_BASE_URL_HINT}.")
        if not base_url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="The address must start with http:// or https://.")
        if base_url.endswith("/chat/completions"):
            raise HTTPException(status_code=400, detail="Give the API base (ending in /v1), not the /chat/completions path.")
        urls = dict(stored.get(runtime_config.PROVIDER_BASE_URLS_KEY) or {})
        urls[provider] = base_url
        runtime_config.write_setting(db, runtime_config.PROVIDER_BASE_URLS_KEY, urls, updated_by=user.email)

    defaults = pricing.PROVIDER_MODELS.get(provider) or {}
    fast = (payload.fast_model or "").strip() or defaults.get("fast", "")
    strong = (payload.strong_model or "").strip() or defaults.get("strong", "") or fast
    fast = fast or strong
    if not strong:
        raise HTTPException(status_code=400, detail="Name the model to use, as your provider or local server lists it.")
    if provider != "selfhost" and not key and not pricing.server_key_for(provider):
        raise HTTPException(status_code=400, detail="Paste an API key for this provider.")

    runtime_config.write_setting(
        db,
        runtime_config.AI_CHOICE_KEY,
        {"provider": provider, "fast_model": fast, "strong_model": strong},
        updated_by=user.email,
    )
    runtime_config.write_setting(db, runtime_config.AI_MODE_KEY, "provider", updated_by=user.email)
    db.commit()
    # After the commit, not only inside `write_setting`: a reader that filled
    # the cache between the flush and the commit would otherwise hold the old
    # choice for the cache's lifetime.
    runtime_config.reset_cache()
    logger.info("ai_settings.saved provider=%s fast=%s strong=%s key_changed=%s", provider, fast, strong, bool(key))
    return _status(db)


@router.put("/mode")
def put_ai_mode(payload: AiModePayload, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    """Choose who does the model work. "agent" needs nothing else; "provider"
    is set by saving a provider, so choosing it here only records the intent."""

    mode = payload.mode.strip().lower()
    if mode not in runtime_config.AI_MODES:
        raise HTTPException(status_code=400, detail="Choose 'agent' or 'provider'.")
    runtime_config.write_setting(db, runtime_config.AI_MODE_KEY, mode, updated_by=user.email)
    db.commit()
    runtime_config.reset_cache()
    logger.info("ai_settings.mode mode=%s", mode)
    return _status(db)


@router.delete("/keys/{provider}")
def delete_ai_key(provider: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    provider = provider.strip().lower()
    if provider not in PROVIDER_IDS:
        raise HTTPException(status_code=400, detail=f"Unknown provider: {provider}")
    stored = runtime_config.read_settings(db)
    keys = dict(stored.get(runtime_config.PROVIDER_KEYS_KEY) or {})
    keys.pop(provider, None)
    runtime_config.write_setting(db, runtime_config.PROVIDER_KEYS_KEY, keys, updated_by=user.email)
    db.commit()
    runtime_config.reset_cache()
    return _status(db)


@router.post("/test")
def test_ai_settings(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    """One tiny call through the route tailoring will use, so a wrong key or a
    stopped local server is found here rather than halfway through a run."""

    from app.services.llm import generate_text

    if not pricing.ai_ready():
        return {"ok": False, "message": "No AI provider is set up yet."}
    provider, model = pricing.route_for("resume_tailoring")
    try:
        reply = generate_text(
            provider,
            model,
            "Reply with the single word OK.",
            max_tokens=200,
            base_url=pricing.server_base_url_for(provider),
            reasoning=False,
        )
    except HTTPException as exc:
        return {"ok": False, "provider": provider, "model": model, "message": str(exc.detail)}
    except (httpx.HTTPError, OSError) as exc:
        return {"ok": False, "provider": provider, "model": model, "message": f"Could not reach {provider}: {exc}"}
    except Exception as exc:  # the provider layer raises a variety of errors
        logger.warning("ai_settings.test_failed provider=%s model=%s error=%s", provider, model, exc)
        return {"ok": False, "provider": provider, "model": model, "message": str(exc)[:500]}
    return {"ok": True, "provider": provider, "model": model, "message": (reply or "").strip()[:200]}
