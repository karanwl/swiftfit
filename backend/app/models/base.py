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
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import TypeDecorator

class JSONDocument(TypeDecorator):
    """JSONB that never carries U+0000 to the server.

    Postgres jsonb rejects ``\\u0000`` outright ("unsupported Unicode escape
    sequence"), and one such character anywhere in a document fails the
    whole statement. Model replies and PDF text extraction both produce it
    occasionally; the LLM boundary strips its own, this is the guard for
    every other path into a JSON column. A document with no NUL — nearly all
    of them — is returned as-is after one read-only walk; only a tainted one
    is rebuilt.
    """

    impl = JSONB
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(JSON())
        return dialect.type_descriptor(JSONB())

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return _strip_nul(value)

def _has_nul(value) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_nul(item) for item in value)
    return False

def _strip_nul(value):
    if not _has_nul(value):
        return value
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {key: _strip_nul(item) for key, item in value.items()}
    return [_strip_nul(item) for item in value]

def json_document():


    return JSONDocument()

SINGLETON_RUN_KINDS = ("match_rebuild", "job_search")

LIVE_RUN_STATUSES = ("queued", "running")

def _live_kinds_predicate() -> str:
    kinds = ", ".join(f"'{kind}'" for kind in SINGLETON_RUN_KINDS)
    statuses = ", ".join(f"'{status}'" for status in LIVE_RUN_STATUSES)
    return f"status IN ({statuses}) AND kind IN ({kinds})"

FINAL_RESUME_ARTIFACT = "final_resume"
