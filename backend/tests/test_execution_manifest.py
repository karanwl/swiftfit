"""The writer's execution contract: manifest, skeleton, and machine validation.

These pin the responsibility split the benchmark motivated: the planner decides
WHAT belongs, the resolved selection is the authoritative entry set, the skeleton
states WHICH slots exist, and the validator is the guarantee that the writer
materialised every required entry — not the prompt.
"""

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring.prompts import selection
from app.services.resumes.tailoring.pipeline import _present_and_content_keys  # noqa: E402


def _plan() -> dict:
    """Four entries on one scale: three roles + one required project."""
    return {
        "entry_ranking": [
            {"source_type": "role", "source_id": "swiftfit", "priority": 1, "relevance": "primary"},
            {"source_type": "project", "source_id": "browser-automation", "priority": 2, "relevance": "supporting"},
            {"source_type": "role", "source_id": "aesop", "priority": 3, "relevance": "primary"},
            {"source_type": "role", "source_id": "northgate", "priority": 4, "relevance": "secondary"},
        ],
        "role_plan": [
            {"source_id": "swiftfit", "employer": "SwiftFit", "title": "Founder",
             "relevance": "primary", "allocation": "keep", "priority": 1, "unique_themes": []},
            {"source_id": "aesop", "employer": "Aesop", "title": "SWE",
             "relevance": "primary", "allocation": "trim", "priority": 3, "unique_themes": []},
            {"source_id": "northgate", "employer": "Northgate", "title": "Ops",
             "relevance": "secondary", "allocation": "header", "priority": 4, "unique_themes": []},
        ],
        "project_plan": [
            {"source_id": "browser-automation", "name": "Browser Automation using LLM and Jev",
             "relevance": "supporting", "allocation": "keep", "priority": 2, "unique_themes": ["agentic"]},
        ],
    }


def test_the_manifest_requires_the_selected_project():
    resolved = selection.resolve_selection(_plan())
    manifest = selection.build_execution_manifest(resolved)

    assert manifest["ranked"] is True
    required = {(e["source_type"], e["source_id"]) for e in manifest["required_entries"]}
    assert ("project", "browser-automation") in required
    # A project carries exactly the same inclusion authority as a role.
    assert ("role", "northgate") in required


def test_the_skeleton_places_the_project_in_its_own_slot():
    resolved = selection.resolve_selection(_plan())
    skeleton = selection.build_entry_skeleton(resolved)

    assert skeleton is not None
    project_names = [p["name"] for p in skeleton["projects"]]
    assert "Browser Automation using LLM and Jev" in project_names
    role_companies = [r["company"] for r in skeleton["experience"]]
    assert role_companies == ["SwiftFit", "Aesop", "Northgate"]
    # Every slot starts empty — the writer POPULATES, it does not re-decide.
    assert all(s["bullets"] == [] for s in skeleton["projects"] + skeleton["experience"])


def test_the_validator_flags_a_missing_required_entry():
    resolved = selection.resolve_selection(_plan())
    # The writer dropped the project and reduced the header role's bullets to
    # zero (header needs no content), but kept swiftfit and aesop substantive.
    present = {"swiftfit", "aesop", "northgate"}
    content = {"swiftfit", "aesop"}
    violations = selection.validate_execution_manifest(resolved, present, content)

    missing = [v for v in violations if v["type"] == "missing_required_entry"]
    assert [v["key"] for v in missing] == ["browser-automation"]
    # northgate is header: present with no content is NOT a violation.
    assert not any(v["type"] == "missing_required_content" for v in violations)


def test_keep_and_trim_require_content_but_header_does_not():
    resolved = selection.resolve_selection(_plan())
    # swiftfit (keep) present but empty -> missing_required_content.
    violations = selection.validate_execution_manifest(
        resolved,
        {"swiftfit", "aesop", "northgate", "browser-automation"},
        {"aesop"},
    )
    content_missing = {v["key"] for v in violations if v["type"] == "missing_required_content"}
    assert "swiftfit" in content_missing
    assert "browser-automation" in content_missing
    # northgate is header — exempt from the content requirement.
    assert "northgate" not in content_missing


def test_an_omitted_entry_is_forbidden():
    plan = _plan()
    plan["role_plan"][2]["allocation"] = "omit"  # northgate -> omit
    resolved = selection.resolve_selection(plan)
    violations = selection.validate_execution_manifest(
        resolved,
        {"swiftfit", "aesop", "northgate", "browser-automation"},
        {"swiftfit", "aesop", "browser-automation"},
    )
    forbidden = [v for v in violations if v["type"] == "forbidden_entry_present"]
    assert [v["key"] for v in forbidden] == ["northgate"]


def test_present_and_content_keys_resolve_a_bad_draft():
    plan = _plan()
    # The writer's actual bad output: roles only, no project, header role with
    # bullets (content) — the deterministic matchers resolve it back to keys.
    draft = {"experience": [
        {"title": "Founder", "company": "SwiftFit", "bullets": ["Built a thing."]},
        {"title": "SWE", "company": "Aesop", "bullets": ["Wrote Python."]},
        {"title": "Ops", "company": "Northgate", "bullets": ["Scheduled shifts."]},
    ], "projects": {"items": []}}
    present, content = _present_and_content_keys(draft, plan)

    assert present == {"swiftfit", "aesop", "northgate"}
    assert "browser-automation" not in present
    assert content == {"swiftfit", "aesop", "northgate"}


def test_terminal_failure_is_a_domain_error_not_an_http_error():
    """After one failed repair, the run raises `WriterExecutionUnreachableError`
    with the violations attached — never an HTTP 502."""

    import pytest

    import app.services.resumes.tailoring.pipeline as pipeline

    class StubRuntime:
        def __init__(self):
            self.artifacts: dict = {}
            self.events: list = []
        def artifact(self, name, data):
            self.artifacts[name] = data
        def event(self, agent, status, message, data=None):
            self.events.append((agent, status, message, data))
        def update_run(self, **kwargs):
            self.update = kwargs
        def call_json_cached(self, *args, **kwargs):
            return {}  # the surgical repair returns nothing usable

    runtime = StubRuntime()
    state = {"base_resume": ""}
    plan = _plan()
    resolved = selection.resolve_selection(plan)
    manifest = selection.build_execution_manifest(resolved)
    # Bad draft: the required project is missing, header role empty.
    draft = {"experience": [
        {"title": "Founder", "company": "SwiftFit", "bullets": ["Built."]},
        {"title": "SWE", "company": "Aesop", "bullets": ["Wrote."]},
        {"title": "Ops", "company": "Northgate", "bullets": []},
    ], "projects": {"items": []}}

    with pytest.raises(pipeline.WriterExecutionUnreachableError):
        pipeline._enforce_execution_manifest(runtime, state, draft, resolved, manifest, plan)

    assert "writer_execution_failure" in runtime.artifacts
    payload = runtime.artifacts["writer_execution_failure"]
    assert payload["stage"] == "writer_execution"
    assert payload["reason"] == "execution_manifest_unsatisfied_after_repair"
    assert any(v["type"] == "missing_required_entry" for v in payload["violations"])
