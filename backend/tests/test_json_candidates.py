import json
import time

from app.services.llm import json_candidates

OBJ_A = {"positioning": {"literal_recent_title": "Data Analyst", "target_title": "Senior Data Analyst"}}
OBJ_B = {"positioning": {"literal_recent_title": "Technical Founder", "target_title": "AI Product Lead"}}


def test_production_leaked_token_between_two_complete_objects():
    # (a) production log shape: complete object + leaked chat-template
    # token + second complete object -> 2 candidates.
    raw = (
        json.dumps(OBJ_A)
        + "\u0627\u0644assistant to=final\n"
        + json.dumps(OBJ_B)
    )
    result = json_candidates(raw)
    assert result == [OBJ_A, OBJ_B]


def test_truncated_second_object_is_dropped():
    # (b) complete object + garbage + truncated second object -> exactly 1
    # candidate (the complete one).
    truncated_tail = '{"positioning":{"literal_recent_title":"Technical Founder","target_title":"AI '
    raw = json.dumps(OBJ_A) + "\nsome stray garbage\n" + truncated_tail
    result = json_candidates(raw)
    assert result == [OBJ_A]


def test_orphaned_closer_fragment_between_objects():
    # (c) `}<lemma\n*** End Patch\nTodo\n"} \n\n{...complete...}` -> both
    # complete objects are returned.
    raw = (
        json.dumps(OBJ_A)
        + '<lemma\n*** End Patch\nTodo\n"} \n\n'
        + json.dumps(OBJ_B)
    )
    result = json_candidates(raw)
    assert result == [OBJ_A, OBJ_B]


def test_pure_garbage_or_truncated_only_returns_empty():
    # (d) pure garbage / truncated only -> [].
    assert json_candidates("not json at all, just prose { with a brace") == []
    assert json_candidates('{"incomplete": [1, 2, ') == []
    assert json_candidates("") == []


def test_prose_with_fenced_json_returns_one():
    # (e) prose + fenced JSON -> 1.
    raw = (
        "Here is the result you asked for:\n\n"
        "```json\n"
        + json.dumps(OBJ_A)
        + "\n```\n\nLet me know if you need anything else."
    )
    result = json_candidates(raw)
    assert result == [OBJ_A]


def test_nested_objects_are_not_reported_separately():
    # (f) nested objects must not be reported as their own candidates.
    nested = {"outer": {"inner": {"deep": [1, 2, {"leaf": True}]}}}
    raw = "prefix garbage " + json.dumps(nested) + " suffix garbage"
    result = json_candidates(raw)
    assert result == [nested]


def test_pathological_input_completes_quickly():
    # (g) a 60k-char pathological input (many unmatched `{`) completes fast.
    raw = "{" * 60000
    start = time.monotonic()
    result = json_candidates(raw)
    elapsed = time.monotonic() - start
    assert result == []
    assert elapsed < 1.0


def test_multiple_arrays_and_objects_mixed():
    arr = [1, 2, 3]
    raw = "noise " + json.dumps(arr) + " more noise " + json.dumps(OBJ_A) + " trailing"
    result = json_candidates(raw)
    assert result == [arr, OBJ_A]
