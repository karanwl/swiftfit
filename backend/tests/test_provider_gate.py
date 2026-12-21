from __future__ import annotations

import threading
import time

import pytest

from app.services import provider_gate


@pytest.fixture
def gated(db_sessions, monkeypatch):
    """Point the gate at the test database and give it a known ceiling."""

    import app.db

    monkeypatch.setattr(app.db, "SessionLocal", db_sessions)
    settings = __import__("app.core.config", fromlist=["config"]).get_settings()
    monkeypatch.setattr(settings, "llm_gate_enabled", True, raising=False)
    monkeypatch.setattr(settings, "llm_max_concurrent_calls", 2, raising=False)
    monkeypatch.setattr(settings, "llm_max_concurrent_calls_by_provider", "", raising=False)
    monkeypatch.setattr(settings, "llm_gate_wait_seconds", 0.2, raising=False)
    return settings


# ---------------------------------------------------------------------------
# What the budget is charged to


def test_a_users_own_api_key_gets_its_own_budget(monkeypatch):
    """Somebody paying their own rate limit must not queue behind the fleet."""

    from app.services import llm

    monkeypatch.setattr(llm, "server_key_for", lambda provider: "server-key")

    shared = provider_gate.budget_key("openrouter", "server-key")
    none_given = provider_gate.budget_key("openrouter", None)
    mine = provider_gate.budget_key("openrouter", "sk-my-own-key")

    assert shared == none_given == "openrouter"
    assert mine != shared
    assert mine.startswith("openrouter:byo:")


def test_the_budget_key_never_carries_the_credential(monkeypatch):

    from app.services import llm

    monkeypatch.setattr(llm, "server_key_for", lambda provider: "server-key")
    key = provider_gate.budget_key("openrouter", "sk-secret-value-9876")
    assert "sk-secret-value-9876" not in key
    assert len(key) <= 80, "the key must fit the column it is written to"


def test_a_per_provider_override_beats_the_default(gated, monkeypatch):

    monkeypatch.setattr(
        gated, "llm_max_concurrent_calls_by_provider", "openrouter=11,anthropic=3", raising=False
    )
    assert provider_gate.limit_for("openrouter") == 11
    assert provider_gate.limit_for("anthropic") == 3
    assert provider_gate.limit_for("openai") == 2
    assert provider_gate.limit_for("openrouter:byo:abc123") == 11, (
        "a user's own budget lost the provider's configured ceiling"
    )


# ---------------------------------------------------------------------------
# The ceiling itself


def test_the_ceiling_holds_across_threads(gated):

    peak = 0
    live = 0
    lock = threading.Lock()
    barrier = threading.Barrier(6)

    def _call() -> None:
        nonlocal peak, live
        barrier.wait()
        with provider_gate.permit_for_budget("openrouter") as held:
            if not held:
                return
            with lock:
                live += 1
                peak = max(peak, live)
            time.sleep(0.05)
            with lock:
                live -= 1

    threads = [threading.Thread(target=_call) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert peak <= 2, f"{peak} calls held a permit against a ceiling of 2"


def test_a_released_permit_is_reusable(gated):

    with provider_gate.permit_for_budget("openrouter") as first:
        assert first is True
    for _ in range(4):
        with provider_gate.permit_for_budget("openrouter") as again:
            assert again is True, "a released permit was not handed out again"


def test_budgets_do_not_share_permits(gated):

    with provider_gate.permit_for_budget("openrouter") as a, \
            provider_gate.permit_for_budget("anthropic") as b, \
            provider_gate.permit_for_budget("openrouter:byo:deadbeef") as c:
        assert (a, b, c) == (True, True, True)


def test_an_expired_permit_is_taken_back(gated, db_sessions, monkeypatch):
    """A SIGKILLed holder costs one lease, not a permanently missing permit."""

    monkeypatch.setattr(provider_gate, "SLOT_TTL_SECONDS", 0, raising=False)
    with provider_gate.permit_for_budget("openrouter"):
        for _ in range(4):
            with provider_gate.permit_for_budget("openrouter") as held:
                assert held is True


# ---------------------------------------------------------------------------
# Fail-open, which is the whole safety argument


def test_a_saturated_budget_proceeds_rather_than_refusing(gated):
    """The gate smooths a burst; it must never become a new way to fail."""

    held = []
    with provider_gate.permit_for_budget("openrouter") as a, \
            provider_gate.permit_for_budget("openrouter") as b:
        held.extend([a, b])
        start = time.monotonic()
        with provider_gate.permit_for_budget("openrouter") as third:
            waited = time.monotonic() - start
            assert third is False, "the third call was gated when it should have proceeded"
    assert held == [True, True]
    assert waited >= 0.2, "it proceeded without waiting out the configured window"


def test_a_database_that_cannot_answer_does_not_stop_the_call(gated, monkeypatch):

    import app.db

    def _broken():
        raise RuntimeError("no database")

    monkeypatch.setattr(app.db, "SessionLocal", _broken)
    with provider_gate.permit_for_budget("openrouter") as held:
        assert held is False, "a gate outage became an app outage"


def test_the_gate_can_be_turned_off(gated, monkeypatch):

    monkeypatch.setattr(gated, "llm_gate_enabled", False, raising=False)
    with provider_gate.permit_for_budget("openrouter") as held:
        assert held is False


def test_a_local_model_is_not_gated(gated):

    with provider_gate.permit_for_budget("ollama") as held:
        assert held is False, "a model on this box was queued against a rate limit it does not have"


# ---------------------------------------------------------------------------
# The permit must not BE a connection


def test_waiting_for_a_permit_holds_no_database_connection(gated, db_sessions, monkeypatch):
    """The reason this is a row with an expiry and not an advisory lock.

    A permit is held for the length of a model call — minutes — and waited on
    for up to `llm_gate_wait_seconds`. If either of those held a pooled
    connection, the gate would cause the contention it exists to relieve: on
    the worker tier that is one connection out of eight, per waiting slot.

    Sampled BETWEEN attempts rather than inside a patched `time.sleep`, which
    would be a patch of the shared `time` module and would let any background
    thread left over by another test take the measurement.
    """

    import threading

    from sqlalchemy import event

    engine = db_sessions.kw["bind"]
    held = {"n": 0, "peak_between_attempts": 0}
    this_thread = threading.get_ident()

    def _out(*_a):
        if threading.get_ident() == this_thread:
            held["n"] += 1

    def _in(*_a):
        if threading.get_ident() == this_thread:
            held["n"] -= 1

    real_try_acquire = provider_gate._try_acquire

    def _sampling_try_acquire(*args, **kwargs):
        # Entered between attempts: the previous attempt's session has closed
        # and this one has not opened. Nothing should be checked out here.
        if threading.get_ident() == this_thread:
            held["peak_between_attempts"] = max(held["peak_between_attempts"], held["n"])
        return real_try_acquire(*args, **kwargs)

    monkeypatch.setattr(provider_gate, "_try_acquire", _sampling_try_acquire)
    event.listen(engine, "checkout", _out)
    event.listen(engine, "checkin", _in)
    try:
        # Both permits taken, so the third call has to wait them out and makes
        # several attempts rather than succeeding on the first.
        with provider_gate.permit_for_budget("openrouter"), \
                provider_gate.permit_for_budget("openrouter"):
            with provider_gate.permit_for_budget("openrouter"):
                pass
    finally:
        event.remove(engine, "checkout", _out)
        event.remove(engine, "checkin", _in)

    assert held["peak_between_attempts"] == 0, (
        f"{held['peak_between_attempts']} connection(s) held between permit attempts"
    )


def test_a_stamped_cooldown_is_observed_and_then_clears(db_sessions, monkeypatch):
    """A cooldown stamped on a budget is seen as active until it passes.

    Regression for the naive-vs-aware datetime comparison: SQLite returns a
    timezone-naive `cooldown_until`, and comparing it against the aware `_now()`
    used to raise TypeError, which the caller's broad except turned into
    "gate unavailable, proceed" — silently disabling the cooldown.
    """

    import app.db

    monkeypatch.setattr(app.db, "SessionLocal", db_sessions)
    from datetime import datetime, timedelta, timezone

    from app.models.tables import LlmBudgetCooldown

    with db_sessions() as db:
        db.add(LlmBudgetCooldown(budget_key="openai", cooldown_until=datetime.now(timezone.utc) + timedelta(seconds=30)))
        db.commit()

    with db_sessions() as db:
        assert provider_gate.in_cooldown(db, "openai") is True

    # Once the stamp has passed, the budget is no longer cooling down.
    with db_sessions() as db:
        row = db.get(LlmBudgetCooldown, "openai")
        row.cooldown_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    with db_sessions() as db:
        assert provider_gate.in_cooldown(db, "openai") is False
