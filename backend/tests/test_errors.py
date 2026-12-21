from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

from fastapi import HTTPException  # noqa: E402

from app.services.errors import (  # noqa: E402
    BUG,
    PROVIDER_TRANSIENT,
    RATE_LIMITED,
    classify,
    is_rate_limited,
    is_retryable,
    reset_after_seconds,
)


def test_a_429_is_rate_limited():
    exc = HTTPException(status_code=429, detail="rate limited")
    assert classify(exc) == RATE_LIMITED
    assert is_retryable(exc)
    assert is_rate_limited(exc)


def test_a_5xx_and_timeout_are_transient():
    assert classify(HTTPException(status_code=500, detail="x")) == PROVIDER_TRANSIENT
    assert classify(HTTPException(status_code=503, detail="x")) == PROVIDER_TRANSIENT
    # llm.py turns a timeout into a 504 HTTPException.
    assert classify(HTTPException(status_code=504, detail="timeout")) == PROVIDER_TRANSIENT


def test_a_408_is_transient():
    assert classify(HTTPException(status_code=408, detail="provider timed out")) == PROVIDER_TRANSIENT


def test_a_400_is_a_bug_not_a_retry():
    assert classify(HTTPException(status_code=400, detail="bad request")) == BUG
    assert not is_retryable(HTTPException(status_code=400, detail="bad request"))


def test_rate_limit_exceeded_code_is_rate_limited():
    exc = HTTPException(
        status_code=400,
        detail="x",
        headers={"x-provider-error-code": "rate_limit_exceeded"},
    )
    assert classify(exc) == RATE_LIMITED


def test_invalid_prompt_code_is_retryable():
    exc = HTTPException(
        status_code=400,
        detail="x",
        headers={"x-provider-error-code": "invalid_prompt"},
    )
    assert is_retryable(exc)
    assert not is_rate_limited(exc)


def test_a_domain_terminal_wrapping_a_429_is_still_terminal():
    # A repair that failed *because* of a 429 must not be retried as an outage.
    class WriterExecutionUnreachableError(RuntimeError):
        pass

    cause = HTTPException(status_code=429, detail="rate limited")
    wrapped = WriterExecutionUnreachableError("manifest unsatisfied")
    wrapped.__cause__ = cause
    assert classify(wrapped) == "domain_terminal"
    assert not is_retryable(wrapped)


def test_a_wrapper_around_a_429_is_rate_limited():
    # `RetryableTailoringStageError` and friends are not HTTPExceptions
    # themselves; the 429 sits one level down on `__cause__`. Classifying only
    # the wrapper returned `bug`, which sent the run through the 2s backoff
    # instead of the defer-to-reset path.
    cause = HTTPException(status_code=429, detail="rate limited")
    wrapper = RuntimeError("job_intent_analyzer could not complete: call_failed")
    wrapper.__cause__ = cause
    assert classify(wrapper) == RATE_LIMITED
    assert is_rate_limited(wrapper)


def test_a_wrapper_around_a_timeout_is_transient():
    cause = HTTPException(status_code=504, detail="timed out")
    wrapper = RuntimeError("stage failed")
    wrapper.__cause__ = cause
    assert classify(wrapper) == PROVIDER_TRANSIENT
    assert is_retryable(wrapper)


def test_reset_after_is_read_from_the_cause_chain():
    cause = HTTPException(
        status_code=429,
        detail="x",
        headers={"x-provider-reset-after": "42.0"},
    )
    wrapper = RuntimeError("stage failed")
    wrapper.__cause__ = cause
    assert reset_after_seconds(wrapper) == 42.0


def test_reset_after_is_none_without_a_provider_stamp():
    assert reset_after_seconds(HTTPException(status_code=429, detail="x")) is None
