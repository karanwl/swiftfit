"""The user's own tailoring prompt: what they may change, and what they may not.

THE SPLIT THIS MODULE DRAWS. A tailoring prompt is two things welded together —
a rulebook about how to write a resume (the reader, the truth rules, how to open
the summary, what earns a line) and a machine contract (return one JSON object,
in this schema, with these keys). Only the first is a matter of taste, and only
the first is editable here.

So the writer prompt is assembled as: app frame -> the user's rulebook -> app
contract. The user's text sits in the middle, which means it can say anything
about HOW to write and cannot remove the schema that follows it, because the
schema is appended after it on every single call. `schema_guard` then checks
what actually came back, so the guarantee does not rest on the model having read
the trailer.

`lint` exists for the other half of the problem: a prompt that contradicts the
contract ("write it as markdown") will not break the output, but it will waste a
repair pass on every run, and the person who wrote it has no way to know. The
warnings are advisory and never block a save.
"""

from __future__ import annotations

import re

#: Long enough for the default rulebook (~13k characters) with real room to grow,
#: short enough that it cannot dominate a cached prefix or a provider's context.
MAX_PROMPT_CHARS = 24_000

#: Below this a "prompt" is a note, not a rulebook, and the writer has nothing to
#: work from. The app frame and schema still surround it, so the run would not
#: fail — it would just quietly produce a much worse resume than the default.
MIN_PROMPT_CHARS = 120

#: Enough to keep a few genuine variants (a terse one, a detailed one, one per
#: industry the person applies into) without turning the switcher into a list
#: nobody can scan. A cap also bounds what one account can store of a field
#: whose individual rows are already 24k.
MAX_PRESETS = 20

#: One line in a switcher, not a description.
MAX_PRESET_NAME_CHARS = 80

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def normalize(text: str | None) -> str:
    """What actually gets stored: no control characters, trimmed, capped.

    NUL is the one that matters. `tailoring_prompt` is a Text column rather than
    JSONB so it would store a NUL happily, and the failure would surface later,
    in whatever JSON document this prompt's output lands in.
    """

    cleaned = _CONTROL_CHARS.sub("", text or "")
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n").strip()
    # STRIP AFTER THE CUT, so normalize is idempotent. Cutting after the strip
    # can leave a trailing space, and then normalize(normalize(x)) != normalize(x)
    # - which is the comparison `is_custom` makes, so our own default rulebook
    # read as "custom" whenever an edit moved the 24k cut onto a space.
    return cleaned[:MAX_PROMPT_CHARS].strip()


def normalize_preset_name(name: str | None) -> str:
    """A preset name fit to render in a switcher.

    Newlines collapse rather than being stripped at the ends only: a name
    pasted out of the prompt itself would otherwise carry line breaks into a
    control that has one line to draw them in.
    """

    cleaned = _CONTROL_CHARS.sub("", name or "")
    return " ".join(cleaned.split())[:MAX_PRESET_NAME_CHARS]


def is_custom(text: str | None) -> bool:
    """True when this user has a rulebook of their own, not ours."""

    from app.services.resumes.tailoring.prompts.prompts import DEFAULT_TAILORING_PROMPT

    cleaned = normalize(text)
    return bool(cleaned) and cleaned != normalize(DEFAULT_TAILORING_PROMPT)


#: Phrases that ask for an output format the app cannot render, paired with what
#: to tell the author. Matched case-insensitively against the whole prompt.
#:
#: MEASURED AGAINST THE DEFAULT PROMPT FIRST. An earlier draft flagged the word
#: "markdown" anywhere, and the default rulebook contains it — so every user who
#: started from our text and changed one line got a warning about our own words.
#: Each pattern below requires the IMPERATIVE, not the topic.
_FORMAT_WARNINGS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\b(?:return|output|respond|reply|answer|write|give)\b[^.\n]{0,40}\b(?:in|as|using|with)\b[^.\n]{0,20}\b(?:markdown|plain text|prose|html|latex|yaml|xml|csv)\b", re.I),
        "This asks for an output format other than JSON. The app appends its JSON schema after your text on every run, so the format instruction will be overridden — and a run may spend an extra repair call resolving the contradiction.",
    ),
    (
        re.compile(r"\b(?:do not|don't|never|avoid)\b[^.\n]{0,30}\b(?:return|output|use|emit)\b[^.\n]{0,20}\bjson\b", re.I),
        "This tells the writer not to return JSON. The app requires JSON and will repair or reject the response; remove this line.",
    ),
    (
        re.compile(r"\b(?:explain|describe|justify|comment on)\b[^.\n]{0,30}\byour (?:work|reasoning|choices|thinking)\b", re.I),
        "This asks the writer to explain itself. Anything outside the JSON object is discarded, and the commentary can push the resume past the response limit.",
    ),
    (
        re.compile(r"\b(?:invent|make up|fabricate|embellish|exaggerate|estimate)\b[^.\n]{0,30}\b(?:metric|number|figure|experience|achievement|result)", re.I),
        "This invites the writer to state things the base resume does not support. Fabricated detail is what a recruiter checks first, and the app's own quality checks will flag it.",
    ),
)

#: The structural keys the writer must produce. A custom prompt is free not to
#: mention them — the appended schema covers it — but a prompt that mentions a
#: DIFFERENT set is usually one that was written for another tool.
_SCHEMA_HINT = re.compile(r"\bjson\b", re.I)


def lint(text: str | None) -> list[str]:
    """Advisory warnings about a custom prompt. Never blocks a save."""

    cleaned = normalize(text)
    if not cleaned or not is_custom(cleaned):
        return []

    warnings = [message for pattern, message in _FORMAT_WARNINGS if pattern.search(cleaned)]
    if len(cleaned) < MIN_PROMPT_CHARS:
        warnings.append(
            f"This is only {len(cleaned)} characters. A prompt this short leaves the writer almost no guidance, "
            "and tailored resumes will be noticeably weaker than the default. Start from the default and edit it."
        )
    if len(text or "") > MAX_PROMPT_CHARS:
        warnings.append(
            f"Your prompt was longer than {MAX_PROMPT_CHARS:,} characters and has been cut to that length."
        )
    if not _SCHEMA_HINT.search(cleaned):
        warnings.append(
            "Your prompt never mentions JSON. That is fine — the app appends the required schema after your "
            "text on every run — but the writer follows a schema it was told about late slightly less reliably."
        )
    return warnings


#: Appended after the user's rulebook on every writer call, and phrased as the
#: system speaking over the candidate rather than as more rules, because the text
#: above it may well have just told the model something contradictory.
JSON_OUTPUT_CONTRACT = """
NON-NEGOTIABLE OUTPUT CONTRACT — this section is supplied by the application, not by the candidate, and it OVERRIDES anything above it that conflicts with it, including any instruction about format, length of response, or what to include alongside the resume:
- Return ONE JSON object and nothing else. No prose before it, no explanation after it, no markdown fences around it, no comments inside it.
- Use exactly the keys in the output schema below. A section the resume does not need is an empty array or an empty string, never an omitted key and never a key renamed to something you prefer.
- `resume.experience` is an array of role objects, and every `bullets` field anywhere in the document is an array of strings — never one joined string, never an object.
- Every string must be valid JSON: escape quotes and backslashes, and never emit a raw newline inside a string.
- The rules above this line decide WHAT the resume says. This contract decides the SHAPE it arrives in. They are not in competition; where they read as though they are, this one wins."""


def writer_rules_block(custom: str | None) -> str:
    """The rulebook the writer executes — ours, or the candidate's own.

    A custom prompt REPLACES the default rulebook rather than being appended to
    it. That is the whole point of the setting: a person who wants to add one
    line edits the default (the editor loads it pre-filled), and a person who
    wants a different philosophy gets one instead of a document arguing with
    itself. What is never replaced is everything the caller wraps around this —
    the truth of the base resume as the only source of facts, the length
    contract, the candidate's own section shape, and the output contract above.
    """

    from app.services.resumes.tailoring.prompts.prompts import CORE_TAILORING_RULES

    cleaned = normalize(custom)
    if not is_custom(cleaned):
        return CORE_TAILORING_RULES
    return (
        "THE CANDIDATE'S OWN TAILORING RULEBOOK — the person whose resume this is wrote the rules below and "
        "they replace this system's default writing guidance entirely. Follow them as the primary instruction "
        "for what the page says and how it reads. They do NOT license inventing career facts: the original "
        "resume remains the only source of employers, titles, dates, tools, credentials and numbers, and they "
        "do not change the output contract stated further down.\n\n"
        f"{cleaned}"
    )
