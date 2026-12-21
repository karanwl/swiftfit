"""Cross-section entry selection: the global ranking and the inversion guard.

These pin the new selection contract independent of the prompts: `entry_ranking`
is ONE priority scale across roles AND projects; `relevance` is a pure
hiring-value judgement separate from `allocation`; a lower-priority entry may
displace a higher-priority one ONLY with a permitted `omission_reason` or when
the higher entry's unique_themes are already covered by stronger entries.
"""

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring.pipeline import (  # noqa: E402
    _printed_entry_keys,
    enforce_resolved_selection,
    enforce_role_plan,
)
from app.services.resumes.tailoring.prompts import selection
from app.services.resumes.tailoring.prompts.prompts import (  # noqa: E402
    plan_entry_allocation,
    plan_entry_omission_reason,
    plan_entry_ranking,
    plan_entry_relevance,
    plan_entry_source_id,
)
from app.services.resumes import resume_shape
from app.services.profile import career_profile


# ── Accessors ────────────────────────────────────────────────────────────────


def test_allocation_reads_the_new_field_then_the_legacy_one():
    assert plan_entry_allocation({"allocation": "keep"}) == "keep"
    assert plan_entry_allocation({"allocation": "KEEP"}) == "keep"
    assert plan_entry_allocation({"decision": "omit"}) == "omit"
    assert plan_entry_allocation({"allocation": "trim", "decision": "omit"}) == "trim"
    assert plan_entry_allocation({}) is None
    assert plan_entry_allocation(None) is None
    assert plan_entry_allocation("not a dict") is None


def test_relevance_and_omission_reason_validate_their_vocabularies():
    for value in ("primary", "supporting", "secondary", "irrelevant"):
        assert plan_entry_relevance({"relevance": value}) == value
    assert plan_entry_relevance({"relevance": "maybe"}) is None
    assert plan_entry_relevance({}) is None

    for value in ("redundant", "entry_cap", "section_hidden", "insufficient_evidence"):
        assert plan_entry_omission_reason({"omission_reason": value}) == value
    assert plan_entry_omission_reason({"omission_reason": "higher_priority_displacement"}) is None, (
        "the removed reason must no longer be accepted"
    )
    assert plan_entry_omission_reason({"omission_reason": "because reasons"}) is None
    assert plan_entry_omission_reason({}) is None


def test_entry_ranking_accepts_only_well_formed_items():
    plan = {"entry_ranking": [
        {"source_type": "role", "source_id": "swiftfit", "priority": 1, "relevance": "primary"},
        {"source_type": "project", "source_id": "aws", "priority": 2, "relevance": "supporting"},
        {"source_type": "nope", "source_id": "x", "priority": 3},        # bad type
        {"source_type": "role", "source_id": "", "priority": 4},          # no id
        {"source_type": "role", "source_id": "y", "priority": "high"},    # bad priority
        "not a dict",
    ]}
    ranking = plan_entry_ranking(plan)
    assert [item["source_id"] for item in ranking] == ["swiftfit", "aws"]
    assert plan_entry_ranking({}) == []
    assert plan_entry_ranking(None) == []


# ── resolve_selection ────────────────────────────────────────────────────────


def _ranked_plan():
    return {
        "entry_ranking": [
            {"source_type": "role", "source_id": "swiftfit", "priority": 1, "relevance": "primary"},
            {"source_type": "role", "source_id": "aesop", "priority": 2, "relevance": "primary"},
            {"source_type": "project", "source_id": "aws", "priority": 3, "relevance": "supporting"},
            {"source_type": "role", "source_id": "northgate", "priority": 4, "relevance": "secondary"},
        ],
        "role_plan": [
            {"source_id": "swiftfit", "employer": "SwiftFit", "title": "Founder",
             "relevance": "primary", "allocation": "keep", "priority": 1, "unique_themes": ["agentic"]},
            {"source_id": "aesop", "employer": "Aesop", "title": "SWE",
             "relevance": "primary", "allocation": "keep", "priority": 2, "unique_themes": []},
            {"source_id": "northgate", "employer": "Northgate", "title": "Ops",
             "relevance": "secondary", "allocation": "keep", "priority": 4, "unique_themes": []},
        ],
        "project_plan": [
            {"source_id": "aws", "name": "AWS Lakehouse",
             "relevance": "supporting", "allocation": "omit",
             "priority": 3, "unique_themes": ["lakehouse"]},
        ],
    }


def test_resolve_selection_is_one_cross_section_list():
    resolved = selection.resolve_selection(_ranked_plan())
    assert resolved["ranked"] is True
    assert resolved["selected_entries"] == ["swiftfit", "aesop", "northgate"]
    assert resolved["header_only_entries"] == []
    assert [e["key"] for e in resolved["excluded_entries"]] == ["aws"]
    assert resolved["excluded_entries"][0]["reason"] is None, (
        "an omit with no omission_reason must stay unexplained, not default to a permitted reason"
    )


def test_resolve_selection_degrades_to_legacy_without_a_ranking():
    # No `entry_ranking` AND no per-entry `priority`: not comparable across
    # sections, so selection simply follows each entry's own `decision`.
    plan = {
        "role_plan": [
            {"employer": "SwiftFit", "title": "Founder", "decision": "keep"},
            {"employer": "Northgate", "title": "Ops", "decision": "header"},
        ],
        "project_plan": [
            {"name": "AWS Lakehouse", "decision": "omit"},
        ],
    }
    resolved = selection.resolve_selection(plan)
    assert resolved["ranked"] is False
    assert resolved["selected_entries"] == ["founder_swiftfit"]
    assert resolved["header_only_entries"] == ["northgate_ops"]
    assert [e["key"] for e in resolved["excluded_entries"]] == ["aws_lakehouse"]


def test_resolve_selection_is_comparable_when_every_entry_has_a_priority():
    # The legacy `priority` on every entry is already a comparable cross-section
    # scale, so it is treated as ranked even without `entry_ranking`.
    plan = {
        "role_plan": [
            {"employer": "SwiftFit", "title": "Founder", "decision": "keep", "priority": 1},
            {"employer": "Northgate", "title": "Ops", "decision": "keep", "priority": 4},
        ],
        "project_plan": [
            {"name": "AWS Lakehouse", "decision": "keep", "priority": 3},
        ],
    }
    resolved = selection.resolve_selection(plan)
    assert resolved["ranked"] is True


# ── find_selection_violations ────────────────────────────────────────────────


def _included(resolved):
    return set(resolved["selected_entries"]) | set(resolved["header_only_entries"])


def test_an_unexplained_omission_is_a_selection_inversion():
    resolved = selection.resolve_selection(_ranked_plan())
    result = selection.find_selection_violations(resolved, _included(resolved))
    inv = [v for v in result["violations"] if v["type"] == "selection_inversion"]
    assert len(inv) == 1, result
    assert inv[0]["omitted"] == "aws"
    assert inv[0]["omitted_priority"] == 3
    assert inv[0]["printed"] == [{"entry": "northgate", "priority": 4}]
    assert inv[0]["claimed_reason"] is None


def test_a_verified_redundant_reason_is_not_an_inversion():
    plan = _ranked_plan()
    plan["project_plan"][0]["omission_reason"] = "redundant"
    plan["role_plan"][0]["unique_themes"] = ["agentic", "lakehouse"]  # stronger entry covers it
    resolved = selection.resolve_selection(plan)
    result = selection.find_selection_violations(resolved, _included(resolved))
    assert result["violations"] == []


def test_an_unverified_redundant_reason_is_still_an_inversion():
    # Claims "redundant" but the stronger entries do NOT cover its theme.
    plan = _ranked_plan()
    plan["project_plan"][0]["omission_reason"] = "redundant"
    resolved = selection.resolve_selection(plan)
    result = selection.find_selection_violations(resolved, _included(resolved))
    inv = [v for v in result["violations"] if v["type"] == "selection_inversion"]
    assert inv, "a redundant claim that is not actually covered must be flagged"


def test_section_hidden_is_verified_against_the_shape():
    plan = _ranked_plan()
    plan["project_plan"][0]["omission_reason"] = "section_hidden"
    resolved = selection.resolve_selection(plan)

    # Section actually hidden -> justified.
    ok = selection.find_selection_violations(
        resolved, _included(resolved), {"hidden_sections": {"projects"}},
    )
    assert ok["violations"] == []

    # Section NOT hidden -> the claimed reason is false -> inversion.
    flagged = selection.find_selection_violations(
        resolved, _included(resolved), {"hidden_sections": set()},
    )
    assert any(v["type"] == "selection_inversion" for v in flagged["violations"])


def test_entry_cap_is_verified_against_an_actual_cap():
    plan = _ranked_plan()
    plan["project_plan"][0]["omission_reason"] = "entry_cap"
    resolved = selection.resolve_selection(plan)

    # No cap stated -> the claim is false.
    no_cap = selection.find_selection_violations(
        resolved, _included(resolved), {"entry_caps": {}},
    )
    assert any(v["type"] == "selection_inversion" for v in no_cap["violations"])

    # A cap too large to explain it -> still false (only one stronger project).
    too_big = selection.find_selection_violations(
        resolved, _included(resolved), {"entry_caps": {"projects": 5}},
    )
    assert any(v["type"] == "selection_inversion" for v in too_big["violations"])


def test_insufficient_evidence_is_verified_from_source_counts():
    plan = _ranked_plan()
    plan["project_plan"][0]["omission_reason"] = "insufficient_evidence"
    resolved = selection.resolve_selection(plan)

    # Source has < 2 printable bullets for the project -> genuinely insufficient.
    ok = selection.find_selection_violations(
        resolved, _included(resolved), {"source_evidence": {"aws": 0}},
    )
    assert ok["violations"] == []

    # No source count at all -> cannot be VERIFIED insufficient -> flag.
    flagged = selection.find_selection_violations(
        resolved, _included(resolved), {"source_evidence": {}},
    )
    assert any(v["type"] == "selection_inversion" for v in flagged["violations"])


def test_a_dropped_selected_entry_is_missing_selected_entry():
    # A plan with no omitted entry: only a dropped selected entry can fire.
    plan = {
        "entry_ranking": [
            {"source_type": "role", "source_id": "swiftfit", "priority": 1},
            {"source_type": "role", "source_id": "aesop", "priority": 2},
            {"source_type": "role", "source_id": "northgate", "priority": 4},
        ],
        "role_plan": [
            {"source_id": "swiftfit", "employer": "SwiftFit", "title": "Founder",
             "allocation": "keep", "priority": 1, "unique_themes": ["agentic"]},
            {"source_id": "aesop", "employer": "Aesop", "title": "SWE",
             "allocation": "keep", "priority": 2, "unique_themes": []},
            {"source_id": "northgate", "employer": "Northgate", "title": "Ops",
             "allocation": "keep", "priority": 4, "unique_themes": []},
        ],
    }
    resolved = selection.resolve_selection(plan)
    # The writer prints swiftfit and northgate, but dropped aesop (#2).
    included = {"swiftfit", "northgate"}
    result = selection.find_selection_violations(resolved, included)
    missing = [v for v in result["violations"] if v["type"] == "missing_selected_entry"]
    assert missing, result
    assert missing[0]["entry"] == "aesop"
    assert missing[0]["priority"] == 2
    assert {"entry": "northgate", "priority": 4} in missing[0]["printed_lower"]
    # It is NOT reported as a selection_inversion.
    assert not any(v["type"] == "selection_inversion" for v in result["violations"])


def test_no_violations_without_a_comparable_ranking():
    # One entry ranked and one not: not comparable, so no violation is claimed.
    resolved = selection.resolve_selection({
        "role_plan": [
            {"employer": "Northgate", "title": "Ops", "decision": "keep", "priority": 4},
            {"employer": "Aesop", "title": "SWE", "decision": "keep"},
        ],
    })
    assert resolved["ranked"] is False
    assert selection.find_selection_violations(resolved, {"northgate_ops", "aesop_swe"}) == {"violations": []}


def test_find_selection_inversions_alias_returns_only_inversions():
    resolved = selection.resolve_selection(_ranked_plan())
    included = {"swiftfit", "northgate"}
    inversions = selection.find_selection_inversions(resolved, included)
    assert inversions == [] or all("omitted" in v for v in inversions)


# ── enforce_resolved_selection ───────────────────────────────────────────────


def _draft() -> dict:
    return {"resume": {
        "experience": [
            {"title": "Founder", "company": "SwiftFit", "dates": "2026 - Present",
             "bullets": ["Built a thing."]},
            {"title": "SWE", "company": "Aesop", "dates": "2024 - Present",
             "bullets": ["Wrote Python."]},
            {"title": "Ops", "company": "Northgate", "dates": "2018 - 2020",
             "bullets": ["Scheduled shifts."]},
        ],
        "projects": {"items": [
            {"name": "AWS Lakehouse", "bullets": ["Built a lakehouse."]},
        ]},
    }}


def test_enforce_resolved_selection_removes_the_excluded_entry_whole():
    draft = _draft()
    out, role_cuts, project_cuts = enforce_resolved_selection(draft, _ranked_plan())
    names = [(r.get("company"), r.get("title")) for r in out["resume"]["experience"]]
    assert ("SwiftFit", "Founder") in names
    assert ("Aesop", "SWE") in names
    assert ("Northgate", "Ops") in names, "northgate is selected in this plan"
    assert [p["name"] for p in out["resume"]["projects"]["items"]] == [], (
        "the omitted project must be removed whole"
    )
    assert any("AWS Lakehouse" in cut for cut in project_cuts), project_cuts


def test_enforce_resolved_selection_header_only_strips_bullets():
    plan = _ranked_plan()
    plan["role_plan"][2]["allocation"] = "header"  # northgate -> header
    out, role_cuts, _project_cuts = enforce_resolved_selection(_draft(), plan)
    northgate = next(r for r in out["resume"]["experience"] if r["company"] == "Northgate")
    assert northgate["bullets"] == []
    assert any("HEADER ONLY" in cut for cut in role_cuts), role_cuts


def test_enforce_resolved_selection_legacy_matches_the_old_two_pass_behaviour():
    plan = {
        "role_plan": [
            {"employer": "Northgate", "title": "Ops", "decision": "omit", "reason": "irrelevant"},
        ],
        "project_plan": [
            {"name": "AWS Lakehouse", "decision": "omit"},
        ],
    }
    draft = _draft()
    out, role_cuts, project_cuts = enforce_resolved_selection(draft, plan)
    names = [(r.get("company"), r.get("title")) for r in out["resume"]["experience"]]
    assert ("Northgate", "Ops") not in names
    assert [p["name"] for p in out["resume"]["projects"]["items"]] == []
    assert role_cuts and project_cuts


# ── _printed_entry_keys ──────────────────────────────────────────────────────


def test_printed_entry_keys_maps_draft_entries_to_plan_keys():
    plan = _ranked_plan()
    keys = _printed_entry_keys(_draft(), plan)
    assert "swiftfit" in keys
    assert "aesop" in keys
    assert "northgate" in keys
    # The omitted project is on the draft in this fixture, so its key prints;
    # the guard's "included" set is the caller's choice about what counts.
    assert "aws" in keys


# ── derive_required_sections ─────────────────────────────────────────────────


def test_derive_required_sections_follows_the_selection():
    plan = _ranked_plan()
    # Select the project, so the selection requires the projects section.
    plan["project_plan"][0]["allocation"] = "keep"
    resolved = selection.resolve_selection(plan)
    sections = selection.derive_required_sections(resolved)
    assert sections[0] == "experience"
    assert "projects" in sections


def test_derive_required_sections_never_hides_experience():
    resolved = selection.resolve_selection({
        "role_plan": [{"employer": "SwiftFit", "title": "Founder", "decision": "keep"}],
    })
    assert selection.derive_required_sections(resolved) == ["experience"]
