"""The evidence interview: strengthening the BASE resume with the user.

Every downstream pass — writer, polisher, filler — can only reorder and
reword the facts the base resume states. Measured on a real run: the writer's
draft held 22 bullets and FIVE carried evidence; polish, fill and salvage then
fought over the same five, and the page shipped at 84% with 38% density. The
pipeline cannot add a sixth fact. The user can, in about a minute, because
they are the only one who knows "45 minutes a day" or "3 drivers, ~40
deliveries".

So this asks them. `quality.review` — the deterministic, LLM-free judge that
already marks each bullet on the free tool — picks the weakest bullets; one
model call writes a specific question per bullet; the user answers in plain
words or skips; one more call rewrites only the answered bullets with the fact
given, and the result is saved into the base resume, which every tailoring run
inherits from then on.

TRUTH RULE, unchanged from tailoring but with a new source of facts: the
user's answer IS the source. A rewrite may carry no number that is not in the
original bullet or the answer, and a rewrite that fails that check is dropped
and the original bullet kept. We never round up, never infer, never pad.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.orm import Session

from app.services.llm import STRICT_JSON

logger = logging.getLogger(__name__)

#: How many questions a person will actually answer. Six weak bullets is a
#: minute of typing; twenty is a form nobody finishes, and the sixth-weakest
#: bullet is where the marginal value drops anyway — the tailoring pipeline
#: only ever ships a handful from each role.
MAX_QUESTIONS = 6

#: Where a question is worth asking. Employment first, then projects; never
#: education or certifications — a degree line has no "outcome" to ask for,
#: and asking makes the whole interview look automated.
_ASKABLE_ROOTS = ("experience", "additional_sections", "extra_sections")

#: The kinds `quality.review` marks, worst first — the order questions are
#: asked in, so a six-question cap spends itself on the lines that need it most.
_KIND_ORDER = ("interchangeable", "no_proof", "filler")

#: What to ask when the model cannot be reached. Plain, and specific to WHY the
#: bullet was marked, which is what makes it answerable without a screen full
#: of instructions.
_FALLBACK_QUESTIONS = {
    "interchangeable": (
        "What would make this line yours — a number, the system you did it in, or what changed because of it?"
    ),
    "no_proof": "What changed because of this — a before and after, a count, or how often it happened?",
    "filler": "This ends with what the work was for. What was the actual result?",
}

_MAX_ANSWER_CHARS = 600
_MAX_BULLET_WORDS = 40

_NUMBER_RE = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)")


def _number_forms(text: str) -> set[str]:

    out: set[str] = set()
    for match in _NUMBER_RE.finditer(str(text or "")):
        raw = match.group(1).replace(",", "")
        out.add(raw)
        if "." in raw:
            out.add(raw.rstrip("0").rstrip("."))
    return out


def _at(resume: dict[str, Any], ref: list[Any]) -> Any:

    node: Any = resume
    for key in ref:
        if isinstance(node, dict):
            node = node.get(key)
        elif isinstance(node, list) and isinstance(key, int) and 0 <= key < len(node):
            node = node[key]
        else:
            return None
    return node


def _set(resume: dict[str, Any], ref: list[Any], value: Any) -> bool:

    parent = _at(resume, ref[:-1])
    key = ref[-1]
    if isinstance(parent, list) and isinstance(key, int) and 0 <= key < len(parent):
        parent[key] = value
        return True
    if isinstance(parent, dict):
        parent[key] = value
        return True
    return False


def _entry_label(resume: dict[str, Any], ref: list[Any]) -> str:
    """Where the bullet sits — the role or project name a question is about."""

    # The entry is the node two levels above "bullets": [..., i, "bullets", j].
    try:
        cut = len(ref) - 1 - ref[::-1].index("bullets")
    except ValueError:
        return ""
    entry = _at(resume, ref[:cut])
    if not isinstance(entry, dict):
        return ""
    title = str(entry.get("title") or entry.get("heading") or entry.get("name") or "").strip()
    org = str(entry.get("company") or entry.get("subheading") or entry.get("subtitle") or "").strip()
    return " — ".join(part for part in (title, org) if part)


def weak_bullets(
    resume: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    limit: int = MAX_QUESTIONS,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The bullets worth asking about, worst first, and the page's own census.

    Deterministic and free: this is `quality.review`, restricted to employment
    and project bullets. Hidden sections are excluded the way the editor
    excludes them — a bullet the user has switched off is not on their resume.
    """

    from app.services.resumes.tailoring.stages.quality import review

    report, findings = review(
        resume, section_order=section_order, hidden_sections=hidden_sections
    )
    askable = [
        finding for finding in findings
        if finding.ref and finding.ref[0] in _ASKABLE_ROOTS and "bullets" in finding.ref
    ]
    # Employment before projects, worst kind first within each, page order
    # within that. `sorted` is stable, so page order survives the two keys.
    askable.sort(
        key=lambda f: (
            _ASKABLE_ROOTS.index(f.ref[0]),
            _KIND_ORDER.index(f.kind) if f.kind in _KIND_ORDER else len(_KIND_ORDER),
        )
    )
    weak = []
    for finding in askable[:limit]:
        text = _at(resume, finding.ref)
        if not str(text or "").strip():
            continue
        weak.append({
            "ref": list(finding.ref),
            "bullet": str(text),
            "kind": finding.kind,
            "label": finding.label,
            "where": _entry_label(resume, finding.ref),
        })
    census = {"bullets": report.bullets, "proof": report.proof}
    return census, weak


_QUESTION_INSTRUCTIONS = """You are helping someone strengthen their own resume before it is tailored to jobs. Each bullet below was flagged because a recruiter reading it learns what the work was, but not its scale, the system it ran in, or what changed because of it.

For EACH bullet write ONE question, addressed to the person in the second person, that asks for the single most useful missing specific. Rules:
- Ask for a FACT they would know off-hand: a count, a frequency, a before/after, a duration, a named tool or system, or the concrete outcome. Never ask two things in one question.
- Make it specific to that bullet's work — name the thing the bullet describes so it reads as a question about their job, not a form. "How many drivers and deliveries did that routing cover?" not "Can you quantify this?"
- Plain words, one sentence, at most 22 words, ending in a question mark. No preamble, no advice.
- If the flag says the line ends in a purpose, ask what actually happened.

Return {"questions":[{"id":"","question":""}]} with exactly one entry per id given, and nothing else."""


def build_questions(
    resume: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:

    census, weak = weak_bullets(
        resume, section_order=section_order, hidden_sections=hidden_sections
    )
    if not weak:
        return {**census, "questions": []}

    questions = {f"q{index}": item for index, item in enumerate(weak)}
    asked: dict[str, str] = {}
    try:
        from app.services.career_tools import call_json

        listing = "\n".join(
            f'- id {qid}: [{item["label"]}] under "{item["where"] or "a role"}": "{item["bullet"]}"'
            for qid, item in questions.items()
        )
        reply = call_json(
            "ResumeEvidenceInterviewer",
            f"{STRICT_JSON}\n{_QUESTION_INSTRUCTIONS}\n\nbullets:\n{listing}",
            config,
            max_tokens=4000,
            task="resume_revision",
        )
        for entry in (reply.get("questions") or []) if isinstance(reply, dict) else []:
            if not isinstance(entry, dict):
                continue
            qid = str(entry.get("id") or "").strip()
            question = " ".join(str(entry.get("question") or "").split())
            if qid in questions and question.endswith("?") and 8 <= len(question) <= 240:
                asked[qid] = question
    except Exception:
        # The interview works without the model — the template questions say
        # why the line was flagged, which is most of what a good question does.
        logger.warning("resume_evidence.questions_failed", exc_info=True)

    return {
        **census,
        "questions": [
            {
                "id": qid,
                **item,
                "question": asked.get(qid) or _FALLBACK_QUESTIONS.get(item["kind"], _FALLBACK_QUESTIONS["no_proof"]),
            }
            for qid, item in questions.items()
        ],
    }


_REWRITE_INSTRUCTIONS = """You are rewriting individual resume bullets using a fact the candidate has just supplied about each one. For each item you get the current bullet, the question they were asked, and their answer in their own words.

Rules, all of them hard:
- The rewritten bullet must state the fact the answer gives — the number, the system, the before/after, the outcome — as plainly as the candidate put it. Claim it at the ANSWER'S OWN STRENGTH: "about 40 a day" stays approximate, "some" does not become a number.
- Every figure in the rewrite must appear in the original bullet or the answer. Never compute, round, extrapolate, or add one. Never introduce a tool, team, employer or metric neither text states.
- Keep what the original bullet already said unless the answer corrects it. If the answer says the bullet is wrong, fix it to what the answer says.
- One sentence, at most 30 words, opening with a verb, no first person, no pronouns for the candidate, the proof landing near the end in natural English. No filler tails ("to improve efficiency").
- If the answer gives nothing usable — "not sure", "n/a", a question back — return the original bullet unchanged.

Return {"bullets":[{"id":"","bullet":""}]} with exactly one entry per id given, and nothing else."""


def _clean_answer(text: Any) -> str:

    return " ".join(str(text or "").split())[:_MAX_ANSWER_CHARS]


def _acceptable(original: str, answer: str, rewrite: str) -> bool:
    """Whether a rewrite may replace the bullet the user has.

    The check that matters is the number one: a figure not in the original or
    the answer is a figure the model made up, and that is the one outcome this
    whole feature exists to avoid. The rest are shape.
    """

    rewrite = " ".join(str(rewrite or "").split())
    if not rewrite or rewrite == original.strip():
        return False
    if len(rewrite.split()) > _MAX_BULLET_WORDS:
        return False
    if _number_forms(rewrite) - _number_forms(f"{original} {answer}"):
        return False
    return True


def apply_answers(
    db: Session,
    user_id: int,
    answers: list[dict[str, Any]],
    *,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Rewrite the answered bullets and save them into the base resume.

    Returns the saved resume state plus what changed: which refs were rewritten
    and the evidence census before and after, so the caller can say "3 lines
    strengthened; 8 of 16 now carry evidence" with numbers it can stand behind.
    """

    from copy import deepcopy

    from app.services.resumes.normalized_storage import load_base_resume, save_base_resume
    from app.services.resumes.tailoring.stages.quality import judge_bullet, review

    state = load_base_resume(db, user_id)
    resume = state["resume"]
    if not resume:
        raise ValueError("There is no resume to strengthen yet.")
    layout = state["layout"]
    kwargs = {
        "section_order": layout.get("section_order") or None,
        "hidden_sections": layout.get("hidden_sections") or None,
    }
    before, _ = review(resume, **kwargs)

    items: dict[str, dict[str, Any]] = {}
    for index, entry in enumerate(answers or []):
        ref = entry.get("ref") if isinstance(entry, dict) else None
        answer = _clean_answer(entry.get("answer") if isinstance(entry, dict) else "")
        if not isinstance(ref, list) or not ref or ref[0] not in _ASKABLE_ROOTS or not answer:
            continue
        original = _at(resume, ref)
        if not isinstance(original, str) or not original.strip():
            continue
        items[f"a{index}"] = {
            "ref": ref,
            "original": original,
            "answer": answer,
            "question": _clean_answer(entry.get("question")),
        }
    if not items:
        return {**state, "applied": [], "before": _census(before), "after": _census(before)}

    from app.services.career_tools import call_json

    listing = "\n".join(
        f'- id {aid}:\n  bullet: "{item["original"]}"\n  question: "{item["question"]}"\n  answer: "{item["answer"]}"'
        for aid, item in items.items()
    )
    reply = call_json(
        "ResumeEvidenceWriter",
        f"{STRICT_JSON}\n{_REWRITE_INSTRUCTIONS}\n\nitems:\n{listing}",
        config,
        max_tokens=6000,
        task="resume_revision",
    )

    updated = deepcopy(resume)
    applied: list[dict[str, Any]] = []
    for entry in (reply.get("bullets") or []) if isinstance(reply, dict) else []:
        if not isinstance(entry, dict):
            continue
        item = items.get(str(entry.get("id") or "").strip())
        if item is None:
            continue
        rewrite = " ".join(str(entry.get("bullet") or "").split())
        if not _acceptable(item["original"], item["answer"], rewrite):
            continue
        if _set(updated, item["ref"], rewrite):
            applied.append({
                "ref": item["ref"],
                "before": item["original"],
                "after": rewrite,
                "proof": judge_bullet(rewrite).is_proof,
            })

    if not applied:
        return {**state, "applied": [], "before": _census(before), "after": _census(before)}

    saved = save_base_resume(db, user_id, updated, layout)
    after, _ = review(saved["resume"] or updated, **kwargs)
    logger.info(
        "resume_evidence.applied user_id=%s answered=%s applied=%s proof=%s->%s of %s",
        user_id, len(items), len(applied), before.proof, after.proof, after.bullets,
    )
    return {**saved, "applied": applied, "before": _census(before), "after": _census(after)}


def _census(report: Any) -> dict[str, int]:

    return {"bullets": int(report.bullets), "proof": int(report.proof)}
