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

class User(Base):


    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(400), default="", nullable=False)
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    #: THIS ACCOUNT'S SESSION GENERATION. Stamped into every token at sign-in
    #: and compared on every request, so bumping it ends every outstanding
    #: session for this account and nobody else's. Before it existed the only
    #: revocation available was rotating AUTH_SECRET — which, because
    #: `core/secrets` derives the credential-encryption key from AUTH_SECRET
    #: when SECRETS_KEY is unset, would also have destroyed every user's stored
    #: provider keys. See migration 0101.
    token_version: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class UserSettings(Base):


    __tablename__ = "user_settings"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    llm_config: Mapped[dict] = mapped_column(json_document(), default=dict, nullable=False)
    tailoring_prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: Length, section order and per-section depth — see services/resume_shape.
    #: NULLABLE, and that is load-bearing: "never asked" and "asked, chose
    #: auto" are different states, and only the first should still be prompted.
    resume_shape: Mapped[dict | None] = mapped_column(json_document(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class AdminSetting(Base):


    __tablename__ = "admin_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(json_document(), default=dict, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(320), default="", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

