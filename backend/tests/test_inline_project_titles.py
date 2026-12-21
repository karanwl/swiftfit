"""task-3: same-line `Title | Python, FastAPI, ...` project headings must be
recognized as titles, not swallowed as pure technology rows.

THE REPORTED FAILURE. Real-user reproduction
`audit/synthetic-tailoring-profile.txt` lists three Projects entries whose
heading puts the title and a comma-separated technology list on ONE line,
separated by `|`:

    Job Search Platform | Python, FastAPI, PostgreSQL, React, TypeScript, Docker
    RAG Evaluation Harness | Python, pgvector, OpenAI, pytest
    Delivery Route Optimizer | Python, OR-Tools, PostgreSQL

Before this fix, `_source_projects` treated ANY line containing a comma as a
pure technology row (the format the codebase already handled correctly is
TWO lines: a bare title, then a separate "Python, SQL, AWS" row below it) and
skipped it outright. On this profile that meant `_source_projects` returned
`[]` and `_source_project_count` fell back to its one-entry floor, so
`fill_headroom` reported `project_opportunity=0` and `project_slots<=1`
even though the source names three distinct, well-evidenced projects and the
page was reported to sit at roughly 64% full — the exact "rich source,
starved fill" shape the task describes.

THE FIX. `_inline_project_title(line)` recognizes the specific
`<comma-free title> | <comma-separated tail>` shape via `|` as the
delimiter, and both `_source_projects` and `_source_project_count` consult
it before falling back to their existing "any comma is a technology row"
rule. The delimiter is intentionally narrow (only `|`, and the title side
must itself be comma-free) so it cannot misfire on an ordinary technology
row, a genuinely comma-bearing title, a bullet line, or a heading in a
non-project section — every one of those is pinned below as a regression.

WHAT THIS FILE DOES NOT DO. It does not invoke a real model or claim a
30-pair production evaluation round; per the task-1 precedent in this
codebase, that corpus and its route/model are gated by
`audit/page-conscious-tailoring/validation/README.md` and unavailable to a
worker without a lead-approved cost budget. Every assertion here is a
deterministic call into `_source_projects`, `_source_project_count`, or
`fill_headroom` against real or synthetic resume text — the same style this
codebase already uses for this exact machinery (see `test_page_fill.py`,
`test_tailoring_editorial_guidance.py`).
"""

from __future__ import annotations

from pathlib import Path

from app.services.resumes.tailoring.prompts.prompts import (
    _source_project_count,
    _source_projects,
    fill_headroom,
)
from app.services.resumes import resume_shape


# Vendored into the repo: the workspace-level `audit/` copy does not exist in
# the box's CI checkout, and reading it from there failed the deploy gate.
SYNTHETIC_PROFILE_PATH = Path(__file__).resolve().parent / "fixtures" / "synthetic-tailoring-profile.txt"


def _read_synthetic_profile() -> str:
    return SYNTHETIC_PROFILE_PATH.read_text(encoding="utf-8")


# ── The actual reported profile ──────────────────────────────────────────────


def test_the_synthetic_profile_file_exists_and_carries_the_reported_headings():
    """A precondition, not a behavior assertion: if this file moves or its
    content changes, every other assertion in this module is testing the
    wrong fixture and should fail loudly here first, not silently pass on
    an empty read."""

    assert SYNTHETIC_PROFILE_PATH.is_file(), (
        f"expected the real-user reproduction fixture at {SYNTHETIC_PROFILE_PATH}"
    )
    text = _read_synthetic_profile()
    assert "Job Search Platform | Python, FastAPI, PostgreSQL, React, TypeScript, Docker" in text
    assert "RAG Evaluation Harness | Python, pgvector, OpenAI, pytest" in text
    assert "Delivery Route Optimizer | Python, OR-Tools, PostgreSQL" in text


def test_source_projects_finds_all_three_same_line_titles_in_the_real_profile():
    text = _read_synthetic_profile()
    entries = _source_projects(text)
    names = [name for name, _bullets in entries]

    assert names == ["Job Search Platform", "RAG Evaluation Harness", "Delivery Route Optimizer"], names
    # Exact, distinct names — no truncation at the delimiter, no duplicate,
    # no tech-list fragment leaking into the name.
    assert len(set(names)) == 3
    for name in names:
        assert "|" not in name
        assert "Python" not in name

    # The bullet counts are source-backed, not invented: each entry's count
    # matches how many `- ` bullets actually follow that heading in the
    # fixture (3, 3, 2 respectively).
    counts = dict(entries)
    assert counts["Job Search Platform"] == 3
    assert counts["RAG Evaluation Harness"] == 3
    assert counts["Delivery Route Optimizer"] == 2


def test_source_project_count_reports_three_not_the_legacy_floor_of_one():
    text = _read_synthetic_profile()
    assert _source_project_count(text) == 3


def test_fill_headroom_recognizes_the_two_missing_planned_projects():
    """Reproduces the downstream symptom directly: a draft that kept only
    ONE of the three source projects must show real project headroom, not
    the `project_opportunity=0` the bug produced despite a rich source and
    a page reported at roughly 64% full."""

    text = _read_synthetic_profile()
    shape = resume_shape.default_shape()
    draft = {"resume": {
        "experience": [
            {"title": "Operations Coordinator", "company": "Northstar Hardware Logistics",
             "bullets": ["Coordinated 40 daily deliveries.", "Built a dispatch dashboard.",
                         "Defined acceptance criteria.", "Automated recurring reports."]},
        ],
        "projects": {"items": [
            {"name": "Job Search Platform", "bullets": ["Built a FastAPI service.", "Implemented a UI."]},
        ]},
    }}

    room = fill_headroom(draft, shape, text)

    # All three source projects are visible to the shape (no explicit cap in
    # the default shape), one is already on the page, two remain missing.
    assert room["project_slots"] == 3
    assert room["project_remaining"] == 2
    # The opportunity is real bullet room, not zero: the two missing
    # projects (RAG Evaluation Harness at 3 source bullets, Delivery Route
    # Optimizer at 2) can honestly fill more than nothing.
    assert room["project_opportunity"] > 0


# ── Regression: simple standalone titles (title line, then tech row below) ──


def test_standalone_title_then_separate_technology_row_is_unaffected():
    """The format the codebase already handled correctly before this fix:
    a bare title line, then a technology row on the NEXT line with no `|`.
    `_source_projects` (the named-entry reader `fill_headroom` actually
    relies on) must keep working exactly as it did — the fix only adds a
    new recognized shape, it does not change this one.

    `_source_project_count` is a separate, cruder counter with its own
    pre-existing quirk unrelated to this fix: a technology row with exactly
    ONE comma ("SQL, Redshift") already passed its `count(",") > 1` skip
    before this change and could be counted as an extra entry when a bullet
    happens to follow it. That is documented, unchanged behavior — pinned
    here as `3`, not silently reasserted as the ideal `2`, so a future
    change to this fix cannot accidentally claim credit for fixing a
    different, pre-existing quirk.
    """

    source = (
        "Projects\n"
        "Alpha Pipeline\n"
        "Python, SQL, AWS\n"
        "- Built a 14-stage pipeline.\n"
        "- Cut runtime 40%.\n"
        "Beta Warehouse\n"
        "SQL, Redshift\n"
        "- Modelled warehouse data.\n"
    )
    entries = _source_projects(source)
    assert entries == [("Alpha Pipeline", 2), ("Beta Warehouse", 1)]
    assert _source_project_count(source) == 3


def test_a_bare_title_with_no_technology_row_at_all_is_still_recognized():
    source = "Projects\nSolo Utility Script\n- Wrote a one-off cleanup script.\n"
    entries = _source_projects(source)
    assert entries == [("Solo Utility Script", 1)]
    assert _source_project_count(source) == 1


# ── Regression: technology-only rows must still be skipped, not titles ──────


def test_a_pure_technology_row_with_no_pipe_is_never_treated_as_a_title():
    """No `|` present: this is exactly the ambiguous case the original,
    more conservative rule exists for, and it must still resolve the same
    way — the tech row is skipped, and the title above it is used."""

    source = (
        "Projects\n"
        "Gamma Monitor\n"
        "Python, Grafana, AWS\n"
        "- Monitored data quality.\n"
    )
    entries = _source_projects(source)
    assert entries == [("Gamma Monitor", 1)]
    # The technology row itself never becomes an entry name.
    assert all("Grafana" not in name for name, _count in entries)


def test_a_line_that_is_only_a_technology_list_produces_no_extra_entry():
    """A projects section whose first content line is a technology list
    with no preceding title (a malformed but real-world source shape) must
    not manufacture a project named after the tool list."""

    source = "Projects\nPython, SQL, Airflow, dbt\n- Some bullet with no title above it.\n"
    entries = _source_projects(source)
    assert all(name != "Python, SQL, Airflow, dbt" for name, _count in entries)


# ── Regression: commas inside project bullets must never be misread ─────────


def test_commas_inside_project_bullets_do_not_create_or_break_entries():
    """A bullet line (starts with `- `) is excluded from title detection
    entirely, regardless of how many commas or pipes it contains — the
    bullet regex is checked first."""

    source = (
        "Projects\n"
        "Inventory Sync API\n"
        "- Built endpoints for create, update, delete, and search, each covered by tests.\n"
        "- Deployed with Docker, Terraform, and GitHub Actions | staging and prod.\n"
    )
    entries = _source_projects(source)
    assert entries == [("Inventory Sync API", 2)]


# ── Regression: non-project sections are never scanned for titles ───────────


def test_inline_pipe_headings_outside_the_projects_section_are_ignored():
    """The same `Title | comma, list` shape appearing in Work Experience
    (a real, common resume convention: `Title | Company | Location | Dates`)
    must not be picked up by the project parser at all — it starts scanning
    only after a literal Projects header and stops at the next section."""

    source = (
        "Work Experience\n"
        "Backend Engineer | Coreline Software | Remote | 2022 - 2024\n"
        "- Owned API design, implementation, and testing.\n"
        "\n"
        "Projects\n"
        "Job Search Platform | Python, FastAPI, PostgreSQL\n"
        "- Built the service.\n"
        "\n"
        "Education\n"
        "Certificate Program | Some Institute | 2021\n"
    )
    entries = _source_projects(source)
    assert entries == [("Job Search Platform", 1)]
    assert all("Backend Engineer" not in name and "Certificate Program" not in name for name, _c in entries)


def test_the_full_synthetic_profile_does_not_leak_work_experience_titles():
    """End-to-end on the real fixture: Work Experience also uses a `|`
    delimiter ("Operations Coordinator | Northstar Hardware Logistics |
    Toronto, ON | October 2024 – February 2026") with commas in its own
    tail (a location). None of that must appear in the parsed project
    list — only the three Projects-section entries."""

    text = _read_synthetic_profile()
    entries = _source_projects(text)
    names = {name for name, _count in entries}

    assert names == {"Job Search Platform", "RAG Evaluation Harness", "Delivery Route Optimizer"}
    assert "Operations Coordinator" not in names
    assert "Shift Supervisor" not in names


# ── Edge cases around the delimiter itself ───────────────────────────────────


def test_a_title_that_itself_contains_a_comma_before_the_pipe_is_not_misparsed():
    """`_inline_project_title` requires the title side to be comma-free so a
    line like "Data, Analytics and Reporting Suite | Python, SQL" (a title
    that itself lists domains) is left to the existing conservative
    any-comma-is-a-tech-row rule rather than risk cutting the title at the
    wrong comma. This is documented, existing-equivalent behavior, not a
    new capability this fix adds — pinned here so a future change to the
    delimiter regex cannot silently start guessing at an ambiguous title."""

    source = "Projects\nData, Analytics Suite | Python, SQL\n- Built dashboards.\n"
    entries = _source_projects(source)
    assert all(name != "Data, Analytics Suite" for name, _count in entries)


def test_a_pipe_with_no_technology_list_after_it_is_still_a_title():
    """The delimiter only requires SOMETHING after the `|`; a short trailing
    label with no comma is still title-shaped and should not be rejected
    merely because it doesn't look like a full technology list."""

    source = "Projects\nInternal Tool | Python\n- Automated a manual process.\n"
    entries = _source_projects(source)
    assert entries == [("Internal Tool", 1)]
