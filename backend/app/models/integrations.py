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


class AssistantClient(Base):
    """An AI assistant (Claude, ChatGPT, any MCP host) registered to connect.

    WRITTEN BY OAUTH DYNAMIC CLIENT REGISTRATION, not by a person. A host
    registers itself the first time somebody adds SwiftFit to it, and the row is
    the host's identity — its name and the redirect URIs a code may be sent to.
    It grants nothing on its own: access is an `AssistantToken`, issued only
    after a signed-in person approves the host on the consent page.

    `client_info` is the SDK's `OAuthClientInformationFull` as JSON, stored
    whole so the server can hand it back unchanged on every request.
    """

    __tablename__ = "assistant_clients"

    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_info: Mapped[dict] = mapped_column(json_document(), default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

class AssistantToken(Base):
    """Every credential the assistant connector hands out, in one table.

    FOUR KINDS, ONE LIFECYCLE. `request` is a pending authorization (the
    consent page's key), `code` the one-use authorization code, `access` and
    `refresh` the tokens a host holds. They share a table because they share a
    life: a `family` ties together everything one approval produced, so revoking
    a host revokes all of it at once, and a refresh rotates within the family.

    ONLY HASHES OF THE CODE AND THE TOKENS ARE STORED, as with partner keys. A
    `request` row is the exception: its id travels in the consent page URL, it
    grants nothing until a signed-in person approves it, and the code it then
    produces goes only to the redirect URI the host registered.

    `token_version` is the user's at approval. "Sign out everywhere" bumps the
    user's version, and a token minted under the old one stops working — so the
    connector is signed out along with every browser.
    """

    __tablename__ = "assistant_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_assistant_tokens_hash"),
        Index("ix_assistant_tokens_family", "family"),
        Index("ix_assistant_tokens_user_kind", "user_id", "kind"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    family: Mapped[str] = mapped_column(String(64), nullable=False)
    client_id: Mapped[str] = mapped_column(
        ForeignKey("assistant_clients.client_id", ondelete="CASCADE"), nullable=False
    )
    #: NULL only on a `request` nobody has approved yet.
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    scopes: Mapped[list] = mapped_column(json_document(), default=list, nullable=False)
    #: The authorization request as the host sent it: redirect URI, PKCE
    #: challenge, state, resource. Carried from `request` to `code`.
    data: Mapped[dict] = mapped_column(json_document(), default=dict, nullable=False)
    token_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: A code or a request is single-use; a refresh is spent when rotated.
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AgentApiKey(Base):
    """A key an agent uses to call SwiftFit's HTTP tool API (`/api/v1`).

    THE SAME TOOLS AS THE MCP CONNECTOR, FOR AGENTS THAT DO NOT SPEAK MCP: a
    script, an OpenAI or LangChain agent, n8n. The person creates a key in
    Settings and pastes it into their agent; it acts as them with the tool
    permissions chosen at creation.

    ONLY THE SHA-256 OF THE KEY IS STORED. The key itself is shown once, at
    creation; `prefix` (its first characters) is what Settings shows so the
    person can tell keys apart.
    """

    __tablename__ = "agent_api_keys"
    __table_args__ = (UniqueConstraint("token_hash", name="uq_agent_api_keys_hash"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    prefix: Mapped[str] = mapped_column(String(24), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    permissions: Mapped[list] = mapped_column(json_document(), default=list, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
