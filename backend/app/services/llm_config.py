from __future__ import annotations
import logging
import json
from typing import Any, Iterator
from fastapi import HTTPException
from sqlalchemy.orm import (
    Session,
    defer,
    joinedload,
    lazyload,
    load_only,
    object_session,
    undefer,
)
from app.core.config import get_settings
from app.services.metering.pricing import server_key_for
from app.core.secrets import decrypt_config_secrets, strip_masked_secrets, unmask_config_secrets
from app.models.tables import AgentRun, Application, JobPosting, User, UserSettings
from app.services.llm import STRICT_JSON, extract_json, generate_text, resolve_llm_options

logger = logging.getLogger(__name__)

SENSITIVE_EMPTY_CONFIG_KEYS = {"apiKey", "baseUrl"}

JSON_REPAIR_PREVIEW_CHARS = 24000

def trace_debug(message: str, *args: Any) -> None:

    settings = get_settings()
    if settings.debug_agent_trace:
        logger.info("[trace] " + message, *args)
    else:
        logger.debug(message, *args)

def clean_llm_config(config: dict[str, Any] | None) -> dict[str, Any]:

    stripped = strip_masked_secrets(config)
    return {
        key: value
        for key, value in stripped.items()
        if not (key in SENSITIVE_EMPTY_CONFIG_KEYS and value == "")
    }

def merged_llm_config(db: Session, user_id: int, request_config: dict[str, Any] | None = None) -> dict[str, Any]:

    settings = db.get(UserSettings, user_id)
    saved = settings.llm_config if settings and isinstance(settings.llm_config, dict) else {}
    saved_plain = decrypt_config_secrets(saved)
    incoming = unmask_config_secrets(request_config, saved_plain)
    return _strip_job_search_config({**saved_plain, **clean_llm_config(incoming)})

_USER_JOB_SEARCH_KEYS = (
    "jobSearchEndpoint",
    "job_search_endpoint",
    "jobSearchDefaults",
    "job_search_defaults",
)

def _strip_job_search_config(config: dict[str, Any]) -> dict[str, Any]:

    return {key: value for key, value in config.items() if key not in _USER_JOB_SEARCH_KEYS}

def call_json(
    agent: str,
    prompt: str = "",
    config: dict[str, Any] | None = None,
    max_tokens: int = 30000,
    task: str = "",
    stable_prefix: str | None = None,
    variable_suffix: str | None = None,
    cache_key: str | None = None,
) -> dict[str, Any]:

    opts = resolve_llm_options(config, task)
    full_prompt = (stable_prefix or "") + (variable_suffix or "") if stable_prefix is not None else prompt
    trace_debug(
        "llm.call_json agent=%s provider=%s model=%s prompt_chars=%s max_tokens=%s",
        agent,
        opts["provider"],
        opts["model"],
        len(full_prompt or ""),
        max_tokens,
    )
    raw = generate_text(
        provider=opts["provider"],
        model=opts["model"],
        message=full_prompt,
        max_tokens=max_tokens,
        api_key=opts["api_key"],
        base_url=opts["base_url"],
        system_message=f"You are {agent}, a specialist in an agentic career assistant. {STRICT_JSON}",
        stable_prefix=stable_prefix,
        variable_suffix=variable_suffix,
        cache_key=cache_key,
        json_mode=True,
        reasoning=opts["reasoning"],
    )
    try:
        parsed = extract_json(raw)
    except json.JSONDecodeError as exc:
        logger.warning(
            "llm.call_json.invalid_json agent=%s provider=%s model=%s raw_chars=%s error=%s",
            agent,
            opts["provider"],
            opts["model"],
            len(raw or ""),
            exc,
        )
        repair_prompt = f"""{STRICT_JSON}
Your previous response for this task was invalid JSON.
Re-answer the original task as one valid JSON value only.
Keep the result compact, escape quotes inside strings, and close every object and array.

Original task:
{full_prompt}

Invalid previous response:
{str(raw or "")[:JSON_REPAIR_PREVIEW_CHARS]}"""
        repair_raw = generate_text(
            provider=opts["provider"],
            model=opts["model"],
            message=repair_prompt,
            max_tokens=max(max_tokens, 30000),
            api_key=opts["api_key"],
            base_url=opts["base_url"],
            system_message=f"You are {agent}, a specialist in repairing malformed JSON output. {STRICT_JSON}",
            json_mode=True,
            reasoning=opts["reasoning"],
        )
        try:
            parsed = extract_json(repair_raw)
        except json.JSONDecodeError as repair_exc:
            logger.warning(
                "llm.call_json.repair_failed agent=%s provider=%s model=%s raw_chars=%s repair_chars=%s error=%s",
                agent,
                opts["provider"],
                opts["model"],
                len(raw or ""),
                len(repair_raw or ""),
                repair_exc,
            )
            raise HTTPException(
                status_code=502,
                detail=(
                    "The AI returned malformed JSON while parsing the resume, and the automatic repair failed. "
                    "The resume text was received correctly; please try again."
                ),
            ) from repair_exc
    trace_debug(
        "llm.call_json.done agent=%s raw_chars=%s parsed_type=%s parsed_keys=%s",
        agent,
        len(raw or ""),
        type(parsed).__name__,
        sorted(parsed.keys()) if isinstance(parsed, dict) else "",
    )
    return parsed if isinstance(parsed, dict) else {"items": parsed}


