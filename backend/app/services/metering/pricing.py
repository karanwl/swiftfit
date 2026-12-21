

from __future__ import annotations

from typing import Any

from app.core.config import get_settings
from app.services import runtime_config

TIER_STANDARD = "standard"
TIER_PRO = "pro"
TIERS = (TIER_STANDARD, TIER_PRO)
DEFAULT_TIER = TIER_STANDARD


_HAIKU = ("anthropic", "claude-haiku-4-5-20251001")
_SONNET = ("anthropic", "claude-sonnet-5")
_OPUS = ("anthropic", "claude-opus-5")

TIER_ROUTES: dict[str, dict[str, tuple[str, str]]] = {
    TIER_STANDARD: {
        "_default": _HAIKU,
        "job_fit": _HAIKU,
        "query_expansion": _HAIKU,
        # LEGACY KEY, LIVE CALLER. It no longer names an LLM reranker — the Jev
        # reranker replaced that — but `jev_rerank.generate_evidence_profile`
        # still resolves its one call per candidate through it, and the live
        # Admin Console route override is keyed on this name. Rename only with
        # the operator override re-pointed in the same change.
        "job_rerank": _HAIKU,
        "resume_parsing": _HAIKU,
        "resume_tailoring": _SONNET,
        "resume_revision": _SONNET,
        "career_suggestions": _HAIKU,
        "interview_prep": _SONNET,
        # An application answer is a claim the candidate signs their name to,
        # and the failure mode of the cheap model here is not a clumsy
        # sentence — it is an invented employer or a number lifted out of the
        # posting. The strong model on both tiers, for a handful of short
        # answers per application.
        "application_answers": _SONNET,
    },
    TIER_PRO: {
        "_default": _SONNET,
        "job_fit": _HAIKU,
        "query_expansion": _HAIKU,
        # See the standard tier: legacy key, still read by the Jev evidence
        # profile and by the live Admin route override.
        "job_rerank": _SONNET,
        "resume_parsing": _HAIKU,
        "resume_tailoring": _OPUS,
        "resume_revision": _SONNET,
        "career_suggestions": _SONNET,
        "interview_prep": _OPUS,
        "application_answers": _SONNET,
    },
}


#: What a provider runs when the person gave its key and named no model. Only
#: providers with a well-known catalogue are listed; DeepInfra and a local
#: server need a model chosen in Settings.
PROVIDER_MODELS: dict[str, dict[str, str]] = {
    "anthropic": {"fast": _HAIKU[1], "strong": _SONNET[1]},
    "openai": {"fast": "gpt-5-mini", "strong": "gpt-5"},
    "openrouter": {"fast": "anthropic/claude-haiku-4.5", "strong": "anthropic/claude-sonnet-5"},
    "deepseek": {"fast": "deepseek-chat", "strong": "deepseek-chat"},
    "groq": {"fast": "llama-3.3-70b-versatile", "strong": "llama-3.3-70b-versatile"},
}

#: Tasks whose output the person reads and signs: these get the strong model.
STRONG_TASKS = frozenset({"resume_tailoring", "resume_revision", "interview_prep", "application_answers"})

PROVIDER_PREFERENCE = ("anthropic", "openai", "openrouter", "deepseek", "groq")


def model_for(provider: str, task: str) -> str | None:
    models = PROVIDER_MODELS.get(provider)
    if not models:
        return None
    return models["strong" if task in STRONG_TASKS else "fast"]


def normalize_tier(tier: Any) -> str:
    value = str(tier or "").strip().lower()
    return value if value in TIERS else DEFAULT_TIER


def route_for(task: str, tier: str = DEFAULT_TIER) -> tuple[str, str]:

    normalized_tier = normalize_tier(tier)
    override = runtime_config.route_override(normalized_tier, task or "_default")
    if override and server_route_usable(override[0]):
        return override
    choice = runtime_config.ai_choice()
    if choice and server_route_usable(choice["provider"]):
        model = choice["strong_model"] if task in STRONG_TASKS else choice["fast_model"]
        return choice["provider"], model
    global_default = runtime_config.default_route_override()
    if global_default and server_route_usable(global_default[0]):
        return global_default
    routes = TIER_ROUTES.get(normalized_tier) or TIER_ROUTES[DEFAULT_TIER]
    provider, model = routes.get(task or "", routes["_default"])
    if server_route_usable(provider):
        return provider, model
    settings = get_settings()
    if server_route_usable(settings.default_provider):
        return settings.default_provider, settings.default_model
    # ANY KEY THE PERSON GAVE IS ENOUGH. Someone who pasted only an OpenAI key
    # should not need to also learn the routing table.
    for name in PROVIDER_PREFERENCE:
        if server_route_usable(name):
            return name, model_for(name, task) or settings.default_model
    return settings.default_provider, settings.default_model


def ai_ready() -> bool:
    """Whether a tailoring run could reach a model right now."""

    provider, model = route_for("resume_tailoring")
    return bool(model) and server_route_usable(provider)


TASK_REASONING_DEFAULTS: dict[str, bool] = {
    "job_rerank": False,
    # Tailoring asks for a large, strict JSON document. Reasoning-capable
    # providers can spend the entire output allowance on hidden thinking and
    # return an empty answer; DeepSeek Flash did exactly that in production.
    # An operator can still opt a route into reasoning explicitly.
    "resume_tailoring": False,
}


def reasoning_for(task: str, tier: str = DEFAULT_TIER) -> bool | None:

    task_choice = runtime_config.reasoning_override(
        normalize_tier(tier), task or "_default"
    )
    if task_choice is not None:
        return task_choice
    global_choice = runtime_config.default_reasoning_override()
    if global_choice is not None:
        return global_choice
    return TASK_REASONING_DEFAULTS.get(task or "")


def server_key_for(provider: str) -> str | None:

    override = runtime_config.api_key_override(provider)
    if override:
        return override
    settings = get_settings()
    return {
        "anthropic": settings.anthropic_api_key,
        "openai": settings.openai_api_key,
        "groq": settings.groq_api_key,
        "openrouter": settings.openrouter_api_key,
        "deepseek": settings.deepseek_api_key,
        "deepinfra": settings.deepinfra_api_key,
        "selfhost": settings.selfhost_api_key,
        "cloudflare": settings.cloudflare_api_token,
    }.get((provider or "").lower())


BASE_URL_REQUIRED_PROVIDERS = ("selfhost",)


def server_base_url_for(provider: str) -> str | None:

    name = (provider or "").lower()
    override = runtime_config.base_url_override(name)
    if override:
        return override
    if name == "selfhost":
        return (get_settings().selfhost_base_url or "").strip() or None
    return None


def server_route_usable(provider: str) -> bool:

    name = (provider or "").lower()
    if name in BASE_URL_REQUIRED_PROVIDERS:
        # A local server (Ollama, LM Studio) usually takes no key at all; its
        # address is what makes it reachable.
        return bool(server_base_url_for(name))
    return bool(server_key_for(name))


