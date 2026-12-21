from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.services.llm import generate_text


def test_an_explicit_null_content_retries_instead_of_crashing():

    calls = []

    def fake_post_json(url, *, headers=None, payload=None):
        calls.append(payload.get("max_tokens"))
        if len(calls) == 1:
            return {"choices": [{"message": {"content": None}, "finish_reason": "stop"}]}
        return {"choices": [{"message": {"content": "recovered"}, "finish_reason": "stop"}]}

    with patch("app.services.llm._post_json", side_effect=fake_post_json):
        result = generate_text(
            provider="deepseek",
            model="deepseek-v4-pro",
            message="hello",
            max_tokens=1000,
            api_key="test-key",
        )

    assert result == "recovered"
    assert len(calls) == 2, "a null content must trigger the same retry-with-more-tokens path as an empty one"


def test_a_null_content_that_never_resolves_raises_cleanly():


    def fake_post_json(url, *, headers=None, payload=None):
        return {"choices": [{"message": {"content": None}, "finish_reason": "stop"}]}

    with patch("app.services.llm._post_json", side_effect=fake_post_json):
        with pytest.raises(HTTPException) as excinfo:
            generate_text(
                provider="deepseek",
                model="deepseek-v4-pro",
                message="hello",
                max_tokens=1000,
                api_key="test-key",
            )

    assert excinfo.value.status_code == 502
    assert "returned empty text" in excinfo.value.detail
