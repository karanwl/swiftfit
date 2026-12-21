"""A provider classifier refusal requeues; a malformed request does not.

Production run 6a4c3142 (2026-09-25) died at the writer stage on OpenAI's
`invalid_prompt` content-policy flag. The same payload, resubmitted minutes
later with a byte-identical writer prompt, completed normally (run 22b91ed8) —
so that failure was a coin-flip, and it used to cost the user the whole run.
"""
from __future__ import annotations

import httpx
import pytest
from fastapi import HTTPException

from app.services.resumes.tailoring import pipeline
from app.services import llm


def _response(status: int, body: dict) -> httpx.Response:
    return httpx.Response(
        status, json=body, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"),
    )


def test_the_policy_flag_is_stamped_retryable():
    with pytest.raises(HTTPException) as caught:
        llm._raise_for_provider_error(_response(400, {"error": {
            "message": "Invalid prompt: your prompt was flagged as potentially violating our usage policy.",
            "type": "invalid_request_error", "code": "invalid_prompt",
        }}))
    assert caught.value.headers["x-provider-error-code"] == "invalid_prompt"
    assert pipeline._retryable_provider_error(caught.value) == "invalid_prompt"


def test_an_ordinary_bad_request_stays_terminal():
    with pytest.raises(HTTPException) as caught:
        llm._raise_for_provider_error(_response(400, {"error": {
            "message": "Invalid value for 'temperature'.", "type": "invalid_request_error",
            "code": "invalid_value",
        }}))
    assert pipeline._retryable_provider_error(caught.value) == ""


def test_a_body_with_no_code_is_not_retried():
    with pytest.raises(HTTPException) as caught:
        llm._raise_for_provider_error(_response(400, {"error": {"message": "bad request"}}))
    assert caught.value.headers is None
    assert pipeline._retryable_provider_error(caught.value) == ""


def test_only_named_codes_are_retryable():
    marked = HTTPException(status_code=400, detail="x", headers={"x-provider-error-code": "context_length_exceeded"})
    assert pipeline._retryable_provider_error(marked) == ""
    unmarked = HTTPException(status_code=400, detail="x")
    assert pipeline._retryable_provider_error(unmarked) == ""
    assert pipeline._retryable_provider_error(RuntimeError("no headers here")) == ""
    assert "invalid_prompt" in llm.RETRYABLE_PROVIDER_ERROR_CODES
