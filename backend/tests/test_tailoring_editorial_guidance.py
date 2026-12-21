"""Depth is allocated by distinct evidence inside the shape the candidate chose.

The positioning plan, the writer, and the measured fill path used to allocate
space role-first: roles were refilled toward a bullet aim, and an omitted source
project could only be restored on a compact one-page document and only up to a
hard-coded three. A project whose distinct JD/ATS/recruiter signal is stronger
than an extra weak role therefore never got the chance to take the depth.

These tests pin the decision contract that replaced it:

  * the planner accepts the saved `shape` and plans inside that geometry — page
    ceiling, visible/absent sections, depth preferences, and explicit entry
    ceilings stated as MAXIMUMS;
  * every relevant role is compared against the alternative evidence in the
    other sections, and a project with the stronger unique signal earns depth
    ahead of additional weak or duplicative roles;
  * `project_plan` names project decisions the downstream passes execute;
  * `fill_headroom` derives project slots from the source and the selected
    shape in every mode and page count, sized by the source's own bullets — no
    fixed per-project allowance, no page-height padding, and no additivity
    assumption about section geometry;
  * no pass may invent, restore, or pad an entry to reach a ceiling.

EVERY ASSERTION IS `phrase in PROMPT` or a deterministic data property, so the
rules they protect survive a rewording that keeps the behaviour.
"""

from __future__ import annotations

import json

import pytest

from app.services.resumes.tailoring.prompts.prompts import (
    CORE_TAILORING_RULES,
    POSITIONING_PLAN_SCHEMA,
    build_fill_prompt,
    build_positioning_plan_prompt,
    build_simple_polish_prompt,
    build_single_stage_tailoring_prompt,
    fill_headroom,
    first_draft_length_contract,
    plan_entry_loss,
    plan_entry_outranks,
    plan_entry_priority,
    plan_entry_unique_themes,
    positioning_space_block,
    shape_block,
)
from app.services.resumes import resume_shape as rs
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring import fill


def _shape(*, pages: int = 1, depth: str = "standard", mode: str = "custom",
           caps: dict | None = None, hidden: tuple[str, ...] = ()) -> dict:
    shape = rs.normalize({
        "mode": mode,
        "max_pages": pages,
        "sections": [
            {"key": key, "enabled": key not in hidden, "depth": depth}
            for key in rs.SECTION_KEYS
        ],
    })
    for key, cap in (caps or {}).items():
        next(section for section in shape["sections"] if section["key"] == key)["max_entries"] = cap
    return shape


def _draft(*, roles: tuple[int, ...] = (5, 5), projects: tuple[tuple[str, int], ...] = ()) -> dict:
    return {"resume": {
        "experience": [
            {"title": f"Role {index}", "company": f"Company {index}", "bullets": ["b"] * count}
            for index, count in enumerate(roles)
        ],
        "projects": {"items": [
            {"name": name, "bullets": ["b"] * count} for name, count in projects
        ]},
    }}


SOURCE_PROJECTS = (
    "Projects\n"
    "Alpha Pipeline\nPython, SQL, AWS\n"
    "- Built a 14-stage pipeline.\n- Cut runtime 40%.\n"
    "Beta Warehouse\nSQL, Redshift\n- Modelled warehouse data.\n"
    "Gamma Monitor\nPython, Grafana\n- Monitored data quality.\n"
)


# ── The planner plans inside the geometry the candidate chose ────────────────


def test_the_planner_takes_the_saved_shape_and_states_its_geometry():
    planner, _ = build_positioning_plan_prompt(
        "resume", {}, page_budget=1,
        shape=_shape(pages=2, caps={"experience": 1, "projects": 2, "skills": 4}),
    )

    # The shape owns the ceiling; the legacy `page_budget` is not consulted.
    assert "ceiling of 2 page(s)" in planner
    assert "SELECTED PAGE GEOMETRY AND ENTRY CEILINGS" in planner
    # The caps are stated as the candidate's maximums, in the planner's voice.
    assert "AT MOST 1 work experience role" in planner
    assert "AT MOST 2 project entries" in planner
    assert "AT MOST 4 skills groups" in planner
    assert "hard maximums, never fills" in planner
    # Geometry is measured, not computed by the planner from section deltas.
    assert "per-section heights are NOT additive across a page break" in planner


def test_an_absent_projects_section_is_planned_as_absent():
    planner, _ = build_positioning_plan_prompt(
        "resume", {}, shape=_shape(pages=2, hidden=("projects",)),
    )
    assert "ABSENT SECTIONS: projects" in planner
    assert "plan no project content" in planner


def test_a_shape_of_zero_project_entries_omits_the_projects_section():
    shape = _shape(pages=1, caps={"projects": 0})
    block = shape_block(shape)
    assert "OMIT ENTIRELY: projects" in block
    assert "ABSENT SECTIONS: projects" in positioning_space_block(shape)


def test_a_shape_without_caps_prints_no_entry_numbers():
    # Dynamic means dynamic: the block must not invent a count to fill.
    block = shape_block(_shape(pages=1))
    assert "AT MOST" not in block
    planner, _ = build_positioning_plan_prompt("resume", {}, shape=_shape(pages=1))
    assert "AT MOST" not in planner


def test_the_legacy_page_budget_still_works_without_a_shape():
    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=2)
    assert "ceiling of 2 page(s)" in planner
    assert "SELECTED PAGE GEOMETRY" not in planner


# ── A project's distinct signal competes with an extra role ──────────────────


def test_short_history_role_floor_is_defeasible_and_requires_an_explanation():
    planner, _ = build_positioning_plan_prompt("Engineer, 2024-2026", {}, page_budget=1)
    writer, _ = build_single_stage_tailoring_prompt("Engineer, 2024-2026", "jd")
    assert "ordinarily retain at least one distinct evidence bullet" in planner
    assert "name that exception and its evidence loss" in planner
    assert "ordinarily retain at least one distinct evidence bullet" in writer
    assert "not a quota" in planner


def test_the_planner_compares_each_project_against_the_alternative_evidence():
    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)
    assert "ALLOCATE DEPTH BY DISTINCT SIGNAL, ROLE AGAINST PROJECT" in planner
    assert "prefer fewer, stronger employment entries over more weak ones" in planner
    assert "not role-first" in planner
    assert "do not reserve depth for an entry merely because it is paid employment" in planner


def test_the_plan_names_project_decisions_the_writer_executes():
    assert '"project_plan"' in POSITIONING_PLAN_SCHEMA
    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)
    assert "`project_plan` IS THE PROJECT SELECTION" in planner
    assert "The writer executes these decisions rather than re-deciding them" in planner


def test_a_project_may_outrank_a_weaker_role_and_the_writer_is_told_so():
    assert "a project that uniquely proves a required capability" in CORE_TAILORING_RULES
    writer, _ = build_single_stage_tailoring_prompt("resume", "jd")
    assert "SPEND DEPTH BY DISTINCT SIGNAL, NOT BY SECTION" in writer
    assert "do not treat employment status alone as a reason to prefer a role" in writer


def test_the_writer_applies_the_fixed_project_plan():
    writer, _ = build_single_stage_tailoring_prompt("resume", "jd")
    assert "`project_plan` in the fixed plan, when present, is the project selection" in writer
    assert "Never restore a project the plan omitted" in writer


# ── Entry ceilings are maximums in every pass ────────────────────────────────


def test_shape_block_states_each_cap_as_a_ceiling_not_a_target():
    block = shape_block(_shape(pages=1, caps={"experience": 3, "projects": 1, "skills": 5}))
    assert "AT MOST 3 work experience roles" in block
    assert "AT MOST 1 project entry" in block
    assert "AT MOST 5 skills groups" in block
    assert "never a target" in block


def test_the_length_contract_carries_the_caps_without_turning_them_into_quotas():
    contract = first_draft_length_contract(_shape(pages=1, caps={"projects": 2}))
    assert "AT MOST 2 project entries" in contract
    assert "never add or pad an entry to reach one" in contract


def test_every_downstream_pass_is_told_caps_are_maximums():
    writer, _ = build_single_stage_tailoring_prompt("resume", "jd", shape=_shape(caps={"experience": 2}))
    assert "ENTRY CEILINGS ARE HARD MAXIMUMS" in writer
    assert "AT MOST 2 work experience roles" in writer

    fill, _ = build_fill_prompt(
        "resume", "jd", _draft(), {"pages": 0.8, "bullets": 3, "lines": 8},
        shape=_shape(caps={"projects": 1}),
    )
    assert "AT MOST 1 project entry" in fill
    assert "DO NOT SELECT BY COUNT" in fill

    polish, _ = build_simple_polish_prompt("resume", "jd", _draft(), shape=_shape(caps={"projects": 1}))
    assert "THE ENTRY CEILINGS AND THE PAGE ARE CEILINGS, NOT TARGETS" in polish
    assert "AT MOST 1 project entry" in polish


def test_no_pass_authorizes_inventing_an_entry_to_reach_a_ceiling():
    assert "never add, restore, repeat, or pad an entry to reach a ceiling" in CORE_TAILORING_RULES
    fill, _ = build_fill_prompt(
        "resume", "jd", _draft(), {"pages": 0.8, "bullets": 3, "lines": 8}, shape=_shape(),
    )
    # The fill path's own budget guard survives the allocation wording.
    assert "A role `fixed_positioning_plan.role_plan` decided `omit` is NEVER restored" in fill
    assert "A project `fixed_positioning_plan.project_plan` decided `omit` is likewise NEVER restored" in fill


# ── Measured feedback spends room by evidence, not by count or role order ────


def test_the_fill_prompt_spends_the_ask_where_the_distinct_signal_is_strongest():
    fill, _ = build_fill_prompt("resume", "jd", _draft(roles=(3, 5)), {"pages": 0.8, "bullets": 4, "lines": 10})
    assert "THE ASK IS A TOTAL ACROSS ROLES AND PROJECTS, NOT A ROLE-FIRST FILL" in fill
    assert "A project that uniquely proves a required capability" in fill
    assert "do not choose by which entry is lower on its aim" in fill


def test_the_fill_prompt_is_not_told_the_page_is_owed_content():
    fill, _ = build_fill_prompt("resume", "jd", _draft(roles=(3, 5)), {"pages": 0.8, "bullets": 4, "lines": 10})
    assert "a page that stops where the evidence stops is finished" in fill
    assert "Never add or restore a weak role or project to reach a number" in fill


# ── fill_headroom: dynamic, capped, and evidence-sized ───────────────────────


def test_omitted_source_projects_are_dynamic_in_auto_and_two_page_modes():
    """The compact one-page case was never the only page that can restore one."""

    for shape in (
        rs.normalize({"mode": "auto", "max_pages": 2}),
        _shape(pages=2),
        _shape(pages=1),
    ):
        room = fill_headroom(_draft(), shape, SOURCE_PROJECTS)
        assert room["project_slots"] == 3, shape["mode"]
        assert room["project_opportunity"] > 0
        assert room["headroom"] > 0


def test_a_hidden_projects_section_has_no_project_opportunity():
    room = fill_headroom(_draft(), _shape(pages=2, hidden=("projects",)), SOURCE_PROJECTS)
    assert room["project_slots"] == 0
    assert room["project_opportunity"] == 0


def test_an_explicit_project_cap_bounds_the_slots_and_zero_omits():
    bounded = fill_headroom(_draft(), _shape(pages=2, caps={"projects": 2}), SOURCE_PROJECTS)
    assert bounded["project_slots"] == 2
    assert bounded["project_remaining"] == 2

    omitted = fill_headroom(_draft(), _shape(pages=2, caps={"projects": 0}), SOURCE_PROJECTS)
    assert omitted["project_slots"] == 0
    assert omitted["project_opportunity"] == 0


def test_the_project_cap_never_invents_a_source_project():
    assert fill_headroom(_draft(), _shape(pages=2, caps={"projects": 8}), "Skills: Python").get("project_slots") == 0


def test_a_rich_source_project_sizes_more_room_than_a_thin_one():
    """The opportunity tracks the source's bullets, not a fixed two-bullet quota."""

    rich = "Projects\nRich Project\n" + "\n".join(f"- bullet {index}" for index in range(6))
    thin = "Projects\nThin Project\n- one bullet"

    rich_room = fill_headroom(_draft(), rs.default_shape(), rich)
    thin_room = fill_headroom(_draft(), rs.default_shape(), thin)

    assert rich_room["project_cap"] == 5
    assert rich_room["project_opportunity"] == 5, "a source with six bullets fills the aim"
    assert thin_room["project_opportunity"] == 2, "a one-line source keeps the two-bullet floor"
    assert rich_room["project_opportunity"] > thin_room["project_opportunity"]


def test_already_shown_project_entries_leave_only_the_remaining_slots():
    room = fill_headroom(
        _draft(projects=(("Alpha Pipeline", 2),)), _shape(pages=2, caps={"projects": 3}), SOURCE_PROJECTS,
    )
    assert room["project_slots"] == 3
    assert room["project_remaining"] == 2
    assert room["project_opportunity"] == 4


def test_headroom_still_measures_bullet_room_when_projects_are_exhausted():
    # Skill/project plumbing must not replace the role-bullet measurement.
    room = fill_headroom(_draft(roles=(3, 5)), _shape(pages=1), "Skills: Python")
    assert room["headroom"] == room["cap"] - 3


@pytest.mark.parametrize("pages", [1, 2])
def test_the_fill_prompt_reports_the_selected_shape_slots_not_a_compact_special_case(pages):
    shape = _shape(pages=pages, caps={"projects": 2})
    fill, _ = build_fill_prompt(
        SOURCE_PROJECTS, "data engineering role", _draft(),
        {"pages": 0.7, "lines": 18, "bullets": 8}, shape=shape,
    )
    assert "within the selected shape" in fill
    assert "Restore up to 2 distinct omitted project(s)" in fill


# ── Caps are custom-only: auto mode must never inherit a stored number ───────


def _stored_caps_shape(mode: str, cap: int = 2) -> dict:
    """A shape whose SECTIONS carry a cap even though the mode may ignore it.

    The settings page keeps the numbers across an auto/custom switch, so a raw
    shape can carry `max_entries` under `mode: "auto"`. Auto promises no
    quotas, and no prompt path may read those numbers back.
    """

    return {
        "mode": mode,
        "max_pages": 1,
        "sections": [
            {"key": key, "enabled": True, "depth": "standard", "max_entries": cap}
            for key in rs.SECTION_KEYS
        ],
    }


def test_stored_caps_are_inert_in_auto_mode_across_every_prompt_path():
    raw = _stored_caps_shape("auto")

    # The service treats the stored number as inert in auto...
    assert rs.max_entries(raw, "experience") is None
    assert rs.max_entries(raw, "projects") is None

    # ...and so does every prompt that states a ceiling.
    assert "AT MOST 2 work experience roles" not in first_draft_length_contract(raw)
    assert "AT MOST 2 project entries" not in positioning_space_block(raw)

    writer, _ = build_single_stage_tailoring_prompt("resume", "jd", shape=raw)
    assert "AT MOST 2 work experience roles" not in writer
    # The general "ceilings are maximums" rule is always present; what must be
    # absent is the candidate's actual selected ceiling.
    assert "ENTRY CEILINGS the candidate selected" not in writer

    fill, _ = build_fill_prompt(
        "resume", "jd", _draft(), {"pages": 0.8, "bullets": 3, "lines": 8}, shape=raw,
    )
    assert "AT MOST 2 work experience roles" not in fill
    assert "AT MOST 2 project entries" not in fill


def test_the_same_stored_caps_are_honoured_in_custom_mode():
    custom = _stored_caps_shape("custom")
    assert "AT MOST 2 work experience roles" in first_draft_length_contract(custom)
    writer, _ = build_single_stage_tailoring_prompt("resume", "jd", shape=custom)
    assert "AT MOST 2 work experience roles" in writer


def test_a_stored_project_cap_is_inert_in_auto_fill_headroom():
    raw = _stored_caps_shape("auto", cap=1)
    room = fill_headroom(_draft(), raw, SOURCE_PROJECTS)
    assert room["project_slots"] == 3, "auto must stay dynamic, not honour a saved cap"
    assert room["project_opportunity"] > 0


def test_the_service_answer_is_final_and_never_second_guessed(monkeypatch):
    """The reader's `None` is a decision, not a missing answer."""

    from app.services.resumes.tailoring.prompts import prompts
    from app.services.resumes import resume_shape as rs_module

    raw = _stored_caps_shape("custom", cap=3)

    monkeypatch.setattr(rs_module, "max_entries", lambda shape, key: None)
    assert prompts._shape_entry_cap(raw, "experience") is None
    assert prompts._shape_entry_cap(raw, "projects") is None

    monkeypatch.setattr(rs_module, "max_entries", lambda shape, key: 4)
    assert prompts._shape_entry_cap(raw, "experience") == 4


def test_a_raising_service_fails_closed_to_dynamic(monkeypatch):
    from app.services.resumes.tailoring.prompts import prompts
    from app.services.resumes import resume_shape as rs_module

    def _boom(shape, key):
        raise RuntimeError("no answer")

    monkeypatch.setattr(rs_module, "max_entries", _boom)
    assert prompts._shape_entry_cap(_stored_caps_shape("custom", cap=3), "experience") is None


def test_the_legacy_fallback_is_also_custom_only(monkeypatch):
    """A service without the API must not read caps under auto either."""

    from app.services.resumes.tailoring.prompts import prompts
    from app.services.resumes import resume_shape as rs_module

    monkeypatch.delattr(rs_module, "max_entries", raising=False)
    assert prompts._shape_entry_cap(_stored_caps_shape("auto"), "experience") is None
    assert prompts._shape_entry_cap(_stored_caps_shape("custom", cap=3), "experience") == 3


# ── The plan and the writer see the ACTUAL measured typography ───────────────


def _layout_shape(*, mode: str = "custom", pages: int = 1, **layout: float) -> dict:
    return rs.normalize({
        "mode": mode,
        "max_pages": pages,
        "sections": [
            {"key": key, "enabled": True, "depth": "standard"} for key in rs.SECTION_KEYS
        ],
        "layout": layout,
    })


def _writer_prompt(shape: dict | None) -> str:
    """The whole writer prompt: the cached prefix AND the per-run suffix.

    The layout figures live in `shape_block` (prefix) for custom shapes and in
    the length contract (suffix) for auto, and the model is sent both parts.
    """

    prefix, suffix = build_single_stage_tailoring_prompt("resume", "jd", shape=shape)
    return prefix + suffix


def test_the_planner_states_the_tight_and_roomy_typography_it_plans_inside():
    tight = _layout_shape(font_size_pt=9.5, margin_vertical_in=0.3, margin_horizontal_in=0.3, line_spacing=0.95)
    roomy = _layout_shape(font_size_pt=14.0, margin_vertical_in=0.5, margin_horizontal_in=0.5, line_spacing=1.15)

    tight_prompt, _ = build_positioning_plan_prompt("resume", {}, shape=tight)
    roomy_prompt, _ = build_positioning_plan_prompt("resume", {}, shape=roomy)

    assert "SELECTED LAYOUT — fixed measured settings" in tight_prompt
    assert "9.5pt" in tight_prompt and "0.3in" in tight_prompt and "0.95" in tight_prompt
    assert "14pt" in roomy_prompt and "0.5in" in roomy_prompt and "1.15" in roomy_prompt
    assert "9.5pt" not in roomy_prompt
    assert "14pt" not in tight_prompt


def test_the_writer_states_the_same_typography_without_estimating_capacity():
    tight = _layout_shape(font_size_pt=9.5, margin_vertical_in=0.3, margin_horizontal_in=0.3, line_spacing=0.95)
    roomy = _layout_shape(font_size_pt=14.0, margin_vertical_in=0.5, margin_horizontal_in=0.5, line_spacing=1.15)

    tight_writer = _writer_prompt(tight)
    roomy_writer = _writer_prompt(roomy)

    assert "9.5pt" in tight_writer and "0.3in" in tight_writer
    assert "14pt" in roomy_writer and "0.5in" in roomy_writer
    assert "9.5pt" not in roomy_writer
    assert "14pt" not in tight_writer
    # The numbers are settings, not a capacity model: no per-section estimate.
    assert "section heights are not additive" in tight_writer
    assert roomy_writer.count("SELECTED LAYOUT — fixed measured settings") >= 1


def test_auto_mode_states_typography_and_the_page_choice_too():
    auto = _layout_shape(mode="auto", pages=2, font_size_pt=12.0, margin_vertical_in=0.4, line_spacing=1.05)

    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1, shape=auto)
    assert "ceiling of 2 page(s)" in planner
    assert "12pt" in planner and "0.4in" in planner and "1.05" in planner
    assert "NO SECTION OR DEPTH PREFERENCES ARE SAVED (auto mode)" in planner
    assert "ENTRY CEILINGS the candidate selected" not in planner

    writer = _writer_prompt(auto)
    assert "up to 2 pages" in writer
    assert "12pt" in writer and "0.4in" in writer and "1.05" in writer


def test_the_stated_typography_is_the_bounded_value_not_the_raw_input():
    shape = _layout_shape(font_size_pt=99.0, margin_vertical_in=-1.0, line_spacing=3.0)
    planner, _ = build_positioning_plan_prompt("resume", {}, shape=shape)

    assert "99.0pt" not in planner and "99pt" not in planner
    assert f"{rs.LAYOUT_BOUNDS['font_size_pt'][1]:g}pt" in planner
    assert "vertical margins -1in" not in planner
    assert "line spacing 3×" not in planner


def test_shape_none_keeps_the_legacy_planner_path_free_of_geometry():
    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)
    assert "SELECTED LAYOUT" not in planner
    assert "SELECTED PAGE GEOMETRY" not in planner


# ── One hiring-value scale: a role and a project are ranked together ─────────
#
# The defect: `role_plan` and `project_plan` each carried a section-local
# vocabulary (`keep|trim|header|omit` against `keep|trim|omit`), so nothing in
# the plan let the page fitter compare an unrelated paid role with a project
# that uniquely proves a required theme. These tests pin the comparable fields
# and the way every pass is told to read them.


def test_the_schema_gives_roles_and_projects_the_same_comparable_fields():
    role = json.loads(POSITIONING_PLAN_SCHEMA)["role_plan"][0]
    project = json.loads(POSITIONING_PLAN_SCHEMA)["project_plan"][0]

    # The space decision is `allocation` (the renamed, single field); readers
    # still fall back to the legacy `decision` so stored plans keep working.
    assert {"employer", "title", "dates", "allocation", "reason"} <= set(role)
    assert {"name", "allocation", "reason"} <= set(project)

    # Both sections carry the SAME comparison fields, so one integer compare
    # orders a role against a project.
    assert {"priority", "unique_themes", "loss"} <= set(role) & set(project)
    # The relevance/allocation split and the global-ranking link are shared too.
    assert {"relevance", "source_id", "omission_reason"} <= set(role) & set(project)
    for entry in (role, project):
        assert isinstance(entry["priority"], int) and not isinstance(entry["priority"], bool)
        assert isinstance(entry["unique_themes"], list)
        assert isinstance(entry["loss"], str)


def test_the_planner_requires_every_role_and_project_on_one_scale():
    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)

    assert "CROSS-SECTION SELECTION PRIORITY" in planner
    assert "ONE integer scale shared by `role_plan` and `project_plan`" in planner
    assert "Every source role and every source project gets an entry and a `priority`" in planner
    assert "Number them together across both lists, with no ties and no gaps" in planner
    # The comparison is stated as an answer, not as a suggestion.
    assert "a project at 2 outranks a role at 5" in planner
    assert "State that comparison as the single `priority` number shared by `role_plan` and `project_plan`" in planner
    # Each section's own bullet requires the fields on its entries.
    assert "Give EVERY role a `priority` on the one cross-section scale stated below" in planner
    assert "Give EVERY project a `priority` on the SAME cross-section scale as the roles" in planner


def test_the_planner_grounds_priority_in_the_job_never_in_employment_status():
    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)

    assert "THE NUMBER IS WHAT THIS POSTING IS BUYING, NEVER EMPLOYMENT STATUS" in planner
    assert (
        "A uniquely relevant project outranks an unrelated or duplicative job however recent or "
        "senior that job is" in planner
    )
    assert "Paid employment, recency, tenure, employer prestige, title, section membership" in planner


def test_the_planner_prices_every_cut_with_its_loss_and_unique_coverage():
    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)

    assert "`unique_themes` lists the `fixed_job_intent.ranked_themes` ids this entry ALONE proves" in planner
    assert "`loss` names the specific source evidence that disappears when the entry is cut" in planner
    assert "State it for `trim`, `header` and `omit`; leave it empty only for `keep`" in planner
    # Backward compatibility, stated to the planner as well as to the readers.
    assert "falls back to the `decision` order and invents no rank" in planner


def test_priority_is_not_a_keyword_or_length_score_and_invents_no_theme():
    planner, _ = build_positioning_plan_prompt("resume", {}, page_budget=1)

    # "No unsupported keywords or invented facts" is part of the contract, not
    # only of the general rulebook.
    assert "It is NOT a keyword count, a matched-term total, a bullet count, or a length" in planner
    assert "no entry's rank may be raised because the posting names a term that entry can claim" in planner
    assert "Never invent a theme id, and never claim one the source evidence does not support" in planner


def test_the_cross_section_contract_holds_in_auto_and_custom_shapes():
    auto, _ = build_positioning_plan_prompt(
        "resume", {}, shape=_shape(mode="auto", pages=2),
    )
    custom, _ = build_positioning_plan_prompt(
        "resume", {}, shape=_shape(mode="custom", pages=1, caps={"projects": 1}),
    )

    for planner in (auto, custom):
        assert "CROSS-SECTION SELECTION PRIORITY" in planner
        assert "ONE integer scale shared by `role_plan` and `project_plan`" in planner
        assert "a project at 2 outranks a role at 5" in planner

    # Auto stays dynamic: the comparable ranking adds no entry ceiling.
    assert "NO SECTION OR DEPTH PREFERENCES ARE SAVED (auto mode)" in auto
    assert "AT MOST" not in auto
    assert "AT MOST 1 project entry" in custom


def test_every_writer_pass_is_told_the_plan_priority_outranks_employment_status():
    shared = "OUTRANKS EMPLOYMENT STATUS"

    writer, _ = build_single_stage_tailoring_prompt("resume", "jd")
    assert shared in writer
    assert "a project whose `priority` is stronger than a role's keeps its depth and its place ahead of that role" in writer
    assert "an unrelated or duplicative role yields before a project that uniquely proves `unique_themes`" in writer

    fill, _ = build_fill_prompt("resume", "jd", _draft(), {"pages": 0.8, "bullets": 3, "lines": 8})
    assert shared in fill

    polish, _ = build_simple_polish_prompt("resume", "jd", _draft())
    assert shared in polish

    # The shared rulebook carries the same single-scale instruction, so a pass
    # that reads only the rulebook cannot re-derive a role-first order.
    assert "that single ranking IS this comparison" in CORE_TAILORING_RULES


def test_a_stronger_project_beats_an_unrelated_role_on_the_comparable_scale():
    """The scenario the schema exists for: an unrelated paid role vs a
    project that uniquely proves a required theme."""

    plan = {
        "role_plan": [{
            "employer": "Unrelated Warehouse Co", "title": "Shift Supervisor", "dates": "2023 - 2024",
            "decision": "omit", "reason": "no supported theme from this posting",
            "priority": 6, "unique_themes": [], "loss": "no unique theme coverage disappears",
        }],
        "project_plan": [{
            "name": "Alpha Pipeline", "decision": "keep",
            "reason": "uniquely proves the required reporting theme",
            "priority": 2, "unique_themes": ["operational_reporting"], "loss": "",
        }],
    }
    job_intent = {
        "primary_function": "own operational reporting",
        "ranked_themes": [
            {"id": "operational_reporting", "theme": "operational reporting", "priority": 1,
             "jd_evidence": ["Build and maintain operational dashboards"]},
        ],
    }
    role = plan["role_plan"][0]
    project = plan["project_plan"][0]

    # The deterministic half: one comparison across the section boundary.
    assert plan_entry_outranks(project, role) is True
    assert plan_entry_outranks(role, project) is False
    assert plan_entry_priority(project) < plan_entry_priority(role)
    assert plan_entry_unique_themes(project) == ["operational_reporting"]
    assert plan_entry_loss(role) == "no unique theme coverage disappears"
    # The theme the project claims is a fixed job-intent theme, not an invented one.
    assert plan_entry_unique_themes(project)[0] == job_intent["ranked_themes"][0]["id"]

    # The writer receives both the contract and the actual comparable numbers.
    writer_prefix, writer_suffix = build_single_stage_tailoring_prompt(
        "resume", "jd", job_intent=job_intent, positioning_plan=plan,
    )
    writer = writer_prefix + writer_suffix
    assert "Never promote a role because it is paid employment, recent, senior, or longer-tenured" in writer
    assert '"priority":2' in writer and '"priority":6' in writer
    assert '"unique_themes":["operational_reporting"]' in writer

    # The measured passes read the same order.
    fill_prefix, fill_suffix = build_fill_prompt(
        "resume", "jd", _draft(), {"pages": 0.8, "bullets": 3, "lines": 8}, positioning_plan=plan,
    )
    polish_prefix, polish_suffix = build_simple_polish_prompt(
        "resume", "jd", _draft(), positioning_plan=plan,
    )
    for prompt in (fill_prefix + fill_suffix, polish_prefix + polish_suffix):
        assert "Never promote a role because it is paid employment, recent, senior, or longer-tenured" in prompt
        assert '"priority":2' in prompt and '"priority":6' in prompt


# ── The comparable fields are additive: legacy plans never gain a rank ───────


def test_a_legacy_or_malformed_entry_reports_no_priority_instead_of_inventing_one():
    for entry in (
        None, {}, {"decision": "keep"}, {"priority": True}, {"priority": False},
        {"priority": 0}, {"priority": -2}, {"priority": "1"}, {"priority": 1.5},
        {"priority": None}, "priority 3", ["priority"],
    ):
        assert plan_entry_priority(entry) is None, entry

    # An unranked entry is not comparable, in either direction, and neither is
    # a stated tie: the caller falls back to `decision` order instead.
    legacy = {"decision": "keep"}
    ranked = {"decision": "omit", "priority": 4}
    assert plan_entry_outranks(legacy, ranked) is None
    assert plan_entry_outranks(ranked, legacy) is None
    assert plan_entry_outranks({"priority": 3}, {"priority": 3}) is None
    assert plan_entry_outranks({"priority": 3}, {"priority": 4}) is True
    assert plan_entry_outranks({"priority": 4}, {"priority": 3}) is False

    # The legacy decision vocabulary is still readable on the same entry.
    assert plan_entry_priority({"decision": "omit", "priority": 2}) == 2


def test_unique_theme_and_loss_readers_tolerate_legacy_shapes():
    assert plan_entry_unique_themes({"unique_themes": ["a", "A", " a ", "", None, "b"]}) == ["a", "b"]
    assert plan_entry_unique_themes({"unique_themes": "operational_reporting"}) == []
    assert plan_entry_unique_themes({}) == []
    assert plan_entry_unique_themes(None) == []

    assert plan_entry_loss({"loss": "  40% runtime cut  "}) == "40% runtime cut"
    assert plan_entry_loss({"loss": None}) == ""
    assert plan_entry_loss({"reason": "no supported theme"}) == ""
    assert plan_entry_loss(None) == ""


def test_a_legacy_plan_still_drives_the_writer_without_a_priority():
    """The fields are additive: a plan saved before them must not break."""

    legacy = {
        "role_plan": [{"employer": "Northline Freight", "title": "Operations Coordinator",
                       "decision": "keep", "reason": "carries the reporting evidence"}],
        "project_plan": [{"name": "Alpha Pipeline", "decision": "omit",
                          "reason": "restates an employment bullet"}],
    }
    writer, suffix = build_single_stage_tailoring_prompt("resume", "jd", positioning_plan=legacy)

    assert plan_entry_priority(legacy["role_plan"][0]) is None
    assert "Where an entry states no `priority` (an older plan), fall back to its `decision` and invent no rank" in writer
    # The legacy decisions themselves still travel unchanged.
    assert '"decision":"keep"' in suffix and '"decision":"omit"' in suffix
