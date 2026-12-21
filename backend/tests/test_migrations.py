"""The migration chain is what a fresh install runs, so it must produce exactly
the schema the models describe, on the default store (SQLite)."""

from __future__ import annotations

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

from app.migrate import alembic_config
from app.models.tables import Base


def _upgraded_engine(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'fresh.db'}"
    # migrations/env.py reads the URL through app.db.database_url.
    monkeypatch.setattr("app.db.database_url", lambda: url)
    command.upgrade(alembic_config(), "head")
    return create_engine(url)


def test_one_head(tmp_path):
    scripts = ScriptDirectory.from_config(alembic_config())
    assert len(scripts.get_heads()) == 1, "the migration chain has forked"


def test_every_revision_id_fits_the_version_column():
    scripts = ScriptDirectory.from_config(alembic_config())
    assert all(len(s.revision) <= 32 for s in scripts.walk_revisions())


def test_a_fresh_database_matches_the_models(tmp_path, monkeypatch):
    engine = _upgraded_engine(tmp_path, monkeypatch)
    with engine.connect() as connection:
        assert "agent_runs" in Base.metadata.tables
        assert connection.exec_driver_sql("SELECT count(*) FROM sqlite_master WHERE name='agent_runs'").scalar() == 1
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        diff = compare_metadata(context, Base.metadata)
    assert diff == [], diff
