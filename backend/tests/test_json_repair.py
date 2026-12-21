

import json

import pytest

from app.services.resumes.tailoring.prompts.prompts import FINAL_RESUME_SCHEMA
from app.services.llm import escape_stray_quotes, extract_json
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.stages import findings
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring.stages import planning
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill

LINES = [
    "Senior level; hands-on data engineering building batch and streaming pipelines.",
    "5+ years in analytics engineering, ideally in logistics or distribution.",
    "SQL, Python, dbt, Airflow, Snowflake; dimensional modelling.",
    "Bachelor's degree in a quantitative field; hybrid, 3 days per week onsite.",
]


def grouped(n: int = 3) -> str:
    return json.dumps(
        {"summaries": [{"posting": i, "lines": list(LINES)} for i in range(1, n + 1)]},
        separators=(",", ":"),
    )


def inject(text: str, marker: str, insert: str) -> str:

    idx = text.find(marker)
    assert idx > 0, marker
    return text[:idx] + insert + text[idx:]



@pytest.mark.parametrize("marker", ["batch and streaming", "analytics engineering", "dimensional modelling"])
def test_one_stray_quote_anywhere_is_rescued(marker):
    broken = inject(grouped(), marker, 'must be a "self-starter" and ')
    with pytest.raises(json.JSONDecodeError):
        extract_json(broken)

    parsed = extract_json(broken, repair=True)
    assert [e["posting"] for e in parsed["summaries"]] == [1, 2, 3]
    assert all(len(e["lines"]) == 4 for e in parsed["summaries"])
    assert any('"self-starter"' in line for e in parsed["summaries"] for line in e["lines"])


def test_several_stray_quotes_in_one_response():
    broken = grouped()
    for marker in ("batch and streaming", "dimensional modelling"):
        broken = inject(broken, marker, 'a "quoted" phrase ')
    assert extract_json(broken, repair=True)["summaries"][0]["posting"] == 1


def test_a_quote_at_the_very_end_of_a_line():
    broken = inject(grouped(), '","5+ years', ' called "ETL')
    parsed = extract_json(broken, repair=True)
    assert len(parsed["summaries"]) == 3


def test_repair_is_only_attempted_when_asked():
    broken = inject(grouped(), "dimensional modelling", 'a "quoted" phrase ')
    with pytest.raises(json.JSONDecodeError):
        extract_json(broken)



def test_valid_json_is_untouched():
    good = grouped()
    assert extract_json(good, repair=True) == extract_json(good) == json.loads(good)


def test_escape_stray_quotes_is_identity_on_valid_json():
    good = grouped()
    assert escape_stray_quotes(good) == good


def test_already_escaped_quotes_are_not_double_escaped():
    payload = json.dumps({"summaries": [{"posting": 1, "lines": ['He said "hi"', "b", "c", "d"]}]})
    assert extract_json(payload, repair=True)["summaries"][0]["lines"][0] == 'He said "hi"'


def test_truncation_is_never_rescued_at_any_offset():

    good = grouped()
    rescued = []
    for cut in range(1, len(good)):
        try:
            extract_json(good[:cut], repair=True)
            rescued.append(cut)
        except Exception:
            pass
    assert rescued == [], f"truncated output parsed at offsets {rescued[:10]}"


def test_a_truncated_response_never_yields_a_short_posting_list():

    good = grouped()
    for cut in range(1, len(good)):
        try:
            parsed = extract_json(good[:cut], repair=True)
        except Exception:
            continue
        postings = [e.get("posting") for e in parsed.get("summaries", [])]
        assert postings == [1, 2, 3], f"offset {cut} parsed as {postings}"


def test_markdown_fences_still_work():
    assert extract_json(f"```json\n{grouped()}\n```", repair=True)["summaries"][0]["posting"] == 1


def test_prose_around_the_json_still_works():
    wrapped = f"Sure, here you go:\n{grouped()}\nLet me know!"
    assert len(extract_json(wrapped, repair=True)["summaries"]) == 3


def test_repeated_complete_answer_uses_the_last_same_shape_object():
    first = {"positioning": {"target": "draft"}, "resume": {"summary": "first"}}
    second = {"positioning": {"target": "final"}, "resume": {"summary": "second"}}
    repeated = json.dumps(first) + " ukl\n\n" + json.dumps(second)
    with pytest.raises(json.JSONDecodeError):
        extract_json(repeated)
    assert extract_json(repeated, repair=True) == second


def test_repeated_answer_with_different_shape_or_truncation_requires_repair():
    first = json.dumps({"positioning": {}, "resume": {"summary": "first"}})
    for trailing in ('{"different": true}', '{"positioning": {}, "resume":'):
        with pytest.raises(json.JSONDecodeError):
            extract_json(first + "\n" + trailing, repair=True)
    with pytest.raises(json.JSONDecodeError):
        extract_json(first + " ukl " + first + " trailing garbage", repair=True)
    # The old slice-to-last-brace fallback silently accepted `first` while
    # discarding the incomplete newer answer; never ship that stale draft.
    with pytest.raises(json.JSONDecodeError):
        extract_json(first + " \n-vesm\n" + '{"positioning":', repair=True)


def test_repeated_complete_tailoring_answer_needs_no_second_model_call():
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    first = {"positioning": {"target": "draft"}, "resume": {"summary": "first"}}
    second = {"positioning": {"target": "final"}, "resume": {"summary": "second"}}
    raw = json.dumps(first) + " buc?\n" + json.dumps(second)
    with patch.object(pipeline, "generate_text", side_effect=AssertionError("unnecessary repair")), patch.object(layout, "generate_text", side_effect=AssertionError("unnecessary repair")):
        parsed = _runtime()._record_call_with_repair("resume_polisher", raw, "task", 1000)
    assert parsed == second


def test_polisher_orphaned_closer_between_answers_uses_last_complete_answer():
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    first = {"positioning": {"literal_recent_title": "Engineer"}, "resume": {"summary": "draft"}}
    second = {"positioning": {"literal_recent_title": "Engineer"}, "resume": {"summary": "final"}}
    # Production polisher output had `\n"} \n\n` between two JSON objects.
    raw = json.dumps(first) + '\n"} \n\n' + json.dumps(second)
    with patch.object(pipeline, "generate_text", side_effect=AssertionError("unnecessary repair")), patch.object(layout, "generate_text", side_effect=AssertionError("unnecessary repair")):
        assert _runtime()._record_call_with_repair("resume_polisher", raw, "task", 30000) == second


@pytest.mark.parametrize("trailing", [
    '{"positioning":',
    '{"positioning": {}, "other": true}',
    '{"positioning": {}, "resume": {"summary": "final"}} trailing',
])
def test_polisher_orphaned_closer_does_not_accept_incomplete_or_different_answer(trailing):
    first = json.dumps({"positioning": {}, "resume": {"summary": "draft"}})
    with pytest.raises(json.JSONDecodeError):
        extract_json(first + '\n"} \n\n' + trailing, repair=True)


def test_planner_repetition_from_log_uses_last_complete_contract_without_regeneration():
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    first = {"desired_reader_classification": "draft", "functional_identity": "Engineer", "role_plan": []}
    last = {**first, "desired_reader_classification": "final"}
    raw = json.dumps(first) + " \n-vesm\n" + json.dumps(last)
    with patch.object(pipeline, "generate_text", side_effect=AssertionError("unnecessary repair")), patch.object(layout, "generate_text", side_effect=AssertionError("unnecessary repair")):
        assert _runtime()._record_call_with_repair("resume_positioning_planner", raw, "task", 12000) == last


def test_initial_json_budget_limits_repetition_without_limiting_reasoning_or_other_passes():
    from app.services.resumes.tailoring.pipeline import _initial_json_token_budget

    plain = {"provider": "openai", "reasoning": False}
    assert _initial_json_token_budget("resume_positioning_planner", plain, "x" * 10000, 12000) == 6000
    assert _initial_json_token_budget("resume_polisher", plain, "x" * 10000, 30000) == 6500
    assert _initial_json_token_budget("resume_filler", plain, "x" * 10000, 30000) == 6500
    assert _initial_json_token_budget("resume_filler", plain, "job" * 10000 + "\ndraft_resume:\n" + "x" * 6385, 30000) == 4692
    assert _initial_json_token_budget("resume_polisher", plain, "x" * 40000, 30000) == 21500
    assert _initial_json_token_budget("resume_polisher", plain, "x" * 200000, 30000) == 30000
    assert _initial_json_token_budget("resume_polisher", plain, "x" * 10000, 5000) == 5000
    assert _initial_json_token_budget("plan_and_write_tailored_resume", plain, "x" * 10000, 30000) == 30000
    assert _initial_json_token_budget("resume_polisher", {**plain, "reasoning": True}, "x", 30000) == 30000
    assert _initial_json_token_budget("resume_polisher", {**plain, "provider": "anthropic"}, "x", 30000) == 30000


def test_first_polisher_call_limits_output_and_instructs_single_object_but_repair_has_full_budget():
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    runtime = _runtime()
    runtime._options_for_agent = lambda agent: {
        "provider": "openai", "model": "gpt-6-luna", "api_key": "test-key",
        "base_url": None, "reasoning": False,
    }
    calls = []
    first = json.dumps({"positioning": {}, "resume": {"summary": "draft"}})
    # Incomplete second answer must trigger regeneration with the full budget.
    answers = iter((first + '\n"} \n\n' + '{"positioning":', first))

    def fake_generate_text(**kwargs):
        calls.append(kwargs)
        return next(answers)

    with (patch.object(pipeline, "_is_cancelled", return_value=False), patch.object(fill, "_is_cancelled", return_value=False), patch.object(lint, "_is_cancelled", return_value=False), patch.object(planning, "_is_cancelled", return_value=False), patch.object(evidence, "_is_cancelled", return_value=False), patch.object(findings, "_is_cancelled", return_value=False), patch.object(layout, "_is_cancelled", return_value=False),
          patch.object(pipeline.run_checkpoint, "load", return_value=None),
          patch.object(pipeline.run_checkpoint, "save"),
          patch.object(pipeline, "generate_text", side_effect=fake_generate_text), patch.object(layout, "generate_text", side_effect=fake_generate_text)):
        assert runtime.call_json_cached("resume_polisher", "prompt", "input", max_tokens=30000) == json.loads(first)
    assert calls[0]["max_tokens"] == 4000
    assert "Stop immediately after its closing brace" in calls[0]["system_message"]
    assert calls[1]["max_tokens"] == 30000
    assert "Invalid previous response:" not in calls[1]["message"]


def test_anthropic_tailoring_moves_shared_rulebook_to_one_cacheable_system_prefix():
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app.services.resumes.tailoring.prompts.prompts import CORE_TAILORING_RULES

    runtime = _runtime()
    runtime._options_for_agent = lambda agent: {
        "provider": "anthropic", "model": "claude-sonnet-test", "api_key": "test-key",
        "base_url": None, "reasoning": False,
    }
    seen = {}

    def fake_generate_text(**kwargs):
        seen.update(kwargs)
        return '{"ok":true}'

    stable = "TASK BEFORE\n" + CORE_TAILORING_RULES + "\nTASK AFTER"
    with (patch.object(pipeline, "_is_cancelled", return_value=False), patch.object(fill, "_is_cancelled", return_value=False), patch.object(lint, "_is_cancelled", return_value=False), patch.object(planning, "_is_cancelled", return_value=False), patch.object(evidence, "_is_cancelled", return_value=False), patch.object(findings, "_is_cancelled", return_value=False), patch.object(layout, "_is_cancelled", return_value=False),
          patch.object(pipeline.run_checkpoint, "load", return_value=None),
          patch.object(pipeline.run_checkpoint, "save"),
          patch.object(pipeline, "generate_text", side_effect=fake_generate_text), patch.object(layout, "generate_text", side_effect=fake_generate_text)):
        assert runtime.call_json_cached("resume_polisher", stable, "\nINPUT") == {"ok": True}

    assert seen["system_cache_prefix"] == CORE_TAILORING_RULES
    assert CORE_TAILORING_RULES not in seen["stable_prefix"]
    assert "shared tailoring rulebook in the system message" in seen["stable_prefix"]
    assert seen["stable_prefix"].count("TASK BEFORE") == 1
    assert seen["stable_prefix"].count("TASK AFTER") == 1


def test_anthropic_system_prefix_is_first_and_cacheable():
    from app.services.llm import _anthropic_system_content

    prefix = "shared rules " * 500
    blocks = _anthropic_system_content("stage-specific system instruction", prefix)
    assert blocks == [
        {"type": "text", "text": prefix, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "stage-specific system instruction"},
    ]


def test_anthropic_request_sends_shared_rules_as_first_system_cache_breakpoint():
    from unittest.mock import patch
    from app.services import llm

    prefix = "shared rules " * 500
    captured = {}

    def fake_post(_url, **kwargs):
        captured.update(kwargs["payload"])
        return {
            "content": [{"type": "text", "text": '{"ok":true}'}],
            "usage": {"input_tokens": 10, "output_tokens": 2},
        }

    with (patch.object(llm, "_post_json", side_effect=fake_post),
          patch.object(llm, "provider_key", return_value="test-key")):
        assert llm._generate_anthropic(
            "claude-sonnet-test",
            "user prompt",
            100,
            "test-key",
            "stage-specific system instruction",
            system_cache_prefix=prefix,
        ) == '{"ok":true}'

    assert captured["system"][0] == {
        "type": "text", "text": prefix, "cache_control": {"type": "ephemeral"}
    }
    assert captured["system"][1] == {
        "type": "text", "text": "stage-specific system instruction"
    }


def test_filler_uses_draft_sized_first_budget_and_full_budget_on_retry():
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    runtime = _runtime()
    runtime._options_for_agent = lambda agent: {
        "provider": "openai", "model": "gpt-6-luna", "api_key": "test-key",
        "base_url": None, "reasoning": False,
    }
    calls = []
    answer = json.dumps({"positioning": {}, "resume": {"summary": "filled"}})
    responses = iter((answer + '\n"} \nfinal\n' + '{"resume":', answer))

    def fake_generate_text(**kwargs):
        calls.append(kwargs)
        return next(responses)

    suffix = "job description" * 2000 + "\ndraft_resume:\n" + ("x" * 6385)
    with (patch.object(pipeline, "_is_cancelled", return_value=False), patch.object(fill, "_is_cancelled", return_value=False), patch.object(lint, "_is_cancelled", return_value=False), patch.object(planning, "_is_cancelled", return_value=False), patch.object(evidence, "_is_cancelled", return_value=False), patch.object(findings, "_is_cancelled", return_value=False), patch.object(layout, "_is_cancelled", return_value=False),
          patch.object(pipeline.run_checkpoint, "load", return_value=None),
          patch.object(pipeline.run_checkpoint, "save"),
          patch.object(pipeline, "generate_text", side_effect=fake_generate_text), patch.object(layout, "generate_text", side_effect=fake_generate_text)):
        assert runtime.call_json_cached("resume_filler", "prompt", suffix, max_tokens=30000) == json.loads(answer)
    assert calls[0]["max_tokens"] == 4692
    assert calls[1]["max_tokens"] == 30000


def test_planner_extra_data_repair_uses_selected_model_without_echoing_partial_answers():
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    runtime = _runtime()
    runtime._options_for_agent = lambda agent: {
        "provider": "openai", "model": "gpt-6-luna", "api_key": "test-key",
        "base_url": None, "reasoning": False,
    }
    expected = {"desired_reader_classification": "final"}
    raw = json.dumps({"desired_reader_classification": "draft"}) + " \n-vesm\n" + '{"different":'
    seen = {}

    def fake_generate_text(**kwargs):
        seen.update(kwargs)
        return json.dumps(expected)

    with patch.object(pipeline, "generate_text", side_effect=fake_generate_text), patch.object(layout, "generate_text", side_effect=fake_generate_text):
        assert runtime._record_call_with_repair("resume_positioning_planner", raw, "original task", 12000) == expected
    assert seen["model"] == "gpt-6-luna"
    assert seen["reasoning"] is False
    assert seen["max_tokens"] == 12000
    assert seen["json_mode"] is True
    assert "original task" in seen["message"]
    assert "draft" not in seen["message"]
    assert "different" not in seen["message"]


# --- schema-gated salvage of a complete answer buried in garbage -----------
# Some replies contain a complete, schema-valid answer followed by leaked
# chat-template tokens or an orphaned patch fragment and then a second,
# truncated copy of the answer. `extract_json`'s own repair heuristics reject
# these (the separator contains braces, or the second copy never completes),
# so `_record_call_with_repair` used to fall through to `RetryableTailoringStageError`
# and requeue the whole stage. When the agent has a strict output schema, the
# last complete JSON value that conforms to it is the model's real answer and
# needs no repair call at all.

def _valid_final_resume(summary: str) -> dict:
    valid = json.loads(FINAL_RESUME_SCHEMA)
    valid["resume"]["summary"] = summary
    return valid


def test_leaked_chat_template_and_truncated_repeat_is_salvaged_without_a_repair_call():
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    # Production shape: a complete valid answer, then a leaked chat-template
    # token, then a truncated second copy of the same answer.
    first = _valid_final_resume("first")
    second_full = json.dumps(first)
    truncated_second = second_full[: len(second_full) // 2]
    raw = json.dumps(first) + "\u0627\u0644assistant to=final\n" + truncated_second

    with patch.object(pipeline, "generate_text", side_effect=AssertionError("unnecessary repair")), patch.object(layout, "generate_text", side_effect=AssertionError("unnecessary repair")):
        parsed = _runtime()._record_call_with_repair("plan_and_write_tailored_resume", raw, "task", 30000)
    assert parsed == first


def test_orphaned_patch_fragment_between_two_complete_answers_uses_the_last_one():
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    first = _valid_final_resume("draft")
    second = _valid_final_resume("final")
    # Production repair shape: a complete answer, then an orphaned patch
    # fragment (which contains a brace, defeating the same-shape heuristic),
    # then a second complete answer.
    raw = json.dumps(first) + '<lemma\n*** End Patch\nTodo\n"} \n\n' + json.dumps(second)

    with patch.object(pipeline, "generate_text", side_effect=AssertionError("unnecessary repair")), patch.object(layout, "generate_text", side_effect=AssertionError("unnecessary repair")):
        parsed = _runtime()._record_call_with_repair("plan_and_write_tailored_resume", raw, "task", 30000)
    assert parsed == second


def test_salvage_from_the_repair_reply_when_the_first_reply_has_no_conforming_answer():
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    unrepairable = '{"summary":"they said "yes": fine","bullets":["a"]}'
    salvaged = _valid_final_resume("repaired")
    salvaged_full = json.dumps(salvaged)
    truncated_repeat = salvaged_full[: len(salvaged_full) // 2]
    repair_raw = json.dumps(salvaged) + "\u0627\u0644assistant to=final\n" + truncated_repeat
    calls = []

    def fake_generate_text(**kwargs):
        calls.append(kwargs)
        return repair_raw

    with patch.object(pipeline, "generate_text", side_effect=fake_generate_text), patch.object(layout, "generate_text", side_effect=fake_generate_text):
        parsed = _runtime()._record_call_with_repair(
            "plan_and_write_tailored_resume", unrepairable, "task", 30000,
        )
    assert parsed == salvaged
    assert len(calls) == 1


def test_neither_raw_nor_repair_conforms_still_requeues_the_stage():
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    unrepairable = '{"summary":"they said "yes": fine","bullets":["a"]}'
    # Missing required top-level keys, so it never conforms to the schema,
    # plus trailing garbage so it also fails to parse outright.
    non_conforming_repair = '{"positioning": {}} garbage after'
    with patch.object(pipeline, "generate_text", return_value=non_conforming_repair), patch.object(layout, "generate_text", return_value=non_conforming_repair):
        with pytest.raises(pipeline.RetryableTailoringStageError) as caught:
            _runtime()._record_call_with_repair(
                "plan_and_write_tailored_resume", unrepairable, "task", 30000,
            )
    assert caught.value.stage == "plan_and_write_tailored_resume"
    assert caught.value.reason == "malformed_json_after_repair"


def test_an_agent_without_a_schema_is_never_salvaged():
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    first = {"summary": "draft"}
    second = {"summary": "final"}
    # A brace inside the separator defeats `_repeated_json_answer`'s
    # same-shape heuristic, so this still raises `JSONDecodeError` even
    # though it looks like a clean repeated answer.
    raw = json.dumps(first) + '<lemma\n*** End Patch\nTodo\n"} \n\n' + json.dumps(second)
    replacement = {"summary": "regenerated"}
    calls = []

    def fake_generate_text(**kwargs):
        calls.append(kwargs)
        return json.dumps(replacement)

    with patch.object(pipeline, "generate_text", side_effect=fake_generate_text), patch.object(layout, "generate_text", side_effect=fake_generate_text):
        parsed = _runtime()._record_call_with_repair("some_agent_without_a_schema", raw, "task", 1000)
    assert parsed == replacement
    assert len(calls) == 1


def test_garbage_still_raises():
    for text in ("", "not json at all", "{{{{", '{"unclosed": '):
        with pytest.raises(Exception):
            extract_json(text, repair=True)


def test_a_repair_that_cannot_work_raises_rather_than_guessing():
    # A colon inside a quoted phrase defeats the look-ahead heuristic; the
    # right outcome is a clean failure so the caller falls back to singles.
    hostile = '{"summaries":[{"posting":1,"lines":["they said "yes": ok","b","c","d"]}]}'
    with pytest.raises(Exception):
        extract_json(hostile, repair=True)



def test_the_tailoring_pipeline_repairs_before_paying_for_a_second_generation():

    import inspect
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    source = inspect.getsource(pipeline.WorkflowRuntime._record_call_with_repair)
    first_attempt = source.split("except json.JSONDecodeError")[0]
    assert "repair=True" in first_attempt, (
        "the pipeline must try escape_stray_quotes before regenerating"
    )


def test_repair_still_refuses_a_truncated_response():

    from app.services.llm import extract_json

    truncated = '{"summary": "did a thing", "experience": [{"title": "Analy'
    with pytest.raises(json.JSONDecodeError):
        extract_json(truncated, repair=True)


def test_single_quoted_python_literal_is_rescued_under_repair():

    single = (
        "{'results': [{'n': 1, 'function': 8, 'domain': 7, 'level': 6, "
        "'mode': 5, 'overall': 78, 'verdict': 'apply', 'blocker': ''}, "
        "{'n': 2, 'function': 3, 'domain': 4, 'level': 2, 'mode': 3, "
        "'overall': 30, 'verdict': 'skip', 'blocker': 'not a \"fit\"'}]}"
    )
    with pytest.raises(json.JSONDecodeError):
        extract_json(single)

    parsed = extract_json(single, repair=True)
    assert [r["n"] for r in parsed["results"]] == [1, 2]
    assert parsed["results"][1]["blocker"] == 'not a "fit"'


def test_prose_around_a_single_quoted_literal_still_works():
    wrapped = "Here you go:\n{'results': [{'n': 1, 'verdict': 'maybe'}]}\nDone."
    parsed = extract_json(wrapped, repair=True)
    assert parsed["results"][0]["n"] == 1


def test_truncated_single_quoted_literal_is_never_rescued():

    single = (
        "{'results': [{'n': 1, 'function': 8, 'domain': 7, 'level': 6, "
        "'mode': 5, 'overall': 78, 'verdict': 'apply', 'blocker': ''}]}"
    )
    for cut in range(1, len(single)):
        with pytest.raises(Exception):
            extract_json(single[:cut], repair=True)


def test_literal_fallback_rejects_scalars_and_arithmetic():

    for text in ("2 + 3", "'hello'", "None", "True", "(1, 2)"):
        with pytest.raises(Exception):
            extract_json(text, repair=True)


def _runtime():

    from unittest.mock import Mock
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    runtime = pipeline.WorkflowRuntime(run_id="run-1", user_id=1, provider="openai", model="gpt-5.6-luna", llm_config={})
    runtime.event = Mock()  # no DB in this test; events are not what is under test
    return runtime


def test_the_regenerated_response_is_parsed_as_leniently_as_the_first():

    # Production run b31088528b55: the writer emitted a stray quote, the
    # repair prompt showed it the bad text, and the model reproduced the same
    # defect one character over. The retry was then parsed STRICTLY, so the
    # lenient parser that would have accepted it never ran and the run failed.
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    unrepairable = '{"summary":"they said "yes": fine","bullets":["a"]}'
    stray_quote = '{"summary":"Led the "Atlas" migration","bullets":["a"]}'
    seen = {}

    def fake_generate_text(**kwargs):
        seen.update(kwargs)
        return stray_quote

    with patch.object(pipeline, "generate_text", side_effect=fake_generate_text), patch.object(layout, "generate_text", side_effect=fake_generate_text):
        parsed = _runtime()._record_call_with_repair("plan_and_write_tailored_resume", unrepairable, "task", 1000)

    assert parsed["summary"] == 'Led the "Atlas" migration'
    assert seen["json_mode"] is True, "the repair call must ask the provider for JSON too"


def test_a_json_failure_logs_the_text_around_the_error(caplog):

    import logging
    from unittest.mock import patch
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    unrepairable = '{"summary":"they said "yes": fine","bullets":["a"]}'
    with patch.object(pipeline, "generate_text", return_value=unrepairable), patch.object(layout, "generate_text", return_value=unrepairable), caplog.at_level(logging.WARNING):
        with pytest.raises(Exception):
            _runtime()._record_call_with_repair("plan_and_write_tailored_resume", unrepairable, "task", 1000)

    assert any('near=' in r.getMessage() and 'yes' in r.getMessage() for r in caplog.records), (
        "a column number alone is not diagnosable; the log must carry the offending text"
    )


def test_a_repair_that_fails_twice_requeues_the_stage_instead_of_a_502():

    from unittest.mock import patch
    from fastapi import HTTPException
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    unrepairable = '{"summary":"they said "yes": fine","bullets":["a"]}'
    with patch.object(pipeline, "generate_text", return_value=unrepairable), patch.object(layout, "generate_text", return_value=unrepairable):
        with pytest.raises(pipeline.RetryableTailoringStageError) as caught:
            _runtime()._record_call_with_repair(
                "plan_and_write_tailored_resume", unrepairable, "task", 1000,
            )

    # A provider outcome, not a verdict about the resume: the worker's bounded
    # retry is the right response, and a terminal 502 is not.
    assert not isinstance(caught.value, HTTPException)
    assert caught.value.stage == "plan_and_write_tailored_resume"
    assert caught.value.reason == "malformed_json_after_repair"


# --- NUL ---------------------------------------------------------------------
# Postgres text/jsonb refuse U+0000. A model once wrote a NUL escape where
# the e-acute of "Café" belonged and the artifact INSERT failed a 41-second
# tailoring run. The character carries no meaning in a reply, so it is
# dropped at the boundary.

NUL = "\x00"


def test_an_escaped_nul_in_the_reply_is_dropped_on_parse():
    parsed = extract_json('{"claims": ["The first two Majlis Caf\\u0000 sites"], "n": {"deep": ["x\\u0000y"]}}')
    assert parsed["claims"] == ["The first two Majlis Caf sites"]
    assert parsed["n"]["deep"] == ["xy"]
    assert NUL not in json.dumps(parsed)


def test_a_raw_nul_in_the_reply_is_dropped_on_parse():
    parsed = extract_json('{"a": "b' + NUL + 'c"}', repair=True)
    assert parsed == {"a": "bc"}


def test_require_text_drops_nul_from_plain_text_replies():
    from app.services.llm import require_text

    assert require_text("Caf" + NUL + " summary", "openai", "m", {}) == "Caf summary"


def test_tool_call_arguments_are_scrubbed_on_both_providers():
    from app.services.llm import _tool_calls_from_anthropic, _tool_calls_from_openai

    openai = _tool_calls_from_openai({"choices": [{"message": {
        "content": "ok" + NUL,
        "tool_calls": [{"id": "1", "function": {"name": "set_pref", "arguments": '{"city": "Montr\\u0000al"}'}}],
    }}]})
    assert openai == {"text": "ok", "tool_calls": [{"id": "1", "name": "set_pref", "args": {"city": "Montral"}}]}

    anthropic = _tool_calls_from_anthropic({"content": [
        {"type": "text", "text": "hi" + NUL},
        {"type": "tool_use", "id": "2", "name": "set_pref", "input": {"tags": ["a" + NUL, "b"]}},
    ]})
    assert anthropic == {"text": "hi", "tool_calls": [{"id": "2", "name": "set_pref", "args": {"tags": ["a", "b"]}}]}
