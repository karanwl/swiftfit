

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

import pytest  # noqa: E402

from app.services.metering import usage as usage_mod
from app.services.metering.usage import _tokens_from, bind_usage_owner, bind_user, current_owner, record_call, usage_summary


@pytest.fixture
def usage_db(db_sessions, monkeypatch):

    monkeypatch.setattr(usage_mod, "SessionLocal", db_sessions)
    return db_sessions


def _make_user(sessions, email="usage@example.com"):
    from app.models.tables import User

    session = sessions()
    user = User(email=email, password_hash="x")
    session.add(user)
    session.commit()
    user_id = user.id
    session.close()
    return user_id




@pytest.mark.parametrize(
    "usage,expected",
    [
        ({"input_tokens": 100, "output_tokens": 20}, (100, 20)),
        ({"prompt_tokens": 70, "completion_tokens": 9}, (70, 9)),
        ({}, (0, 0)),
        (None, (0, 0)),
        ({"input_tokens": "not a number"}, (0, 0)),
    ],
)
def test_tokens_are_read_from_any_provider_shape(usage, expected):
    assert _tokens_from(usage or {}) == expected




def test_a_call_is_recorded_against_the_bound_user(usage_db):
    user_id = _make_user(usage_db)
    with bind_user(user_id, "job_fit"):
        record_call("anthropic", "claude-x", {"usage": {"input_tokens": 500, "output_tokens": 50}})

    session = usage_db()
    summary = usage_summary(session, user_id)
    assert summary["total"]["calls"] == 1
    assert summary["total"]["tokens"] == 550
    assert summary["by_task"][0]["task"] == "job_fit"
    assert summary["by_task"][0]["label"] == "Job fit checks"
    session.close()


def test_repeated_calls_aggregate_into_one_daily_row(usage_db):
    user_id = _make_user(usage_db)
    with bind_user(user_id, "job_fit"):
        for _ in range(3):
            record_call("anthropic", "claude-x", {"usage": {"input_tokens": 10, "output_tokens": 1}})

    session = usage_db()
    from app.models.tables import LlmUsageDaily

    rows = session.query(LlmUsageDaily).all()
    assert len(rows) == 1, "same user/day/task/model should upsert, not insert"
    assert rows[0].calls == 3
    assert rows[0].input_tokens == 30
    session.close()


def test_usage_is_never_attributed_to_the_wrong_user(usage_db):
    alice = _make_user(usage_db, "alice-usage@example.com")
    bob = _make_user(usage_db, "bob-usage@example.com")
    with bind_user(alice, "chat"):
        record_call("openai", "gpt-x", {"usage": {"prompt_tokens": 10, "completion_tokens": 2}})

    session = usage_db()
    assert usage_summary(session, alice)["total"]["calls"] == 1
    assert usage_summary(session, bob)["total"]["calls"] == 0
    session.close()


def test_a_call_with_no_owner_in_scope_is_dropped_not_misattributed(usage_db):
    user_id = _make_user(usage_db)
    record_call("anthropic", "claude-x", {"usage": {"input_tokens": 999}})

    session = usage_db()
    assert usage_summary(session, user_id)["total"]["calls"] == 0
    session.close()


def test_binding_is_restored_after_the_scope_exits(usage_db):
    with bind_user(1, "chat"):
        assert current_owner() == (1, "chat")
    assert current_owner()[0] is None


def test_calls_are_counted_even_when_the_provider_omits_token_usage(usage_db):

    user_id = _make_user(usage_db)
    with bind_user(user_id, "resume_tailoring"):
        record_call("ollama", "llama-x", {"response": "hi"})

    session = usage_db()
    summary = usage_summary(session, user_id)
    assert summary["total"]["calls"] == 1
    assert summary["total"]["tokens"] == 0
    session.close()




def test_a_bookkeeping_failure_never_propagates_to_the_caller(monkeypatch, usage_db):

    user_id = _make_user(usage_db)

    def boom(_batch):
        raise RuntimeError("database is on fire")

    monkeypatch.setattr(usage_mod, "_upsert_many", boom)
    with bind_user(user_id, "chat"):
        record_call("anthropic", "claude-x", {"usage": {"input_tokens": 1}})
    usage_mod.flush()


def test_a_failed_flush_keeps_the_counters_for_the_next_one(monkeypatch, usage_db):

    user_id = _make_user(usage_db)

    attempts = []
    working = usage_mod._upsert_many

    def boom(batch):
        attempts.append(dict(batch))
        raise RuntimeError("database is on fire")

    monkeypatch.setattr(usage_mod, "_upsert_many", boom)
    with bind_user(user_id, "chat"):
        record_call("anthropic", "claude-x", {"usage": {"input_tokens": 1}})
    usage_mod.flush()
    assert len(attempts) >= 1

    # Now let it succeed: the counters must still be there to write. Restored
    # by name rather than `monkeypatch.undo()`, which would also undo the
    # fixture's redirection of `SessionLocal` to the test database.
    monkeypatch.setattr(usage_mod, "_upsert_many", working)
    usage_mod.flush()

    session = usage_db()
    assert usage_summary(session, user_id)["total"]["calls"] == 1
    session.close()


def test_one_statement_for_calls_that_share_a_slice(monkeypatch, usage_db):

    user_id = _make_user(usage_db)

    batches = []
    original = usage_mod._upsert_many

    def _counted(batch):
        batches.append(dict(batch))
        return original(batch)

    monkeypatch.setattr(usage_mod, "_upsert_many", _counted)

    with bind_user(user_id, "job_rerank"):
        for _ in range(27):
            record_call("anthropic", "claude-x", {"usage": {"input_tokens": 5, "output_tokens": 1}})
        assert batches == [], "recording must not write per call"
    usage_mod.flush()

    assert len(batches) == 1, f"expected one write for the whole unit, got {len(batches)}"
    assert len(batches[0]) == 1, "27 calls sharing a slice must collapse to one row"

    session = usage_db()
    total = usage_summary(session, user_id)["total"]
    assert total["calls"] == 27
    assert total["tokens"] == 27 * 6, "input and output both survive the coalesce"
    session.close()


def test_thread_entry_binding_covers_workers_that_start_a_fresh_context(usage_db):

    import threading

    user_id = _make_user(usage_db)
    leaked_owner = []

    def worker(bind: bool):
        leaked_owner.append(current_owner()[0])
        if bind:
            bind_usage_owner(user_id)
            usage_mod.set_task("job_fit")
        record_call("anthropic", "claude-x", {"usage": {"input_tokens": 5, "output_tokens": 1}})

    for bind in (True, True, False):
        thread = threading.Thread(target=worker, args=(bind,))
        thread.start()
        thread.join()

    assert leaked_owner == [None, None, None], "context leaked across threads"

    # These threads use the bare `bind_usage_owner` setter and exit without
    # touching any of the boundaries that flush in production (the HTTP
    # middleware, the worker's run, `reset_usage_owner`). The subject here is
    # context propagation, so the flush is explicit rather than incidental.
    usage_mod.flush()

    session = usage_db()
    assert usage_summary(session, user_id)["total"]["calls"] == 2
    session.close()
