"""A required model contract must be present AND shaped as the prompt declares.

The key-presence check at `_required_contract_call` accepted a reply whose key
names were right and whose values were the wrong type, so it flowed into
consumers expecting lists. These tests pin the type check at that seam, on every
affected pass, including the non-OpenAI route where no strict schema is sent.
"""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from app.services.resumes.tailoring import pipeline
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.prompts.prompts import build_job_intent_prompt
from app.services.resumes.tailoring.stages import findings
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring.stages import planning
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill

#: The required-key tuples the three call sites pass to the seam. Mirrored here
#: so a call site that stops requiring a field fails this file loudly instead of
#: silently shrinking the checked surface.
REQUIRED_KEYS = {
    "job_intent_analyzer": (
        "header_title", "role_family", "reader_classification", "primary_function",
        "primary_workflow", "decision_criteria", "ranked_themes",
    ),
    "resume_positioning_planner": (
        "desired_reader_classification", "functional_identity", "identity_type", "lead_story",
        "evidence", "theme_evidence", "primary_function_support", "primary_function_bridge",
    ),
    "resume_positioning_auditor": (
        "expected_reader_classification", "perceived_reader_classification",
    ),
}


JOB_INTENT = {
    "header_title": "Operations Analyst",
    "role_family": "Operations business analysis",
    "reader_classification": "operations business analyst",
    "primary_function": "Improve operational performance through data and process analysis",
    "primary_workflow": [
        {"step": "analyze operational performance", "outcome": "prioritized workflow changes"},
    ],
    "decision_criteria": ["operational analysis", "tested process improvements"],
    "ranked_themes": [
        {"id": "kpi_reporting", "theme": "KPI reporting", "priority": 1, "jd_evidence": ["reports"]},
    ],
}

POSITIONING_PLAN = {
    "desired_reader_classification": "operations business analysis",
    "functional_identity": "operations and systems professional",
    "identity_type": "synthesized_functional",
    "lead_story": "operational reporting, workflow analysis, and tested system changes",
    "evidence": ["live operations dashboard", "requirements gathering and testing"],
    "theme_evidence": [{
        "theme_id": "kpi_reporting",
        "support": "direct",
        "source_evidence": ["live operations dashboard"],
        "use": "lead",
    }],
    "primary_function_support": "direct",
    "primary_function_bridge": "analyzes operational reporting and carries workflow changes through testing",
}

AUDIT = {
    "expected_reader_classification": "operations business analysis",
    "perceived_reader_classification": "operations business analysis",
}

WELL_SHAPED = {
    "job_intent_analyzer": JOB_INTENT,
    "resume_positioning_planner": POSITIONING_PLAN,
    "resume_positioning_auditor": AUDIT,
}

#: agent -> (field, wrong value, expected type name, actual type name). Each
#: wrong value is the shape a model realistically returns instead: a list field
#: flattened to a sentence, or a string field wrapped in a list.
WRONG_SHAPE = {
    "job_intent_analyzer": ("primary_workflow", "step one then step two", "list", "str"),
    "resume_positioning_planner": ("evidence", "live operations dashboard", "list", "str"),
    "resume_positioning_auditor": (
        "expected_reader_classification", ["operations business analysis"], "str", "list",
    ),
}


class _Runtime:
    """The seam's runtime surface, with the LLM reply supplied directly."""

    run_id = "contract-shape-run"
    tailoring_prompt = ""
    risk_notes = ""
    shape = None

    def __init__(self, reply):
        self.reply = reply
        self.events: list[tuple] = []
        self.artifacts: dict = {}

    def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
        return self.reply

    def event(self, agent, status, message, data=None):
        self.events.append((agent, status, message, data))

    def artifact(self, name, data, kind="json"):
        self.artifacts[name] = data
        return data


def _contract_call(agent, reply):
    return pipeline._required_contract_call(
        _Runtime(reply), agent, "task", "suffix", required=REQUIRED_KEYS[agent]
    )


# ── Correctly-typed contracts pass unchanged ────────────────────────────────

@pytest.mark.parametrize("agent", sorted(WELL_SHAPED))
def test_correctly_typed_contracts_pass_for_every_affected_agent(agent):
    reply = WELL_SHAPED[agent]
    assert _contract_call(agent, reply) is reply


def test_absent_optional_fields_and_extra_keys_still_pass():
    reply = {**{key: JOB_INTENT[key] for key in REQUIRED_KEYS["job_intent_analyzer"]},
             "a_key_the_contract_never_declared": 7}
    assert _contract_call("job_intent_analyzer", reply) is reply


def test_only_required_fields_are_shape_checked():
    # `screening_terms` is declared as a list by the prompt contract but is not
    # required at this call site. The seam's scope is the caller's `required`
    # tuple, so a wrong-typed optional field is not a new failure mode here.
    reply = {**JOB_INTENT, "screening_terms": "Excel, SQL"}
    assert _contract_call("job_intent_analyzer", reply) is reply


# ── Wrong-typed required fields fail at the seam ────────────────────────────

@pytest.mark.parametrize("agent", sorted(WRONG_SHAPE))
def test_wrong_typed_required_field_fails_at_the_seam(agent):
    field, wrong_value, expected_type, actual_type = WRONG_SHAPE[agent]
    runtime = _Runtime({**WELL_SHAPED[agent], field: wrong_value})

    with pytest.raises(pipeline.RetryableTailoringStageError) as raised:
        pipeline._required_contract_call(
            runtime, agent, "task", "suffix", required=REQUIRED_KEYS[agent]
        )

    assert raised.value.stage == agent
    assert field in raised.value.reason
    assert f"expected {expected_type}" in raised.value.reason
    assert f"got {actual_type}" in raised.value.reason
    (event_agent, status, _, data), = runtime.events
    assert (event_agent, status) == (agent, "retrying")
    assert any(field in mismatch for mismatch in data["type_mismatches"])


def test_demonstrated_string_where_a_list_is_expected_fails_at_the_seam():
    # The exact reply from the reproduced defect: a model answers both list
    # fields with a sentence, the key-presence check finds nothing missing, and
    # the reply used to pass into consumers that expect lists.
    reply = {
        "header_title": "Field Operations Manager",
        "role_family": "Field operations management",
        "reader_classification": "operations manager",
        "primary_function": "Run field operations",
        "primary_workflow": "step one then step two",
        "decision_criteria": ["scheduling"],
        "ranked_themes": "data engineering",
    }

    with pytest.raises(pipeline.RetryableTailoringStageError) as raised:
        _contract_call("job_intent_analyzer", reply)

    reason = raised.value.reason
    assert "primary_workflow expected list, got str" in reason
    assert "ranked_themes expected list, got str" in reason


def test_wrong_shape_does_not_coerce_and_only_fails_the_offending_fields():
    reply = {**JOB_INTENT, "primary_workflow": "step one then step two", "decision_criteria": "a,b"}
    runtime = _Runtime(reply)

    with pytest.raises(pipeline.RetryableTailoringStageError) as raised:
        pipeline._required_contract_call(
            runtime, "job_intent_analyzer", "task", "suffix", required=REQUIRED_KEYS["job_intent_analyzer"]
        )

    mismatches = runtime.events[0][3]["type_mismatches"]
    assert [m.split(" expected")[0] for m in mismatches] == ["primary_workflow", "decision_criteria"]


# ── Existing key-presence semantics and error shape are unchanged ───────────

def test_missing_required_key_keeps_its_exact_error_shape():
    reply = {key: value for key, value in JOB_INTENT.items() if key != "ranked_themes"}
    runtime = _Runtime(reply)

    with pytest.raises(pipeline.RetryableTailoringStageError) as raised:
        pipeline._required_contract_call(
            runtime, "job_intent_analyzer", "task", "suffix", required=REQUIRED_KEYS["job_intent_analyzer"]
        )

    assert raised.value.reason == "incomplete_contract"
    assert raised.value.stage == "job_intent_analyzer"
    assert runtime.events[0][3] == {"missing": ["ranked_themes"]}


def test_missing_key_is_reported_before_a_wrong_typed_key():
    reply = {**JOB_INTENT, "primary_workflow": "step one then step two"}
    del reply["ranked_themes"]
    runtime = _Runtime(reply)

    with pytest.raises(pipeline.RetryableTailoringStageError) as raised:
        pipeline._required_contract_call(
            runtime, "job_intent_analyzer", "task", "suffix", required=REQUIRED_KEYS["job_intent_analyzer"]
        )

    assert raised.value.reason == "incomplete_contract"
    assert runtime.events[0][3] == {"missing": ["ranked_themes"]}


def test_an_empty_required_value_is_still_reported_as_missing():
    # Pre-existing truthiness semantics: `[]` is treated as absent, not as a
    # shaped value, so the message stays the presence failure it always was.
    reply = {**JOB_INTENT, "ranked_themes": []}

    with pytest.raises(pipeline.RetryableTailoringStageError) as raised:
        _contract_call("job_intent_analyzer", reply)

    assert raised.value.reason == "incomplete_contract"


# ── Provider independence: the non-OpenAI route sends no schema ─────────────

def test_wrong_shape_fails_on_the_non_openai_route_where_no_schema_is_sent():
    runtime = pipeline.WorkflowRuntime(
        run_id="run-1", user_id=1, provider="deepseek", model="deepseek-flash", llm_config={}
    )
    runtime.event = lambda *args, **kwargs: None
    calls: list[dict] = []
    wrong_reply = {**JOB_INTENT, "primary_workflow": "step one then step two", "ranked_themes": "data engineering"}

    def fake_generate_text(**kwargs):
        calls.append(kwargs)
        return json.dumps(wrong_reply)

    state = {
        "runtime": runtime,
        "job_description": "Seeking an operations analyst who improves reporting.",
        "company": "Example Co",
        "role_title": "Operations Analyst",
    }
    with (patch.object(pipeline, "_is_cancelled", return_value=False), patch.object(fill, "_is_cancelled", return_value=False), patch.object(lint, "_is_cancelled", return_value=False), patch.object(planning, "_is_cancelled", return_value=False), patch.object(evidence, "_is_cancelled", return_value=False), patch.object(findings, "_is_cancelled", return_value=False), patch.object(layout, "_is_cancelled", return_value=False),
          patch.object(pipeline.run_checkpoint, "load", return_value=None),
          patch.object(pipeline.run_checkpoint, "save"),
          patch.object(pipeline, "generate_text", side_effect=fake_generate_text), patch.object(layout, "generate_text", side_effect=fake_generate_text)):
        with pytest.raises(pipeline.RetryableTailoringStageError) as raised:
            pipeline.analyze_job_intent_node(state)

    assert len(calls) == 1
    assert calls[0]["json_schema"] is None, "a non-OpenAI route gets no strict schema"
    assert "primary_workflow expected list, got str" in raised.value.reason
    assert "ranked_themes expected list, got str" in raised.value.reason


def test_well_shaped_non_openai_reply_still_passes_the_real_route():
    runtime = pipeline.WorkflowRuntime(
        run_id="run-1", user_id=1, provider="deepseek", model="deepseek-flash", llm_config={}
    )
    runtime.event = lambda *args, **kwargs: None
    runtime.artifact = lambda name, data, kind="json": data

    with (patch.object(pipeline, "_is_cancelled", return_value=False), patch.object(fill, "_is_cancelled", return_value=False), patch.object(lint, "_is_cancelled", return_value=False), patch.object(planning, "_is_cancelled", return_value=False), patch.object(evidence, "_is_cancelled", return_value=False), patch.object(findings, "_is_cancelled", return_value=False), patch.object(layout, "_is_cancelled", return_value=False),
          patch.object(pipeline.run_checkpoint, "load", return_value=None),
          patch.object(pipeline.run_checkpoint, "save"),
          patch.object(pipeline, "generate_text", return_value=json.dumps(JOB_INTENT)), patch.object(layout, "generate_text", return_value=json.dumps(JOB_INTENT))):
        result = pipeline.analyze_job_intent_node({
            "runtime": runtime,
            "job_description": "Seeking an operations analyst who improves reporting.",
            "company": "Example Co",
            "role_title": "Operations Analyst",
        })

    assert result["job_intent"] == JOB_INTENT


def test_job_intent_prompt_explains_header_title_purpose():
    prefix, _suffix = build_job_intent_prompt(
        "Seeking an operations analyst.", "Example Co", "Operations Analyst (Toronto-based) - Remote"
    )
    assert "header_title" in prefix
    assert "directly under the candidate's name" in prefix.lower()
    assert "role and nothing else" in prefix.lower()
    assert "location" in prefix and "work arrangement" in prefix
    assert '"Software Engineer (New Grad)", output exactly "Software Engineer"' in prefix
    assert "hiring cohort or applicant-level label" in prefix
    assert '"Senior Software Engineer"' in prefix
    assert '"Data Engineer II" becomes exactly "Data Engineer"' in prefix
    assert "DO NOT MAKE UP A NEW TITLE" in prefix
    assert "preserve that occupation" in prefix
    assert "Do not replace it with a title inferred from responsibilities" in prefix
