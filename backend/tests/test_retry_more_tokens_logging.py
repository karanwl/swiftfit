from __future__ import annotations

from unittest.mock import Mock, patch

import pytest

from app.services import llm
from app.services.llm import REASONING_RETRY_MAX_TOKENS, generate_text


def test_generate_text_calls_retry_callback_with_retry_details():
    callback = Mock()

    def fake_post_json(url, *, headers=None, payload=None):
        if payload.get("max_tokens") == 1000:
            return {"choices": [{"message": {"content": ""}}]}
        return {"choices": [{"message": {"content": "ok"}}]}

    with patch("app.services.llm._post_json", side_effect=fake_post_json):
        generate_text(
            provider="groq",
            model="test-model",
            message="hello",
            max_tokens=1000,
            api_key="test-key",
            retry_log_callback=callback,
        )

    callback.assert_called_once()
    payload = callback.call_args.args[0]
    assert payload["event"] == "retry_more_tokens"
    assert payload["provider"] == "groq"
    assert payload["model"] == "test-model"
    assert payload["max_tokens"] == 1000
    assert payload["retry_max_tokens"] == REASONING_RETRY_MAX_TOKENS


def test_deepseek_thinking_can_be_explicitly_disabled():
    seen = {}

    def fake_post_json(url, *, headers=None, payload=None):
        seen.update(payload)
        return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}

    with patch("app.services.llm._post_json", side_effect=fake_post_json):
        generate_text(
            provider="deepseek",
            model="deepseek-v4-pro",
            message="hello",
            max_tokens=350,
            api_key="test-key",
            reasoning=False,
        )

    assert seen["thinking"] == {"type": "disabled"}


def test_deepseek_thinking_can_be_explicitly_enabled():
    seen = {}

    def fake_post_json(url, *, headers=None, payload=None):
        seen.update(payload)
        return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}

    with patch("app.services.llm._post_json", side_effect=fake_post_json):
        generate_text(
            provider="deepseek",
            model="deepseek-v4-pro",
            message="hello",
            max_tokens=350,
            api_key="test-key",
            reasoning=True,
        )

    assert seen["thinking"] == {"type": "enabled"}




def _openai_payload(model: str, reasoning: bool) -> dict:
    seen = {}

    def fake_post_json(url, *, headers=None, payload=None):
        seen.update(payload)
        return {"output": [{"content": [{"type": "output_text", "text": "ok"}]}]}

    with patch("app.services.llm._post_json", side_effect=fake_post_json):
        generate_text(
            provider="openai",
            model=model,
            message="hello",
            max_tokens=350,
            api_key="test-key",
            reasoning=reasoning,
        )
    return seen


def test_a_gpt5_model_asked_not_to_reason_is_sent_minimal_effort():

    assert _openai_payload("gpt-5-nano", False)["reasoning"] == {"effort": "minimal"}


def test_a_gpt56_model_asked_not_to_reason_is_sent_none():

    assert _openai_payload("gpt-5.6-luna", False)["reasoning"] == {"effort": "none"}


def test_a_gpt5_model_asked_to_reason_says_so_explicitly():

    assert _openai_payload("gpt-5-nano", True)["reasoning"] == {"effort": "medium"}


def test_a_non_reasoning_openai_model_is_sent_no_reasoning_field():

    assert "reasoning" not in _openai_payload("gpt-4o-mini", False)


def test_a_later_gpt_family_asked_not_to_reason_is_sent_none():

    # THE REGRESSION. `is_openai_reasoning_model` was `gpt-5* or o1* or o3*`,
    # so `gpt-6-luna` matched nothing and `reasoning=False` dropped the field
    # entirely — the model ran at the provider's default (thinking ON) while
    # the route said reasoning was off. Measured in production on 2026-09-22:
    # 61-second tailoring runs became 190-270-second ones.
    assert _openai_payload("gpt-6-luna", False)["reasoning"] == {"effort": "none"}


def test_a_later_gpt_family_asked_to_reason_says_so_explicitly():

    assert _openai_payload("gpt-6-luna", True)["reasoning"] == {"effort": "medium"}


@pytest.mark.parametrize(
    "model",
    ["gpt-5", "gpt-5-nano", "gpt-5.6-luna", "gpt-5.6-luna-2026-09-01",
     "gpt-6", "gpt-6-luna", "gpt-7.1-mini", "gpt-10", "o1-mini", "o3-mini"],
)
def test_reasoning_capable_models_are_recognised_by_family_version(model):

    assert llm.is_openai_reasoning_model(model) is True


@pytest.mark.parametrize(
    "model", ["", "gpt-4", "gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4-turbo", "claude-sonnet-5"],
)
def test_models_below_the_first_reasoning_family_stay_out(model):

    assert llm.is_openai_reasoning_model(model) is False


@pytest.mark.parametrize(
    "model,expected",
    [("gpt-5", "minimal"), ("gpt-5-nano", "minimal"),
     ("gpt-5.1", "none"), ("gpt-5.6-luna", "none"),
     ("gpt-6-luna", "none"), ("gpt-7-mini", "none")],
)
def test_the_lowest_effort_enum_follows_the_family_version(model, expected):

    # `minimal` is a hard 400 from GPT-5.1 on. A family added after that must
    # get `none` on the strength of its version, not fall through a regex that
    # only knows `gpt-5.`.
    assert llm._openai_reasoning_effort(model, False) == expected


def test_openai_json_mode_reaches_the_responses_api():

    # json_mode was threaded to every chat-completions provider and dropped
    # for this one, the provider production tailoring runs on. The Responses
    # API spells it text.format, not response_format.
    seen = {}

    def fake_post_json(url, *, headers=None, payload=None):
        seen.update(payload)
        return {"output": [{"content": [{"type": "output_text", "text": "{}"}]}]}

    with patch("app.services.llm._post_json", side_effect=fake_post_json):
        generate_text(provider="openai", model="gpt-5.6-luna", message="hello", api_key="k", json_mode=True)
    assert seen["text"] == {"format": {"type": "json_object"}}

    seen.clear()
    with patch("app.services.llm._post_json", side_effect=fake_post_json):
        generate_text(provider="openai", model="gpt-5.6-luna", message="hello", api_key="k")
    assert "text" not in seen


def test_openai_strict_schema_replaces_json_object_mode_without_changing_other_calls():
    seen = {}
    schema = {"type": "json_schema", "name": "resume_filler", "strict": True, "schema": {
        "type": "object", "properties": {"resume": {"type": "string"}},
        "required": ["resume"], "additionalProperties": False,
    }}

    def fake_post_json(url, *, headers=None, payload=None):
        seen.update(payload)
        return {"output": [{"content": [{"type": "output_text", "text": '{"resume":"ok"}'}]}]}

    # A model outside the leaking families, because the Luna line now sends
    # schema-bound calls to Chat Completions instead of `text.format` (covered
    # in test_openai_responses_decoder.py). This asserts the Responses spelling.
    with patch("app.services.llm._post_json", side_effect=fake_post_json):
        generate_text(provider="openai", model="gpt-5-nano", message="json", api_key="k",
                      json_mode=True, json_schema=schema)
    assert seen["text"]["format"] == schema
