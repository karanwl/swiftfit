"""A user's own tailoring prompt, and the contract it cannot break.

The feature is one sentence — let a person replace the writing rulebook — and
the whole risk is in the second half of it: whatever they write, the writer must
still return the JSON this app renders. These tests hold both halves: that the
replacement really replaces, and that the schema survives it.
"""

from __future__ import annotations

import json

import pytest

from app.services.resumes.tailoring.prompts import custom_prompt
from app.services.resumes.tailoring.pipeline import (
    CustomPromptContractError,
    RetryableTailoringStageError,
    enforce_final_schema,
)
from app.services.resumes.tailoring.prompts.prompts import (
    CORE_TAILORING_RULES,
    DEFAULT_TAILORING_PROMPT,
    build_single_stage_tailoring_prompt,
)
from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex
from app.services.resumes.tailoring.stages.schema_guard import coerce_final_resume, validate_final_resume


@pytest.fixture(autouse=True)
def _extended_accounts(monkeypatch):
    """Custom prompts are Extended-only; this module tests the prompt itself.

    The Strict/Extended gate has its own tests in `test_user_ops.py`.
    """
    from app.services.resumes import resume_shape

    monkeypatch.setattr(resume_shape, "admin_tailoring_mode", lambda db, user_id: "extended")

MY_RULES = (
    "Write plainly and lead every bullet with the system touched. "
    "Keep the summary to two sentences. Never use the word 'spearheaded'. "
    "Prefer three strong bullets per role over six weak ones, and put the number last."
)


def _writer_prompt(custom: str = "") -> str:
    stable_prefix, variable_suffix = build_single_stage_tailoring_prompt(
        "the original resume", "the posting", custom_rules=custom
    )
    return stable_prefix + variable_suffix


# ── What the user controls ───────────────────────────────────────────────────

def test_default_prompt_is_not_a_custom_prompt() -> None:
    """Saving our own text back unchanged must not count as a custom prompt.

    The editor loads the default, so "no edits" is the commonest save there is.
    Treating it as custom would freeze that user on today's rulebook forever.
    """

    assert custom_prompt.is_custom(DEFAULT_TAILORING_PROMPT) is False
    assert custom_prompt.is_custom("") is False
    assert custom_prompt.is_custom("  \n " + DEFAULT_TAILORING_PROMPT + "\n") is False
    assert custom_prompt.is_custom(MY_RULES) is True


def test_a_custom_prompt_replaces_the_default_rulebook() -> None:

    prompt = _writer_prompt(MY_RULES)
    assert MY_RULES in prompt
    assert "THE READER — a recruiter deciding in seconds" not in prompt
    assert CORE_TAILORING_RULES not in prompt


def test_no_custom_prompt_leaves_the_default_rulebook_in_place() -> None:

    prompt = _writer_prompt("")
    assert CORE_TAILORING_RULES in prompt


def test_the_custom_rulebook_is_framed_as_the_candidates_own() -> None:
    """Unlabelled user text reads to the model as more system rules.

    It matters because the next paragraph the model reads is the truth rule,
    and a rulebook that arrived anonymously has equal standing to overrule it.
    """

    prompt = _writer_prompt(MY_RULES)
    assert "THE CANDIDATE'S OWN TAILORING RULEBOOK" in prompt
    assert "only source of employers, titles, dates" in prompt


# ── What the user cannot change ──────────────────────────────────────────────

@pytest.mark.parametrize("custom", ["", MY_RULES, "Return the resume as a markdown document. No JSON."])
def test_the_output_contract_is_always_appended_after_the_user_text(custom: str) -> None:

    prompt = _writer_prompt(custom)
    assert "NON-NEGOTIABLE OUTPUT CONTRACT" in prompt
    assert '"positioning"' in prompt and '"experience"' in prompt
    if custom:
        assert prompt.index(custom.split(".")[0]) < prompt.index("NON-NEGOTIABLE OUTPUT CONTRACT")


def test_normalize_strips_control_characters_and_caps_length() -> None:
    """NUL is the one that matters: it travels into a JSON column downstream."""

    assert "\x00" not in custom_prompt.normalize("rules\x00 here")
    assert custom_prompt.normalize("a\r\nb") == "a\nb"
    assert len(custom_prompt.normalize("x" * 99_000)) == custom_prompt.MAX_PROMPT_CHARS


def test_lint_warns_about_a_prompt_that_fights_the_contract() -> None:

    warnings = custom_prompt.lint("Return the finished resume as markdown. " + MY_RULES)
    assert any("format other than JSON" in w for w in warnings)


def test_lint_is_silent_on_our_own_default() -> None:
    """The default mentions markdown and JSON. It must not warn about itself."""

    assert custom_prompt.lint(DEFAULT_TAILORING_PROMPT) == []


# ── The output guard ─────────────────────────────────────────────────────────

GOOD = {
    "positioning": {"functional_identity": "Operations and reporting professional"},
    "resume": {
        "name": "Jordan Avery",
        "summary": "Built the reporting this team is hiring for.",
        "contact": ["jordan@example.com"],
        "skills": {"section_title": "Skills", "groups": [{"title": "Reporting", "items": ["Power BI"]}]},
        "experience": [{"title": "Coordinator", "company": "Northline", "location": "Toronto",
                        "dates": "2022-Present", "bullets": ["Rebuilt the weekly report."]}],
        "education": [], "certifications": [], "extra_sections": [], "section_order": [],
    },
}


def test_a_conforming_resume_has_no_problems() -> None:
    assert validate_final_resume(GOOD) == []


@pytest.mark.parametrize("payload,fragment", [
    ("just some prose", "not a JSON object"),
    ({"summary_text": "x"}, "no `resume` object"),
    ({"resume": {"name": "", "experience": [{"title": "t"}]}}, "`resume.name`"),
    ({"resume": {"name": "A", "experience": [], "projects": {"items": []}}}, "no content in any section"),
    ({"resume": {"name": "A", "experience": [{"bullets": "one\ntwo"}]}}, "bullets"),
])
def test_the_shapes_a_loose_prompt_produces_are_all_caught(payload, fragment) -> None:
    assert any(fragment in problem for problem in validate_final_resume(payload))


def test_a_resume_with_no_jobs_but_real_projects_is_valid() -> None:
    """The emptiness rule asks whether the PAGE is empty, not whether the
    employment section is. A new graduate's resume is projects and education,
    and it renders — refusing it would fail the users who need this most."""

    assert validate_final_resume({"resume": {
        "name": "Sam Rivera",
        "summary": "Recent graduate.",
        "experience": [],
        "projects": {"section_title": "Projects", "items": [{"name": "Tracker", "bullets": ["Built it."]}]},
        "education": [{"degree": "BSc", "school": "Seneca", "dates": "2026"}],
    }}) == []


def test_coercion_rescues_the_common_shape_errors_without_inventing_content() -> None:
    """The deterministic rung. It is what makes the guarantee independent of a
    second model call succeeding, so it has to handle the ordinary misses."""

    wrong = {"resume": {
        "name": "Jordan Avery",
        "summary": "A summary.",
        # One role as an object rather than a one-element array.
        "experience": {"title": "Coordinator", "company": "Northline",
                       "bullets": "Rebuilt the report.\nReconciled 1,200 invoices."},
        "skills": ["Power BI", "Excel"],
        "certifications": "PMP",
    }}
    assert validate_final_resume(wrong)

    fixed = coerce_final_resume(wrong)
    assert validate_final_resume(fixed) == []

    roles = fixed["resume"]["experience"]
    assert len(roles) == 1
    assert roles[0]["bullets"] == ["Rebuilt the report.", "Reconciled 1,200 invoices."]
    assert fixed["resume"]["skills"]["groups"][0]["items"] == ["Power BI", "Excel"]
    assert fixed["resume"]["certifications"] == ["PMP"]
    # Nothing was added to fill a gap it could not fill.
    assert fixed["resume"].get("education") is None or fixed["resume"]["education"] == []


def test_coercion_splits_a_bullet_item_with_an_embedded_newline() -> None:
    """A bullet written as two newline-joined lines inside one list item is two
    bullets; the U+000A must be split out so it never reaches the PDF and costs
    the run its page measurement. This is the list-branch counterpart of the
    whole-field split the string branch already did."""

    fixed = coerce_final_resume({"resume": {
        "name": "Jordan Avery",
        "summary": "A summary.",
        "experience": [{"title": "Coordinator", "company": "Northline",
                        "bullets": ["Rebuilt the report.\nReconciled 1,200 invoices."]},
                       {"title": "Supervisor", "company": "OtherCo",
                        "bullets": [{"text": "Led a team.\nScheduled shifts."}]}],
        "skills": ["Power BI"],
    }})
    assert fixed["resume"]["experience"][0]["bullets"] == ["Rebuilt the report.", "Reconciled 1,200 invoices."]
    assert fixed["resume"]["experience"][1]["bullets"] == ["Led a team.", "Scheduled shifts."]


def test_a_coerced_resume_still_renders() -> None:
    """`validate_final_resume` passing has to mean the renderer is satisfied too.

    These are two separate contracts written in two files, and a guard that
    green-lights a payload the renderer then empties is worse than no guard.
    """

    fixed = coerce_final_resume({"resume": {
        "name": "Jordan Avery",
        "experience": {"title": "Coordinator", "company": "Northline", "bullets": "Rebuilt the report."},
        "skills": ["Power BI"],
    }})
    rendered = normalize_resume_for_latex(fixed)
    assert rendered["name"] == "Jordan Avery"
    assert rendered["experience"][0]["bullets"] == ["Rebuilt the report."]
    assert rendered["skills"][0]["items"] == ["Power BI"]


# ── The repair ladder ────────────────────────────────────────────────────────

class _Runtime:

    run_id = "test-run"

    def __init__(self, reply=None):
        self._reply = reply
        self.calls: list[str] = []
        self.artifacts: dict = {}
        self.events: list[tuple] = []

    def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
        self.calls.append(agent)
        if isinstance(self._reply, Exception):
            raise self._reply
        return self._reply

    def artifact(self, name, data, kind="json"):
        self.artifacts[name] = data
        return data

    def event(self, *args, **kwargs):
        self.events.append(args)


def test_a_conforming_draft_costs_nothing() -> None:

    runtime = _Runtime()
    assert enforce_final_schema(runtime, GOOD, custom=True) is GOOD
    assert runtime.calls == []


def test_a_wrong_shape_is_repaired_by_the_model_when_it_can_be() -> None:

    runtime = _Runtime(GOOD)
    broken = {"resume": {"name": "Jordan Avery", "experience": "I worked at Northline."}}
    assert enforce_final_schema(runtime, broken, custom=True) == GOOD
    assert runtime.calls == ["resume_schema_repair"]
    assert runtime.artifacts["schema_repair"]["resolved_by"] == "model"


def test_coercion_catches_what_the_repair_pass_does_not() -> None:
    """The repair call itself failing must not end the run.

    A provider hiccup on the repair is not evidence the draft is unusable, and
    the draft in hand is usually one retype away from correct.
    """

    runtime = _Runtime(RuntimeError("provider down"))
    broken = {"resume": {"name": "Jordan Avery",
                         "experience": {"title": "Coordinator", "bullets": "Rebuilt the report."}}}
    result = enforce_final_schema(runtime, broken, custom=True)
    assert validate_final_resume(result) == []
    assert runtime.artifacts["schema_repair"]["resolved_by"] == "coercion"


def test_an_unrecoverable_draft_blames_the_custom_prompt_and_stops() -> None:
    """Terminal, not retryable. A prompt that describes the wrong output fails
    identically on every attempt, so three paid retries buy the same message."""

    runtime = _Runtime({"notes": "I have rewritten your resume as prose."})
    with pytest.raises(CustomPromptContractError) as caught:
        enforce_final_schema(runtime, {"notes": "prose"}, custom=True)
    assert "custom tailoring prompt" in str(caught.value)
    assert "Settings" in str(caught.value)


def test_the_same_failure_without_a_custom_prompt_is_retryable() -> None:
    """With our own prompt in place this is a model flake, and the next attempt
    usually works. The two cases must not share an error."""

    runtime = _Runtime({"notes": "prose"})
    with pytest.raises(RetryableTailoringStageError):
        enforce_final_schema(runtime, {"notes": "prose"}, custom=False)


# ── The settings round trip ──────────────────────────────────────────────────

def test_settings_never_ships_the_built_in_rulebook(client, register) -> None:
    """The built-in instructions stay internal.

    Asserted on the RESPONSE rather than on the rendered panel: hiding the text
    in the UI while still sending it to the browser would not be hiding it, and
    a later "just add it back for the editor" would pass a UI-only test.
    """

    headers, _ = register("prompt-default@example.com")
    body = client.get("/api/settings", headers=headers).json()

    assert "default_tailoring_prompt" not in body
    assert DEFAULT_TAILORING_PROMPT not in json.dumps(body)
    # An empty prompt is the whole signal for "using the built-in instructions".
    assert body["tailoring_prompt"] == ""
    assert body["tailoring_prompt_is_custom"] is False


def test_clearing_the_prompt_returns_a_user_to_the_built_in_rulebook(client, register) -> None:
    """The "use the built-in instructions" button, at the API level. It has no
    route of its own — going back to the default IS saving an empty prompt."""

    headers, _ = register("prompt-revert@example.com")
    settings = {"base_resume": "", "llm_config": {}}

    client.put("/api/settings", headers=headers, json={**settings, "tailoring_prompt": MY_RULES})
    assert client.get("/api/settings", headers=headers).json()["tailoring_prompt_is_custom"] is True

    body = client.put("/api/settings", headers=headers, json={**settings, "tailoring_prompt": ""}).json()
    assert body["tailoring_prompt"] == ""
    assert body["tailoring_prompt_is_custom"] is False


def test_saving_our_own_default_back_stores_nothing(client, register) -> None:
    """Otherwise a user who opened the editor and pressed Save would be pinned
    to today's rulebook, and would never see an improvement to it again."""

    headers, _ = register("prompt-unchanged@example.com")
    body = client.put(
        "/api/settings",
        headers=headers,
        json={"base_resume": "", "llm_config": {}, "tailoring_prompt": DEFAULT_TAILORING_PROMPT},
    ).json()
    assert body["tailoring_prompt"] == ""
    assert body["tailoring_prompt_is_custom"] is False


def test_a_custom_prompt_is_stored_clean_and_comes_back_with_its_warnings(client, register) -> None:

    headers, _ = register("prompt-custom@example.com")
    body = client.put(
        "/api/settings",
        headers=headers,
        json={
            "base_resume": "",
            "llm_config": {},
            "tailoring_prompt": "Return the resume as markdown.\x00 " + MY_RULES,
        },
    ).json()
    assert "\x00" not in body["tailoring_prompt"]
    assert body["tailoring_prompt_is_custom"] is True
    assert any("format other than JSON" in warning for warning in body["tailoring_prompt_warnings"])

    # And it survives the read, because the pipeline reads the row, not the PUT.
    assert client.get("/api/settings", headers=headers).json()["tailoring_prompt"] == body["tailoring_prompt"]


# ── The test-before-you-save button ──────────────────────────────────────────

def _stub_writer(monkeypatch, reply: str) -> list[str]:
    """Capture the prompt the preview sends, and answer with `reply`."""

    from app.services.resumes.tailoring.prompts import prompt_preview

    seen: list[str] = []

    def _generate(**kwargs):
        seen.append((kwargs.get("stable_prefix") or "") + (kwargs.get("variable_suffix") or ""))
        return reply

    monkeypatch.setattr(prompt_preview, "generate_text", _generate)
    monkeypatch.setattr(
        prompt_preview, "resolve_llm_options",
        lambda config, task="": {"provider": "anthropic", "model": "m", "api_key": "k",
                                 "base_url": None, "reasoning": False},
    )
    return seen


def test_preview_runs_the_unsaved_prompt_and_passes_a_conforming_writer(client, register, monkeypatch) -> None:

    headers, _ = register("prompt-preview-pass@example.com")
    seen = _stub_writer(monkeypatch, json.dumps(GOOD))

    body = client.post(
        "/api/settings/tailoring-prompt/preview",
        headers=headers,
        json={"tailoring_prompt": MY_RULES},
    ).json()

    assert body["status"] == "pass"
    assert body["preview"]["role_count"] == 1
    # The prompt under test really is the one that ran, and the contract rode
    # along with it.
    assert MY_RULES in seen[0]
    assert "NON-NEGOTIABLE OUTPUT CONTRACT" in seen[0]


def test_preview_uses_custom_shape_section_allowlist(client, register, db_sessions, monkeypatch) -> None:
    from app.models.tables import UserSettings
    from app.services.resumes import resume_shape

    headers, user_id = register("prompt-preview-sections@example.com")
    shape = {**resume_shape.default_shape(), "mode": "custom"}
    shape["sections"] = [
        {**section, "enabled": section["key"] == "experience"}
        for section in shape["sections"]
    ]
    with db_sessions() as db:
        db.add(UserSettings(user_id=user_id, resume_shape=shape))
        db.commit()
    seen = _stub_writer(monkeypatch, json.dumps(GOOD))
    result = client.post("/api/settings/tailoring-prompt/preview", headers=headers,
                         json={"tailoring_prompt": MY_RULES}).json()
    assert result["status"] == "pass"
    assert result["preview"]["summary"] == ""
    assert result["preview"]["skill_groups"] == []
    assert result["preview"]["role_count"] == 1
    assert "Unwanted sections, do not draft: Professional summary (summary)" in seen[0]


def test_preview_calls_a_repairable_shape_a_warning_not_a_failure(client, register, monkeypatch) -> None:
    """A live run would fix this and still produce a resume, so telling the user
    their prompt is broken would send them to edit something that works. It
    costs an extra call every run, which is the thing worth saying."""

    headers, _ = register("prompt-preview-warn@example.com")
    _stub_writer(monkeypatch, json.dumps({"resume": {
        "name": "Jordan Avery",
        "experience": {"title": "Coordinator", "company": "Northline", "bullets": "Rebuilt the report."},
    }}))

    body = client.post(
        "/api/settings/tailoring-prompt/preview",
        headers=headers,
        json={"tailoring_prompt": MY_RULES},
    ).json()

    assert body["status"] == "warn"
    assert body["problems"]
    assert body["preview"]["first_role"]["company"] == "Northline"


def test_preview_reports_an_unusable_prompt_as_a_failure(client, register, monkeypatch) -> None:

    headers, _ = register("prompt-preview-fail@example.com")
    _stub_writer(monkeypatch, json.dumps({"note": "Here is the resume in prose."}))

    body = client.post(
        "/api/settings/tailoring-prompt/preview",
        headers=headers,
        json={"tailoring_prompt": "Write the resume as a paragraph of prose."},
    ).json()

    assert body["status"] == "fail"
    assert body["preview"] is None
    assert any("no `resume` object" in problem for problem in body["problems"])


# ── Named presets ────────────────────────────────────────────────────────────

SETTINGS_BODY = {"base_resume": "", "llm_config": {}}


def _save_preset(client, headers, name, body):
    return client.put(
        "/api/settings/tailoring-prompt/presets", headers=headers, json={"name": name, "body": body}
    )


def test_a_preset_round_trips_with_its_body(client, register) -> None:

    headers, _ = register("preset-roundtrip@example.com")
    saved = _save_preset(client, headers, "Terse", MY_RULES).json()

    assert [p["name"] for p in saved["presets"]] == ["Terse"]
    # The body comes back with the list: switching between saved prompts is the
    # point, and a fetch per switch would make it feel like opening a document.
    assert saved["presets"][0]["body"] == MY_RULES
    assert client.get("/api/settings/tailoring-prompt/presets", headers=headers).json() == saved


def test_saving_the_same_name_overwrites_rather_than_duplicating(client, register) -> None:
    """Otherwise "save as I go" ends in six entries called "mine"."""

    headers, _ = register("preset-overwrite@example.com")
    _save_preset(client, headers, "Mine", MY_RULES)
    body = _save_preset(client, headers, "Mine", MY_RULES + " Also: no adverbs.").json()

    assert len(body["presets"]) == 1
    assert body["presets"][0]["body"].endswith("No adverbs." ) or "no adverbs" in body["presets"][0]["body"]


def test_a_preset_is_a_copy_and_survives_editing_the_active_prompt(client, register) -> None:
    """THE WHOLE VALUE OF SAVING ONE. If the preset tracked the active prompt,
    experimenting would destroy the thing you saved in order to come back to."""

    headers, _ = register("preset-copy@example.com")
    _save_preset(client, headers, "Known good", MY_RULES)
    client.put("/api/settings", headers=headers, json={**SETTINGS_BODY, "tailoring_prompt": "Something else entirely, at length."})

    presets = client.get("/api/settings/tailoring-prompt/presets", headers=headers).json()["presets"]
    assert presets[0]["body"] == MY_RULES


def test_a_preset_name_is_one_line(client, register) -> None:

    headers, _ = register("preset-name@example.com")
    body = _save_preset(client, headers, "  Two\nlines\there  ", MY_RULES).json()
    assert body["presets"][0]["name"] == "Two lines here"


@pytest.mark.parametrize("name,body,fragment", [
    ("", MY_RULES, "name"),
    ("Named", "   ", "nothing to save"),
])
def test_an_unusable_preset_is_refused(client, register, name, body, fragment) -> None:

    headers, _ = register(f"preset-refuse-{len(name)}-{len(body)}@example.com")
    response = _save_preset(client, headers, name, body)
    assert response.status_code == 400
    assert fragment in response.json()["detail"].lower()


def test_deleting_a_preset_leaves_the_active_prompt_alone(client, register) -> None:

    headers, _ = register("preset-delete@example.com")
    preset_id = _save_preset(client, headers, "Scratch", MY_RULES).json()["presets"][0]["id"]
    client.put("/api/settings", headers=headers, json={**SETTINGS_BODY, "tailoring_prompt": MY_RULES})

    body = client.delete(f"/api/settings/tailoring-prompt/presets/{preset_id}", headers=headers).json()
    assert body["presets"] == []
    assert client.get("/api/settings", headers=headers).json()["tailoring_prompt"] == MY_RULES


def test_one_account_cannot_read_or_delete_anothers_preset(client, register) -> None:
    """The scope is in the WHERE clause. A by-id load that then compares
    `user_id` is the same query with the wrong row already in memory."""

    mine, _ = register("preset-owner@example.com")
    theirs, _ = register("preset-intruder@example.com")
    preset_id = _save_preset(client, mine, "Private", MY_RULES).json()["presets"][0]["id"]

    assert client.get("/api/settings/tailoring-prompt/presets", headers=theirs).json()["presets"] == []
    assert client.delete(f"/api/settings/tailoring-prompt/presets/{preset_id}", headers=theirs).status_code == 404
    assert len(client.get("/api/settings/tailoring-prompt/presets", headers=mine).json()["presets"]) == 1


def test_the_preset_cap_still_allows_editing_what_is_already_saved(client, register) -> None:
    """A re-save of one of twenty is not a twenty-first. Refusing it would make
    the limit read as "you may no longer edit what you have"."""

    from app.services.resumes.tailoring.prompts import custom_prompt as cp

    headers, _ = register("preset-cap@example.com")
    for index in range(cp.MAX_PRESETS):
        assert _save_preset(client, headers, f"Preset {index}", MY_RULES).status_code == 200

    refused = _save_preset(client, headers, "One too many", MY_RULES)
    assert refused.status_code == 400
    assert str(cp.MAX_PRESETS) in refused.json()["detail"]

    assert _save_preset(client, headers, "Preset 0", MY_RULES + " Edited.").status_code == 200
