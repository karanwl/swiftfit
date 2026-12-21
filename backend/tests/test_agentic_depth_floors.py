"""Agentic (connected-assistant) runs get source-bounded minimums, not exits.

Measured 2026-10-17: every agentic draft carried 3 bullets per role and 1 per
project while the same jobs through the model API drafted 4-7 per role. The
prompts' "return the draft unchanged" / "a short page is finished" lines were
the exits taken. These tests hold that agentic prompts replace those exits with
floors the original resume itself can satisfy, and that model-API prompts are
byte-for-byte unchanged.
"""

from __future__ import annotations

from app.services.resumes.tailoring.prompts import prompts as P

BASE = """Jane Doe
jane@example.com · janedoe.dev

PROFESSIONAL SUMMARY
Engineer at Acme Corp and builder of side projects.

EXPERIENCE
Senior Engineer — Acme Corp — 2022 - Present
Python, PostgreSQL
- Built the billing service handling 2M invoices a month.
- Cut p95 latency 40% by rewriting the query layer.
- Migrated the queue to PostgreSQL with retries.
- Added structured logging to every request.
- Wrote the on-call runbook used by the platform team.
- Automated the release process with GitHub Actions.

Engineer — Beta Inc — 2020 - 2022
- Built the reporting API for 300 customers.
- Reduced nightly ETL from 4 hours to 40 minutes.

PROJECTS
Route Planner
FastAPI, OR-Tools
- Backtested a solver that cut travel distance 25% versus manual plans.
- Designed 20 REST endpoints with idempotency keys.
- Secured the API with role-based access.
- Cached distance matrices to avoid repeat lookups.

Tiny Script
- Wrote a one-off script to rename files in a folder.
"""

PLAN = {
    "role_plan": [
        {"employer": "Acme Corp", "title": "Senior Engineer", "allocation": "keep", "priority": 1},
        {"employer": "Beta Inc", "title": "Engineer", "allocation": "trim", "priority": 2},
    ],
    "project_plan": [
        {"name": "Route Planner", "allocation": "trim", "priority": 3},
        {"name": "Tiny Script", "allocation": "omit", "priority": 4},
    ],
}


def test_source_entry_bullets_reads_each_entry_and_skips_a_tech_line():
    assert len(P.source_entry_bullets(BASE, "Acme Corp", "Senior Engineer")) == 6
    assert len(P.source_entry_bullets(BASE, "Beta Inc", "Engineer")) == 2
    assert len(P.source_entry_bullets(BASE, "Route Planner")) == 4
    assert P.source_entry_bullets(BASE, "Nowhere Ltd") == []


def test_floors_are_capped_by_what_the_source_states():
    floors = {f["name"]: f["floor"] for f in P.agentic_depth_floors(BASE, PLAN, None)}
    assert floors["Acme Corp"] == 5            # keep: the aim, source has 6
    assert floors["Beta Inc"] == 2             # trim floor is 3, but the source states only 2
    assert floors["Route Planner"] == 2        # trim project
    assert "Tiny Script" not in floors         # omitted entries never get a floor


def test_writer_prompt_carries_the_floor_only_on_agentic_runs():
    regular = P.build_single_stage_tailoring_prompt(BASE, "Hiring engineers.", positioning_plan=PLAN)
    agentic = P.build_single_stage_tailoring_prompt(BASE, "Hiring engineers.", positioning_plan=PLAN, agentic=True)
    assert "MINIMUM DEPTH FOR THIS RUN" not in "".join(regular)
    text = "".join(agentic)
    assert "MINIMUM DEPTH FOR THIS RUN" in text
    assert "Senior Engineer — Acme Corp (keep): at least 5 bullet(s)" in text
    assert agentic[0] == regular[0], "the stable prefix (rulebook, source) is unchanged"


def test_fill_floor_is_half_the_ask_bounded_by_ask_and_source():
    assert P.agentic_fill_floor(17, 20) == 9
    assert P.agentic_fill_floor(3, 1) == 1
    assert P.agentic_fill_floor(2, 10) == 2
    assert P.agentic_fill_floor(0, 10) == 0
    assert P.agentic_fill_floor(8, 0) == 0


def test_project_restore_exit_is_replaced_only_on_agentic_runs():
    bullets = P.source_entry_bullets(BASE, "Route Planner")
    regular, _ = P.build_project_restore_prompt({"name": "Route Planner"}, bullets, {}, "JD")
    agentic, _ = P.build_project_restore_prompt({"name": "Route Planner"}, bullets, {}, "JD", agentic=True)
    assert "return an empty bullets array" in regular
    assert "return an empty bullets array" not in agentic
    assert "return exactly 3 bullets" in agentic


def _short_draft() -> dict:
    return {"resume": {
        "name": "Jane Doe",
        "experience": [
            {"title": "Senior Engineer", "company": "Acme Corp", "dates": "2022 - Present",
             "bullets": ["Built the billing service handling 2M invoices a month."]},
            {"title": "Engineer", "company": "Beta Inc", "dates": "2020 - 2022",
             "bullets": ["Built the reporting API for 300 customers."]},
        ],
    }}


def test_fill_prompt_replaces_the_exits_with_a_floor_only_on_agentic_runs():
    shortfall = {"pages": 0.55, "lines": 30, "bullets": 14}
    regular, _ = P.build_fill_prompt(BASE, "jd", _short_draft(), shortfall, positioning_plan=PLAN)
    agentic, _ = P.build_fill_prompt(BASE, "jd", _short_draft(), shortfall, positioning_plan=PLAN, agentic=True)
    assert "RETURN THE DRAFT UNCHANGED. That is a correct answer" in regular
    assert "THE ASK IS NOT REACHED - return what you have" in regular
    assert "THIS RUN HAS A MINIMUM: ADD AT LEAST" not in regular
    assert "RETURN THE DRAFT UNCHANGED. That is a correct answer" not in agentic
    assert "THE ASK IS NOT REACHED - return what you have" not in agentic
    assert "THIS RUN HAS A MINIMUM: ADD AT LEAST" in agentic
    assert "DO NOT RETURN THE DRAFT UNCHANGED OR NEARLY UNCHANGED" in agentic


def test_overshoot_and_density_retries_keep_their_exits_on_agentic_runs():
    shortfall = {"pages": 0.55, "lines": 30, "bullets": 14}
    for strict in ("overshoot", True):
        prompt, _ = P.build_fill_prompt(
            BASE, "jd", _short_draft(), shortfall, positioning_plan=PLAN, agentic=True, strict=strict,
        )
        assert "THIS RUN HAS A MINIMUM" not in prompt
