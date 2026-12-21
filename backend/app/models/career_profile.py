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

class CareerProfile(Base):


    __tablename__ = "career_profiles"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    ideal_role_profile: Mapped[str] = mapped_column(Text, default="", nullable=False)
    target_title_count: Mapped[int | None] = mapped_column(nullable=True)
    resume_parsed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: What the user answered in the role interview, and what was derived from it.
    #:
    #: `{"answers": [{"id", "question", "values": [...], "note": ""}],
    #:   "seniority": "", "management": ""}`
    #:
    #: Kept alongside `ideal_role_profile` rather than replaced by it. The
    #: paragraph is what gets embedded; these are what it was written FROM, so a
    #: user revising their profile does not re-answer an interview and a better
    #: composer can be re-run over the same evidence. `seniority` is also the one
    #: structured field ranking needs — `role_shape.shape_penalty` used to parse
    #: it out of a LEVEL line, and a fixed-vocabulary answer beats a regex over
    #: prose.
    role_answers: Mapped[dict | None] = mapped_column(json_document(), nullable=True)
    title_refresh_last_count: Mapped[int] = mapped_column(default=0, nullable=False)
    #: How many rungs of EPOCH_LADDER this user's decisions have passed.
    #: Derived artifacts (the learned reject-title document) are rebuilt only
    #: when this advances, and it is what enters `match_set_fingerprint` — so a
    #: user's stored ranking is invalidated O(log n) times over their lifetime
    #: instead of once per click. See app/services/users/engagement_learning.py.
    learning_epoch: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    learning_epoch_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class CareerResumeRisk(Base):
    __tablename__ = "career_resume_risks"
    __table_args__ = (UniqueConstraint("user_id", "risk_key", name="uq_career_resume_risks_user_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    risk_key: Mapped[str] = mapped_column(String(160), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    label: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    period: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    dismissed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


