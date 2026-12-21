"""The provider's grammar should match the human-readable tailoring schemas."""

import json
from unittest.mock import patch

import pytest

from app.services.resumes.tailoring import pipeline
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.json_output import format_for_agent
from app.services.resumes.tailoring.prompts.prompts import FINAL_RESUME_SCHEMA, JOB_INTENT_SCHEMA, POSITIONING_PLAN_SCHEMA
from app.services.resumes.tailoring.stages import findings
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring.stages import planning
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill


@pytest.mark.parametrize("agent,example", [
    ("job_intent_analyzer", JOB_INTENT_SCHEMA),
    ("resume_positioning_planner", POSITIONING_PLAN_SCHEMA),
    ("resume_filler", FINAL_RESUME_SCHEMA),
    ("resume_polisher", FINAL_RESUME_SCHEMA),
    ("plan_and_write_tailored_resume", FINAL_RESUME_SCHEMA),
])
def test_strict_format_requires_every_documented_field(agent, example):
    output = format_for_agent(agent)
    assert output["type"] == "json_schema"
    assert output["strict"] is True

    def compare(value, schema):
        if isinstance(value, dict):
            assert schema["type"] == "object"
            assert schema["required"] == list(value)
            assert schema["additionalProperties"] is False
            for key, item in value.items():
                compare(item, schema["properties"][key])
        elif isinstance(value, list):
            assert schema["type"] == "array"
            if value:
                compare(value[0], schema["items"])
        else:
            assert schema["type"] in ("string", "boolean", "integer")

    compare(json.loads(example), output["schema"])


def test_unknown_pass_keeps_existing_json_mode():
    assert format_for_agent("resume_schema_repair") is None


def test_tailoring_first_call_and_repair_both_request_strict_schema():
    runtime = pipeline.WorkflowRuntime(run_id="run-1", user_id=1, provider="openai", model="gpt-6-luna", llm_config={})
    runtime.event = lambda *args, **kwargs: None
    runtime._options_for_agent = lambda agent: {
        "provider": "openai", "model": "gpt-6-luna", "api_key": "test",
        "base_url": None, "reasoning": False,
    }
    calls = []

    def fake_generate_text(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return '{"positioning":{}}\n{"resume":'
        return '{"positioning":{},"resume":{}}'

    with (patch.object(pipeline, "_is_cancelled", return_value=False), patch.object(fill, "_is_cancelled", return_value=False), patch.object(lint, "_is_cancelled", return_value=False), patch.object(planning, "_is_cancelled", return_value=False), patch.object(evidence, "_is_cancelled", return_value=False), patch.object(findings, "_is_cancelled", return_value=False), patch.object(layout, "_is_cancelled", return_value=False),
          patch.object(pipeline.run_checkpoint, "load", return_value=None),
          patch.object(pipeline.run_checkpoint, "save"),
          patch.object(pipeline, "generate_text", side_effect=fake_generate_text), patch.object(layout, "generate_text", side_effect=fake_generate_text)):
        runtime.call_json_cached("resume_filler", "task", "\ndraft_resume:\n{}")
    assert len(calls) == 2
    assert all(call["json_schema"]["strict"] is True for call in calls)
    assert all(call["json_schema"]["schema"]["required"] == ["positioning", "resume"] for call in calls)
    assert calls[0]["variable_suffix"].endswith("Do not include alternatives, commentary, markdown, a second JSON object, or text after the final brace.")
    assert calls[1]["max_tokens"] == 30000
