"""A project the positioning plan KEPT reaches the page it was kept for.

Production run 526ee2b3 (2026-09-25, the supplied Protocase case): the plan ranked
"Browser Automation using LLM and Jev" priority 2 = `keep`, above two of the three
roles, and the finished page carried no projects at all — three roles had taken
every bullet, and `project_opportunity` only restores a project while the page is
still SHORT.
"""
from __future__ import annotations

import pytest

from app.services.resumes.tailoring import pipeline
from app.services.resumes.tailoring.stages import layout
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring.stages import planning
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill

SOURCE = """Agent Works | AI Engineer
- Built a guarded agent with tool calling and measured evaluation coverage.
- Cut cold search time from 32-47 seconds to 2-4 seconds by rebuilding the ranking path.
API Works | Software Engineer
- Integrated validated third-party APIs with retry and failure handling.
City Delivery | Coordinator
- Coordinated routine dispatch tasks and gathered feedback.
Browser Automation using LLM and Jev | Python, LLM APIs
- Designed a two-model observe, plan, choose, execute loop that re-observes the page every turn.
- Enforced fail-closed guardrails so submission controls are never candidates and CAPTCHAs halt the run.
- Measured four configurations across 130 behavioural tests to choose the model pairing.
"""
PLAN = {
    "role_plan": [
        {"employer": "Agent Works", "title": "AI Engineer", "decision": "keep", "priority": 1},
        {"employer": "API Works", "title": "Software Engineer", "decision": "keep", "priority": 3},
        {"employer": "City Delivery", "title": "Coordinator", "decision": "trim", "priority": 4},
    ],
    "project_plan": [
        {"name": "Browser Automation using LLM and Jev", "decision": "keep", "priority": 2,
         "unique_themes": ["agentic_tool_use"]},
        {"name": "Smart Logistics Routing & Delivery Management Platform", "decision": "trim", "priority": 5},
    ],
}


def _resume(with_project=False):
    doc = {
        "name": "Sample Candidate",
        "skills": {"groups": [{"label": "Backend", "items": ["Python", "FastAPI"]}]},
        "experience": [
            {"company": "Agent Works", "title": "AI Engineer", "bullets": [
                "Cut cold search time from 32-47 seconds to 2-4 seconds by rebuilding the ranking path.",
                "Built a guarded agent with tool calling and measured evaluation coverage.",
                "Documented the agent workflow so the team could extend it.",
            ]},
            {"company": "API Works", "title": "Software Engineer", "bullets": [
                "Integrated validated third-party APIs with retry and failure handling.",
                "Wrote SQL to validate records before they reached the reporting layer.",
            ]},
            {"company": "City Delivery", "title": "Coordinator", "bullets": [
                "Coordinated routine dispatch tasks and gathered feedback.",
                "Supported operational planning discussions with staff.",
                "Tracked delivery exceptions and reported them weekly.",
            ]},
        ],
        "projects": {"items": []},
    }
    if with_project:
        doc["projects"]["items"] = [{"name": "Browser Automation using LLM and Jev", "bullets": ["x", "y"]}]
    return {"resume": doc}


class _Runtime:
    def __init__(self, response=None):
        self.response, self.calls, self.artifacts, self.events = response, 0, [], []
        self.run_id = "test-restore"

    def call_json_cached(self, agent, prefix, suffix, max_tokens=0):
        self.calls += 1
        assert agent == "project_restore"
        assert "source_bullets" in suffix
        if self.response is not None:
            return self.response
        return {"name": "Browser Automation using LLM and Jev", "bullets": [
            "Designed a two-model observe, plan, choose, execute loop that re-observes the page every turn.",
            "Enforced fail-closed guardrails so submission controls are never candidates.",
        ]}

    def artifact(self, name, value):
        self.artifacts.append((name, value))

    def event(self, *args, **kwargs):
        self.events.append(args)


def _state():
    return {"positioning_plan": PLAN, "base_resume": SOURCE,
            "job_description": "Build agentic workflows with LLM tool calling and guardrails."}


def _call(runtime, verdict=None, resume=None):
    shape = resume_shape.default_shape()
    document = resume if resume is not None else _resume()
    present = runtime.response == "already"
    if present:
        document = _resume(with_project=True)
    sections, hidden = pipeline._section_plan(document, shape)
    prefs = {"section_order": sections, "hidden_sections": hidden, "pins": pipeline._shipping_pins(shape)}
    return pipeline._restore_planned_project(
        runtime, _state(), document, shape, 1, sections, hidden, prefs, {},
        verdict or {"density_satisfied": True},
    )


def test_source_bullets_for_an_absent_project_are_found():
    bullets = pipeline._source_project_bullets("Browser Automation using LLM and Jev", SOURCE)
    assert len(bullets) == 3
    assert any("observe, plan, choose, execute" in bullet for bullet in bullets)


def test_a_kept_project_is_restored_by_trading_lower_priority_bullets(monkeypatch):
    # The page is full until the trade is made, exactly as in production.
    verdicts = iter([
        {"over_budget": True, "density_satisfied": False},
        {"over_budget": False, "density_satisfied": True},
    ])
    monkeypatch.setattr(pipeline, "page_verdict", lambda *a, **k: next(verdicts))
    monkeypatch.setattr(fill, "page_verdict", lambda *a, **k: next(verdicts))
    monkeypatch.setattr(lint, "page_verdict", lambda *a, **k: next(verdicts))
    monkeypatch.setattr(planning, "page_verdict", lambda *a, **k: next(verdicts))
    monkeypatch.setattr(evidence, "page_verdict", lambda *a, **k: next(verdicts))
    monkeypatch.setattr(layout, "page_verdict", lambda *a, **k: next(verdicts))
    runtime = _Runtime()
    restored, cuts = _call(runtime)
    assert runtime.calls == 1
    assert restored is not None and cuts
    items = restored["resume"]["projects"]["items"]
    assert [item["name"] for item in items] == ["Browser Automation using LLM and Jev"]
    assert len(items[0]["bullets"]) == 2
    # Room came from the entries the plan ranked BELOW the project, never from
    # the priority-1 role that outranks it.
    payload = dict(runtime.artifacts)["project_restore"]
    assert all("Agent Works" not in cut for cut in payload["cuts"])
    assert all(len(row["bullets"]) >= pipeline._FIT_MIN_ROLE_BULLETS
               for row in restored["resume"]["experience"])
    assert "Browser Automation using LLM and Jev" in str(runtime.events)


def test_nothing_happens_when_the_plan_kept_no_missing_project():
    runtime = _Runtime()
    state_plan = {"role_plan": [], "project_plan": [
        {"name": "Smart Logistics Routing & Delivery Management Platform", "decision": "omit"}
    ]}
    shape = resume_shape.default_shape()
    document = _resume()
    sections, hidden = pipeline._section_plan(document, shape)
    prefs = {"section_order": sections, "hidden_sections": hidden, "pins": pipeline._shipping_pins(shape)}
    restored, cuts = pipeline._restore_planned_project(
        runtime, {"positioning_plan": state_plan, "base_resume": SOURCE, "job_description": ""},
        document, shape, 1, sections, hidden, prefs, {}, {"density_satisfied": True},
    )
    assert restored is None and cuts == []
    assert runtime.calls == 0


def test_a_project_already_on_the_page_is_not_added_twice():
    runtime = _Runtime(response="already")
    restored, cuts = _call(runtime)
    assert restored is None
    assert runtime.calls == 0


def test_an_invented_bullet_is_refused(monkeypatch):
    monkeypatch.setattr(pipeline, "page_verdict", lambda *a, **k: {
        "over_budget": False, "density_satisfied": True,
    })
    monkeypatch.setattr(fill, "page_verdict", lambda *a, **k: {
        "over_budget": False, "density_satisfied": True,
    })
    monkeypatch.setattr(lint, "page_verdict", lambda *a, **k: {
        "over_budget": False, "density_satisfied": True,
    })
    monkeypatch.setattr(planning, "page_verdict", lambda *a, **k: {
        "over_budget": False, "density_satisfied": True,
    })
    monkeypatch.setattr(evidence, "page_verdict", lambda *a, **k: {
        "over_budget": False, "density_satisfied": True,
    })
    monkeypatch.setattr(layout, "page_verdict", lambda *a, **k: {
        "over_budget": False, "density_satisfied": True,
    })
    runtime = _Runtime(response={"name": "Browser Automation using LLM and Jev", "bullets": [
        "Designed a two-model observe, plan, choose, execute loop validated across 82 deployments.",
        "Enforced fail-closed guardrails so submission controls are never candidates.",
    ]})
    restored, cuts = _call(runtime)
    assert restored is None and cuts == []


def test_one_bullet_from_the_model_is_not_a_project():
    runtime = _Runtime(response={"name": "Browser Automation using LLM and Jev",
                                 "bullets": ["Designed a two-model loop."]})
    restored, _cuts = _call(runtime)
    assert restored is None
    assert not any(name == "project_restore" for name, _value in runtime.artifacts)


def test_an_underfilled_page_still_gets_the_project(monkeypatch):
    """Run 41dc4c3b: 93% of a one-page ceiling, so the 95% floor was out of
    reach and the fill attempt had already failed to add the project."""
    verdicts = iter([
        {"over_budget": False, "density_satisfied": False},
        {"over_budget": False, "density_satisfied": False},
    ])
    monkeypatch.setattr(pipeline, "page_verdict", lambda *a, **k: next(verdicts))
    monkeypatch.setattr(fill, "page_verdict", lambda *a, **k: next(verdicts))
    monkeypatch.setattr(lint, "page_verdict", lambda *a, **k: next(verdicts))
    monkeypatch.setattr(planning, "page_verdict", lambda *a, **k: next(verdicts))
    monkeypatch.setattr(evidence, "page_verdict", lambda *a, **k: next(verdicts))
    monkeypatch.setattr(layout, "page_verdict", lambda *a, **k: next(verdicts))
    runtime = _Runtime()
    restored, _cuts = _call(runtime, verdict={"over_budget": False, "density_satisfied": False})
    assert restored is not None
    assert [item["name"] for item in restored["resume"]["projects"]["items"]] == [
        "Browser Automation using LLM and Jev"
    ]
    assert "project_restore" in dict(runtime.artifacts)


def test_the_cut_budget_is_bounded_when_the_page_never_fits(monkeypatch):
    monkeypatch.setattr(pipeline, "page_verdict", lambda *a, **k: {
        "over_budget": True, "density_satisfied": False,
    })
    monkeypatch.setattr(fill, "page_verdict", lambda *a, **k: {
        "over_budget": True, "density_satisfied": False,
    })
    monkeypatch.setattr(lint, "page_verdict", lambda *a, **k: {
        "over_budget": True, "density_satisfied": False,
    })
    monkeypatch.setattr(planning, "page_verdict", lambda *a, **k: {
        "over_budget": True, "density_satisfied": False,
    })
    monkeypatch.setattr(evidence, "page_verdict", lambda *a, **k: {
        "over_budget": True, "density_satisfied": False,
    })
    monkeypatch.setattr(layout, "page_verdict", lambda *a, **k: {
        "over_budget": True, "density_satisfied": False,
    })
    runtime = _Runtime()
    restored, cuts = _call(runtime)
    assert restored is None
    assert runtime.calls == 1


# ── An OMITTED but relevant project, on a page that rendered short ───────────
#
# The 2026-09-29 defect: the planner cut every source project as `redundant`
# (a label `selection._redundancy_is_verified` cannot confirm against an empty
# `unique_themes`), the fill pass is forbidden from restoring a plan-`omit`
# project, and this function only looked for `keep`. Three one-pagers shipped at
# 62-71% with 27 bullets of unused source evidence. The rendered page is the
# measurement of the plan's space call, so it decides these candidates.

_OMITTED_PLAN = {
    "role_plan": [
        {"employer": "Agent Works", "title": "AI Engineer", "decision": "keep", "priority": 1},
    ],
    "project_plan": [
        {"name": "Browser Automation using LLM and Jev", "decision": "omit", "priority": 3,
         "relevance": "supporting", "omission_reason": "redundant",
         "loss": "the browser form-filling workflow and its guardrails"},
    ],
}


def _call_with_plan(runtime, plan, verdict, document=None):
    shape = resume_shape.default_shape()
    document = document if document is not None else _resume()
    sections, hidden = pipeline._section_plan(document, shape)
    prefs = {"section_order": sections, "hidden_sections": hidden, "pins": pipeline._shipping_pins(shape)}
    return pipeline._restore_planned_project(
        runtime, {"positioning_plan": plan, "base_resume": SOURCE, "job_description": ""},
        document, shape, 1, sections, hidden, prefs, {}, verdict,
    )


def _short_page(monkeypatch):
    monkeypatch.setattr(pipeline, "page_verdict", lambda *a, **k: {
        "over_budget": False, "density_satisfied": False,
    })
    monkeypatch.setattr(fill, "page_verdict", lambda *a, **k: {
        "over_budget": False, "density_satisfied": False,
    })
    monkeypatch.setattr(lint, "page_verdict", lambda *a, **k: {
        "over_budget": False, "density_satisfied": False,
    })
    monkeypatch.setattr(planning, "page_verdict", lambda *a, **k: {
        "over_budget": False, "density_satisfied": False,
    })
    monkeypatch.setattr(evidence, "page_verdict", lambda *a, **k: {
        "over_budget": False, "density_satisfied": False,
    })
    monkeypatch.setattr(layout, "page_verdict", lambda *a, **k: {
        "over_budget": False, "density_satisfied": False,
    })


def test_an_omitted_relevant_project_is_restored_onto_a_short_page(monkeypatch):
    _short_page(monkeypatch)
    runtime = _Runtime()
    restored, _cuts = _call_with_plan(
        runtime, _OMITTED_PLAN, {"over_budget": False, "density_satisfied": False},
    )
    assert runtime.calls == 1
    assert restored is not None
    assert [item["name"] for item in restored["resume"]["projects"]["items"]] == [
        "Browser Automation using LLM and Jev"
    ]
    assert "omitted project onto an under-filled page" in str(runtime.events)
    # The completion line must not claim the plan kept it: this timeline is the
    # surface an operator reads to tell the two restores apart.
    assert "Restored a project the plan omitted" in str(runtime.events)
    assert "the plan kept" not in str(runtime.events)


def test_an_omitted_project_is_never_restored_onto_a_full_page():
    """The width of the change: a full page keeps the plan's omissions."""

    runtime = _Runtime()
    restored, cuts = _call_with_plan(runtime, _OMITTED_PLAN, {"density_satisfied": True})
    assert restored is None and cuts == []
    assert runtime.calls == 0


def test_an_irrelevant_omitted_project_is_never_restored(monkeypatch):
    """The plan said this entry contributes nothing to the target. Empty space
    does not overrule that."""

    _short_page(monkeypatch)
    plan = {
        **_OMITTED_PLAN,
        "project_plan": [{**_OMITTED_PLAN["project_plan"][0], "relevance": "irrelevant"}],
    }
    runtime = _Runtime()
    restored, _cuts = _call_with_plan(
        runtime, plan, {"over_budget": False, "density_satisfied": False},
    )
    assert restored is None
    assert runtime.calls == 0


def test_a_project_omitted_for_insufficient_evidence_is_never_restored(monkeypatch):
    """The source cannot support it, so a short page is not a reason to try."""

    _short_page(monkeypatch)
    plan = {
        **_OMITTED_PLAN,
        "project_plan": [{**_OMITTED_PLAN["project_plan"][0], "omission_reason": "insufficient_evidence"}],
    }
    runtime = _Runtime()
    restored, _cuts = _call_with_plan(
        runtime, plan, {"over_budget": False, "density_satisfied": False},
    )
    assert restored is None
    assert runtime.calls == 0


def test_the_strongest_omitted_relevant_project_is_the_one_restored(monkeypatch):
    """The plan's own cross-section rank orders the candidates.

    The priority-5 project is offered second and has no usable source bullets,
    so a wrong order would return nothing rather than this project.
    """

    _short_page(monkeypatch)
    plan = {
        **_OMITTED_PLAN,
        "project_plan": [
            {"name": "Smart Logistics Routing & Delivery Management Platform", "decision": "omit",
             "priority": 5, "relevance": "secondary", "omission_reason": "redundant"},
            {**_OMITTED_PLAN["project_plan"][0]},
        ],
    }
    runtime = _Runtime()
    restored, _cuts = _call_with_plan(
        runtime, plan, {"over_budget": False, "density_satisfied": False},
    )
    assert restored is not None
    assert [item["name"] for item in restored["resume"]["projects"]["items"]] == [
        "Browser Automation using LLM and Jev"
    ]


def test_the_restore_loop_is_bounded():
    """Pinned: a page cannot take the plan apart one restore at a time."""

    assert pipeline.MAX_PROJECT_RESTORES_PER_PAGE == 3
    assert "irrelevant" not in pipeline._RESTORABLE_RELEVANCE
