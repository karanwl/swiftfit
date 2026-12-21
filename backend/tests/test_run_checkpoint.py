from __future__ import annotations

import uuid

import pytest

from app.models.tables import AgentRun, AgentRunCheckpoint, User
from app.services.runs import run_checkpoint

@pytest.fixture
def checkpointing(db_sessions, monkeypatch):

    import app.db
    import app.services.runs.run_checkpoint as module

    monkeypatch.setattr(app.db, "SessionLocal", db_sessions)
    monkeypatch.setattr(module, "SessionLocal", db_sessions)
    return db_sessions

def _run(sessions, *, status="running") -> str:
    run_id = uuid.uuid4().hex
    with sessions() as session:
        if session.get(User, 1) is None:
            session.add(User(id=1, email="c@example.com", password_hash="x", email_verified=True))
            session.commit()
        session.add(AgentRun(id=run_id, user_id=1, kind="tailoring", status=status, input={}))
        session.commit()
    return run_id

# ---------------------------------------------------------------------------
# The key, which is what makes resumption safe

def test_the_prompt_never_reaches_the_key():
    """Prompts carry the user's resume. Only the digest is stored."""

    key = run_checkpoint.step_key("writer", "openrouter", "m", "SSN 123-45-6789 in the resume")
    assert "123-45-6789" not in key
    assert len(key) == 64

def test_a_changed_prompt_is_a_different_pass():
    """This is what makes the checkpoints a chain rather than a cache.

    Every stage's prompt embeds the previous stage's output, so if anything
    upstream comes back different the downstream key differs and the stale
    entry is never looked up. No explicit invalidation is needed.
    """

    first = run_checkpoint.step_key("filler", "openrouter", "m", "draft A")
    second = run_checkpoint.step_key("filler", "openrouter", "m", "draft B")
    assert first != second

def test_changing_the_model_is_a_different_pass():
    """A user who switched models is asking a different question."""

    base = run_checkpoint.step_key("writer", "openrouter", "model-a", "p")
    assert run_checkpoint.step_key("writer", "openrouter", "model-b", "p") != base
    assert run_checkpoint.step_key("writer", "anthropic", "model-a", "p") != base

def test_the_same_pass_is_the_same_key():
    args = ("writer", "openrouter", "model-a", "prompt")
    assert run_checkpoint.step_key(*args) == run_checkpoint.step_key(*args)

# ---------------------------------------------------------------------------
# Storing and resuming

def test_a_saved_pass_is_returned_instead_of_being_repeated(checkpointing):

    run_id = _run(checkpointing)
    key = run_checkpoint.step_key("writer", "openrouter", "m", "prompt")

    assert run_checkpoint.load(run_id, key) is None
    run_checkpoint.save(run_id, key, "writer", {"summary": "tailored"})
    assert run_checkpoint.load(run_id, key) == {"summary": "tailored"}

def test_one_runs_checkpoints_are_invisible_to_another(checkpointing):

    first, second = _run(checkpointing), _run(checkpointing)
    key = run_checkpoint.step_key("writer", "openrouter", "m", "prompt")
    run_checkpoint.save(first, key, "writer", {"summary": "mine"})

    assert run_checkpoint.load(second, key) is None, "a checkpoint leaked between runs"

def test_re_saving_the_same_pass_overwrites_rather_than_duplicating(checkpointing):

    run_id = _run(checkpointing)
    key = run_checkpoint.step_key("writer", "openrouter", "m", "prompt")
    run_checkpoint.save(run_id, key, "writer", {"v": 1})
    run_checkpoint.save(run_id, key, "writer", {"v": 2})

    with checkpointing() as session:
        rows = session.query(AgentRunCheckpoint).filter_by(run_id=run_id).all()
    assert len(rows) == 1
    assert run_checkpoint.load(run_id, key) == {"v": 2}

def test_an_enormous_pass_is_skipped_rather_than_stored(checkpointing):

    run_id = _run(checkpointing)
    key = run_checkpoint.step_key("writer", "openrouter", "m", "prompt")
    run_checkpoint.save(run_id, key, "writer", {"blob": "x" * (run_checkpoint.MAX_CHECKPOINT_BYTES + 10)})

    assert run_checkpoint.load(run_id, key) is None, (
        "a runaway response was stored instead of being repeated on retry"
    )

def test_a_run_cannot_write_checkpoints_without_end(checkpointing):

    run_id = _run(checkpointing)
    for index in range(run_checkpoint.MAX_CHECKPOINTS_PER_RUN + 5):
        run_checkpoint.save(run_id, f"{index:064d}", "writer", {"i": index})

    with checkpointing() as session:
        rows = session.query(AgentRunCheckpoint).filter_by(run_id=run_id).count()
    assert rows == run_checkpoint.MAX_CHECKPOINTS_PER_RUN

# ---------------------------------------------------------------------------
# They must not outlive their run

def test_clearing_a_run_drops_its_checkpoints(checkpointing):

    run_id = _run(checkpointing)
    run_checkpoint.save(run_id, "a" * 64, "writer", {"v": 1})
    assert run_checkpoint.clear(run_id) == 1
    assert run_checkpoint.load(run_id, "a" * 64) is None

def test_the_sweep_catches_runs_that_ended_some_other_way(checkpointing):
    """A run cancelled while queued never reaches the worker's clear."""

    live = _run(checkpointing, status="running")
    cancelled = _run(checkpointing, status="cancelled")
    completed = _run(checkpointing, status="completed")
    for run_id in (live, cancelled, completed):
        run_checkpoint.save(run_id, "b" * 64, "writer", {"v": 1})

    assert run_checkpoint.sweep_terminal() == 2
    assert run_checkpoint.load(live, "b" * 64) == {"v": 1}, "the sweep took a live run's work"
    assert run_checkpoint.load(cancelled, "b" * 64) is None
    assert run_checkpoint.load(completed, "b" * 64) is None

def test_deleting_a_run_takes_its_checkpoints_with_it(checkpointing):

    run_id = _run(checkpointing)
    run_checkpoint.save(run_id, "c" * 64, "writer", {"v": 1})

    with checkpointing() as session:
        session.delete(session.get(AgentRun, run_id))
        session.commit()
        assert session.query(AgentRunCheckpoint).filter_by(run_id=run_id).count() == 0

# ---------------------------------------------------------------------------
# Never the thing that fails a run

def test_a_broken_store_does_not_break_the_run(monkeypatch):

    import app.services.runs.run_checkpoint as module

    def _broken():
        raise RuntimeError("no database")

    monkeypatch.setattr(module, "SessionLocal", _broken)
    assert run_checkpoint.load("run", "key") is None
    run_checkpoint.save("run", "key", "writer", {"v": 1})
    assert run_checkpoint.clear("run") == 0
    assert run_checkpoint.sweep_terminal() == 0
