

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.services.metering import pricing
from app.services import (
    llm,
    runtime_config,
)


@pytest.fixture(autouse=True)
def _clean_overlay(monkeypatch):

    monkeypatch.setattr(runtime_config, "_load", lambda: {})
    runtime_config.reset_cache()
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
    runtime_config.reset_cache()


def _configure(monkeypatch, *, key="sk-selfhost", url="https://gpu.example.com/v1"):
    monkeypatch.setenv("SELFHOST_API_KEY", key or "")
    monkeypatch.setenv("SELFHOST_BASE_URL", url or "")
    get_settings.cache_clear()



def test_server_route_carries_the_selfhost_base_url(monkeypatch):

    _configure(monkeypatch)
    monkeypatch.setattr(pricing, "route_for", lambda task, tier: ("selfhost", "gemma-4-12b-rerank"))
    monkeypatch.setattr(llm, "route_for", pricing.route_for)

    options = llm.resolve_llm_options({}, "job_rerank")

    assert options["provider"] == "selfhost"
    assert options["base_url"] == "https://gpu.example.com/v1"


def test_server_route_invents_no_url_for_hosted_providers(monkeypatch):

    _configure(monkeypatch)
    monkeypatch.setattr(pricing, "route_for", lambda task, tier: ("anthropic", "claude-haiku-4-5-20251001"))
    monkeypatch.setattr(llm, "route_for", pricing.route_for)

    assert llm.resolve_llm_options({}, "job_rerank")["base_url"] is None


def test_a_user_key_still_wins_and_keeps_its_own_url(monkeypatch):

    _configure(monkeypatch)
    config = {
        "provider": "openrouter",
        "model": "google/gemma-4-12b-it",
        "apiKeys": {"openrouter": "sk-user-owned"},
        "baseUrl": "https://openrouter.ai/api/v1",
    }

    options = llm.resolve_llm_options(config, "job_rerank")

    assert options["api_key"] == "sk-user-owned"
    assert options["base_url"] == "https://openrouter.ai/api/v1"



def test_key_without_endpoint_is_not_routable(monkeypatch):
    _configure(monkeypatch, url="")
    assert pricing.server_key_for("selfhost") == "sk-selfhost"
    assert pricing.server_route_usable("selfhost") is False


def test_endpoint_without_key_is_routable(monkeypatch):
    # Ollama and LM Studio take no key: the address is what makes them usable.
    _configure(monkeypatch, key="")
    assert pricing.server_route_usable("selfhost") is True


def test_both_halves_present_is_routable(monkeypatch):
    _configure(monkeypatch)
    assert pricing.server_route_usable("selfhost") is True


def test_route_override_at_an_unusable_selfhost_falls_through(monkeypatch):

    _configure(monkeypatch, url="")
    monkeypatch.setattr(
        runtime_config, "route_override",
        lambda tier, task: ("selfhost", "gemma-4-12b-rerank"),
    )
    monkeypatch.setattr(runtime_config, "default_route_override", lambda: None)

    provider, _model = pricing.route_for("job_rerank", pricing.TIER_STANDARD)

    assert provider != "selfhost"


def test_route_override_at_a_usable_selfhost_is_honoured(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        runtime_config, "route_override",
        lambda tier, task: ("selfhost", "gemma-4-12b-rerank"),
    )

    assert pricing.route_for("job_rerank", pricing.TIER_STANDARD) == (
        "selfhost", "gemma-4-12b-rerank",
    )


def test_admin_endpoint_overrides_the_environment(monkeypatch):
    _configure(monkeypatch, url="https://from-env/v1")
    monkeypatch.setattr(
        runtime_config, "base_url_override",
        lambda provider: "https://from-admin/v1" if provider == "selfhost" else None,
    )

    assert pricing.server_base_url_for("selfhost") == "https://from-admin/v1"



def test_missing_endpoint_raises_400_not_keyerror():

    with pytest.raises(HTTPException) as caught:
        llm._chat_completions_url("selfhost", None, {"deepseek": "https://api.deepseek.com/chat/completions"})

    assert caught.value.status_code == 400
    assert "base URL" in caught.value.detail


def test_explicit_endpoint_wins_and_trailing_slash_is_harmless():
    url = llm._chat_completions_url("selfhost", "https://gpu.example.com/v1/", {})
    assert url == "https://gpu.example.com/v1/chat/completions"


def test_hosted_provider_still_uses_its_compiled_in_default():
    defaults = {"deepseek": "https://api.deepseek.com/chat/completions"}
    assert llm._chat_completions_url("deepseek", None, defaults) == defaults["deepseek"]



@pytest.mark.parametrize("reasoning", [True, False])
def test_selfhost_thinking_is_always_explicit(reasoning):

    payload: dict = {}
    llm._apply_reasoning_control("selfhost", payload, reasoning)

    assert payload["chat_template_kwargs"]["enable_thinking"] is reasoning
    assert "thinking" not in payload  # that is DeepSeek's spelling, not this one


def test_deepseek_thinking_control_is_unchanged():
    payload: dict = {}
    llm._apply_reasoning_control("deepseek", payload, False)
    assert payload == {"thinking": {"type": "disabled"}}


def test_selfhost_reasoning_control_preserves_other_template_kwargs():
    payload: dict = {"chat_template_kwargs": {"something_else": 1}}
    llm._apply_reasoning_control("selfhost", payload, False)
    assert payload["chat_template_kwargs"] == {"something_else": 1, "enable_thinking": False}


def test_hosted_providers_get_no_reasoning_field():
    for provider in ("anthropic", "openai", "groq", "openrouter"):
        payload: dict = {}
        llm._apply_reasoning_control(provider, payload, True)
        assert payload == {}, provider







def test_selfhost_is_absent_from_user_provider_preference():

    assert "selfhost" not in llm._PROVIDER_PREFERENCE
    assert "selfhost" not in llm.PROVIDER_DEFAULT_MODELS





def test_deepinfra_routes_on_its_key_alone(monkeypatch):

    monkeypatch.setenv("DEEPINFRA_API_KEY", "di-key")
    get_settings.cache_clear()
    assert pricing.server_key_for("deepinfra") == "di-key"
    assert pricing.server_route_usable("deepinfra") is True
    assert pricing.server_base_url_for("deepinfra") is None


def test_deepinfra_has_a_compiled_in_endpoint():

    from app.services import llm as llm_mod

    defaults = {"deepinfra": "https://api.deepinfra.com/v1/openai/chat/completions"}
    assert llm_mod._chat_completions_url("deepinfra", None, defaults) == defaults["deepinfra"]


def test_deepinfra_endpoint_is_the_openai_compatible_path():

    import inspect
    from app.services import llm as llm_mod

    source = inspect.getsource(llm_mod._generate_openai_compatible)
    assert "https://api.deepinfra.com/v1/openai/chat/completions" in source


@pytest.mark.parametrize("reasoning,expected", [(True, "medium"), (False, "none")])
def test_deepinfra_reasoning_uses_the_effort_scale(reasoning, expected):

    payload: dict = {}
    llm._apply_reasoning_control("deepinfra", payload, reasoning)
    assert payload == {"reasoning_effort": expected}




def test_deepinfra_stays_out_of_the_user_provider_preference():

    assert "deepinfra" not in llm._PROVIDER_PREFERENCE



def test_output_heavy_tasks_default_to_thinking_off(monkeypatch):

    monkeypatch.setattr(runtime_config, "reasoning_override", lambda tier, task: None)
    monkeypatch.setattr(runtime_config, "default_reasoning_override", lambda: None)
    for task in ("job_rerank", "resume_tailoring"):
        assert pricing.reasoning_for(task, pricing.TIER_STANDARD) is False
        assert pricing.reasoning_for(task, pricing.TIER_PRO) is False


def test_other_tasks_keep_the_generic_default(monkeypatch):

    monkeypatch.setattr(runtime_config, "reasoning_override", lambda tier, task: None)
    monkeypatch.setattr(runtime_config, "default_reasoning_override", lambda: None)
    for task in ("chat", "job_fit", "interview_prep"):
        assert pricing.reasoning_for(task) is None, task


def test_admin_can_still_turn_rerank_thinking_back_on(monkeypatch):

    monkeypatch.setattr(runtime_config, "reasoning_override", lambda tier, task: True)
    assert pricing.reasoning_for("job_rerank", pricing.TIER_STANDARD) is True


def test_global_admin_override_beats_the_task_default(monkeypatch):
    monkeypatch.setattr(runtime_config, "reasoning_override", lambda tier, task: None)
    monkeypatch.setattr(runtime_config, "default_reasoning_override", lambda: True)
    assert pricing.reasoning_for("job_rerank") is True


def test_the_default_reaches_the_wire_for_deepinfra(monkeypatch):

    _configure(monkeypatch)
    monkeypatch.setenv("DEEPINFRA_API_KEY", "di-key")
    get_settings.cache_clear()
    monkeypatch.setattr(runtime_config, "reasoning_override", lambda tier, task: None)
    monkeypatch.setattr(runtime_config, "default_reasoning_override", lambda: None)
    monkeypatch.setattr(llm, "route_for", lambda task, tier: ("deepinfra", "deepseek-v4-flash"))

    options = llm.resolve_llm_options({}, "job_rerank")
    assert options["reasoning"] is False

    payload: dict = {}
    llm._apply_reasoning_control(options["provider"], payload, options["reasoning"])
    assert payload == {"reasoning_effort": "none"}


def test_deepinfra_reasoning_off_is_none_not_minimal():

    payload: dict = {}
    llm._apply_reasoning_control("deepinfra", payload, False)
    assert payload["reasoning_effort"] == "none"
    assert payload["reasoning_effort"] != "minimal"


@pytest.mark.parametrize("reasoning", [True, False])
def test_deepinfra_effort_stays_inside_the_providers_enum(reasoning):
    payload: dict = {}
    llm._apply_reasoning_control("deepinfra", payload, reasoning)
    assert payload["reasoning_effort"] in llm.DEEPINFRA_REASONING_EFFORT


def test_openai_and_deepinfra_do_not_share_an_effort_scale():

    assert "minimal" not in llm.DEEPINFRA_REASONING_EFFORT
    assert llm._openai_reasoning_effort("gpt-5-nano", False) == "minimal"
