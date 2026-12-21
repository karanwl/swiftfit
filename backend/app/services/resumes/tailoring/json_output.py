"""Provider-enforced output shapes for the resume tailoring graph.

The prompt's example JSON is already the source of truth for each pass. Convert
it into the subset of JSON Schema accepted by OpenAI's strict structured-output
mode, instead of maintaining a second independently drifting field list.
"""

from __future__ import annotations

import json
from typing import Any

from app.services.resumes.tailoring.prompts.prompts import (
    FINAL_RESUME_SCHEMA,
    HEADLINE_AGENT,
    HEADLINE_SCHEMA,
    JOB_INTENT_SCHEMA,
    POSITIONING_AUDIT_SCHEMA,
    POSITIONING_PLAN_SCHEMA,
)


def _schema_for_example(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return {
            "type": "object",
            "properties": {key: _schema_for_example(item) for key, item in value.items()},
            "required": list(value),
            "additionalProperties": False,
        }
    if isinstance(value, list):
        # Bare [] in the prompt contract means a list of textual evidence,
        # bullets, terms, etc.; object lists supply an example item.
        return {"type": "array", "items": _schema_for_example(value[0]) if value else {"type": "string"}}
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    return {"type": "string"}


_TEMPLATES = {
    "job_intent_analyzer": JOB_INTENT_SCHEMA,
    "resume_positioning_planner": POSITIONING_PLAN_SCHEMA,
    "resume_positioning_auditor": POSITIONING_AUDIT_SCHEMA,
    "plan_and_write_tailored_resume": FINAL_RESUME_SCHEMA,
    "resume_polisher": FINAL_RESUME_SCHEMA,
    HEADLINE_AGENT: HEADLINE_SCHEMA,
    "resume_filler": FINAL_RESUME_SCHEMA,
    "resume_writer_repair": FINAL_RESUME_SCHEMA,
    "resume_positioning_repair": FINAL_RESUME_SCHEMA,
    "resume_exact_fit": FINAL_RESUME_SCHEMA,
    "extended_single_shot_writer": FINAL_RESUME_SCHEMA,
    "extended_length_revision": FINAL_RESUME_SCHEMA,
}


def format_for_agent(agent: str) -> dict[str, Any] | None:
    """Return an OpenAI Responses API text.format, if this pass has a contract."""
    template = _TEMPLATES.get(agent)
    if template is None:
        return None
    return {
        "type": "json_schema",
        "name": agent,
        "strict": True,
        "schema": _schema_for_example(json.loads(template)),
    }


_SCHEMA_CACHE: dict[str, dict[str, Any]] = {}


def _schema_for_agent(agent: str) -> dict[str, Any] | None:
    cached = _SCHEMA_CACHE.get(agent)
    if cached is not None:
        return cached
    template = _TEMPLATES.get(agent)
    if template is None:
        return None
    schema = _schema_for_example(json.loads(template))
    _SCHEMA_CACHE[agent] = schema
    return schema


def _matches_schema(value: Any, schema: dict[str, Any]) -> bool:
    schema_type = schema.get("type")
    if schema_type == "object":
        if not isinstance(value, dict):
            return False
        required = schema.get("required", [])
        if any(key not in value for key in required):
            return False
        if schema.get("additionalProperties") is False:
            allowed = set(schema.get("properties", {}))
            if any(key not in allowed for key in value):
                return False
        properties = schema.get("properties", {})
        for key, subschema in properties.items():
            if key in value and not _matches_schema(value[key], subschema):
                return False
        return True
    if schema_type == "array":
        if not isinstance(value, list):
            return False
        items_schema = schema.get("items", {})
        return all(_matches_schema(item, items_schema) for item in value)
    if schema_type == "boolean":
        return isinstance(value, bool)
    if schema_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if schema_type == "string":
        return isinstance(value, str)
    return False


def conforms_to_agent_schema(agent: str, value: Any) -> bool | None:
    """Validate ``value`` against the strict output schema for ``agent``.

    Returns ``None`` when ``agent`` has no output contract (mirroring
    ``format_for_agent``), otherwise ``True``/``False`` for whether ``value``
    conforms to the schema produced by ``_schema_for_example``.
    """
    schema = _schema_for_agent(agent)
    if schema is None:
        return None
    return _matches_schema(value, schema)
