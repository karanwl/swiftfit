"""The page ceiling holds against the RENDER, not the estimator.

Production run bf068ac3 (2026-09-25, the supplied Protocase case) shipped a
resume labelled one page that rendered onto a second: `fit_to_budget` measures
with `fit_layout`, an estimate, and found 0.999 pages while `page_verdict`
rendered the real PDF and found it spilling. A fuller page makes that gap
likelier, so the acceptance path now cuts against the render.
"""
from __future__ import annotations

import pytest

from app.services.resumes.tailoring import pipeline
from app.services.resumes.tailoring.stages import layout
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages import findings
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring.stages import planning
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill


def _resume():
    return {"resume": {
        "name": "Sample Candidate",
        "skills": {"groups": [{"label": "Backend", "items": ["Python", "FastAPI"]}]},
        "experience": [
            {"company": "Agent Works", "title": "AI Engineer", "bullets": [
                "Cut cold search time from 32-47 seconds to 2-4 seconds by rebuilding the ranking path.",
                "Built a guarded agent with tool calling and measured evaluation coverage.",
                "Documented the workflow so the team could extend it.",
            ]},
            {"company": "City Delivery", "title": "Coordinator", "bullets": [
                "Coordinated routine dispatch tasks and gathered feedback.",
                "Supported operational planning discussions with staff.",
                "Tracked delivery exceptions and reported them weekly.",
            ]},
        ],
        "projects": {"items": []},
    }}


class _Runtime:
    def __init__(self):
        self.artifacts, self.events = [], []

    def artifact(self, name, value):
        self.artifacts.append((name, value))

    def event(self, *args, **kwargs):
        self.events.append(args)


PLAN = {"role_plan": [
    {"employer": "Agent Works", "title": "AI Engineer", "decision": "keep", "priority": 1},
    {"employer": "City Delivery", "title": "Coordinator", "decision": "trim", "priority": 5},
], "project_plan": []}


def _run(monkeypatch, scripted, incoming=None, plan=PLAN):
    """Call the helper with a scripted sequence of rendered verdicts."""
    seen = iter(scripted)
    monkeypatch.setattr(pipeline, "page_verdict", lambda *a, **k: next(seen))
    monkeypatch.setattr(fill, "page_verdict", lambda *a, **k: next(seen))
    monkeypatch.setattr(lint, "page_verdict", lambda *a, **k: next(seen))
    monkeypatch.setattr(planning, "page_verdict", lambda *a, **k: next(seen))
    monkeypatch.setattr(evidence, "page_verdict", lambda *a, **k: next(seen))
    monkeypatch.setattr(layout, "page_verdict", lambda *a, **k: next(seen))
    shape = resume_shape.default_shape()
    resume = _resume()
    sections, hidden = pipeline._section_plan(resume, shape)
    prefs = {"section_order": sections, "hidden_sections": hidden, "pins": pipeline._shipping_pins(shape)}
    runtime = _Runtime()
    return (runtime,) + pipeline._tighten_to_rendered_ceiling(
        runtime, resume, shape, 1, sections, hidden, prefs, {},
        incoming if incoming is not None else {"over_budget": True}, plan,
    )


def test_a_rendered_overflow_is_cut_until_the_real_page_fits(monkeypatch):
    # The loop measures AFTER each cut, so the first scripted verdict is the
    # page as it renders once the weakest bullet is gone.
    runtime, resume, _sections, _hidden, _prefs, _resolved, _layout, verdict, cuts = _run(
        monkeypatch, [{"over_budget": False, "density_satisfied": True}],
    )
    assert cuts and len(cuts) == 1
    assert verdict["over_budget"] is False
    total = sum(len(row["bullets"]) for row in resume["resume"]["experience"])
    assert total == 5          # exactly one bullet went
    assert [c for c in cuts if "City Delivery" in c]
    assert ("render_ceiling_cuts", {"cuts": cuts}) in runtime.artifacts


def test_nothing_is_cut_when_the_render_already_fits(monkeypatch):
    runtime, resume, *_rest, cuts = _run(
        monkeypatch, [], incoming={"over_budget": False, "density_satisfied": True},
    )
    assert cuts == []
    assert sum(len(r["bullets"]) for r in resume["resume"]["experience"]) == 6
    assert runtime.artifacts == []


def test_the_cut_budget_is_bounded(monkeypatch):
    # Floors lifted: this test is about the cap, not about what may be cut.
    monkeypatch.setattr(pipeline, "_may_cut", lambda *a, **k: True)
    monkeypatch.setattr(fill, "_may_cut", lambda *a, **k: True)
    monkeypatch.setattr(lint, "_may_cut", lambda *a, **k: True)
    monkeypatch.setattr(planning, "_may_cut", lambda *a, **k: True)
    monkeypatch.setattr(evidence, "_may_cut", lambda *a, **k: True)
    monkeypatch.setattr(findings, "_may_cut", lambda *a, **k: True)
    monkeypatch.setattr(layout, "_may_cut", lambda *a, **k: True)
    runtime, resume, _s, _h, _p, _r, _l, _v, cuts = _run(
        monkeypatch, [{"over_budget": True, "density_satisfied": False}] * 4,
    )
    assert len(cuts) == pipeline.MAX_RENDER_CEILING_CUTS
    assert not runtime.events == []          # the cut is reported, never silent


def test_floors_stop_the_cut_and_keep_the_honest_page(monkeypatch):
    monkeypatch.setattr(pipeline, "_may_cut", lambda *a, **k: False)
    monkeypatch.setattr(fill, "_may_cut", lambda *a, **k: False)
    monkeypatch.setattr(lint, "_may_cut", lambda *a, **k: False)
    monkeypatch.setattr(planning, "_may_cut", lambda *a, **k: False)
    monkeypatch.setattr(evidence, "_may_cut", lambda *a, **k: False)
    monkeypatch.setattr(findings, "_may_cut", lambda *a, **k: False)
    monkeypatch.setattr(layout, "_may_cut", lambda *a, **k: False)
    runtime, resume, *_rest, cuts = _run(monkeypatch, [{"over_budget": True}])
    assert cuts == []
    assert sum(len(r["bullets"]) for r in resume["resume"]["experience"]) == 6
    assert runtime.events == []
