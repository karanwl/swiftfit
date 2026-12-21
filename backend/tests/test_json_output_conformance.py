import json

from app.services.resumes.tailoring.json_output import _TEMPLATES, conforms_to_agent_schema
from app.services.resumes.tailoring.prompts.prompts import FINAL_RESUME_SCHEMA


def test_final_resume_example_conforms():
    value = json.loads(FINAL_RESUME_SCHEMA)
    assert conforms_to_agent_schema("plan_and_write_tailored_resume", value) is True


def test_missing_required_top_level_key_fails():
    value = json.loads(FINAL_RESUME_SCHEMA)
    first_key = next(iter(value))
    del value[first_key]
    assert conforms_to_agent_schema("plan_and_write_tailored_resume", value) is False


def test_extra_top_level_key_fails():
    value = json.loads(FINAL_RESUME_SCHEMA)
    value["unexpected_extra_field"] = "surprise"
    assert conforms_to_agent_schema("plan_and_write_tailored_resume", value) is False


def test_wrong_nested_type_fails():
    value = json.loads(FINAL_RESUME_SCHEMA)
    # "evidence" under "positioning" is a list in the example; swap it for a
    # string to exercise nested type-mismatch detection.
    assert isinstance(value["positioning"]["evidence"], list)
    value["positioning"]["evidence"] = "this should be a list, not a string"
    assert conforms_to_agent_schema("plan_and_write_tailored_resume", value) is False


def test_unknown_agent_returns_none():
    assert conforms_to_agent_schema("not_a_real_agent", {"anything": 1}) is None


def test_each_agent_accepts_its_own_example_template():
    for agent, template in _TEMPLATES.items():
        value = json.loads(template)
        assert conforms_to_agent_schema(agent, value) is True, agent


def test_integer_field_rejects_bool():
    value = json.loads(FINAL_RESUME_SCHEMA)
    int_keys = [key for key, item in value.items() if isinstance(item, int) and not isinstance(item, bool)]
    if int_keys:
        value[int_keys[0]] = True
        assert conforms_to_agent_schema("plan_and_write_tailored_resume", value) is False
