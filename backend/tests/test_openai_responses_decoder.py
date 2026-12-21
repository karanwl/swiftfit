"""The Responses constrained decoder leaks on the Luna line; route schema calls away.

The bug is upstream and still open: `/v1/responses` with `text.format` carrying a
strict `json_schema` intermittently appends degenerate tokens (foreign scripts, or
the model's own reasoning) inside a value or after the closing brace while
`status` stays `completed`. The same call through Chat Completions is clean for
the reporter, so schema-bound calls on those families use it.
"""

from __future__ import annotations

import json
from unittest.mock import patch

from app.services.resumes.tailoring.json_output import format_for_agent
from app.services.llm import generate_text
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.stages import findings
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring.stages import planning
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill

SCHEMA = format_for_agent("plan_and_write_tailored_resume")


def _call(
    model: str,
    *,
    reasoning: bool = False,
    json_schema: dict | None = SCHEMA,
    json_mode: bool = True,
    response: dict | None = None,
):
    seen: dict = {}

    def fake_post_json(url, *, headers=None, payload=None):
        seen["url"] = url
        seen["payload"] = payload
        seen["headers"] = headers
        if response is not None:
            return response
        if url.endswith("/v1/responses"):
            return {"output": [{"content": [{"type": "output_text", "text": "{}"}]}]}
        return {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}

    with patch("app.services.llm._post_json", side_effect=fake_post_json):
        text = generate_text(
            provider="openai",
            model=model,
            message="hello",
            max_tokens=4000,
            api_key="test-key",
            system_message="sys",
            json_mode=json_mode,
            json_schema=json_schema,
            reasoning=reasoning,
        )
    return seen, text


def test_luna_schema_call_uses_chat_completions_structured_outputs():

    seen, _ = _call("gpt-6-luna")

    assert seen["url"].endswith("/v1/chat/completions")
    payload = seen["payload"]
    # The Responses spelling must be gone, not merely joined by a second one.
    assert "text" not in payload
    assert "max_output_tokens" not in payload
    assert payload["max_completion_tokens"] == 4000
    assert payload["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hello"},
    ]
    assert payload["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "plan_and_write_tailored_resume",
            "strict": True,
            "schema": SCHEMA["schema"],
        },
    }
    # `reasoning: false` is the operator's control; it must survive the reroute.
    assert payload["reasoning_effort"] == "none"


def test_the_whole_luna_line_reroutes_including_dated_snapshots():

    for model in ("gpt-5.6-luna", "gpt-5.6-luna-2026-09-01", "gpt-6-luna"):
        seen, _ = _call(model)
        assert seen["url"].endswith("/v1/chat/completions"), model


def test_reasoning_request_maps_to_the_chat_completions_field():

    seen, _ = _call("gpt-6-luna", reasoning=True)
    assert seen["payload"]["reasoning_effort"] == "medium"


def test_chat_completions_content_becomes_the_answer():

    body = json.dumps({"positioning": {}, "resume": {"summary": "ok"}})
    _, text = _call("gpt-6-luna", response={"choices": [{"message": {"content": body}, "finish_reason": "stop"}]})
    assert text == body


def test_non_luna_models_keep_the_responses_schema_path():

    # gpt-5-nano is outside the leaking families and keeps explicit caching.
    seen, _ = _call("gpt-5-nano")
    assert seen["url"].endswith("/v1/responses")
    assert seen["payload"]["text"]["format"]["type"] == "json_schema"
    assert seen["payload"]["max_output_tokens"] == 4000
    assert "max_completion_tokens" not in seen["payload"]


def test_luna_without_a_schema_keeps_responses_json_object_mode():

    seen, _ = _call("gpt-6-luna", json_schema=None, json_mode=True)
    assert seen["url"].endswith("/v1/responses")
    assert seen["payload"]["text"]["format"] == {"type": "json_object"}


def test_a_luna_call_with_no_json_contract_keeps_responses():

    seen, _ = _call("gpt-6-luna", json_schema=None, json_mode=False)
    assert seen["url"].endswith("/v1/responses")
    assert "text" not in seen["payload"]


def test_the_tailoring_writer_reaches_chat_completions_end_to_end():

    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    runtime = pipeline.WorkflowRuntime(
        run_id="run-1", user_id=1, provider="openai", model="gpt-6-luna",
        llm_config={}, api_key="test-key",
    )
    runtime.event = lambda *args, **kwargs: None
    body = json.dumps({"positioning": {}, "resume": {"summary": "ok"}})
    seen: dict = {}

    def fake_post_json(url, *, headers=None, payload=None):
        seen["url"] = url
        seen["payload"] = payload
        return {"choices": [{"message": {"content": body}, "finish_reason": "stop"}]}

    with (patch.object(pipeline, "_is_cancelled", return_value=False), patch.object(fill, "_is_cancelled", return_value=False), patch.object(lint, "_is_cancelled", return_value=False), patch.object(planning, "_is_cancelled", return_value=False), patch.object(evidence, "_is_cancelled", return_value=False), patch.object(findings, "_is_cancelled", return_value=False), patch.object(layout, "_is_cancelled", return_value=False),
          patch.object(pipeline.run_checkpoint, "load", return_value=None),
          patch.object(pipeline.run_checkpoint, "save"),
          patch("app.services.llm._post_json", side_effect=fake_post_json)):
        parsed = runtime.call_json_cached("plan_and_write_tailored_resume", "prefix", "suffix", max_tokens=30000)

    assert parsed == json.loads(body)
    assert seen["url"].endswith("/v1/chat/completions")
    assert seen["payload"]["response_format"]["json_schema"]["name"] == "plan_and_write_tailored_resume"
