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
from app.models.base import (
    FINAL_RESUME_ARTIFACT, JSONDocument, LIVE_RUN_STATUSES,
    SINGLETON_RUN_KINDS, _has_nul, _live_kinds_predicate,
    _strip_nul, json_document, )


class TailoringPromptPreset(Base):
    """A named tailoring rulebook the user can switch back to.

    SEPARATE FROM THE ACTIVE PROMPT, which stays on `user_settings`. A preset is
    a saved copy, not a pointer: switching to one COPIES its body into
    `tailoring_prompt`, so editing the active prompt afterwards never silently
    rewrites the thing the user saved to get back to. That is the whole value of
    "save it under a name" — it has to still be there after you experiment.
    """

    __tablename__ = "tailoring_prompt_presets"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    #: SAVING THE SAME NAME TWICE IS AN UPDATE, not a second row. Anything else
    #: turns "save as I go" into a list of six things called "mine".
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_tailoring_preset_user_name"),
    )

class AgentRun(Base):


    __tablename__ = "agent_runs"
    __table_args__ = (
        Index("ix_agent_runs_user_created", "user_id", "created_at"),
        Index("ix_agent_runs_status_updated", "status", "updated_at"),
        Index("ix_agent_runs_user_kind_status", "user_id", "kind", "status"),
        UniqueConstraint("id", "user_id", name="uq_agent_runs_id_user"),
        # The claim query's index. Partial, because the queue is a tiny and
        # short-lived subset of a table that keeps every run it has ever
        # executed — a full index would be mostly history nobody claims.
        Index(
            "ix_agent_runs_queue",
            "priority",
            "available_at",
            postgresql_where=text("status = 'queued'"),
            sqlite_where=text("status = 'queued'"),
        ),
        # THE PER-USER BUDGET'S INDEX, and it is a partial one for the same
        # reason the queue index above is. The claim's correlated subquery
        # counts a user's RUNNING runs by lane, and it runs once per candidate
        # row on every poll of every slot. Against
        # `ix_agent_runs_user_kind_status` that is an index scan over every run
        # the account has ever completed — history this query has no interest
        # in. Restricted to `running`, it scans the handful that are live.
        Index(
            "ix_agent_runs_user_running",
            "user_id",
            "kind",
            postgresql_where=text("status = 'running'"),
            sqlite_where=text("status = 'running'"),
        ),
        # One live run per user per singleton kind, enforced by the database.
        # The application still checks first — it wants to RETURN the live run's
        # id, not an error — but the check is a read followed by a write with a
        # multi-second gap, and two tabs land in it routinely.
        Index(
            "uq_agent_runs_user_kind_live",
            "user_id",
            "kind",
            unique=True,
            postgresql_where=text(_live_kinds_predicate()),
            sqlite_where=text(_live_kinds_predicate()),
        ),
        # One run per idempotency token, per user. A double-click or a retried
        # request carries the same token and hits this instead of enqueueing a
        # second run; the enqueue path handles the IntegrityError by returning
        # the existing run.
        Index(
            "uq_agent_runs_idempotency",
            "user_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
            sqlite_where=text("idempotency_key IS NOT NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="queued", nullable=False)
    kind: Mapped[str] = mapped_column(String(30), default="tailoring", nullable=False)
    company: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    role_title: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    job_url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    input: Mapped[dict] = mapped_column(json_document(), default=dict, nullable=False)
    result: Mapped[dict | None] = mapped_column(json_document(), nullable=True)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    next_event_sequence: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: Which worker holds the claim. Diagnostic — the lease is what expires.
    claimed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: When this claim goes stale. NULL for anything not currently claimed.
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: The earliest this run may be claimed. Now, unless a retry pushed it out.
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    #: Higher is sooner. Work a user is watching outranks a speculative warm-up.
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: The instant past which this run is failed if it has not finished. Set at
    #: enqueue from the lane's deadline; a run that waits in the queue is NOT
    #: failed for waiting — it is failed only when this absolute deadline passes.
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Bumped on every claim. The fencing token: a status write that names the
    #: wrong epoch matched zero rows and is dropped, so a worker that lost its
    #: lease cannot overwrite the new owner's result.
    lease_epoch: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: Set by the cancel endpoint; the owning worker observes it and commits the
    #: terminal `cancelled` status itself, so a cancel can never be overwritten
    #: by a racing `completed`.
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: How many times this run was deferred for a provider rate limit. Rate-limit
    #: deferrals do not count toward `attempts`; this column bounds them instead
    #: so a provider outage cannot defer a run forever.
    rate_limit_deferrals: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: The last classified failure reason (`rate_limited`, `provider_transient`,
    #: `bug`, ...), for diagnostics. Never drives a transition by itself.
    last_error_class: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    #: Client-supplied idempotency token. Unique per user, so a double-click or
    #: a retried request cannot enqueue a duplicate run.
    idempotency_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class ExternalTailoringStep(Base):
    """Durable MCP handoff for a graph-owned model call.

    The current call and its version live here rather than in a best-effort
    checkpoint. The graph is replayed from its immutable work order after each
    accepted answer; completed calls are loaded from strict checkpoints.
    """

    __tablename__ = "external_tailoring_steps"

    run_id: Mapped[str] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), primary_key=True
    )
    phase: Mapped[str] = mapped_column(String(24), nullable=False, default="advancing")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    step_key: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    agent: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    request: Mapped[dict] = mapped_column(json_document(), nullable=False, default=dict)
    answer_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    prior_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prior_answer_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    feedback: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: What the assistant has already been sent in this run (segment id ->
    #: first stage version), so later stages can reference unchanged text.
    #: Transport only; see app/services/integrations/external_transport.py.
    transport: Mapped[dict] = mapped_column(json_document(), nullable=False, default=dict)
    lease_token: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The waiting stage's idle deadline. Set when a stage is issued and renewed
    # by reads and heartbeats on that stage, never past
    # `stage_issued_at + STAGE_MAX_DURATION`.
    stage_deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # When the current waiting stage was issued; bounds every renewal.
    stage_issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

class AgentEvent(Base):
    __tablename__ = "agent_events"
    __table_args__ = (UniqueConstraint("run_id", "sequence", name="uq_agent_events_run_sequence"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False)
    sequence: Mapped[int] = mapped_column(nullable=False)
    agent: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    message: Mapped[str] = mapped_column(Text, default="", nullable=False)
    data: Mapped[dict] = mapped_column(json_document(), default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class AgentArtifact(Base):


    __tablename__ = "agent_artifacts"
    __table_args__ = (UniqueConstraint("run_id", "name", name="uq_agent_artifacts_run_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(50), default="json", nullable=False)
    data: Mapped[dict] = mapped_column(json_document(), default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class AgentRunCheckpoint(Base):
    """One completed model pass, kept so a retry does not repeat it.

    WHY THIS EXISTS. A required stage that cannot complete — a provider
    timeout, a 429 that outlived the retry budget — raises
    `RetryableTailoringStageError`, and the worker requeues the WHOLE run. That
    is the right call for quality (the alternative was shipping a shorter
    pipeline and calling it done) and a bad deal for cost and latency: a
    failure in the fill pass threw away five completed passes and their spend,
    and three of those round trips exhausted `WORKER_MAX_ATTEMPTS` and reached
    the user as "please try again".

    WHY THE KEY IS A PROMPT HASH RATHER THAN A STAGE NAME. It makes the
    checkpoints a CHAIN. Every stage's prompt contains the previous stage's
    output, so if anything upstream comes back different the downstream key
    differs too and the stale entry is simply never looked up. A stage name
    would need explicit invalidation, and the retry paths in the filler call
    the same stage twice with different prompts — which under a name key would
    silently return the first call's answer to the second call's question.

    The rows are deleted when the run reaches a terminal state: this is a
    resumption buffer, not a record.
    """

    __tablename__ = "agent_run_checkpoints"
    __table_args__ = (
        UniqueConstraint("run_id", "step_key", name="uq_agent_run_checkpoint_step"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: sha256 of agent + provider + model + the full prompt. Never the prompt.
    step_key: Mapped[str] = mapped_column(String(64), nullable=False)
    agent: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    data: Mapped[dict] = mapped_column(json_document(), default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class SchedulerLease(Base):


    __tablename__ = "scheduler_leases"

    name: Mapped[str] = mapped_column(String(80), primary_key=True)
    lease_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
