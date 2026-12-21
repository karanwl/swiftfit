"""Already-full pages may swap weak lines for stronger source-backed JD proof."""
from __future__ import annotations

import pytest

from app.services.resumes.tailoring import pipeline
from app.services.resumes.tailoring.stages import exchange
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring.stages import planning
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill

SOURCE = """Agent Works | AI Engineer
- Integrated multiple LLM providers through OpenRouter and DeepInfra with model routing chosen by cost, latency and task.
API Works | Software Engineer
- Built validated API integrations and reliable backend services.
City Delivery | Operations Coordinator
- Coordinated routine dispatch tasks and gathered feedback.
"""
PLAN = {"role_plan": [
    {"employer": "Agent Works", "title": "AI Engineer", "decision": "keep", "priority": 1},
    {"employer": "API Works", "title": "Software Engineer", "decision": "keep", "priority": 2},
    {"employer": "City Delivery", "title": "Operations Coordinator", "decision": "trim", "priority": 5},
], "project_plan": [], "term_map": [
    {"term": "gateway/proxy layers", "print_as": "provider routing through OpenRouter and DeepInfra",
     "support": "transferable", "placement": "bullet"},
], "top_third_must_signal": ["Production LLM applications", "Model routing and latency"]}


def _draft():
    return {"resume": {"name": "Sample Candidate", "experience": [
        {"company": "Agent Works", "title": "AI Engineer", "bullets": [
            "Built a guarded AI agent with tool calling, structured outputs and evaluation.",
            "Improved agent response reliability with an explicit tool registry and bounded steps.",
        ]},
        {"company": "API Works", "title": "Software Engineer", "bullets": [
            "Built validated API integrations and reliable backend services.",
        ]},
        {"company": "City Delivery", "title": "Operations Coordinator", "bullets": [
            "Coordinated routine dispatch tasks and gathered feedback.",
            "Supported operational planning discussions with staff.",
        ]},
    ], "projects": {"items": []}}}


class _Runtime:
    def __init__(self, response=None):
        self.response = response
        self.calls = 0
        self.artifacts = []
        self.events = []
        self.run_id = "test-exchange"

    def call_json_cached(self, agent, prefix, suffix, max_tokens=0):
        self.calls += 1
        assert agent == "resume_exchange"
        assert "source_bullet" in suffix
        if self.response is not None:
            return self.response
        offer = exchange.proposal(_draft(), PLAN, SOURCE, [
            "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
            "with model routing chosen by cost, latency and task.",
        ])
        return {"remove": offer["donor"], "target": offer["target"], "add": offer["source_bullet"]}

    def artifact(self, name, value):
        self.artifacts.append((name, value))

    def event(self, *args, **kwargs):
        self.events.append(args)


def _state():
    return {"positioning_plan": PLAN, "base_resume": SOURCE,
            "job_description": "Build LLM provider routing with gateway/proxy layers."}


def _attempt(runtime, verdict=None):
    return pipeline._exchange_full_page_evidence(
        runtime, _state(), _draft(), resume_shape.default_shape(),
        verdict or {"density_satisfied": True, "last_page_fill_ratio": .95}, 1,
    )


def test_source_backed_offer_chooses_strong_role_and_weak_donor():
    offer = exchange.proposal(_draft(), PLAN, SOURCE, [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    assert offer["target"]["name"] == "Agent Works"
    assert offer["donor"]["name"] == "City Delivery"
    assert offer["term"] == "gateway/proxy layers"


def test_inverse_operations_posting_selects_operations_evidence_over_agent_lines():
    plan = {**PLAN, "role_plan": [
        {**entry, "priority": {"Agent Works": 5, "API Works": 2, "City Delivery": 1}[entry["employer"]]}
        for entry in PLAN["role_plan"]
    ], "term_map": [{"term": "dispatcher workflow", "print_as": "dispatcher feedback routing changes",
                      "support": "direct", "placement": "bullet"}]}
    source = SOURCE + "- Translated dispatcher feedback into routing changes and deployment workflows.\n"
    result = exchange.proposal(_draft(), plan, source, [
        "City Delivery: Translated dispatcher feedback into routing changes and deployment workflows.",
    ])
    assert result and result["target"]["name"] == "City Delivery"
    assert result["donor"]["name"] == "Agent Works"


def test_one_model_call_exchanges_without_new_entries_or_bullets(monkeypatch):
    monkeypatch.setattr(pipeline, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(fill, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(lint, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(planning, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(evidence, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(layout, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(pipeline, "measure_fill", lambda *_args: {"fits": True})
    monkeypatch.setattr(fill, "measure_fill", lambda *_args: {"fits": True})
    monkeypatch.setattr(lint, "measure_fill", lambda *_args: {"fits": True})
    monkeypatch.setattr(planning, "measure_fill", lambda *_args: {"fits": True})
    monkeypatch.setattr(evidence, "measure_fill", lambda *_args: {"fits": True})
    runtime = _Runtime()
    result = _attempt(runtime)
    assert runtime.calls == 1
    assert result is not None
    assert len(result["resume"]["experience"]) == 3
    assert sum(len(row["bullets"]) for row in result["resume"]["experience"]) == 5
    assert "OpenRouter" in str(result)
    assert "Coordinated routine dispatch" not in str(result)
    assert ("exchange_result", {"accepted": True, "term": "gateway/proxy layers",
                                "from": "City Delivery", "to": "Agent Works"}) in runtime.artifacts


@pytest.mark.parametrize("verdict", [
    {"density_satisfied": False, "last_page_fill_ratio": .75},
    {"density_satisfied": True, "last_page_fill_ratio": .85},
])
def test_underfilled_page_is_the_filler_responsibility(verdict):
    runtime = _Runtime()
    assert _attempt(runtime, verdict) is None
    assert runtime.calls == 0


def test_no_missing_planned_evidence_means_no_model_call():
    runtime = _Runtime()
    state = _state()
    state["positioning_plan"] = {**PLAN, "term_map": []}
    assert pipeline._exchange_full_page_evidence(
        runtime, state, _draft(), resume_shape.default_shape(),
        {"density_satisfied": True, "last_page_fill_ratio": .95}, 1,
    ) is None
    assert runtime.calls == 0


def test_fabricated_number_and_unrelated_claim_are_rejected():
    offer = exchange.proposal(_draft(), PLAN, SOURCE, [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    for claim in (
        offer["source_bullet"] + " Saved 82% on provider costs.",
        "Integrated OpenRouter and DeepInfra by training a custom model to predict shipments.",
    ):
        result = exchange.apply(_draft(), offer,
                                {"remove": offer["donor"], "target": offer["target"], "add": claim}, PLAN, SOURCE)
        assert result is None or not pipeline._final_fill_source_supported(_draft(), result, SOURCE)


def test_tolerates_an_add_only_or_reordered_pair_response():
    """The pair is chosen mechanically; the model only has to name it back."""
    offer = exchange.proposal(_draft(), PLAN, SOURCE, [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    add = offer["source_bullet"]
    for response in (
        {"add": add},
        {"add": add, "remove": {"kind": "role", "name": "City Delivery"}},
        {"remove": offer["donor"], "target": offer["target"], "add": add},
    ):
        result = exchange.apply(_draft(), offer, response, PLAN, SOURCE)
        assert result is not None, response
        assert "OpenRouter" in str(result)


def test_a_model_that_repicks_a_different_entry_is_refused():
    offer = exchange.proposal(_draft(), PLAN, SOURCE, [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    assert exchange.apply(_draft(), offer, {
        "remove": {"kind": "role", "name": "API Works"}, "target": offer["target"],
        "add": offer["source_bullet"],
    }, PLAN, SOURCE) is None
    assert exchange.apply(_draft(), offer, {
        "remove": offer["donor"], "target": {"kind": "role", "name": "API Works"},
        "add": offer["source_bullet"],
    }, PLAN, SOURCE) is None


def test_rejected_exchange_records_the_model_response(monkeypatch):
    monkeypatch.setattr(pipeline, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(fill, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(lint, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(planning, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(evidence, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(layout, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    runtime = _Runtime(response={"remove": {"kind": "role", "name": "Wrong"},
                                 "target": {"kind": "role", "name": "Wrong"}, "add": "Something"})
    assert _attempt(runtime) is None
    recorded = dict(runtime.artifacts)["exchange_result"]
    assert recorded["accepted"] is False and recorded["reason"]
    assert recorded["model_response"]["add"] == "Something"


def test_rejects_unchanged_coverage_and_illegal_entry_replacement():
    offer = exchange.proposal(_draft(), PLAN, SOURCE, [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    assert exchange.apply(_draft(), offer, {"remove": offer["donor"], "target": offer["target"],
                                            "add": "Updated the platform with routine maintenance and team reviews."}, PLAN, SOURCE) is None
    assert exchange.apply(_draft(), offer, {"remove": offer["donor"],
                                            "target": {"kind": "project", "name": "Omitted Project"},
                                            "add": offer["source_bullet"]}, PLAN, SOURCE) is None


def test_rejects_overflow_and_density_regression(monkeypatch):
    monkeypatch.setattr(pipeline, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(fill, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(lint, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(planning, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(evidence, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(layout, "fill_source_evidence", lambda *_args: [
        "Agent Works: Integrated multiple LLM providers through OpenRouter and DeepInfra "
        "with model routing chosen by cost, latency and task.",
    ])
    monkeypatch.setattr(pipeline, "measure_fill", lambda *_args: {"fits": False})
    monkeypatch.setattr(fill, "measure_fill", lambda *_args: {"fits": False})
    monkeypatch.setattr(lint, "measure_fill", lambda *_args: {"fits": False})
    monkeypatch.setattr(planning, "measure_fill", lambda *_args: {"fits": False})
    monkeypatch.setattr(evidence, "measure_fill", lambda *_args: {"fits": False})
    runtime = _Runtime()
    assert _attempt(runtime) is None
    assert runtime.calls == 1
    monkeypatch.setattr(pipeline, "measure_fill", lambda *_args: {"fits": True})
    monkeypatch.setattr(fill, "measure_fill", lambda *_args: {"fits": True})
    monkeypatch.setattr(lint, "measure_fill", lambda *_args: {"fits": True})
    monkeypatch.setattr(planning, "measure_fill", lambda *_args: {"fits": True})
    monkeypatch.setattr(evidence, "measure_fill", lambda *_args: {"fits": True})
    monkeypatch.setattr(pipeline, "_fill_density_rejected", lambda *_args: True)
    monkeypatch.setattr(fill, "_fill_density_rejected", lambda *_args: True)
    monkeypatch.setattr(lint, "_fill_density_rejected", lambda *_args: True)
    monkeypatch.setattr(planning, "_fill_density_rejected", lambda *_args: True)
    monkeypatch.setattr(evidence, "_fill_density_rejected", lambda *_args: True)
    runtime = _Runtime()
    assert _attempt(runtime) is None
    assert runtime.calls == 1
