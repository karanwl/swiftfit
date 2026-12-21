"""The shared JSON column type never sends U+0000 to the server.

Postgres jsonb rejects it ("unsupported Unicode escape sequence") and the
whole INSERT fails. The LLM boundary strips its own; this is the guard for
every other path into a JSON column.
"""

from sqlalchemy import Column, Integer, MetaData, Table, create_engine, insert, select
from sqlalchemy.dialects import postgresql

from app.models.tables import JSONDocument, _strip_nul, json_document

NUL = "\x00"


def test_clean_documents_are_passed_through_untouched():
    doc = {"a": ["b", {"c": "d"}], "n": 1, "f": 2.5, "z": None}
    assert _strip_nul(doc) is doc


def test_nul_is_dropped_at_any_depth():
    doc = {"a": "x" + NUL + "y", "l": ["p" + NUL, {"q": [NUL]}], "n": 1}
    assert _strip_nul(doc) == {"a": "xy", "l": ["p", {"q": [""]}], "n": 1}


def test_the_postgres_bind_carries_no_nul():
    table = Table("t", MetaData(), Column("id", Integer, primary_key=True), Column("data", json_document()))
    stmt = insert(table).values(data={"claims": ["Majlis Caf" + NUL]})
    compiled = stmt.compile(dialect=postgresql.dialect())
    processed = compiled._bind_processors["data"](compiled.construct_params()["data"])
    assert NUL not in str(processed)
    assert "Majlis Caf" in str(processed)


def test_sqlite_round_trip_still_works_and_is_scrubbed():
    engine = create_engine("sqlite://")
    metadata = MetaData()
    table = Table("t", metadata, Column("id", Integer, primary_key=True), Column("data", json_document()))
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(insert(table).values(data={"a": "b" + NUL + "c", "n": [1, NUL]}))
        assert conn.scalar(select(table.c.data)) == {"a": "bc", "n": [1, ""]}


def test_type_is_still_jsonb_on_postgres_for_migrations():
    assert isinstance(JSONDocument().load_dialect_impl(postgresql.dialect()), postgresql.JSONB)
