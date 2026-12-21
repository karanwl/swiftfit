"""One place that decides whether a failure is worth a retry.

The pipeline, the interview agent and the match builder each
had their own guess at which exceptions mean "the provider had a bad minute"
and which mean "this request is wrong and will fail identically forever".
Those guesses disagreed, and the disagreement is what turned a transient 429
at the writer stage into a permanently failed run — `_invoke_tailoring_graph`
only requeued when the exception carried the single provider code
`invalid_prompt`, so an ordinary `429 rate_limit_exceeded` was classified as
a terminal bug and `work_queue.release` saw a `failed` row and skipped the
retry.

This module is the single policy. Every handler classifies through it, so a
transient provider failure can never again become a terminal failure.
"""

from __future__ import annotations

import logging

from fastapi import HTTPException

logger = logging.getLogger(__name__)

#: Error classes. A run's disposition is decided from these, not from the
#: exception type directly, so every handler applies the same policy.
RATE_LIMITED = "rate_limited"
PROVIDER_TRANSIENT = "provider_transient"
PROVIDER_REFUSED_RETRYABLE = "provider_refused_retryable"
DOMAIN_TERMINAL = "domain_terminal"
BUG = "bug"

#: Every class a handler may treat as "wait and try again".
RETRYABLE_CLASSES = frozenset(
    {RATE_LIMITED, PROVIDER_TRANSIENT, PROVIDER_REFUSED_RETRYABLE}
)

#: HTTP statuses that mean "the provider had a bad minute", not "fix the request".
#: `408` is included because a slow provider under load times a request out from
#: its side, which is indistinguishable from a retryable 5xx and identical in
#: remedy: wait, then ask again.
_TRANSIENT_STATUSES = frozenset({408, 429, 500, 502, 503, 504})

#: Provider error codes that mean "try again" even on a non-5xx status.
#: `rate_limit_exceeded` is OpenAI's 429 code; `invalid_prompt` is the reasoning
#: model's content-classifier refusal that flips on re-submission.
RETRYABLE_PROVIDER_ERROR_CODES = frozenset({"invalid_prompt", "rate_limit_exceeded"})

#: Exception types whose meaning is a domain verdict, not an outage. These are
#: terminal regardless of anything they wrap, and a handler that sees one must
#: not convert it to a retry.
_DOMAIN_TERMINAL_NAMES = frozenset(
    {
        "WriterExecutionUnreachableError",
        "PositioningUnreachableError",
        "CustomPromptContractError",
        # `UnderfilledRunError` / `UnderfilledResumeError` used to live here.
        # They are gone with the under-fill refusal itself: a short page is now
        # closed by opening the layout up inside the reader's own limits, so it
        # never reaches an error handler and has no disposition to classify.
        "TailoringCancelled",
    }
)


class ProviderRateLimited(Exception):
    """The provider refused a call for exceeding a rate or token budget.

    `reset_at` is the earliest monotonic instant a retry has a chance, parsed
    from the provider's own headers when it stated one. It is wall-clock
    `time.monotonic()` on the machine that made the call, so it is only useful
    for deciding how long *this* worker slot should wait before retrying; the
    durable deferral that survives a crash is the datetime carried separately
    on `RetryableTailoringStageError.reset_at_utc`.
    """

    def __init__(self, message: str = "", *, reset_at: float | None = None) -> None:
        super().__init__(message)
        self.reset_at = reset_at


def provider_status_code(exc: BaseException) -> int | None:
    """The HTTP status an exception carries, if it is an ``HTTPException``."""
    if isinstance(exc, HTTPException):
        return exc.status_code
    return None


def provider_error_code(exc: BaseException) -> str:
    """The provider's machine-readable error code stamped on the exception."""
    if not isinstance(exc, HTTPException):
        return ""
    headers = getattr(exc, "headers", None)
    if not isinstance(headers, dict):
        return ""
    return str(headers.get("x-provider-error-code") or "").strip()


def classify(exc: BaseException) -> str:
    """Decide the class of a failure so every handler retries identically.

    The order matters: a wrapped ``ProviderRateLimited`` is rate-limited even
    if its cause is not an ``HTTPException``; a domain-terminal exception is
    terminal even if it wraps a 429; an ``HTTPException`` carrying a transient
    status is transient; anything else is a bug.

    The cause chain is walked at every level, not just the top. A
    ``RetryableTailoringStageError`` is not an ``HTTPException`` itself — the 429
    that caused it lives one level down on ``__cause__`` — and classifying only
    the wrapper returned ``bug``, which sent a rate-limited run through the
    ordinary 2s backoff instead of the defer-to-reset path.
    """

    seen: set[int] = set()
    node: BaseException | None = exc
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        # A domain verdict wins even over a 429 that happened to be its cause:
        # the repair failed *because* the provider rate-limited, but it is still
        # a repair failure, not an outage the queue can retry its way past.
        if type(node).__name__ in _DOMAIN_TERMINAL_NAMES:
            return DOMAIN_TERMINAL
        if isinstance(node, ProviderRateLimited):
            return RATE_LIMITED
        status = provider_status_code(node)
        if status is not None and status in _TRANSIENT_STATUSES:
            return RATE_LIMITED if status == 429 else PROVIDER_TRANSIENT
        code = provider_error_code(node)
        if code in RETRYABLE_PROVIDER_ERROR_CODES:
            return RATE_LIMITED if code == "rate_limit_exceeded" else PROVIDER_REFUSED_RETRYABLE
        node = node.__cause__

    return BUG


def is_retryable(exc: BaseException) -> bool:
    """Whether a handler should wait and try again rather than fail."""
    return classify(exc) in RETRYABLE_CLASSES


def is_rate_limited(exc: BaseException) -> bool:
    """Whether this failure is a rate limit rather than a generic outage."""
    return classify(exc) == RATE_LIMITED


def reset_after_seconds(exc: BaseException) -> float | None:
    """Seconds a provider said to wait, if it stated one on this exception.

    Walked down the cause chain, because the reset travels as a header on the
    ``HTTPException`` the LLM client raises, which may be the ``__cause__`` of
    a ``RetryableTailoringStageError`` or other wrapper further up.
    """

    seen: set[int] = set()
    node: BaseException | None = exc
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        if isinstance(node, HTTPException):
            headers = getattr(node, "headers", None) or {}
            raw = headers.get("x-provider-reset-after")
            if raw:
                try:
                    return max(0.0, float(raw))
                except (TypeError, ValueError):
                    return None
        node = node.__cause__
    return None
