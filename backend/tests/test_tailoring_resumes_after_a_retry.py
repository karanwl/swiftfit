from __future__ import annotations

import uuid
from unittest.mock import Mock, patch

import pytest

from app.models.tables import AgentRun, User
from app.services.resumes.tailoring import pipeline
from app.services.resumes.tailoring.stages import layout
from app.services.runs import run_checkpoint
from app.services.resumes.tailoring.stages import findings
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring.stages import planning
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill


@pytest.fixture
def run_id(db_sessions, monkeypatch):
    """A running tailoring row, with the checkpoint store pointed at it."""

    import app.db
    import app.services.runs.run_checkpoint as checkpoint_module

    monkeypatch.setattr(app.db, "SessionLocal", db_sessions)
    monkeypatch.setattr(checkpoint_module, "SessionLocal", db_sessions)

    identifier = uuid.uuid4().hex
    with db_sessions() as session:
        session.add(User(id=1, email="r@example.com", password_hash="x", email_verified=True))
        session.commit()
        session.add(AgentRun(id=identifier, user_id=1, kind="tailoring", status="running", input={}))
        session.commit()
    return identifier


def _runtime(run_id: str) -> pipeline.WorkflowRuntime:

    runtime = pipeline.WorkflowRuntime(
        run_id=run_id, user_id=1, provider="openai", model="gpt-5.6-luna", llm_config={}
    )
    # Events are not what is under test, and they open their own sessions.
    runtime.event = Mock()
    return runtime


def test_a_completed_pass_is_not_paid_for_twice(run_id, monkeypatch):
    """The point of the whole mechanism.

    A required stage that cannot complete requeues the WHOLE run — correct for
    quality, and it used to mean a timeout in the fill pass discarded five
    finished passes and their spend. Three such rounds exhausted
    WORKER_MAX_ATTEMPTS and reached the user as a failure.
    """

    monkeypatch.setattr(pipeline, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(fill, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(lint, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(planning, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(evidence, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(findings, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(layout, "_is_cancelled", lambda _run_id: False)
    calls = []

    def _generate(**kwargs):
        calls.append(kwargs)
        return '{"summary": "first answer"}'

    with patch.object(pipeline, "generate_text", side_effect=_generate), patch.object(layout, "generate_text", side_effect=_generate):
        first = _runtime(run_id).call_json_cached("plan_positioning", "PREFIX", "SUFFIX")
        # The attempt that follows a requeue: same run, same prompts.
        second = _runtime(run_id).call_json_cached("plan_positioning", "PREFIX", "SUFFIX")

    assert first == second == {"summary": "first answer"}
    assert len(calls) == 1, (
        f"the second attempt called the provider {len(calls)} times; a finished pass was repeated"
    )


def test_a_different_prompt_is_still_a_real_call(run_id, monkeypatch):
    """The chain property.

    Every stage's prompt embeds the previous stage's output, so a pass whose
    input changed must not be served an answer to the old question. The filler
    relies on this directly: its retry paths call the same stage again with a
    different prompt.
    """

    monkeypatch.setattr(pipeline, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(fill, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(lint, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(planning, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(evidence, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(findings, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(layout, "_is_cancelled", lambda _run_id: False)
    calls = []

    def _generate(**kwargs):
        calls.append(kwargs)
        return '{"n": %d}' % len(calls)

    with patch.object(pipeline, "generate_text", side_effect=_generate), patch.object(layout, "generate_text", side_effect=_generate):
        runtime = _runtime(run_id)
        first = runtime.call_json_cached("resume_filler", "PREFIX", "draft A")
        second = runtime.call_json_cached("resume_filler", "PREFIX", "draft B")

    assert len(calls) == 2, "a changed prompt was served the previous answer"
    assert first != second


def test_a_resumed_pass_says_so_in_the_run_events(run_id, monkeypatch):
    """Otherwise a resumed attempt is indistinguishable from a fast model."""

    monkeypatch.setattr(pipeline, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(fill, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(lint, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(planning, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(evidence, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(findings, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(layout, "_is_cancelled", lambda _run_id: False)
    with patch.object(pipeline, "generate_text", return_value='{"summary": "x"}'), patch.object(layout, "generate_text", return_value='{"summary": "x"}'):
        _runtime(run_id).call_json_cached("plan_positioning", "PREFIX", "SUFFIX")
        runtime = _runtime(run_id)
        runtime.call_json_cached("plan_positioning", "PREFIX", "SUFFIX")

    statuses = [call.args for call in runtime.event.call_args_list]
    assert any(args[1] == "completed" and "Reusing" in args[2] for args in statuses), (
        f"a resumed pass was not reported as resumed: {statuses}"
    )


def test_another_run_does_not_inherit_this_ones_work(run_id, db_sessions, monkeypatch):

    monkeypatch.setattr(pipeline, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(fill, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(lint, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(planning, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(evidence, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(findings, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(layout, "_is_cancelled", lambda _run_id: False)
    other = uuid.uuid4().hex
    with db_sessions() as session:
        session.add(AgentRun(id=other, user_id=1, kind="tailoring", status="running", input={}))
        session.commit()

    calls = []
    with patch.object(pipeline, "generate_text", side_effect=lambda **k: calls.append(k) or '{"a": 1}'), patch.object(layout, "generate_text", side_effect=lambda **k: calls.append(k) or '{"a": 1}'):
        _runtime(run_id).call_json_cached("plan_positioning", "PREFIX", "SUFFIX")
        _runtime(other).call_json_cached("plan_positioning", "PREFIX", "SUFFIX")

    assert len(calls) == 2, "one run was served another run's answer"


def test_a_cancelled_run_is_refused_before_the_checkpoint_is_read(run_id, monkeypatch):
    """Cancellation has to win over resumption, not be short-circuited by it."""

    monkeypatch.setattr(pipeline, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(fill, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(lint, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(planning, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(evidence, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(findings, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(layout, "_is_cancelled", lambda _run_id: False)
    with patch.object(pipeline, "generate_text", return_value='{"a": 1}'), patch.object(layout, "generate_text", return_value='{"a": 1}'):
        _runtime(run_id).call_json_cached("plan_positioning", "PREFIX", "SUFFIX")

    monkeypatch.setattr(pipeline, "_is_cancelled", lambda _run_id: True)
    monkeypatch.setattr(fill, "_is_cancelled", lambda _run_id: True)
    monkeypatch.setattr(lint, "_is_cancelled", lambda _run_id: True)
    monkeypatch.setattr(planning, "_is_cancelled", lambda _run_id: True)
    monkeypatch.setattr(evidence, "_is_cancelled", lambda _run_id: True)
    monkeypatch.setattr(findings, "_is_cancelled", lambda _run_id: True)
    monkeypatch.setattr(layout, "_is_cancelled", lambda _run_id: True)
    with pytest.raises(pipeline.TailoringCancelled):
        _runtime(run_id).call_json_cached("plan_positioning", "PREFIX", "SUFFIX")


def test_a_failing_pass_writes_no_checkpoint(run_id, monkeypatch):
    """Only a pass that produced a usable answer is worth resuming into."""

    monkeypatch.setattr(pipeline, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(fill, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(lint, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(planning, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(evidence, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(findings, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(layout, "_is_cancelled", lambda _run_id: False)
    with patch.object(pipeline, "generate_text", side_effect=RuntimeError("provider down")), patch.object(layout, "generate_text", side_effect=RuntimeError("provider down")):
        with pytest.raises(RuntimeError):
            _runtime(run_id).call_json_cached("plan_positioning", "PREFIX", "SUFFIX")

    key = run_checkpoint.step_key("plan_positioning", "openai", "gpt-5.6-luna", "PREFIXSUFFIX")
    assert run_checkpoint.load(run_id, key) is None


def test_a_rejected_contract_is_not_replayed_on_the_retry(run_id, monkeypatch):
    """Run c6185637913841a2bbc6fbe2f96c80f9 (2026-10-05).

    The job intent parsed, was checkpointed, then failed the required-field
    check. Every requeue resumed into that same incomplete answer, so all three
    attempts failed identically without a second model call.
    """

    monkeypatch.setattr(pipeline, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(fill, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(lint, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(planning, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(evidence, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(findings, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(layout, "_is_cancelled", lambda _run_id: False)
    replies = iter(['{"header_title": ""}', '{"header_title": "Engineer"}'])
    calls = []

    def _generate(**kwargs):
        calls.append(kwargs)
        return next(replies)

    with patch.object(pipeline, "generate_text", side_effect=_generate), patch.object(layout, "generate_text", side_effect=_generate):
        with pytest.raises(pipeline.RetryableTailoringStageError):
            pipeline._required_contract_call(
                _runtime(run_id), "job_intent_analyzer", "PREFIX", "SUFFIX",
                required=("header_title",),
            )
        # The requeued attempt: same run, same prompt.
        contract = pipeline._required_contract_call(
            _runtime(run_id), "job_intent_analyzer", "PREFIX", "SUFFIX",
            required=("header_title",),
        )

    assert len(calls) == 2, "the retry resumed into the rejected answer instead of calling the model"
    assert contract == {"header_title": "Engineer"}


def test_an_accepted_contract_is_still_resumed(run_id, monkeypatch):

    monkeypatch.setattr(pipeline, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(fill, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(lint, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(planning, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(evidence, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(findings, "_is_cancelled", lambda _run_id: False)
    monkeypatch.setattr(layout, "_is_cancelled", lambda _run_id: False)
    calls = []
    with patch.object(
        pipeline, "generate_text",
        side_effect=lambda **k: calls.append(k) or '{"header_title": "Engineer"}',
    ), patch.object(
        layout, "generate_text",
        side_effect=lambda **k: calls.append(k) or '{"header_title": "Engineer"}',
    ):
        for _ in range(2):
            pipeline._required_contract_call(
                _runtime(run_id), "job_intent_analyzer", "PREFIX", "SUFFIX",
                required=("header_title",),
            )

    assert len(calls) == 1
