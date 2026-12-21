

from __future__ import annotations

import ast
import contextlib
import contextvars
import hashlib
import json
import logging
import random
import re
import threading
import time
from typing import Any

import httpx
from fastapi import HTTPException

from app.core.config import get_settings
from app.core.secrets import MASK_SENTINEL
from app.services.metering.pricing import TASK_REASONING_DEFAULTS, normalize_tier, reasoning_for, route_for, server_base_url_for, server_key_for
from app.services.metering.usage import record_call, set_task

logger = logging.getLogger(__name__)


#: Hosts a USER-SUPPLIED base URL may name.
#:
#: `llm_config` is a free-form JSON blob a user writes through `PUT
#: /api/settings`, and `baseUrl` inside it decided where this module POSTed. Any
#: non-empty api key in the same blob was enough to take the user branch of
#: `resolve_llm_options`, so a signed-in account could name any host on the
#: internet or off it — and `?x=` on the end of the value pushed the appended
#: `/chat/completions` into the query string, which made every path reachable
#: too. The response came back: `_raise_for_provider_error` put the body in the
#: HTTP detail. That is a read SSRF, and on this deployment it pointed straight
#: at loopback, where the admin API is bound precisely so the internet cannot
#: reach it.
#:
#: AN ALLOWLIST RATHER THAN A PRIVATE-RANGE DENYLIST, for two reasons. A
#: denylist has to resolve the name to judge it and the HTTP client resolves it
#: again when it connects, so the check and the connection can disagree — DNS
#: rebinding lives in that gap. And this list costs nothing: there is no
#: user-facing base-URL field anywhere in the product (the only one is the ADMIN
#: panel's `provider_base_urls`, which is operator config and takes the server
#: branch below), so nothing a real user can do in the app reaches this at all.
#:
#: THE OPERATOR'S OWN ENDPOINT IS DELIBERATELY ABSENT. `SELFHOST_BASE_URL` and
#: the admin base-url overrides are trusted input and are free to name a
#: loopback GPU box; they arrive through `server_base_url_for` and never through
#: here. Keeping them out of this list is what lets a self-hosted deployment
#: point at 127.0.0.1 while a user still cannot.
USER_BASE_URL_HOSTS = frozenset(
    {
        "api.anthropic.com",
        "api.openai.com",
        "api.groq.com",
        "openrouter.ai",
        "api.deepseek.com",
        "api.deepinfra.com",
    }
)


def _extra_user_base_url_hosts() -> frozenset[str]:

    raw = (getattr(get_settings(), "user_llm_base_url_hosts", "") or "").replace(";", ",")
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())


def validated_user_base_url(raw: str | None) -> str | None:

    value = (raw or "").strip()
    if not value:
        return None

    from urllib.parse import urlsplit

    parts = urlsplit(value)
    host = (parts.hostname or "").lower()
    allowed = USER_BASE_URL_HOSTS | _extra_user_base_url_hosts()

    # HTTPS ONLY, and not merely on principle: the caller's API key travels in
    # an Authorization header on the very next line of `_generate_*`.
    if parts.scheme != "https" or not host or host not in allowed:
        logger.warning("llm.user_base_url_refused host=%s scheme=%s", host or "-", parts.scheme or "-")
        raise HTTPException(
            status_code=400,
            detail=(
                "That provider endpoint isn't allowed. Remove the custom base URL "
                "from your model settings, or ask the operator to add its host."
            ),
        )
    return value


ERROR_PREVIEW_CHARS = 1200
REQUEST_TIMEOUT = httpx.Timeout(180.0, connect=20.0)
STRICT_JSON = "Return only valid JSON. Do not include markdown, comments, or explanations."
MIN_CACHEABLE_PREFIX_CHARS = 3500
MAX_PROMPT_CACHE_KEY_CHARS = 64


_JSON_VALUE_ENDINGS = ",}]:"


_client_lock = threading.Lock()
_shared_client: httpx.Client | None = None


def _http_client() -> httpx.Client:

    global _shared_client
    if _shared_client is None:
        with _client_lock:
            if _shared_client is None:
                _shared_client = httpx.Client(
                    timeout=REQUEST_TIMEOUT,
                    # Comfortably more than the reranker's worker count so a
                    # burst of batches never queues behind a connection.
                    limits=httpx.Limits(
                        max_connections=32, max_keepalive_connections=16,
                        keepalive_expiry=300.0,
                    ),
                )
    return _shared_client


def escape_stray_quotes(text: str) -> str:

    out: list[str] = []
    in_string = escaped = False
    for index, char in enumerate(text):
        if escaped:
            out.append(char)
            escaped = False
            continue
        if char == "\\":
            out.append(char)
            escaped = True
            continue
        if char == '"':
            if not in_string:
                in_string = True
                out.append(char)
                continue
            following = text[index + 1 :].lstrip()
            if following and following[0] not in _JSON_VALUE_ENDINGS:
                out.append('\\"')  # still inside the value: content, not a delimiter
                continue
            in_string = False
            out.append(char)
            continue
        out.append(char)
    return "".join(out)


def _literal_json(text: str) -> Any | None:

    try:
        parsed = ast.literal_eval(text)
    except (ValueError, SyntaxError, RecursionError, MemoryError):
        return None
    return parsed if isinstance(parsed, (dict, list)) else None


def strip_nul(value: Any) -> Any:
    """Drop U+0000 from every string in a parsed document, in place where possible.

    Postgres text and jsonb both refuse NUL, so one stray character anywhere
    in a model's reply fails the whole INSERT — in production a model wrote
    ``Caf\\u0000`` for "Café" and a 41-second tailoring run died on the
    artifact commit. Nothing a model says legitimately contains NUL, so the
    character is dropped rather than the reply rejected.
    """
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, dict):
        for key, item in value.items():
            value[key] = strip_nul(item)
        return value
    if isinstance(value, list):
        for index, item in enumerate(value):
            value[index] = strip_nul(item)
        return value
    return value


def extract_json(raw: str, *, repair: bool = False) -> Any:

    # A raw NUL is an invalid control character to json.loads, an escaped
    # one (\u0000) parses into a real NUL — so strip before and after.
    return strip_nul(_extract_json(strip_nul(raw), repair=repair))


def _extract_json(raw: str, *, repair: bool = False) -> Any:

    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).strip()
        text = re.sub(r"```$", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        if repair and error.msg == "Extra data":
            repeated = _repeated_json_answer(text)
            if repeated is not None:
                return repeated
            # Do not slice from the first opening brace to the last closing
            # brace here: a complete first answer followed by a truncated
            # second answer would silently pass as the first, possibly stale
            # draft. The caller must regenerate when repetition is incomplete.
            if text.startswith(("{", "[")):
                raise
        start = min([idx for idx in [text.find("{"), text.find("[")] if idx >= 0], default=-1)
        end = max(text.rfind("}"), text.rfind("]"))
        sliced = text[start : end + 1] if start >= 0 and end > start else None
        if sliced is not None:
            try:
                return json.loads(sliced)
            except json.JSONDecodeError:
                if not repair:
                    raise
        elif not repair:
            raise
        candidate = sliced if sliced is not None else text
        try:
            return json.loads(escape_stray_quotes(candidate))
        except json.JSONDecodeError:
            parsed = _literal_json(candidate)
            if parsed is not None:
                return parsed
            raise


def _repeated_json_answer(text: str) -> Any | None:
    """Use the last complete answer when a model repeats the same JSON shape.

    Some JSON-mode responses contain two full answers separated by a few stray
    characters. Only accept the repetition when every object is complete and
    has the same top-level keys; an unfinished or different second object still
    goes through the normal repair call.
    """

    decoder = json.JSONDecoder()
    try:
        first, end = decoder.raw_decode(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(first, (dict, list)):
        return None
    answers = [first]
    while end < len(text):
        tail = text[end:]
        next_positions = [position for position in (tail.find("{"), tail.find("[")) if position >= 0]
        if not next_positions:
            if tail.strip():
                return None
            break
        offset = min(next_positions)
        separator = tail[:offset].strip()
        # A polisher has emitted `}\n"} \n\n{` between two full answers:
        # the stray quote/closing brace is not part of either object. Permit
        # only that exact orphaned closing suffix, not arbitrary JSON-looking
        # material between answers. Both complete answers must still have the
        # same top-level keys, and any truncated tail still rejects the reply.
        orphaned_closer = re.fullmatch(r'"\s*}', separator) is not None
        if len(separator) > 32 or (any(char in separator for char in "{}[]") and not orphaned_closer):
            return None
        try:
            answer, consumed = decoder.raw_decode(tail, offset)
        except json.JSONDecodeError:
            return None
        if type(answer) is not type(first):
            return None
        if isinstance(first, dict) and set(answer) != set(first):
            return None
        answers.append(answer)
        end += consumed
    return answers[-1] if len(answers) > 1 else None


def json_candidates(raw: str) -> list[Any]:
    """Return every complete top-level JSON object/array found in ``raw``.

    Model replies sometimes interleave leaked chat-template tokens or other
    garbage between otherwise-complete JSON answers, e.g. a full object
    followed by ``\u0627\u0644assistant to=final\\n`` and a second full
    object, or a stray ``<lemma\\n*** End Patch\\nTodo\\n"}`` fragment. This
    scans left to right, attempting a decode at every ``{``/``[`` and keeping
    only values that parse completely; a truncated trailing candidate is
    dropped rather than guessed at, and nested sub-objects of an already
    accepted value are never reported separately since scanning resumes past
    the accepted value's end.
    """

    text = strip_nul(str(raw or ""))
    decoder = json.JSONDecoder()
    candidates: list[Any] = []
    pos = 0
    length = len(text)
    attempts = 0
    max_attempts = 2000
    while pos < length and attempts < max_attempts:
        next_positions = [p for p in (text.find("{", pos), text.find("[", pos)) if p >= 0]
        if not next_positions:
            break
        start = min(next_positions)
        attempts += 1
        try:
            value, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            pos = start + 1
            continue
        if isinstance(value, (dict, list)):
            candidates.append(value)
        pos = end
    return candidates


def provider_key(provider: str, explicit_key: str | None) -> str:

    if explicit_key == MASK_SENTINEL:
        explicit_key = None
    if explicit_key:
        return explicit_key
    server = server_key_for(provider)
    if server:
        return server
    if provider == "selfhost":
        # Local OpenAI-compatible servers ignore the header, but most clients
        # and some servers expect one to be present.
        return "local"
    raise HTTPException(
        status_code=409,
        detail=f"No {provider} key is set. Add one in Settings → AI provider.",
    )


def _provider_error_code(body: str) -> str:
    """The provider's own machine-readable error code, when it states one.

    Read from the body rather than guessed from the status: a 400 carries
    several unrelated meanings and only some of them are worth retrying.
    """

    try:
        payload = json.loads(body or "{}")
    except (ValueError, TypeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else payload.get("code")
    return str(code or "").strip()


#: PROVIDER CODES THAT MEAN "TRY AGAIN", NOT "FIX THE REQUEST".
#:
#: `invalid_prompt` is OpenAI's reasoning-model content classifier refusing a
#: prompt it judged to violate the usage policy. On this pipeline that is almost
#: always a false positive on a long resume-and-posting prompt, and it is not
#: stable: production run 6a4c3142 (2026-09-25) died on it at the writer stage,
#: and the same run resubmitted minutes later — byte-identical writer prompt —
#: completed normally (run 22b91ed8, 0.975 fill, density satisfied). A run whose
#: only problem is a classifier coin-flip should requeue through the machinery
#: that already exists for flaky stages, not hand the user a failed tailoring
#: with no resume.
#:
#: Deliberately narrow. A genuinely malformed request repeats identically, and
#: three paid retries end in the same message the first attempt could have given.
RETRYABLE_PROVIDER_ERROR_CODES = frozenset({"invalid_prompt"})


def _raise_for_provider_error(response: httpx.Response, *, reset_after: float | None = None) -> None:

    if response.status_code >= 400:
        body = response.text[:ERROR_PREVIEW_CHARS]
        logger.warning(
            "llm.provider_error status=%s host=%s body=%s",
            response.status_code,
            response.request.url.host if response.request else "-",
            body,
        )
        code = _provider_error_code(response.text)
        headers: dict[str, str] = {}
        if code:
            headers["x-provider-error-code"] = code
        if reset_after is not None:
            headers["x-provider-reset-after"] = str(reset_after)
        raise HTTPException(
            status_code=response.status_code,
            detail=f"The model provider returned {response.status_code}.",
            headers=headers or None,
        )


_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_RETRY_BACKOFF_SECONDS = 2.0
#: Three tries, not two. Every extra attempt is bounded by REQUEST_TIMEOUT, so
#: this is a latency budget as much as a resilience one; two retries is what a
#: transient rate limit needs and a third would double a worst case nobody is
#: watching.
_RETRY_ATTEMPTS = 3


#: A provider that says "wait 90 seconds" means it. Honoured up to this for an
#: in-process retry, past which the call is better off failing and letting the
#: queue defer the run to the provider's reset time than holding a worker slot
#: and a database connection doing nothing. The deferral itself is NOT capped
#: here — `work_queue.release` schedules the run at the provider's stated reset,
#: which is the only schedule that actually clears a token-bucket limit.
MAX_RETRY_AFTER_SECONDS = 30.0


def _http_date_seconds(value: str) -> float | None:
    """Seconds from now until an RFC 7231 HTTP-date, or None if unparseable."""
    try:
        from email.utils import parsedate_to_datetime

        when = parsedate_to_datetime(value.strip())
    except (TypeError, ValueError, OverflowError):
        return None
    if when is None:
        return None
    return (when.timestamp() - time.time())


def _rate_limit_reset_delay(response: httpx.Response | None) -> float | None:
    """Seconds the provider says to wait, from any header it states one in.

    Providers disagree on the header: `Retry-After` is an integer second count
    or an HTTP-date, OpenAI adds `retry-after-ms` in milliseconds and
    `x-ratelimit-reset-tokens` / `x-ratelimit-reset-requests` in seconds or an
    RFC3339 instant. Guessing shorter than a stated wait is how a retry budget
    gets spent on refusals the provider already told us the schedule for.
    """

    if response is None:
        return None
    headers = response.headers
    candidates: list[float] = []

    for name in ("retry-after-ms",):
        value = headers.get(name)
        if value:
            try:
                candidates.append(float(value.strip()) / 1000.0)
            except (TypeError, ValueError):
                pass

    for name in ("x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
        value = headers.get(name)
        if value:
            try:
                candidates.append(float(value.strip()))
            except (TypeError, ValueError):
                # An RFC3339 instant instead of a duration.
                from datetime import datetime

                for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
                    try:
                        when = datetime.fromisoformat(value.strip())
                        candidates.append(when.timestamp() - time.time())
                        break
                    except ValueError:
                        continue

    retry_after = headers.get("retry-after")
    if retry_after:
        stripped = retry_after.strip()
        try:
            candidates.append(float(stripped))
        except (TypeError, ValueError):
            parsed = _http_date_seconds(stripped)
            if parsed is not None:
                candidates.append(parsed)

    if not candidates:
        return None
    return max(0.0, max(candidates))


def _retry_delay(attempt: int, response: httpx.Response | None = None) -> float:

    # EXPONENTIAL, AND JITTERED, BECAUSE THE CALLERS ARRIVE TOGETHER. A flat
    # 2.0s is the wrong shape for the failure that actually happens here: the
    # worker runs WORKER_CONCURRENCY tailoring runs at once, so when a provider
    # rate-limits it rate-limits all of them within the same second - and a
    # fixed sleep sends the whole group back in lockstep, recreating the burst
    # that caused the 429. The jitter is what breaks the convoy up; without it
    # more retries make the problem worse rather than better.
    base = _RETRY_BACKOFF_SECONDS * (2 ** attempt)
    jittered = base * (0.5 + random.random())

    stated = _rate_limit_reset_delay(response)
    if stated is None:
        return jittered
    return min(max(stated, jittered), MAX_RETRY_AFTER_SECONDS)


def _gate_for_call(need_tokens: int = 0):
    """A permit for the budget the in-flight call belongs to.

    Reads the contextvars `_describing_call` set rather than taking arguments,
    because `_post_json` is shared by every provider shape and none of them
    thread the credential this far down. `need_tokens` is the call's `max_tokens`
    budget, reserved against the shared token bucket when the operator has stated
    the account's TPM. A call made outside `_describing_call` — a direct
    `_post_json` in a test — gets an unnamed budget and is ungated, which is the
    right default for something that is not a real user request.
    """

    from app.services.provider_gate import permit_for_budget

    return permit_for_budget(_call_budget.get(""), need_tokens=need_tokens)


def _post_json(url: str, *, headers: dict[str, str] | None = None, payload: dict[str, Any]) -> dict[str, Any]:

    last_error: HTTPException | None = None
    last_response: httpx.Response | None = None
    #: The longest reset the provider stated across the attempts, so the final
    #: exception can carry it and the worker can defer the run to that instant
    #: instead of re-racing into the same token window.
    reset_after: float | None = None
    #: The call's token budget, reserved against the shared token bucket so the
    #: fleet cannot collectively exceed the account's TPM.
    need_tokens = int(payload.get("max_tokens") or payload.get("max_completion_tokens") or 0)
    for attempt in range(_RETRY_ATTEMPTS):
        if attempt:
            time.sleep(_retry_delay(attempt - 1, last_response))
        last_response = None
        try:
            # THE PERMIT IS TAKEN PER ATTEMPT, NOT PER CALL. A retry is a new
            # request against the same account and has to queue like one;
            # holding a permit across the backoff sleep would reserve capacity
            # precisely while doing nothing with it. The gate is fail-open, so
            # this never adds a way for a call to be refused.
            with _gate_for_call(need_tokens):
                response = _http_client().post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            # A TIMEOUT IS THE MOST RETRYABLE FAILURE THERE IS, and it used to
            # be the only one that was not retried at all - it raised straight
            # out of the loop. That is exactly backwards under load: a slow
            # provider is what concurrency produces, and the tailoring graph
            # catches this exception and SHIPS THE PREVIOUS DRAFT, so a single
            # slow response silently downgrades a resume to the unpolished one.
            logger.warning("llm.post_json.timeout url=%s attempt=%s", url, attempt)
            last_error = HTTPException(status_code=504, detail=f"Timed out waiting for {url}")
            last_error.__cause__ = exc
            continue
        except httpx.HTTPError as exc:
            last_error = HTTPException(status_code=502, detail=f"Could not reach {url}: {exc}")
            last_error.__cause__ = exc
            continue
        if response.status_code in _RETRYABLE_STATUS_CODES and attempt < _RETRY_ATTEMPTS - 1:
            # Kept so the next iteration's backoff can read its Retry-After.
            last_response = response
            stated = _rate_limit_reset_delay(response)
            if stated is not None:
                reset_after = stated if reset_after is None else max(reset_after, stated)
            if response.status_code == 429:
                # STAMP THE SHARED COOLDOWN so every other caller on this budget
                # stops too, instead of each retrying into the same window.
                from app.services.provider_gate import report_rate_limit

                report_rate_limit(_call_budget.get(""), reset_after)
            logger.warning(
                "llm.post_json.retrying url=%s status=%s attempt=%s retry_after=%s reset_after=%s",
                url, response.status_code, attempt,
                response.headers.get("retry-after") or "-", reset_after,
            )
            last_error = HTTPException(
                status_code=response.status_code,
                detail=f"The model provider returned {response.status_code}.",
            )
            continue
        if response.status_code == 429 and reset_after is not None:
            # The final attempt hit the rate limit too. Carry the reset so the
            # worker defers the run to the provider's stated recovery instant.
            _raise_for_provider_error(response, reset_after=reset_after)
        _raise_for_provider_error(response)
        try:
            data = response.json()
            record_call(_call_provider.get(""), _call_model.get(""), data)
            return data
        except json.JSONDecodeError as exc:
            # The body is the interesting part and it is exactly what must not
            # travel back — see `_raise_for_provider_error`.
            logger.warning(
                "llm.non_json_response url=%s body=%s", url, response.text[:ERROR_PREVIEW_CHARS]
            )
            raise HTTPException(
                status_code=502, detail="The model provider returned a malformed response."
            ) from exc

    final = last_error if last_error else HTTPException(status_code=502, detail=f"Could not reach {url}")
    if reset_after is not None and isinstance(final, HTTPException):
        headers = dict(getattr(final, "headers", None) or {})
        headers["x-provider-reset-after"] = str(reset_after)
        final.headers = headers
    raise final


_call_provider: contextvars.ContextVar[str] = contextvars.ContextVar("llm_call_provider", default="")
_call_model: contextvars.ContextVar[str] = contextvars.ContextVar("llm_call_model", default="")
#: Which provider budget the in-flight call is charged against. Set alongside
#: the two above because `_post_json` is the single funnel every provider
#: request passes through and it has no other way to know whose account this
#: is — see `provider_gate.budget_key` for why a user's own key gets its own.
_call_budget: contextvars.ContextVar[str] = contextvars.ContextVar("llm_call_budget", default="")


@contextlib.contextmanager
def _describing_call(provider: str, model: str, api_key: str | None = None):
    from app.services.provider_gate import budget_key

    provider_token = _call_provider.set(provider or "")
    model_token = _call_model.set(model or "")
    budget_token = _call_budget.set(budget_key(provider or "", api_key))
    try:
        yield
    finally:
        _call_provider.reset(provider_token)
        _call_model.reset(model_token)
        _call_budget.reset(budget_token)


def _chat_messages(message: str, system_message: str | None = None) -> list[dict[str, str]]:

    messages: list[dict[str, str]] = []
    if system_message:
        messages.append({"role": "system", "content": system_message})
    messages.append({"role": "user", "content": message})
    return messages


def _text_from_anthropic_response(data: dict[str, Any]) -> str:

    return "\n".join(
        block.get("text", "")
        for block in data.get("content", [])
        if isinstance(block, dict) and block.get("type") == "text"
    )


def _text_from_openai_response(data: dict[str, Any]) -> str:

    if isinstance(data.get("output_text"), str):
        return data["output_text"]
    parts: list[str] = []
    for item in data.get("output", []) or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content", []) or []:
            if not isinstance(content, dict):
                continue
            text = content.get("text") or content.get("value")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def _text_from_chat_completion(data: dict[str, Any]) -> str:

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message") if isinstance(choices[0], dict) else {}
    return (message.get("content") or "") if isinstance(message, dict) else ""


def _chat_completion_reasoned_without_answer(data: dict[str, Any]) -> bool:

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return False
    message = choices[0].get("message") if isinstance(choices[0], dict) else {}
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    reasoning = message.get("reasoning_content")
    return not str(content or "").strip() and bool(str(reasoning or "").strip())


def _response_truncated_by_length(data: dict[str, Any]) -> bool:

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return False
    choice = choices[0] if isinstance(choices[0], dict) else {}
    return choice.get("finish_reason") == "length"


REASONING_RETRY_MAX_TOKENS = 24000


def require_text(text: str, provider: str, model: str, raw: Any) -> str:

    if text and text.strip():
        return strip_nul(text)
    preview = str(raw)[:ERROR_PREVIEW_CHARS]
    raise HTTPException(status_code=502, detail=f"{provider} {model} returned empty text: {preview}")


def _stable_prefix_cache_key(namespace: str | None, stable_prefix: str | None) -> str | None:

    if not stable_prefix:
        return namespace
    safe_namespace = re.sub(r"[^a-zA-Z0-9_-]+", "-", namespace or "prompt").strip("-").lower() or "prompt"
    digest = hashlib.sha256(stable_prefix.encode("utf-8")).hexdigest()[:20]
    suffix = f"-{digest}"
    return f"{safe_namespace[: MAX_PROMPT_CACHE_KEY_CHARS - len(suffix)]}{suffix}"


def _log_cache_usage(provider: str, model: str, data: dict[str, Any], cache_key: str | None = None) -> None:

    usage = data.get("usage") if isinstance(data, dict) else {}
    if not isinstance(usage, dict):
        return
    if provider == "anthropic":
        created = usage.get("cache_creation_input_tokens") or 0
        read = usage.get("cache_read_input_tokens") or 0
        if created or read:
            logger.info(
                "llm.cache_usage provider=%s model=%s cache_created_tokens=%s cache_read_tokens=%s",
                provider,
                model,
                created,
                read,
            )
    elif provider == "openai":
        # `/v1/responses` reports `input_tokens_details`; Chat Completions
        # reports the same number as `prompt_tokens_details`. Both paths cache,
        # and an empty cache log on one of them reads as "caching stopped".
        details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
        cached = details.get("cached_tokens") if isinstance(details, dict) else 0
        if cached:
            logger.info(
                "llm.cache_usage provider=%s model=%s cache_key=%s cached_input_tokens=%s",
                provider,
                model,
                cache_key or "",
                cached,
            )


def _anthropic_message_content(message: str, stable_prefix: str | None, variable_suffix: str | None) -> Any:

    if not stable_prefix or len(stable_prefix) < MIN_CACHEABLE_PREFIX_CHARS:
        return message
    blocks: list[dict[str, Any]] = [{"type": "text", "text": stable_prefix, "cache_control": {"type": "ephemeral"}}]
    if variable_suffix:
        blocks.append({"type": "text", "text": variable_suffix})
    return blocks


def _anthropic_system_content(
    system_message: str | None,
    cacheable_prefix: str | None = None,
) -> Any:
    """Build system blocks with a reusable cross-stage prefix when supplied."""

    if cacheable_prefix and len(cacheable_prefix) >= MIN_CACHEABLE_PREFIX_CHARS:
        blocks: list[dict[str, Any]] = [
            {"type": "text", "text": cacheable_prefix, "cache_control": {"type": "ephemeral"}}
        ]
        if system_message:
            blocks.append({"type": "text", "text": system_message})
        return blocks
    if not system_message:
        return None
    if len(system_message) < MIN_CACHEABLE_PREFIX_CHARS:
        return system_message
    return [{"type": "text", "text": system_message, "cache_control": {"type": "ephemeral"}}]


def _generate_anthropic(
    model: str,
    message: str,
    max_tokens: int,
    api_key: str | None,
    system_message: str | None,
    stable_prefix: str | None = None,
    variable_suffix: str | None = None,
    system_cache_prefix: str | None = None,
) -> str:

    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": _anthropic_message_content(message, stable_prefix, variable_suffix)}],
    }
    system_content = _anthropic_system_content(system_message, system_cache_prefix)
    if system_content:
        payload["system"] = system_content
    if model.startswith("claude-sonnet-5"):
        payload["thinking"] = {"type": "disabled"}

    data = _post_json(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": provider_key("anthropic", api_key),
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        payload=payload,
    )
    _log_cache_usage("anthropic", model, data)
    return require_text(_text_from_anthropic_response(data), "anthropic", model, data)


#: A GPT family name and its version: `gpt-5`, `gpt-5.6-luna`,
#: `gpt-5.6-luna-2026-09-01`, `gpt-6-luna`. The major is bounded by a dot, a
#: dash, another digit or the end of the name, so `gpt-4o` does not match at
#: all and `gpt-4.1` parses as family 4 — neither is a reasoning family.
_GPT_FAMILY_RE = re.compile(r"^gpt-(\d+)(?:\.(\d+))?(?:[-\d]|$)")

#: The first family that understands `reasoning.effort`. Below it the field is
#: not part of the API and must not be sent.
_FIRST_REASONING_GPT_FAMILY = 5


def _openai_gpt_family(model: str) -> tuple[int, int | None] | None:

    match = _GPT_FAMILY_RE.match((model or "").strip().lower())
    if match is None:
        return None
    return int(match.group(1)), (int(match.group(2)) if match.group(2) else None)


def is_openai_reasoning_model(model: str) -> bool:
    """Whether this model takes OpenAI's `reasoning.effort` control.

    VERSION-BASED, NOT A LIST OF NAMES. The check used to be
    `gpt-5* or o1* or o3*`, which silently stopped at the family the operator
    happened to be running when it was written. `gpt-6-luna` matched nothing,
    so `reasoning=False` produced NO reasoning field at all and the model ran
    at the provider's default — thinking ON — for every call. That is not
    hypothetical: routing tailoring at `gpt-6-luna` for nineteen minutes on
    2026-09-22 turned 61-second runs into 190-270-second ones, inflated
    uniformly across all five model calls, while the route and the operator's
    `reasoning: false` both looked correct. A new family must not be able to
    re-enable hidden thinking by being newer than this list.
    """

    if (model or "").strip().lower().startswith(("o1", "o3")):
        return True
    family = _openai_gpt_family(model)
    return family is not None and family[0] >= _FIRST_REASONING_GPT_FAMILY


def _openai_reasoning_effort(model: str, reasoning: bool) -> str | None:
    """The effort to send, or None when this model must not be sent one."""

    if not is_openai_reasoning_model(model):
        return None
    if reasoning:
        return "medium"
    # The original GPT-5 family used `minimal` for its lowest effort. Starting
    # with GPT-5.1 that enum member became `none`, and sending `minimal` to a
    # newer model is a hard 400 rather than a graceful fallback. Everything
    # from GPT-5.1 onward — including a later family such as GPT-6 — takes
    # `none`, so the split is the FAMILY VERSION and not a regex pinned to
    # `gpt-5.`. Dated snapshots such as `gpt-5.6-luna-2026-09-01` parse through
    # the same family prefix.
    family = _openai_gpt_family(model)
    if family is None:
        # The o-series. UNCHANGED, AND NOT VERIFIED: no route uses an o-model,
        # so this branch keeps the value it has always produced rather than
        # quietly changing an effort scale nobody has measured.
        return "minimal"
    major, minor = family
    return "none" if major > _FIRST_REASONING_GPT_FAMILY or (minor or 0) >= 1 else "minimal"


#: URL endpoints, kept beside the generators that post to them.
_OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"
_OPENAI_CHAT_COMPLETIONS_URL = "https://api.openai.com/v1/chat/completions"


def _responses_json_decoder_leaks(model: str) -> bool:
    """Whether schema-bound text from `/v1/responses` is untrustworthy for this model.

    THE RESPONSES API'S CONSTRAINED DECODER LEAKS TOKENS ON THE LUNA LINE, AND IT
    LEAKS THEM WHERE THE GRAMMAR CANNOT CATCH IT. Reported upstream for
    `gpt-5.6-luna` (July 2026, still open): with `text.format` carrying a strict
    `json_schema`, the model intermittently emits degenerate tokens immediately
    before a closing quote or after the closing brace — foreign scripts
    (Cyrillic, Han, Hebrew), or a stretch of its own reasoning ("... Nope. Need
    valid JSON only."). `status` stays `completed`, `incomplete_details` is null,
    and the surrounding JSON stays schema-valid, so a mild leak ships as trailing
    whitespace or stray punctuation inside a value and a severe one corrupts the
    reply. The reporter's identical model, prompt and schema through Chat
    Completions produced zero anomalies across ~55 runs.

    Our writer hit the severe form on 2026-09-24 with `gpt-6-luna`: the reply was
    a complete resume object followed by `\\u049fатәи it's all right? Wait contact
    leading space violates exact. Need JSON valid and schema. Terms required
    print exact`, which the parser correctly refused as `Extra data` and the
    repair call then paid to regenerate. Routing around the decoder is the
    fix; a retry only re-rolls the same defect.

    Scoped to the families the decoder is documented to break, so a model that
    does not leak keeps the Responses API (and its explicit prompt caching).
    """

    family = _openai_gpt_family(model)
    if family is None:
        return False
    major, minor = family
    return major > _FIRST_REASONING_GPT_FAMILY or (major == _FIRST_REASONING_GPT_FAMILY and (minor or 0) >= 6)


def _generate_openai_chat(
    model: str,
    message: str,
    max_tokens: int,
    api_key: str | None,
    system_message: str | None,
    *,
    reasoning: bool,
    json_mode: bool = False,
    json_schema: dict[str, Any] | None = None,
) -> str:
    """Structured output through Chat Completions, the clean path for these models."""

    payload: dict[str, Any] = {
        "model": model,
        "messages": _chat_messages(message, system_message),
        # Every model this path serves is a reasoning family, and those reject
        # `max_tokens`. `max_completion_tokens` is the replacement and carries
        # the output budget including hidden reasoning.
        "max_completion_tokens": max_tokens,
    }
    effort = _openai_reasoning_effort(model, reasoning)
    if effort:
        payload["reasoning_effort"] = effort
    if json_schema is not None:
        # Chat Completions nests the contract one level deeper than
        # `text.format` does: the format's own `type` moves to the outer object.
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {key: value for key, value in json_schema.items() if key != "type"},
        }
    elif json_mode:
        payload["response_format"] = {"type": "json_object"}

    data = _post_json(
        _OPENAI_CHAT_COMPLETIONS_URL,
        headers={"authorization": f"Bearer {provider_key('openai', api_key)}", "content-type": "application/json"},
        payload=payload,
    )
    # No `prompt_cache_key` here: it is a Responses-only field. Chat Completions
    # caches on the prompt prefix automatically, which is what the stable
    # tailoring prefix already gives it.
    _log_cache_usage("openai", model, data)
    return require_text(_text_from_chat_completion(data), "openai", model, data)


def _generate_openai(
    model: str,
    message: str,
    max_tokens: int,
    api_key: str | None,
    system_message: str | None,
    cache_key: str | None = None,
    reasoning: bool = True,
    json_mode: bool = False,
    json_schema: dict[str, Any] | None = None,
) -> str:

    if json_schema is not None and _responses_json_decoder_leaks(model):
        # Visible on purpose: after a deploy this line is how an operator
        # confirms the schema-bound passes left the leaking endpoint.
        logger.info(
            "llm.openai.structured_output_route model=%s route=chat_completions reason=responses_decoder_leak",
            model,
        )
        return _generate_openai_chat(
            model,
            message,
            max_tokens,
            api_key,
            system_message,
            reasoning=reasoning,
            json_mode=json_mode,
            json_schema=json_schema,
        )

    payload: dict[str, Any] = {
        "model": model,
        "input": message,
        "max_output_tokens": max_tokens,
    }
    effort = _openai_reasoning_effort(model, reasoning)
    if effort:
        payload["reasoning"] = {"effort": effort}
    if system_message:
        payload["instructions"] = system_message
    if cache_key:
        payload["prompt_cache_key"] = cache_key
    # The Responses API spells json_object mode differently from chat
    # completions. Until this was set, the flag every JSON caller passes was
    # dropped on the floor for this one provider, and a 6KB tailored resume
    # written freehand at effort "none" arrived with a stray quote often enough
    # to fail runs in production.
    if json_schema is not None:
        payload["text"] = {"format": json_schema}
    elif json_mode:
        payload["text"] = {"format": {"type": "json_object"}}

    data = _post_json(
        _OPENAI_RESPONSES_URL,
        headers={"authorization": f"Bearer {provider_key('openai', api_key)}", "content-type": "application/json"},
        payload=payload,
    )
    _log_cache_usage("openai", model, data, cache_key)
    return require_text(_text_from_openai_response(data), "openai", model, data)


def _log_retry_more_tokens(
    provider: str,
    model: str,
    max_tokens: int,
    *,
    retry_log_callback: Any | None = None,
    context: str | None = None,
    reason: str | None = None,
) -> None:

    payload = {
        "event": "retry_more_tokens",
        "provider": provider,
        "model": model,
        "max_tokens": max_tokens,
        "retry_max_tokens": REASONING_RETRY_MAX_TOKENS,
        "context": context,
        "reason": reason,
    }
    logger.warning(
        "llm.retry_more_tokens provider=%s model=%s max_tokens=%s retry_max_tokens=%s context=%s reason=%s",
        provider,
        model,
        max_tokens,
        REASONING_RETRY_MAX_TOKENS,
        context or "unknown",
        reason or "response_truncated_or_no_answer",
    )
    if retry_log_callback is not None:
        retry_log_callback(payload)


def _chat_completions_url(provider: str, base_url: str | None, default_urls: dict[str, str]) -> str:

    if base_url:
        return base_url.rstrip("/") + "/chat/completions"
    url = default_urls.get(provider)
    if not url:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Provider '{provider}' has no default endpoint. Set its base "
                "URL (SELFHOST_BASE_URL, or the admin panel's endpoint field) "
                "before routing a task at it."
            ),
        )
    return url


DEEPINFRA_REASONING_EFFORT = ("none", "low", "medium", "high")


def _apply_reasoning_control(provider: str, payload: dict[str, Any], reasoning: bool) -> None:

    if provider == "deepseek":
        payload["thinking"] = {"type": "enabled" if reasoning else "disabled"}
        return
    if provider == "selfhost":
        kwargs = payload.setdefault("chat_template_kwargs", {})
        kwargs["enable_thinking"] = bool(reasoning)
        return
    if provider == "deepinfra":
        payload["reasoning_effort"] = "medium" if reasoning else "none"


def _generate_openai_compatible(
    provider: str,
    model: str,
    message: str,
    max_tokens: int,
    api_key: str | None,
    base_url: str | None,
    system_message: str | None,
    json_mode: bool = False,
    retry_log_callback: Any | None = None,
    reasoning: bool = True,
) -> str:

    default_urls = {
        "groq": "https://api.groq.com/openai/v1/chat/completions",
        "openrouter": "https://openrouter.ai/api/v1/chat/completions",
        "deepseek": "https://api.deepseek.com/chat/completions",
        "deepinfra": "https://api.deepinfra.com/v1/openai/chat/completions",
    }
    url = _chat_completions_url(provider, base_url, default_urls)
    payload: dict[str, Any] = {"model": model, "messages": _chat_messages(message, system_message), "max_tokens": max_tokens}
    _apply_reasoning_control(provider, payload, reasoning)
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {"authorization": f"Bearer {provider_key(provider, api_key)}", "content-type": "application/json"}
    data = _post_json(url, headers=headers, payload=payload)
    response_text = _text_from_chat_completion(data)
    if (
        _response_truncated_by_length(data)
        or _chat_completion_reasoned_without_answer(data)
        or not response_text.strip()
    ) and max_tokens < REASONING_RETRY_MAX_TOKENS:
        _log_retry_more_tokens(
            provider,
            model,
            max_tokens,
            retry_log_callback=retry_log_callback,
            context="chat_completion",
            reason="response_truncated_or_no_answer",
        )
        payload["max_tokens"] = REASONING_RETRY_MAX_TOKENS
        data = _post_json(url, headers=headers, payload=payload)
    return require_text(_text_from_chat_completion(data), provider, model, data)


def _generate_ollama(model: str, message: str, base_url: str | None) -> str:

    url = (base_url or "http://localhost:11434").rstrip("/") + "/api/generate"
    data = _post_json(url, payload={"model": model, "prompt": message, "stream": False})
    return require_text(data.get("response", ""), "ollama", model, data)


def generate_text(
    provider: str,
    model: str,
    message: str = "",
    max_tokens: int = 30000,
    api_key: str | None = None,
    base_url: str | None = None,
    system_message: str | None = None,
    stable_prefix: str | None = None,
    variable_suffix: str | None = None,
    cache_key: str | None = None,
    json_mode: bool = False,
    retry_log_callback: Any | None = None,
    reasoning: bool = True,
    json_schema: dict[str, Any] | None = None,
    system_cache_prefix: str | None = None,
) -> str:

    provider = (provider or "anthropic").lower()
    if stable_prefix is not None:
        message = stable_prefix + (variable_suffix or "")
        cache_key = _stable_prefix_cache_key(cache_key, stable_prefix)

    with _describing_call(provider, model, api_key):
        return _generate_text_dispatch(
            provider, model, message, max_tokens, api_key, base_url, system_message,
            stable_prefix, variable_suffix, cache_key, json_mode, retry_log_callback, reasoning, json_schema,
            system_cache_prefix,
        )


def _generate_text_dispatch(
    provider, model, message, max_tokens, api_key, base_url, system_message,
    stable_prefix, variable_suffix, cache_key, json_mode, retry_log_callback, reasoning, json_schema,
    system_cache_prefix,
) -> str:

    if provider == "anthropic":
        return _generate_anthropic(
            model, message, max_tokens, api_key, system_message, stable_prefix, variable_suffix,
            system_cache_prefix,
        )

    if provider == "openai":
        return _generate_openai(
            model, message, max_tokens, api_key, system_message, cache_key, reasoning,
            json_mode=json_mode, json_schema=json_schema,
        )

    if provider in {"groq", "openrouter", "deepseek", "deepinfra", "selfhost"}:
        return _generate_openai_compatible(
            provider,
            model,
            message,
            max_tokens,
            api_key,
            base_url,
            system_message,
            json_mode,
            retry_log_callback=retry_log_callback,
            reasoning=reasoning,
        )

    if provider == "ollama":
        return _generate_ollama(model, message, base_url)

    raise HTTPException(status_code=400, detail=f"Unsupported provider: {provider}")


def _tool_calls_from_anthropic(data: dict[str, Any]) -> dict[str, Any]:

    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for block in data.get("content", []) or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            text_parts.append(block.get("text", ""))
        elif block.get("type") == "tool_use":
            tool_calls.append({"id": block.get("id", ""), "name": block.get("name", ""), "args": block.get("input") or {}})
    return strip_nul({"text": "\n".join(part for part in text_parts if part), "tool_calls": tool_calls})


def _tool_calls_from_openai(data: dict[str, Any]) -> dict[str, Any]:

    choices = data.get("choices")
    message = choices[0].get("message", {}) if isinstance(choices, list) and choices else {}
    tool_calls: list[dict[str, Any]] = []
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        try:
            args = json.loads(function.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        tool_calls.append({"id": call.get("id", ""), "name": function.get("name", ""), "args": args if isinstance(args, dict) else {}})
    return strip_nul({"text": message.get("content") or "", "tool_calls": tool_calls})


PROVIDER_DEFAULT_MODELS = {
    "anthropic": "claude-sonnet-5",
    "openai": "gpt-5",
    "deepseek": "deepseek-chat",
    "groq": "llama-3.3-70b-versatile",
    "openrouter": "anthropic/claude-sonnet-5",
}

_PROVIDER_PREFERENCE = ("anthropic", "openai", "deepseek", "groq", "openrouter")


def _only_configured_provider(api_keys: dict[str, Any], config: dict[str, Any]) -> str:

    configured = [
        name for name in _PROVIDER_PREFERENCE
        if isinstance(api_keys.get(name), str)
        and api_keys[name].strip()
        and api_keys[name] != MASK_SENTINEL
    ]
    if not configured:
        return ""
    return configured[0]


def _first_real_key(*candidates: Any) -> Any:

    for candidate in candidates:
        if candidate and candidate != MASK_SENTINEL:
            return candidate
    return None


AI_NOT_READY = (
    "SwiftFit has no AI provider of its own set up. Ask your connected AI agent to do this, "
    "or add a provider in Settings → AI."
)


def require_ai_ready(config: dict[str, Any] | None, task: str = "resume_tailoring") -> None:
    """Refuse model work BEFORE it starts when no model can be reached.

    Without this a run is queued, the worker picks it up, and it fails
    minutes later on the first call. A key in the request's own config counts.
    """

    from app.services.metering.pricing import ai_ready

    if _resolve_user_options(config, task)["api_key"] or ai_ready():
        return
    raise HTTPException(status_code=409, detail=AI_NOT_READY)


def resolve_llm_options(config: dict[str, Any] | None, task: str = "") -> dict[str, Any]:

    config = config or {}
    set_task(task)
    user_options = _resolve_user_options(config, task)
    if user_options["api_key"]:
        return user_options

    tier = normalize_tier(config.get("tier"))
    provider, model = route_for(task, tier)
    forced_reasoning = reasoning_for(task, tier)
    return {
        "provider": provider,
        "model": model,
        "api_key": None,
        "base_url": server_base_url_for(provider),
        "reasoning": user_options["reasoning"] if forced_reasoning is None else forced_reasoning,
    }


def _resolve_user_options(config: dict[str, Any] | None, task: str = "") -> dict[str, Any]:

    config = config or {}
    settings = get_settings()
    task_override = ((config.get("taskModels") or {}).get(task)) or {} if task else {}
    api_keys_map = config.get("apiKeys") if isinstance(config.get("apiKeys"), dict) else {}
    provider = str(
        task_override.get("provider")
        or config.get("provider")
        or _only_configured_provider(api_keys_map, config)
        or settings.default_provider
    )
    model = str(
        task_override.get("model")
        or task_override.get("customModel")
        or config.get("model")
        or config.get("customModel")
        or (settings.default_model if provider == settings.default_provider else "")
        or PROVIDER_DEFAULT_MODELS.get(provider)
        or settings.default_model
    )
    api_keys = api_keys_map
    reasoning = task_override.get("reasoning")
    if reasoning is None:
        reasoning = config.get("reasoning")
    if reasoning is None:
        thinking = config.get("thinking")
        if isinstance(thinking, dict) and thinking.get("type") == "disabled":
            reasoning = False
    if reasoning is None:
        # THE TASK DEFAULT REACHES THE USER ROUTE TOO. `TASK_REASONING_DEFAULTS`
        # was consulted only by the server branch of `resolve_llm_options`, so
        # every bring-your-own-key account ran `job_rerank` with thinking ON —
        # the arm measured WORSE on every ranking metric, 8x slower (41.5s vs
        # 5.1s p50), and the only one that drops calls. Found by running the
        # rerank eval through this path: a batch of three took 155s against a
        # 180s timeout and half of them 504'd.
        #
        # This is the task's own nature and not a spend decision, so it applies
        # whoever is paying. The ADMIN's runtime overrides deliberately do not:
        # those are operator policy over the operator's route, and a user
        # spending their own key should not be steered by them. Anything the
        # user actually said still wins, because this is only reached when
        # every field above was silent.
        reasoning = TASK_REASONING_DEFAULTS.get(task or "")
    return {
        "provider": provider,
        "model": model,
        "api_key": _first_real_key(
            api_keys.get(provider), task_override.get("apiKey"), config.get("apiKey")
        ),
        # VALIDATED, NOT TAKEN. This is the untrusted half of the config — see
        # `validated_user_base_url` for what it used to reach.
        "base_url": validated_user_base_url(
            task_override.get("baseUrl") or config.get("baseUrl")
        ),
        "reasoning": True if reasoning is None else bool(reasoning),
    }
