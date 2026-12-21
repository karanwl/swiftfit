"""task-5: Skills hygiene and honest term mapping — named tools, not JD phrases.

THE REPORTED FAILURE (production run 4648b28c, real user's resume, a
Protocase "AI Engineer (Agentic Workflows)" posting — reproduced here with a
SYNTHETIC name/contact and an abridged version of the source/JD text, never
the user's actual resume). Shipped Skills carried the posting's own capability
phrases as if they were product names: "Prompts", "Test Suites",
"Observability Tooling", "Evaluation Harnesses", "RAG Architecture", and
"Containers (Docker)" (the last with a real product hidden inside its own
gloss). It also shipped "WhatsApp Business API" — a real product, but one the
candidate never used; a generic term_map term ("APIs") had licensed a scan of
the entire posting text for any named product, and this one happened to
appear there. Meanwhile the source's own stated skills — OpenRouter,
DeepInfra, an evaluation of LangChain and LangGraph, a self-hosted-model
provider abstraction — never reached the page, because the planner marked
that evidence `unsupported` instead of `transferable`.

FOUR LAYERS OF FIX, TESTED HERE:
  A. `prompts.py` planner rules: `term_map.print_as` for `skills`/`both`
     placement must name a thing the ORIGINAL RESUME states, not the
     posting's capability phrase; adjacent evidence (evaluated, compared, an
     abstraction over X) is `transferable`, never `unsupported`.
  B. `pipeline.py` deterministic cleanup (`_prune_lifted_jd_phrase_skills`,
     wired into `complete_run_node` beside `_prune_unstated_product_skills`):
     mechanically removes a posting-phrase item that never appears in the
     source, salvaging a source-stated product from its own gloss or as a
     sub-phrase before dropping it outright. The polisher's LINT wording no
     longer suggests title-casing as a fix.
  C. `pipeline.py` `_skills_depth_candidates`: a generic screening term
     ("APIs") no longer licenses a posting-wide product scan; a `transferable`
     entry's own source evidence can still nominate a real product
     (OpenRouter, DeepInfra, LangChain, LangGraph).

RESULT-2 CORRECTION (lead validation on the real run). The first version of
`_prune_lifted_jd_phrase_skills` only handled `resume["skills"]` as a dict
with a `groups` key, and returned early on the OTHER shape the pipeline's own
`draft_resume`/`final_resume` artifacts actually use just as often: a BARE
LIST of group dicts, `[{"title"/"label": ..., "items": [...]}, ...]`. Run
against the real production documents this had zero effect — the guarantee
was inert on the exact artifact it exists to protect. Fixed by reading
through `_named_list` (the same shape-tolerant reader `_skills_depth_candidates`
and the pre-existing lints already trust) and writing the result back in
WHATEVER SHAPE IT WAS RECEIVED IN. Also fixed a salvage-quality gap the same
review caught: "LLM APIs" was salvaging to a bare "LLM", which is the same
defect one word shorter, not a fix — a salvage is now rejected (item dropped
instead) when it folds to a generic category word (LLM, AI, ML, API, cloud,
data); "RAG" stays a valid salvage, since it names one specific technique,
not a category. See the "── B, corrected ──" section below for the tests
this required: list-shape unit coverage plus an end-to-end `complete_run_node`
run on a list-shape draft.

WHAT THIS FILE DOES NOT DO. It does not invoke a real model or claim a live
30-pair production evaluation round — consistent with every other worker task
in this codebase's delegation log, that corpus and its route/model are gated
by `audit/page-conscious-tailoring/validation/README.md` and unavailable to a
worker without a lead-approved cost budget. Every assertion below is a
deterministic call into the fixed functions, or a static string check against
the built prompts — the same style `test_skills_section_shape.py` and
`test_tailoring_editorial_guidance.py` already use for this exact machinery.
"""

from __future__ import annotations

import os
from copy import deepcopy

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.resumes.tailoring.pipeline import (  # noqa: E402
    _is_generic_screening_term,
    _lifted_jd_phrase_salvage,
    _phrase_present,
    _prune_lifted_jd_phrase_skills,
    _prune_unstated_product_skills,
    _skills_depth_candidates,
    _skills_shape_findings,
    complete_run_node,
)
from app.services.resumes.tailoring.prompts.prompts import (  # noqa: E402
    SELECTION_PRIORITY_CONTRACT,
    build_positioning_plan_prompt,
)
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages import findings


# ── The synthetic reproduction fixture ───────────────────────────────────────
#
# A SYNTHETIC CANDIDATE, NEVER THE REAL USER'S RESUME. "Jordan Reyes" is a
# placeholder name; the contact line is a placeholder too. The technical
# content below is an ABRIDGED, restated version of the reported source/JD
# shape — every tool named here is a real, well-known product, but the
# sentences are written for this test, not copied from anyone's application.

SYNTHETIC_NAME = "Jordan Reyes"
SYNTHETIC_CONTACT = "jordan.reyes.demo@example.com"

BASE_RESUME = """
Jordan Reyes
jordan.reyes.demo@example.com

Skills
Python, SQL, FastAPI, Pydantic, pytest
LLM applications: RAG, Embeddings, Vector Search, PostgreSQL with pgvector, Model Routing, Tool Calling
OpenAI, Anthropic, Claude, Gemini
Testing: Integration Testing, Structured Logging
Docker, AWS, Linux, Git, GitHub

Experience
AI Platform Engineer | Example Robotics Co | 2023 - 2025
- Built retrieval-augmented generation services on PostgreSQL with pgvector, serving requests through OpenAI, Anthropic, and Gemini.
- Routed traffic across OpenRouter and DeepInfra to compare latency and cost for the same workload.
- Evaluated agent frameworks including LangChain and LangGraph against a purpose-built tool registry, and documented the trade-offs.
- Built a provider abstraction that allows self-hosted models to serve behind the same interface as hosted APIs.
- Wrote automated pytest coverage and structured logging for the request pipeline.
Backend Engineer | Prior Systems Inc | 2021 - 2023
- Built FastAPI services with Pydantic validation, cutting request errors by 60%.
- Wrote pytest coverage across the request pipeline, raising coverage from 40% to 88%.
- Migrated the deployment to Docker on AWS, reducing provisioning time from a day to an hour.
"""

JOB_DESCRIPTION = """
AI Engineer (Agentic Workflows)

Own prompts, test suites, observability tooling and evaluation harnesses for
production LLM APIs and RAG architecture. Select and integrate an appropriate
agent orchestration framework for multi-step agent workflows. Deploy with
containers (Docker) on cloud infrastructure. Experience with LLM
inference/serving frameworks for self-hosted and open-weight models is
valued. Some client integrations used the WhatsApp Business API for customer
messaging.
"""

#: The exact shipped Skills groups from the reported failure, restated with
#: the synthetic fixture's own vocabulary.
SHIPPED_SKILLS_GROUPS = [
    {"title": "Languages & Backend", "items": ["Python", "SQL", "FastAPI", "Pydantic", "pytest"]},
    {"title": "LLM Applications & Retrieval", "items": [
        "LLM APIs", "RAG Architecture", "Embeddings", "Vector Search", "PostgreSQL with pgvector",
        "Prompts", "Evaluation Harnesses", "Model Routing", "Tool Calling",
        "OpenAI", "Anthropic", "Claude", "Gemini",
    ]},
    {"title": "Testing & Observability", "items": [
        "Test Suites", "Observability Tooling", "Integration Testing", "Structured Logging",
    ]},
    {"title": "Infrastructure & Delivery", "items": [
        "Containers (Docker)", "AWS", "Linux", "Git", "GitHub", "WhatsApp Business API",
    ]},
]


def _shipped_draft() -> dict:
    return {"resume": {
        "name": SYNTHETIC_NAME, "contact": [SYNTHETIC_CONTACT],
        "skills": {"section_title": "Skills", "groups": [
            {"title": g["title"], "items": list(g["items"])} for g in SHIPPED_SKILLS_GROUPS
        ]},
    }}


# ── B. The deterministic cleanup removes/salvages exactly as specified ──────


def test_lifted_jd_phrases_are_removed_or_salvaged_exactly_as_reported():
    draft = _shipped_draft()
    updated, unstated = _prune_unstated_product_skills(draft, BASE_RESUME, None)
    updated, changes = _prune_lifted_jd_phrase_skills(updated, BASE_RESUME, JOB_DESCRIPTION)

    change_map = {c["from"]: c["to"] for c in changes}

    # Bare posting capability phrases with no source-stated product: dropped.
    assert change_map["Prompts"] == ""
    assert change_map["Evaluation Harnesses"] == ""
    assert change_map["Test Suites"] == ""
    assert change_map["Observability Tooling"] == ""

    # A gloss naming a source-stated product: salvage the product.
    assert change_map["Containers (Docker)"] == "Docker"

    # A source-stated named skill as a sub-phrase of the posting's fuller
    # phrase: salvage the sub-phrase, not the posting's wording around it —
    # but ONLY when that sub-phrase is a real named thing, not a bare
    # generic category. "RAG" is a named technique acronym and salvages;
    # "LLM" (from "LLM APIs") is a generic category word and must be
    # dropped outright rather than salvaged (see the dedicated salvage-
    # quality tests below).
    assert change_map["RAG Architecture"] == "RAG"
    assert change_map["LLM APIs"] == ""

    # WhatsApp Business API is a real product but absent from this
    # candidate's source: caught by the pre-existing unstated-product prune,
    # not by the lifted-phrase prune (they are two different defects with
    # two different tests).
    assert "WhatsApp Business API" in unstated

    groups = {g["title"]: g["items"] for g in updated["resume"]["skills"]["groups"]}
    assert "Docker" in groups["Infrastructure & Delivery"]
    assert "WhatsApp Business API" not in groups["Infrastructure & Delivery"]
    assert "Prompts" not in groups["LLM Applications & Retrieval"]
    assert "Evaluation Harnesses" not in groups["LLM Applications & Retrieval"]
    assert "RAG" in groups["LLM Applications & Retrieval"]
    assert "LLM APIs" not in groups["LLM Applications & Retrieval"]
    assert "LLM" not in groups["LLM Applications & Retrieval"], "must not leave a bare generic salvage behind"
    assert "Test Suites" not in groups["Testing & Observability"]
    assert "Observability Tooling" not in groups["Testing & Observability"]


def test_legitimate_source_stated_items_are_never_touched():
    """The items the task explicitly protects: all four appear in the
    source resume's own wording, so they must survive both prune passes
    completely unchanged, never inspected for salvage or removal."""

    draft = _shipped_draft()
    updated, _unstated = _prune_unstated_product_skills(draft, BASE_RESUME, None)
    updated, changes = _prune_lifted_jd_phrase_skills(updated, BASE_RESUME, JOB_DESCRIPTION)

    changed_names = {c["from"] for c in changes}
    for legit in ("Vector Search", "Embeddings", "Model Routing", "Tool Calling"):
        assert legit not in changed_names, f"{legit} must not be touched by the cleanup"

    groups = {g["title"]: g["items"] for g in updated["resume"]["skills"]["groups"]}
    for legit in ("Vector Search", "Embeddings", "Model Routing", "Tool Calling"):
        assert legit in groups["LLM Applications & Retrieval"]

    # Named products that are ALSO posting vocabulary must survive too —
    # "Docker", "AWS", "OpenAI" etc. are real products first.
    for legit in ("OpenAI", "Anthropic", "Claude", "Gemini", "AWS", "Linux", "Git", "GitHub"):
        assert legit not in changed_names


def test_empty_groups_are_dropped_after_cleanup():
    """A group whose every item is a lifted phrase with no salvage must not
    survive as an empty heading."""

    draft = {"resume": {"skills": {"section_title": "Skills", "groups": [
        {"title": "Posting Phrases Only", "items": ["Prompts", "Evaluation Harnesses", "Test Suites"]},
        {"title": "Real Tools", "items": ["Python", "Docker"]},
    ]}}}
    source = "Built services with Python and deployed them with Docker."
    jd = "Own prompts, evaluation harnesses and test suites for production systems."

    updated, changes = _prune_lifted_jd_phrase_skills(draft, source, jd)
    titles = [g["title"] for g in updated["resume"]["skills"]["groups"]]
    assert "Posting Phrases Only" not in titles
    assert "Real Tools" in titles
    assert len(changes) == 3


def test_cleanup_is_a_no_op_when_nothing_is_lifted():
    draft = {"resume": {"skills": {"section_title": "Skills", "groups": [
        {"title": "Backend", "items": ["Python", "FastAPI", "PostgreSQL"]},
    ]}}}
    source = "Built services with Python, FastAPI and PostgreSQL."
    jd = "Looking for Python, FastAPI and PostgreSQL experience."

    updated, changes = _prune_lifted_jd_phrase_skills(draft, source, jd)
    assert changes == []
    assert updated is draft


def test_plural_singular_tolerance_matches_the_source():
    """An item stated in the source as a singular (or plural) must not be
    flagged merely because the JD or the item uses the other form."""

    assert _phrase_present("test suite", "This source states a test suites framework.") is True
    assert _phrase_present("Evaluation Harnesses", "Built one evaluation harness from scratch.") is True
    assert _phrase_present("Prompts", "Wrote a single production prompt template.") is True


def test_the_lint_wording_no_longer_suggests_title_casing():
    """Before the fix, the lifted-phrase finding told the polisher to
    'title-case these ... or drop them' — which is how items got
    title-cased instead of removed and then slipped past the capability
    check. The finding must now say remove/replace, never title-case."""

    resume = {
        "skills": {"groups": [
            {"title": "LLM Applications", "items": ["Python", "prompt engineering skills", "PostgreSQL"]},
        ]},
        "experience": [], "projects": {"items": []}, "certifications": [],
    }
    findings = _skills_shape_findings(resume)
    joined = " ".join(findings)
    assert "prompt engineering skills" in joined
    assert "title-case" not in joined.lower()
    assert "remove the item" in joined.lower() or "replace it" in joined.lower()


# ── C. _skills_depth_candidates: generic terms don't license a JD-wide scan ─


def test_generic_screening_term_does_not_nominate_an_unrelated_product():
    assert _is_generic_screening_term("APIs") is True
    assert _is_generic_screening_term("apis") is True
    assert _is_generic_screening_term("Tools") is True
    assert _is_generic_screening_term("Spark") is False
    assert _is_generic_screening_term("LLM APIs") is False, "a specific multi-word term stays specific"

    draft = {"resume": {"skills": {"groups": [
        {"title": "Backend", "items": ["Python", "FastAPI"]},
    ]}}}
    source = BASE_RESUME + "\nThis candidate never mentions WhatsApp anywhere."
    jd = JOB_DESCRIPTION
    plan = {"term_map": [
        {"term": "APIs", "support": "direct", "placement": "skills",
         "source_evidence": "OpenAI, Anthropic, Gemini APIs"},
    ]}
    candidates = _skills_depth_candidates(draft, source, jd, plan)
    assert not any("whatsapp" in c.lower() for c in candidates)


def test_a_specific_direct_term_still_opens_the_scan():
    """The gate must not become blanket-restrictive: a genuinely specific
    direct term (not in the generic set) still lets a real, source-stated,
    JD-relevant product be nominated."""

    draft = {"resume": {"skills": {"groups": [
        {"title": "Backend", "items": ["Python"]},
    ]}}}
    source = "Python, FastAPI, PostgreSQL with pgvector for retrieval."
    jd = "We use FastAPI and PostgreSQL with pgvector for retrieval-heavy services."
    plan = {"term_map": [
        {"term": "FastAPI", "support": "direct", "placement": "skills", "source_evidence": "FastAPI"},
    ]}
    candidates = _skills_depth_candidates(draft, source, jd, plan)
    assert "FastAPI" in candidates


def test_transferable_entries_nominate_their_own_named_products():
    """OpenRouter and DeepInfra: the exact products the task reports as
    missing. Their evidence sits on `transferable` entries (the model was
    evaluated/abstracted-over rather than claimed as a direct JD match),
    and a transferable entry's own source evidence must still be able to
    nominate a real, source-stated product."""

    draft = {"resume": {"skills": {"groups": [
        {"title": "LLM Applications", "items": ["Python", "OpenAI"]},
    ]}}}
    plan = {"term_map": [
        {"term": "agent orchestration framework", "support": "transferable", "placement": "skills",
         "source_evidence": "Evaluated agent frameworks including LangChain and LangGraph against a "
                             "purpose-built tool registry, and documented the trade-offs."},
        {"term": "LLM inference/serving frameworks", "support": "transferable", "placement": "skills",
         "source_evidence": "Routed traffic across OpenRouter and DeepInfra to compare latency and cost."},
    ]}
    candidates = _skills_depth_candidates(draft, BASE_RESUME, JOB_DESCRIPTION, plan)
    assert "OpenRouter" in candidates
    assert "DeepInfra" in candidates
    assert "LangChain" in candidates
    assert "LangGraph" in candidates


def test_no_plan_fallback_keeps_the_prior_unconditional_scan():
    """Without a supplied positioning_plan (no term_map to judge genericity
    against), the JD-wide scan stays unconditional exactly as it was before
    this fix — the base_resume gate is still what keeps an unstated
    product off the page in that path. This pins the fallback so a future
    change to the gating condition cannot silently regress it."""

    draft = {"resume": {"skills": {"groups": [
        {"title": "Backend", "items": ["Python"]},
    ]}}}
    source = "Python, FastAPI. Built services with FastAPI."
    jd = "Looking for a FastAPI developer."
    candidates = _skills_depth_candidates(draft, source, jd, None)
    assert "FastAPI" in candidates


# ── A. The planner prompt states the new print_as and transferable rules ───


def test_the_planner_prompt_requires_a_source_named_thing_for_skills_placement():
    prefix, _suffix = build_positioning_plan_prompt(BASE_RESUME, {}, page_budget=1)

    assert "`skills` IS FOR NAMED THINGS ONLY" in prefix
    assert "STATED IN THE ORIGINAL'S OWN WORDING" in prefix
    assert '"Prompts"' in prefix and '"Test Suites"' in prefix and '"Observability Tooling"' in prefix
    assert '"Evaluation Harnesses"' in prefix and '"RAG Architecture"' in prefix
    assert "THE TEST IS NOT WHETHER THE PHRASE SOUNDS LIKE A TOOL, IT IS WHETHER THE ORIGINAL NAMES ONE" in prefix


def test_the_planner_prompt_requires_transferable_not_unsupported_for_adjacent_evidence():
    prefix, _suffix = build_positioning_plan_prompt(BASE_RESUME, {}, page_budget=1)

    assert "ADJACENT SOURCE EVIDENCE IS `transferable`, NEVER `unsupported`" in prefix
    assert "evaluating, comparing, prototyping, or building an abstraction" in prefix
    assert "LangChain and LangGraph" in prefix
    assert "self-hosted models" in prefix
    # The rule is stated on the CONTRACT, so every builder of the planner
    # prompt carries it, not just one call site.
    assert "ADJACENT SOURCE EVIDENCE IS `transferable`, NEVER `unsupported`" in SELECTION_PRIORITY_CONTRACT \
        or "ADJACENT SOURCE EVIDENCE IS `transferable`, NEVER `unsupported`" in prefix


def test_the_reported_scenario_examples_appear_verbatim_in_the_contract():
    """The exact production failures are named, not just described
    abstractly, so the concrete case is stated to the model."""

    prefix, _suffix = build_positioning_plan_prompt(BASE_RESUME, {}, page_budget=1)
    assert "agent orchestration framework" in prefix
    assert "LLM inference/serving frameworks" in prefix
    assert "provider abstraction that allows self-hosted models" in prefix


# ── B, corrected: the LIST shape production documents actually use ─────────
#
# `resume["skills"]` ships as EITHER `{"section_title": ..., "groups": [...]}`
# OR a bare `[{"title"/"label": ..., "items": [...]}, ...]` list — the second
# is what run 4648b28c's real draft_resume/final_resume artifacts carried,
# and the first version of `_prune_lifted_jd_phrase_skills` silently no-opped
# on it. Every test below uses the LIST shape specifically.


LIST_SHAPE_GROUPS = [
    {"label": "Languages & Backend", "items": ["Python", "SQL", "FastAPI", "Pydantic", "pytest"]},
    {"label": "LLM Applications & Retrieval", "items": [
        "LLM APIs", "RAG Architecture", "Embeddings", "Vector Search", "PostgreSQL with pgvector",
        "Prompts", "Evaluation Harnesses", "Model Routing", "Tool Calling",
        "OpenAI", "Anthropic", "Claude", "Gemini",
    ]},
    {"label": "Testing & Observability", "items": [
        "Test Suites", "Observability Tooling", "Integration Testing", "Structured Logging",
    ]},
    {"label": "Infrastructure & Delivery", "items": [
        "Containers (Docker)", "AWS", "Linux", "Git", "GitHub", "WhatsApp Business API",
    ]},
]


def _shipped_draft_list_shape() -> dict:
    """The same reported shipped Skills content, in the LIST shape the real
    pipeline artifacts actually use — `resume["skills"]` is the list itself,
    not a dict wrapping it."""

    return {"resume": {
        "name": SYNTHETIC_NAME, "contact": [SYNTHETIC_CONTACT],
        "skills": [dict(g, items=list(g["items"])) for g in LIST_SHAPE_GROUPS],
    }}


def test_list_shape_skills_are_read_and_written_back_as_a_list():
    """THE EXACT BUG THE LEAD FOUND: a first version of this function
    returned the draft UNCHANGED whenever `skills` was a bare list rather
    than a dict, because it only checked `isinstance(skills, dict)`. This
    pins both halves of the fix — the shape is read via `_named_list`
    (list-tolerant), and it is written back as a LIST, not silently
    upgraded to the dict shape."""

    draft = _shipped_draft_list_shape()
    updated, changes = _prune_lifted_jd_phrase_skills(draft, BASE_RESUME, JOB_DESCRIPTION)

    assert changes, "the deterministic cleanup must actually fire on the list shape"
    assert isinstance(updated["resume"]["skills"], list), (
        "the result must stay a list — writing back a dict here is what made "
        "the guarantee silently inert on the real production artifact shape"
    )

    change_map = {c["from"]: c["to"] for c in changes}
    assert change_map["Prompts"] == ""
    assert change_map["Evaluation Harnesses"] == ""
    assert change_map["Test Suites"] == ""
    assert change_map["Observability Tooling"] == ""
    assert change_map["Containers (Docker)"] == "Docker"
    assert change_map["RAG Architecture"] == "RAG"

    groups = {g["label"]: g["items"] for g in updated["resume"]["skills"]}
    assert "Docker" in groups["Infrastructure & Delivery"]
    assert "Prompts" not in groups["LLM Applications & Retrieval"]
    assert "RAG" in groups["LLM Applications & Retrieval"]
    # The legitimate items are untouched in the list shape exactly as they
    # are in the dict shape.
    for legit in ("Vector Search", "Embeddings", "Model Routing", "Tool Calling"):
        assert legit in groups["LLM Applications & Retrieval"]


def test_list_shape_skills_dict_shape_produces_the_identical_result():
    """The two shapes must produce the SAME decisions — this is a reader
    difference, not a behavior difference. Rebuild the same content in the
    dict shape and compare the set of changes."""

    list_draft = _shipped_draft_list_shape()
    dict_draft = {"resume": {
        "name": SYNTHETIC_NAME, "contact": [SYNTHETIC_CONTACT],
        "skills": {"section_title": "Skills", "groups": [
            {"title": g["label"], "items": list(g["items"])} for g in LIST_SHAPE_GROUPS
        ]},
    }}

    _list_updated, list_changes = _prune_lifted_jd_phrase_skills(list_draft, BASE_RESUME, JOB_DESCRIPTION)
    _dict_updated, dict_changes = _prune_lifted_jd_phrase_skills(dict_draft, BASE_RESUME, JOB_DESCRIPTION)

    assert {(c["from"], c["to"]) for c in list_changes} == {(c["from"], c["to"]) for c in dict_changes}


def test_skills_depth_candidates_accepts_the_list_shape():
    """`_skills_depth_candidates` (Fix C) already read `skills` through
    `_named_list`; pinned here explicitly against the list shape so a
    future refactor cannot silently reintroduce a dict-only assumption."""

    draft = {"resume": {"skills": [
        {"label": "LLM Applications", "items": ["Python", "OpenAI"]},
    ]}}
    plan = {"term_map": [
        {"term": "LLM inference/serving frameworks", "support": "transferable", "placement": "skills",
         "source_evidence": "Routed traffic across OpenRouter and DeepInfra to compare latency and cost."},
    ]}
    candidates = _skills_depth_candidates(draft, BASE_RESUME, JOB_DESCRIPTION, plan)
    assert "OpenRouter" in candidates
    assert "DeepInfra" in candidates


def test_skills_shape_findings_accepts_the_list_shape():
    """The pre-existing lint already used `_named_list`; pinned here so the
    list shape is exercised by this file too, alongside the dict-shape
    coverage in `test_skills_section_shape.py`."""

    resume = {
        "skills": [{"label": "LLM Applications", "items": ["Python", "prompt engineering skills", "PostgreSQL"]}],
        "experience": [], "projects": {"items": []}, "certifications": [],
    }
    findings = _skills_shape_findings(resume)
    joined = " ".join(findings)
    assert "prompt engineering skills" in joined
    assert "title-case" not in joined.lower()


# ── Salvage quality: never salvage to a bare generic category word ─────────


def test_llm_apis_drops_instead_of_salvaging_to_the_bare_word_llm():
    """`_lifted_jd_phrase_salvage` itself still returns "LLM" for "LLM APIs"
    (it correctly finds the gazetteer fragment) — the QUALITY gate belongs to
    the caller, `_prune_lifted_jd_phrase_skills`, which must reject a salvage
    that folds to a generic category and drop the item outright instead."""

    salvage = _lifted_jd_phrase_salvage("LLM APIs", BASE_RESUME)
    assert salvage == "LLM"
    assert _is_generic_screening_term(salvage)

    draft = {"resume": {"skills": [
        {"label": "LLM Applications", "items": ["LLM APIs", "OpenAI"]},
    ]}}
    updated, changes = _prune_lifted_jd_phrase_skills(draft, BASE_RESUME, JOB_DESCRIPTION)
    change_map = {c["from"]: c["to"] for c in changes}
    assert change_map["LLM APIs"] == "", "must drop, not salvage to the bare category word LLM"
    items = updated["resume"]["skills"][0]["items"]
    assert "LLM" not in items
    assert "LLM APIs" not in items


def test_rag_architecture_still_salvages_to_rag_a_real_technique_not_a_category():
    """The contrast case: RAG is a named technique acronym, not a generic
    category, so it remains a valid salvage."""

    salvage = _lifted_jd_phrase_salvage("RAG Architecture", BASE_RESUME)
    assert salvage == "RAG"
    assert not _is_generic_screening_term(salvage)


def test_other_generic_category_words_are_recognized():
    for word in ("LLM", "AI", "ML", "API", "APIs", "cloud", "data"):
        assert _is_generic_screening_term(word), f"{word!r} should be treated as a generic category"
    for word in ("RAG", "AWS", "Docker", "FastAPI", "PostgreSQL"):
        assert not _is_generic_screening_term(word), f"{word!r} must not be treated as generic"


# ── End-to-end: complete_run_node on a LIST-shape draft ─────────────────────
#
# This is the exact artifact shape the lead validated against and found
# broken: `draft_resume`/`final_resume` with `resume["skills"]` as a bare
# list. The node must run the deterministic cleanup on it without error and
# actually apply the pruning, exactly as it already does for the dict shape
# in `test_complete_run_node.py::test_the_node_removes_unstated_products_without_literal_jd_pruning`.


class _HygieneRuntime:
    """Enough of WorkflowRuntime for complete_run_node to finish, recording
    what it did — mirrors `test_complete_run_node.py::_Runtime`."""

    run_id = "test-run-skills-hygiene"
    shape = resume_shape.default_shape()
    risk_notes = ""
    degraded: list = []

    def __init__(self):
        self.events: list = []
        self.artifacts: dict = {}
        self.latex = ""
        self.saved: dict = {}
        self.calls: list = []

    def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
        self.calls.append((agent, stable_prefix, variable_suffix))
        return None

    def event(self, *args, **kwargs):
        self.events.append(args)

    def artifact(self, name, data, kind="json"):
        self.artifacts[name] = data
        return data

    def save_resume_latex(self, latex):
        self.latex = latex

    def update_run(self, **kwargs):
        self.saved.update(kwargs)


_HYGIENE_PROOF_BULLETS = [
    "Built retrieval-augmented generation services on PostgreSQL with pgvector, serving requests through OpenAI, Anthropic, and Gemini for 40,000 monthly queries.",
    "Routed traffic across OpenRouter and DeepInfra, cutting median latency from 850ms to 310ms across three model providers.",
    "Evaluated agent frameworks including LangChain and LangGraph against a purpose-built tool registry, cutting integration time from 3 weeks to 4 days.",
    "Built a provider abstraction that allows self-hosted models to serve behind the same interface as hosted APIs, covering 6 open-weight models.",
    "Wrote automated pytest coverage and structured logging for the request pipeline, catching 14 regressions before release.",
]


def _hygiene_document() -> dict:
    """A one-page-filling document whose Skills section is the LIST shape
    and carries the exact reported lifted-phrase items, so
    `complete_run_node`'s deterministic cleanup has real work to do."""

    return {"resume": {
        "name": SYNTHETIC_NAME, "contact": [SYNTHETIC_CONTACT],
        "summary": (
            "AI platform engineer building retrieval-augmented generation services and evaluating "
            "agent orchestration frameworks for production LLM workloads."
        ),
        "skills": [dict(g, items=list(g["items"])) for g in LIST_SHAPE_GROUPS],
        "experience": [
            {"title": "AI Platform Engineer", "company": "Example Robotics Co", "location": "Remote",
             "dates": "2023 - 2025", "bullets": deepcopy(_HYGIENE_PROOF_BULLETS)},
            {"title": "Backend Engineer", "company": "Prior Systems Inc", "location": "Remote",
             "dates": "2021 - 2023", "bullets": [
                "Built FastAPI services with Pydantic validation, cutting request errors by 60%.",
                "Wrote pytest coverage across the request pipeline, raising coverage from 40% to 88%.",
                "Migrated the deployment to Docker on AWS, reducing provisioning time from a day to an hour.",
            ]},
        ],
        "projects": {"section_title": "Projects", "items": [
            {"name": "Internal Eval Harness", "bullets": [
                "Compared retrieval accuracy across five embedding models over 500 labeled queries.",
                "Automated a nightly regression suite that caught 9 quality drops before release.",
            ]},
        ]},
        "education": [{"degree": "B.Sc. Computer Science", "school": "Fictional Institute of Technology", "dates": "2016 - 2020"}],
        "certifications": [],
        "extra_sections": [],
        "section_order": ["summary", "skills", "experience", "projects", "education"],
    }}


def _hygiene_state() -> dict:
    runtime = _HygieneRuntime()
    runtime.shape = resume_shape.default_shape()
    return {
        "runtime": runtime,
        "base_resume": BASE_RESUME,
        "job_description": JOB_DESCRIPTION,
        "draft_resume": _hygiene_document(),
        "job_analysis": {"role_title": "AI Engineer"},
        "job_intent": {"primary_function": "build and evaluate LLM agent workflows"},
        "positioning_plan": {"term_map": [
            {"term": "agent orchestration framework", "support": "transferable", "placement": "skills",
             "source_evidence": "Evaluated agent frameworks including LangChain and LangGraph against a "
                                 "purpose-built tool registry."},
            {"term": "LLM inference/serving frameworks", "support": "transferable", "placement": "skills",
             "source_evidence": "Routed traffic across OpenRouter and DeepInfra."},
        ]},
        "positioning_audit": {"pass": True},
    }


def test_complete_run_node_prunes_lifted_phrases_from_a_list_shape_draft():
    """END-TO-END, THE EXACT ARTIFACT SHAPE THE LEAD VALIDATED AGAINST. Runs
    the real `complete_run_node` on a draft whose `resume["skills"]` is a
    bare list carrying the reported shipped items, and asserts the
    deterministic cleanup actually fires: the lifted phrases are gone from
    the SHIPPED resume, the salvaged names are present, and the artifact/
    event the fix records are both there."""

    state = _hygiene_state()
    result = complete_run_node(state)
    shipped_skills = result["final_resume"]["resume"]["skills"]

    assert isinstance(shipped_skills, list), "the shipped shape must still be a list"
    shipped_items = [item for group in shipped_skills for item in group["items"]]

    for lifted in ("Prompts", "Evaluation Harnesses", "Test Suites", "Observability Tooling"):
        assert lifted not in shipped_items, f"{lifted!r} must not survive to the shipped resume"
    assert "LLM APIs" not in shipped_items
    assert "LLM" not in shipped_items, "must not salvage to the bare generic word LLM"

    assert "Docker" in shipped_items
    assert "RAG" in shipped_items

    # The pruning event and artifact this fix is required to record.
    runtime = state["runtime"]
    assert "skills_lifted_phrase_prune" in runtime.artifacts
    recorded_changes = runtime.artifacts["skills_lifted_phrase_prune"]["changes"]
    assert any(c["from"] == "Prompts" for c in recorded_changes)
    assert any(event[0] == "complete_run" and "Skills:" in str(event[2]) for event in runtime.events)
