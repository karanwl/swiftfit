

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.core.secrets import (  # noqa: E402
    ENC_PREFIX,
    MASK_SENTINEL,
    decrypt_config_secrets,
    decrypt_secret,
    encrypt_config_secrets,
    encrypt_secret,
    mask_config_secrets,
    strip_masked_secrets,
    unmask_config_secrets,
)


def test_encrypt_then_decrypt_round_trips():
    assert decrypt_secret(encrypt_secret("sk-ant-real-key")) == "sk-ant-real-key"


def test_encrypted_value_does_not_contain_the_plaintext():
    stored = encrypt_secret("sk-ant-real-key")
    assert stored.startswith(ENC_PREFIX)
    assert "sk-ant-real-key" not in stored


def test_empty_stays_empty_and_encryption_is_idempotent():
    assert encrypt_secret("") == ""
    once = encrypt_secret("sk-key")
    assert encrypt_secret(once) == once


def test_legacy_plaintext_is_readable_so_no_backfill_is_needed():
    assert decrypt_secret("sk-legacy-plaintext") == "sk-legacy-plaintext"


def test_unopenable_token_degrades_to_empty_not_an_exception():
    assert decrypt_secret(ENC_PREFIX + "not-a-valid-fernet-token") == ""


def _sample_config():
    return {
        "provider": "anthropic",
        "apiKey": "legacy-flat-key",
        "embeddingsApiKey": "sk-openai-embed",
        "apiKeys": {"anthropic": "sk-ant", "openai": "sk-oai", "groq": ""},
        "taskModels": {"chat": {"provider": "deepseek", "apiKey": "sk-deepseek-task"}},
        "jobSearchEndpoint": "https://jobs.example.com",
    }


def test_every_credential_location_is_encrypted_and_nothing_else_is():
    stored = encrypt_config_secrets(_sample_config())
    assert stored["apiKey"].startswith(ENC_PREFIX)
    assert stored["embeddingsApiKey"].startswith(ENC_PREFIX)
    assert stored["apiKeys"]["anthropic"].startswith(ENC_PREFIX)
    assert stored["apiKeys"]["openai"].startswith(ENC_PREFIX)
    assert stored["taskModels"]["chat"]["apiKey"].startswith(ENC_PREFIX)
    assert stored["provider"] == "anthropic"
    assert stored["jobSearchEndpoint"] == "https://jobs.example.com"
    assert stored["taskModels"]["chat"]["provider"] == "deepseek"
    assert stored["apiKeys"]["groq"] == ""


def test_decrypting_a_stored_config_restores_exactly_what_was_saved():
    original = _sample_config()
    assert decrypt_config_secrets(encrypt_config_secrets(original)) == original


def test_masking_hides_set_keys_and_leaves_unset_ones_empty():
    masked = mask_config_secrets(encrypt_config_secrets(_sample_config()))
    assert masked["apiKey"] == MASK_SENTINEL
    assert masked["apiKeys"]["anthropic"] == MASK_SENTINEL
    assert masked["taskModels"]["chat"]["apiKey"] == MASK_SENTINEL
    assert masked["apiKeys"]["groq"] == ""
    assert masked["provider"] == "anthropic"
    blob = repr(masked)
    assert "sk-ant" not in blob and ENC_PREFIX not in blob


def test_untouched_field_keeps_its_stored_value_on_resave():
    stored = encrypt_config_secrets(_sample_config())
    echoed = mask_config_secrets(stored)
    resolved = unmask_config_secrets(echoed, stored)
    assert resolved["apiKey"] == stored["apiKey"]
    assert resolved["apiKeys"]["anthropic"] == stored["apiKeys"]["anthropic"]
    assert resolved["taskModels"]["chat"]["apiKey"] == stored["taskModels"]["chat"]["apiKey"]


def test_empty_string_still_clears_a_key():

    stored = encrypt_config_secrets(_sample_config())
    echoed = mask_config_secrets(stored)
    echoed["apiKey"] = ""
    resolved = unmask_config_secrets(echoed, stored)
    assert resolved["apiKey"] == ""


def test_a_newly_typed_key_replaces_the_stored_one():
    stored = encrypt_config_secrets(_sample_config())
    echoed = mask_config_secrets(stored)
    echoed["apiKeys"]["openai"] = "sk-brand-new"
    resolved = unmask_config_secrets(echoed, stored)
    assert decrypt_secret(encrypt_secret(resolved["apiKeys"]["openai"])) == "sk-brand-new"


def test_sentinel_with_nothing_stored_is_dropped_not_sent_to_a_provider():
    resolved = unmask_config_secrets({"apiKey": MASK_SENTINEL}, {})
    assert "apiKey" not in resolved




def test_strip_masked_secrets_drops_sentinels_at_every_depth():
    stripped = strip_masked_secrets(
        {
            "provider": "deepseek",
            "apiKey": MASK_SENTINEL,
            "embeddingsApiKey": MASK_SENTINEL,
            "apiKeys": {"deepseek": MASK_SENTINEL, "openai": "sk-real-typed-key"},
            "taskModels": {"chat": {"provider": "deepseek", "apiKey": MASK_SENTINEL}},
        }
    )
    assert "apiKey" not in stripped
    assert "embeddingsApiKey" not in stripped
    assert "deepseek" not in stripped["apiKeys"]
    assert stripped["apiKeys"]["openai"] == "sk-real-typed-key"
    assert "apiKey" not in stripped["taskModels"]["chat"]
    assert stripped["taskModels"]["chat"]["provider"] == "deepseek"


def test_a_masked_request_resolves_to_the_saved_key_not_an_empty_map():

    saved_plain = {"apiKeys": {"deepseek": "sk-the-real-saved-key", "openai": "sk-oai"}}
    request = {"apiKeys": {"deepseek": MASK_SENTINEL, "openai": MASK_SENTINEL}, "provider": "deepseek"}
    incoming = unmask_config_secrets(request, saved_plain)
    merged = {**saved_plain, **incoming}
    assert merged["apiKeys"]["deepseek"] == "sk-the-real-saved-key"
    assert merged["apiKeys"]["openai"] == "sk-oai"
    assert MASK_SENTINEL not in repr(merged)


def test_resolve_llm_options_never_returns_the_sentinel_as_a_key():
    from app.services.llm import resolve_llm_options

    options = resolve_llm_options(
        {"provider": "deepseek", "apiKeys": {"deepseek": MASK_SENTINEL}, "apiKey": "sk-legacy-real"}
    )
    assert options["api_key"] == "sk-legacy-real"

    only_masked = resolve_llm_options({"provider": "deepseek", "apiKeys": {"deepseek": MASK_SENTINEL}})
    assert only_masked["api_key"] is None


def test_provider_key_treats_the_sentinel_as_no_key():

    from fastapi import HTTPException

    from app.services.llm import provider_key

    try:
        resolved = provider_key("deepseek", MASK_SENTINEL)
    except HTTPException as exc:
        assert exc.status_code == 409
    else:
        assert resolved != MASK_SENTINEL




def test_a_single_configured_key_selects_its_provider():
    from app.services.llm import resolve_llm_options

    options = resolve_llm_options({"apiKeys": {"deepseek": "sk-deepseek"}})
    assert options["provider"] == "deepseek"
    assert options["api_key"] == "sk-deepseek"


def test_the_auto_selected_provider_gets_its_own_default_model():

    from app.services.llm import PROVIDER_DEFAULT_MODELS, resolve_llm_options

    options = resolve_llm_options({"apiKeys": {"deepseek": "sk-deepseek"}})
    assert options["model"] == PROVIDER_DEFAULT_MODELS["deepseek"]
    assert "claude" not in options["model"]


def test_an_explicit_provider_always_wins():
    from app.services.llm import resolve_llm_options

    options = resolve_llm_options({"provider": "openai", "apiKeys": {"deepseek": "sk-d", "openai": "sk-o"}})
    assert options["provider"] == "openai"


def test_a_masked_or_blank_key_does_not_select_a_provider():

    from app.core.secrets import MASK_SENTINEL
    from app.services.llm import resolve_llm_options

    for value in (MASK_SENTINEL, "", "   "):
        options = resolve_llm_options({"apiKeys": {"deepseek": value}})
        assert options["provider"] != "deepseek", f"{value!r} selected a provider"


def test_several_keys_pick_one_deterministically():
    from app.services.llm import resolve_llm_options

    options = resolve_llm_options({"apiKeys": {"groq": "sk-g", "anthropic": "sk-a", "openai": "sk-o"}})
    assert options["provider"] == "anthropic"


def test_no_keys_at_all_falls_back_to_the_deployment_default():
    from app.core.config import get_settings
    from app.services.llm import resolve_llm_options

    assert resolve_llm_options({})["provider"] == get_settings().default_provider
