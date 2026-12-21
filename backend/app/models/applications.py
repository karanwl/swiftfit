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

class Application(Base):


    __tablename__ = "applications"
    __table_args__ = (
        Index("ix_applications_user_created", "user_id", "created_at"),
        Index("ix_applications_user_status_updated", "user_id", "status", "updated_at"),
        UniqueConstraint("user_id", "job_id", name="uq_applications_user_job"),
        UniqueConstraint("id", "user_id", name="uq_applications_id_user"),
        ForeignKeyConstraint(
            ["job_id", "user_id"],
            ["jobs.id", "jobs.user_id"],
            name="fk_applications_owned_job",
        ),
        ForeignKeyConstraint(
            ["tailored_run_id", "user_id"],
            ["agent_runs.id", "agent_runs.user_id"],
            name="fk_applications_owned_tailored_run",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    job_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    status: Mapped[str] = mapped_column(String(40), default="interested", nullable=False)
    tailored_run_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    reason: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    manual: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    manual_latex_saved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    manual_latex_saved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resume_latex: Mapped[str] = mapped_column(Text, default="", nullable=False)
    resume_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # First known submission, not row creation or its last stage update. Older
    # applications remain unknown rather than acquiring an invented date.
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    submission_source: Mapped[str] = mapped_column(String(24), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    # A FOREIGN KEY ALONE DOES NOT ORDER THE FLUSH. SQLAlchemy derives statement
    # order from `relationships`; a bare FK column is invisible to the unit of
    # work, so whether the `agent_runs` INSERT ran before the `applications`
    # INSERT/UPDATE that points at it came down to set-iteration order over
    # mappers — which is hash order, and therefore luck. It held only so long as
    # nothing moved. Declaring the relationship states the dependency that the
    # composite FK above already expresses in SQL.
    tailored_run = relationship(
        "AgentRun",
        primaryjoin="Application.tailored_run_id == AgentRun.id",
        foreign_keys="Application.tailored_run_id",
    )

