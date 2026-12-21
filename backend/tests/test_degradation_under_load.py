"""A busy provider may delay a resume, but may not downgrade its pipeline."""
from __future__ import annotations

import httpx
import pytest

from app.services.resumes.tailoring import pipeline as P


class _Runtime:
    run_id = "load-test"
    shape = None
    risk_notes = ""

    def __init__(self, reply):
        self._reply = reply
        self.artifacts: dict = {}
        self.events: list[tuple] = []
        self.degraded: list[dict] = []

    def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
        if isinstance(self._reply, Exception):
            raise self._reply
        return self._reply

    def degrade(self, agent, reason):
        self.degraded.append({"agent": agent, "reason": reason})

    def artifact(self, name, data, kind="json"):
        self.artifacts[name] = data

    def event(self, agent, status, message, data=None):
        self.events.append((agent, status, message))


DRAFT = {"resume": {
    "name": "Sam Rivera",
    "summary": "Operations coordinator who rebuilt the dispatch board in Power Automate.",
    "experience": [{"title": "Coordinator", "company": "Northgate", "dates": "2024 - 2026",
                    "bullets": ["Replaced the Excel hand-off with a Power Automate flow, ending 45 minutes daily."]}],
    "certifications": ["CPA"],
}}


def _state(runtime, **extra):
    return {
        "runtime": runtime, "base_resume": "RESUME", "job_description": "JD",
        "draft_resume": DRAFT, "job_analysis": {"role_title": "Coordinator"}, **extra,
    }


# ── Required passes wait rather than disappear ──────────────────────────────

@pytest.mark.parametrize("boom", [
    RuntimeError("provider down"),
    httpx.TimeoutException("read timeout"),
])
def test_a_failed_polish_retries_instead_of_shipping_an_unpolished_resume(boom):
    runtime = _Runtime(boom)
    with pytest.raises(P.RetryableTailoringStageError) as raised:
        P.resume_polisher_node(_state(runtime))
    assert raised.value.stage == "resume_polisher"
    assert runtime.degraded == []
    assert any(status == "retrying" for _, status, _ in runtime.events)


def test_a_polish_that_returns_nothing_retries_too():
    runtime = _Runtime({"resume": {}})
    with pytest.raises(P.RetryableTailoringStageError) as raised:
        P.resume_polisher_node(_state(runtime))
    assert raised.value.reason == "no_usable_resume"
    assert runtime.degraded == []


def test_a_successful_polish_records_nothing():
    polished = {"resume": {**DRAFT["resume"], "summary": "Tightened."}}
    runtime = _Runtime(polished)
    out = P.resume_polisher_node(_state(runtime))
    assert out["final_resume"] == polished
    assert runtime.degraded == []


def test_a_failed_fill_retries_instead_of_shipping_a_sparse_resume():
    runtime = _Runtime(RuntimeError("429 rate limited"))
    with pytest.raises(P.RetryableTailoringStageError) as raised:
        P.resume_filler_node(_state(runtime, final_resume=DRAFT))
    assert raised.value.stage == "resume_filler"
    assert runtime.degraded == []


def test_a_deliberate_fill_rejection_is_not_degradation():
    # A fill rejected for overshooting or for dropping evidence is the guard
    # working. Recording that here would bury the real signal in the noise of
    # normal operation.
    runtime = _Runtime({"resume": {**DRAFT["resume"], "experience": [
        {"title": "Coordinator", "company": "Northgate", "dates": "2024 - 2026",
         "bullets": ["Replaced the Excel hand-off with a Power Automate flow, ending 45 minutes daily."]
                    + [f"Supported operational activities number {i}." for i in range(14)]},
    ]}})
    P.resume_filler_node(_state(runtime, final_resume=DRAFT))
    assert runtime.degraded == []


# ── The retry layer, which is what makes the above rare ──────────────────────

def test_a_timeout_is_retried_rather_than_raised_on_the_first_try():
    # It used to raise straight out of the loop - the ONE failure that was not
    # retried, and the one concurrency actually produces.
    from app.services import llm

    calls = {"n": 0}

    class _Client:
        def post(self, url, headers=None, json=None):
            calls["n"] += 1
            raise httpx.TimeoutException("read timeout")

    llm._http_client.cache_clear() if hasattr(llm._http_client, "cache_clear") else None
    original = llm._http_client
    llm._http_client = lambda: _Client()
    try:
        with pytest.raises(Exception):
            llm._post_json("https://example.test/v1", payload={})
    finally:
        llm._http_client = original
    assert calls["n"] == llm._RETRY_ATTEMPTS, f"expected {llm._RETRY_ATTEMPTS} attempts, got {calls['n']}"


def test_the_backoff_is_jittered_so_concurrent_runs_do_not_retry_in_lockstep():
    from app.services import llm

    # The worker runs several tailoring runs at once, so a rate limit hits them
    # all inside the same second. A fixed sleep sends the whole group back
    # together and recreates the burst.
    delays = {llm._retry_delay(0) for _ in range(50)}
    assert len(delays) > 40, "a fixed delay would collapse to one value"
    assert all(0 < d < 8 for d in delays)
    # And it grows, so a provider that is still busy is given more room.
    assert min(llm._retry_delay(1) for _ in range(50)) > min(llm._retry_delay(0) for _ in range(50))
