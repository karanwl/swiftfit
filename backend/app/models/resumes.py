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

class InterviewPrep(Base):


    __tablename__ = "interview_preps"
    __table_args__ = (
        UniqueConstraint("application_id", name="uq_interview_preps_application"),
        ForeignKeyConstraint(
            ["application_id", "user_id"],
            ["applications.id", "applications.user_id"],
            ondelete="CASCADE",
            name="fk_interview_preps_owned_application",
        ),
        ForeignKeyConstraint(
            ["job_id", "user_id"],
            ["jobs.id", "jobs.user_id"],
            name="fk_interview_preps_owned_job",
        ),
        Index("ix_interview_preps_job", "job_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    application_id: Mapped[str] = mapped_column(String(64), nullable=False)
    job_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pack: Mapped[dict] = mapped_column(json_document(), default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class ResumeDocument(Base):


    __tablename__ = "resume_documents"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_resume_documents_user"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    candidate_name: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    source_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: The resume as a structured document, in the same shape the tailored side
    #: renders — `normalize_resume_for_latex`'s output. THIS IS THE CANONICAL
    #: COPY once it is set: `source_text` and the entry/skill rows below are
    #: both projections of it, rewritten together on every save.
    #:
    #: NULL for an account that has never edited its resume here. Those are
    #: served by projecting the rows UP into this shape on read, so the editor
    #: works before the column has ever been written. See
    #: `normalized_storage.load_base_resume`.
    structured: Mapped[dict | None] = mapped_column(json_document(), nullable=True)
    #: Section order and hidden sections for `structured`, exactly as a
    #: tailoring run's layout carries them. Rows have a `sort_order` within an
    #: entry type and nothing between types, so the order of the SECTIONS had
    #: no representation at all before this.
    layout: Mapped[dict | None] = mapped_column(json_document(), nullable=True)
    parsed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    #: The resume as it was immediately before the last thing that replaced it.
    #: One slot, not a history: the case people actually have is "undo what I
    #: just did". Held as the parsed shape rather than as rows, because it has
    #: to outlive the DELETE that clears those rows. See migration 0086.
    previous_snapshot: Mapped[dict | None] = mapped_column(json_document(), nullable=True)
    previous_snapshot_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    previous_snapshot_reason: Mapped[str] = mapped_column(
        String(80), default="", server_default="", nullable=False
    )

class ResumeSkill(Base):
    __tablename__ = "resume_skills"
    __table_args__ = (UniqueConstraint("document_id", "name", name="uq_resume_skills_document_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("resume_documents.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

class ResumeEntry(Base):


    __tablename__ = "resume_entries"
    __table_args__ = (
        CheckConstraint(
            "entry_type IN ('experience', 'project', 'education', 'certification')",
            name="ck_resume_entries_type",
        ),
        Index("ix_resume_entries_document_type_order", "document_id", "entry_type", "sort_order"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("resume_documents.id", ondelete="CASCADE"), nullable=False
    )
    entry_type: Mapped[str] = mapped_column(String(30), nullable=False)
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    organization: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    dates: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

class ResumeEntryBullet(Base):


    __tablename__ = "resume_entry_bullets"

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(
        ForeignKey("resume_entries.id", ondelete="CASCADE"), index=True, nullable=False
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
