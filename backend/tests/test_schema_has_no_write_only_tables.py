

from __future__ import annotations

import ast
import os
import pathlib

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

from app.models.tables import Base  # noqa: E402

DROPPED = {
    "job_search_titles",
    "job_search_metrics",
    "job_search_source_runs",
    "job_search_diagnostics",
    "followed_companies",
}


def test_the_dropped_tables_are_gone_from_the_orm():

    assert DROPPED.isdisjoint(set(Base.metadata.tables))


def test_no_code_references_the_dropped_models():

    names = {
        "JobSearchTitle", "JobSearchMetric", "JobSearchSourceRun",
        "JobSearchDiagnostic", "FollowedCompany",
    }
    offenders: list[str] = []
    for path in pathlib.Path("app").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        used = {
            node.id for node in ast.walk(tree) if isinstance(node, ast.Name)
        } | {
            node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
        } | {
            alias.name for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        }
        offenders += [f"{path}: {name}" for name in names & used]
    assert not offenders, offenders


def test_the_jd_recovery_claim_column_is_gone():

    assert "jd_recovery_claimed_until" not in Base.metadata.tables["jobs"].columns


def test_the_search_path_no_longer_calls_the_dropped_writers():

    source = pathlib.Path("app/services/resumes/normalized_storage.py").read_text(encoding="utf-8")
    defined = {
        node.name
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef)
    }
    assert defined.isdisjoint({
        "replace_search_metrics", "add_source_run", "replace_search_titles",
        "replace_search_diagnostics", "load_search_diagnostics",
    })
