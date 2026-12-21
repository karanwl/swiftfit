from datetime import date, datetime
from sqlalchemy import (
    Computed,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, query_expression, relationship
from app.db import Base

class LlmProviderSlot(Base):
    """One permit in a cross-process concurrency budget for a model provider.

    WHY A TABLE AND NOT A SEMAPHORE. The budget has to hold across PROCESSES —
    three web workers and however many lane worker units — and a
    `threading.Semaphore` is per process, so dividing a global number by a
    process count is only correct while every unit is up. Postgres is already
    the shared dependency of everything on this box and is 0.05 ms away over a
    unix socket.

    WHY NOT AN ADVISORY LOCK. `pg_try_advisory_lock` is session-scoped, so
    holding one across a model call means holding a pooled connection across a
    model call — the exact thing that took the free tools down. A row with an
    expiry holds nothing: acquire and release are each one short statement.

    The claim is the same `FOR UPDATE SKIP LOCKED` shape as `agent_runs`, and
    `expires_at` is what makes a SIGKILLed holder cost one lease rather than a
    permanently missing permit.
    """

    __tablename__ = "llm_provider_slots"
    __table_args__ = (
        UniqueConstraint("budget_key", "slot_index", name="uq_llm_provider_slot"),
        # The acquire query: free slots for one budget, cheapest first.
        Index("ix_llm_provider_slots_budget", "budget_key", "slot_index"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: `provider`, or `provider:byo:<hash>` for a user's own API key. A person
    #: paying their own rate limit must not queue behind the shared budget.
    budget_key: Mapped[str] = mapped_column(String(80), nullable=False)
    slot_index: Mapped[int] = mapped_column(Integer, nullable=False)
    holder: Mapped[str | None] = mapped_column(String(64), nullable=True)
    acquired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: A held slot past this instant is free. Longer than the request timeout,
    #: so a slow call keeps its permit and a dead process loses one.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

class LlmBudgetCooldown(Base):
    """A provider budget's shared cool-down after a rate limit.

    The concurrency gate (`llm_provider_slots`) counts calls in flight; it does
    not know that the provider said "wait until T before asking again". When any
    caller observes a 429, it stamps that instant here, and EVERY other caller on
    the same budget stops issuing new requests until it passes — in one process,
    across the fleet, and across the Admin and eval harnesses that share the same
    database and the same provider account. Without this, the gate's fail-open
    path let a synchronized herd through on top of the permitted calls, which is
    exactly the 429 storm the gate exists to stop.
    """

    __tablename__ = "llm_budget_cooldowns"
    __table_args__ = ()

    budget_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class LlmBudget(Base):
    """A per-provider-account token bucket (tokens and requests per minute).

    The concurrency gate stops too many calls in flight; it does not stop the
    fleet from collectively exceeding the account's TPM, because each in-flight
    call is a large token reservation and eight of them pass a 200k-TPM budget on
    their own. This bucket reserves each call's estimated token cost before it
    is issued and refunds the over-reservation after, so the fleet cannot exceed
    the account's token ceiling even with every concurrency slot full.

    `tpm`/`rpm` are zero when the operator has not stated the account's tier, in
    which case this bucket is inert and the concurrency gate is the whole limit —
    which is still a correct, if weaker, ceiling.
    """

    __tablename__ = "llm_budgets"

    budget_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    tpm: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rpm: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: Current token level (refilled on demand from `tpm` since `refilled_at`).
    tokens: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    #: Requests issued in the current window.
    requests: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    refilled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

class LlmUsageDaily(Base):


    __tablename__ = "llm_usage_daily"
    __table_args__ = (
        UniqueConstraint("user_id", "day", "task", "provider", "model", name="uq_llm_usage_daily_slice"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    task: Mapped[str] = mapped_column(String(48), default="", nullable=False)
    provider: Mapped[str] = mapped_column(String(24), default="", nullable=False)
    model: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    calls: Mapped[int] = mapped_column(default=0, nullable=False)
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
