"""Word-first fitting must not trade away a contracted bullet or metric."""
from copy import deepcopy

import app.services.resumes.tailoring.pipeline as pipeline

PAGE = {"resume": {
    "name": "Candidate", "summary": "Reporting analyst",
    "experience": [{"company": "Northwind", "title": "Analyst", "dates": "2024",
                    "bullets": ["Built the daily financial reports in Excel for stakeholders, cutting manual effort by 30%."]}],
    "projects": {"items": []},
}}


class Runtime:
    run_id = "exact-fit-test"

    def __init__(self, response):
        self.response = response
        self.artifacts = {}
        self.calls = []

    def call_json_cached(self, agent, *_args, **_kwargs):
        self.calls.append(agent)
        return deepcopy(self.response)

    def artifact(self, name, value):
        self.artifacts[name] = value


def fake_fit(page, **_kwargs):
    bullet = page["resume"]["experience"][0]["bullets"][0]
    pages = 1.4 if "for stakeholders" in bullet else 1.2
    return {"fits": False, "estimated_pages": pages}


def test_accepts_shorter_language_with_same_bullet_and_metric(monkeypatch):
    monkeypatch.setattr(pipeline, "fit_layout", fake_fit)
    candidate = deepcopy(PAGE)
    candidate["resume"]["experience"][0]["bullets"][0] = (
        "Built daily financial reports in Excel, cutting manual effort by 30%."
    )
    runtime = Runtime(candidate)
    result = pipeline._exact_fit_candidate(runtime, PAGE,
        {"exact_bullets": {"experience": 1}}, "Built financial reports in Excel, cutting manual effort by 30%.",
        ["experience"], [], 1)
    assert result is not None
    assert len(result["resume"]["experience"][0]["bullets"]) == 1
    assert runtime.artifacts["exact_fit_rewrite"]["accepted"] is True


def test_rejects_bullet_deletion_even_if_shorter(monkeypatch):
    monkeypatch.setattr(pipeline, "fit_layout", fake_fit)
    candidate = deepcopy(PAGE)
    candidate["resume"]["experience"][0]["bullets"] = []
    runtime = Runtime(candidate)
    assert pipeline._exact_fit_candidate(runtime, PAGE, {"exact_bullets": {"experience": 1}},
                                         "source", ["experience"], [], 1) is None
    assert runtime.artifacts["exact_fit_rewrite"]["reason"] == "count_or_evidence_changed"


def test_rejects_metric_loss(monkeypatch):
    monkeypatch.setattr(pipeline, "fit_layout", fake_fit)
    candidate = deepcopy(PAGE)
    candidate["resume"]["experience"][0]["bullets"] = ["Built daily financial reports in Excel."]
    runtime = Runtime(candidate)
    assert pipeline._exact_fit_candidate(runtime, PAGE, {"exact_bullets": {"experience": 1}},
                                         "source", ["experience"], [], 1) is None
