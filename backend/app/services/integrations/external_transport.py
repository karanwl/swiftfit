"""What an MCP-connected assistant has already been sent in one tailoring run.

An assistant answering stages in a chat keeps every earlier tool result in its
conversation, and its host re-reads that whole conversation on every turn. The
graph, however, builds each stage prompt self-contained: the 33k-character
tailoring rulebook, the base resume and earlier stages' JSON are repeated in
several prompts. Sending those again is pure re-reading cost.

This module is transport only. The graph's canonical prompt is never changed:
it is what the stage's checkpoint key binds and what `get_agent_tailoring_stage`
returns in full. When rendering a stage for the assistant, a segment identical
to one first sent in an EARLIER stage (or to one of the assistant's own earlier
answers) is replaced by a marker naming that block. A segment that changed in
any way does not match and is sent in full, so nothing is ever approximated.

A segment is a known multi-line block (rulebook, base resume, job description)
or any single prompt line of at least MIN_SEGMENT_CHARS, which is how the graph
embeds JSON (`compact_json`) and long paragraphs.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

#: Shorter segments are cheaper to resend than to reference.
MIN_SEGMENT_CHARS = 400
BASE_RESUME_LABEL = "the person's base resume"
#: BLOCKS THAT ARE NEVER REPLACED BY A MARKER. The base resume is the only
#: source of candidate facts, and every stage that embeds it (writer, repairs,
#: polisher, filler, project restore, exchange, headliner) writes from it. A
#: marker made that evidence a recall task: on run 860e97c4 the assistant had to
#: call get_agent_tailoring_stage for the full prompt at stage v13, i.e. it no
#: longer held the resume it was tailoring, and every draft in that batch was
#: thin. Resending ~14k characters per stage is the price of the writer
#: actually reading the source; the rulebook and job description still dedupe.
ALWAYS_FULL_LABELS = frozenset({BASE_RESUME_LABEL})
ANCHOR_CHARS = 60
MARKER_PREFIX = "[[UNCHANGED "


def segment_id(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def known_blocks(run_input: dict[str, Any] | None) -> list[tuple[str, str]]:
    """Multi-line blocks that recur verbatim across stage prompts."""
    from app.services.jobs.jd_sections import clean_for_llm
    from app.services.resumes.tailoring.prompts.prompts import CORE_TAILORING_RULES

    run_input = run_input or {}
    blocks = [("the SwiftFit tailoring rulebook", CORE_TAILORING_RULES)]
    resume = str(run_input.get("base_resume") or "").strip()
    if resume:
        blocks.append((BASE_RESUME_LABEL, resume))
    description = clean_for_llm(str(run_input.get("job_description") or "")).strip()
    if description:
        blocks.append(("the job description", description))
    return [(label, text) for label, text in blocks if len(text) >= MIN_SEGMENT_CHARS]


def _line_label(line: str) -> str:
    return "JSON block" if line.lstrip()[:1] in "{[" else "passage"


def segments(prompt: str, blocks: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """(id, exact text, label) for every referenceable segment of `prompt`."""
    found: list[tuple[str, str, str]] = []
    rest = prompt
    for label, text in blocks:
        if text in rest:
            found.append((segment_id(text), text, label))
            rest = rest.replace(text, "\n")
    for line in rest.split("\n"):
        if len(line) >= MIN_SEGMENT_CHARS:
            found.append((segment_id(line), line, _line_label(line)))
    return found


def record_prompt(
    sent: dict[str, Any], prompt: str, blocks: list[tuple[str, str]], version: int, agent: str,
) -> dict[str, Any]:
    """`sent` plus this stage's segments, first-sent at `version`."""
    updated = dict(sent or {})
    for sid, text, label in segments(prompt, blocks):
        updated.setdefault(sid, {
            "v": version, "agent": agent, "label": label, "chars": len(text), "anchor": text[:ANCHOR_CHARS],
        })
    return updated


def answer_text(answer: dict[str, Any]) -> str:
    """The exact form the graph embeds an earlier stage's JSON in a prompt."""
    from app.services.resumes.tailoring.prompts.prompts import compact_json

    return compact_json(answer)


def record_answer(sent: dict[str, Any], answer: dict[str, Any], version: int, agent: str) -> dict[str, Any]:
    """The assistant wrote this itself, so it is already in its conversation."""
    updated = dict(sent or {})
    text = answer_text(answer)
    if len(text) >= MIN_SEGMENT_CHARS:
        updated.setdefault(segment_id(text), {
            "v": version, "agent": agent, "label": "your own answer", "chars": len(text),
            "anchor": text[:ANCHOR_CHARS],
        })
    return updated


def marker(sid: str, entry: dict[str, Any]) -> str:
    return (
        f"{MARKER_PREFIX}{entry['label']} (block {sid}, {entry['chars']} chars): identical to the text "
        f"first seen in stage v{entry['v']} ({entry['agent']}), which begins {json.dumps(entry['anchor'])}. "
        "Use that exact text here. If it is no longer in your context, call "
        "get_agent_tailoring_stage for the full prompt.]]"
    )


def render(prompt: str, blocks: list[tuple[str, str]], sent: dict[str, Any], version: int) -> str:
    """`prompt` with every segment first sent BEFORE `version` replaced by a marker.

    A block in `ALWAYS_FULL_LABELS` is always sent verbatim, and so is every
    line inside it: the prompt is split around it and only the parts outside
    it are rendered.
    """
    for label, text in blocks:
        if label in ALWAYS_FULL_LABELS and text in prompt:
            others = [block for block in blocks if block[1] != text]
            return text.join(render(part, others, sent, version) for part in prompt.split(text))
    sent = sent or {}

    def earlier(sid: str) -> dict[str, Any] | None:
        entry = sent.get(sid)
        return entry if entry and int(entry.get("v") or 0) < version else None

    for label, text in blocks:
        sid = segment_id(text)
        entry = earlier(sid)
        if entry and text in prompt:
            prompt = prompt.replace(text, marker(sid, entry))
    lines = prompt.split("\n")
    for index, line in enumerate(lines):
        if len(line) >= MIN_SEGMENT_CHARS and not line.startswith(MARKER_PREFIX):
            sid = segment_id(line)
            entry = earlier(sid)
            if entry:
                lines[index] = marker(sid, entry)
    return "\n".join(lines)
