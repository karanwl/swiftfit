"""Token-saving transport for agent-driven (MCP) tailoring.

Each stage after the first replaces text the assistant was already sent in
this run with an [[UNCHANGED ...]] reference. These tests hold the two promises
that make that safe: the reference is lossless (expanding every marker with
the earlier text it names reproduces the graph's canonical prompt exactly),
and changed text is never referenced. A realistic run is driven through real
OAuth + MCP JSON-RPC, and its total payload is held to a budget.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.models.tables import ExternalTailoringStep
from app.services.resumes.tailoring.rendering.docx_render import render_resume_text
from app.services.resumes.tailoring.prompts.prompts import CORE_TAILORING_RULES
from app.services.integrations import external_transport as T
from tests.test_assistant_connector import _connect, _rpc
from tests.test_external_tailoring import _job, _save_resume
from tests.test_simple_tailoring_pipeline import AUDIT_PASS, JOB_INTENT, POSITIONING_PLAN
from app.services.resumes.tailoring.stages import layout

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "tailored_resume_two_pages.json").read_text())
MARKER = re.compile(r"\[\[UNCHANGED [^\]]*?\(block ([0-9a-f]{12}), \d+ chars\)[^\]]*\]\]")

JD = """Operations Analyst — Distribution & Logistics

About the role
We are hiring an Operations Analyst to join our distribution team in Toronto. You will turn operational
data into decisions: building the reporting our warehouse and fleet leads rely on every morning,
finding the bottlenecks in routing and fulfilment, and carrying process changes from an idea through
testing and rollout. You will partner with operations managers, dispatch, customer service and finance.

What you will do
- Own daily and weekly operational reporting for fulfilment, delivery performance and inventory accuracy.
- Automate recurring reports and data pulls so the team spends its time on decisions, not compilation.
- Analyze routing, dispatch and delivery data to reduce travel distance, late deliveries and cost per stop.
- Gather requirements from operations stakeholders and translate them into tools, dashboards and SOPs.
- Run root-cause analysis on service failures, stock discrepancies and recurring customer complaints.
- Test process and system changes with users, document results and support rollout and training.
- Build and maintain KPI dashboards in Excel and Power BI; keep definitions consistent across teams.
- Support month-end reporting with finance and reconcile operational figures against the ledger.
- Identify continuous-improvement opportunities and present recommendations to leadership.

What you bring
- 2+ years in operations, logistics, supply chain or business analysis.
- Advanced Excel (pivot tables, lookups, Power Query); experience with Power BI or Tableau.
- Working SQL; Python or VBA for automation is a strong asset.
- Experience with routing, dispatch, WMS or ERP systems.
- Clear written communication and comfort presenting findings to non-technical stakeholders.
- A degree or diploma in business, supply chain, engineering, computer science or a related field.
"""

#: Measured before this transport existed, for this exact run: 355,924
#: characters of tailoring tool results (9 stages + the final result). The
#: budget holds the reduction so a later prompt or envelope change cannot
#: silently bring the repetition back.
BASELINE_CHARS = 355_924
#: Was 180,000. Raised when the base resume stopped being referenced (it is
#: now resent whole to every stage that writes from it, ~23k characters on
#: this run, measured at 203,044): thin agentic drafts on 2026-10-17 traced to
#: the assistant no longer holding the source it was tailoring.
BUDGET_CHARS = 210_000

# ── Unit: the reference is lossless, and only ever names unchanged text ──────

BLOCKS = [("the SwiftFit tailoring rulebook", CORE_TAILORING_RULES)]
LONG_JSON = json.dumps({"plan": "x" * 600}, separators=(",", ":"))

def _expand(rendered: str, texts: dict[str, str]) -> str:
    return MARKER.sub(lambda m: texts[m.group(1)], rendered)

def test_a_reference_expands_back_to_the_exact_prompt():
    first = f"Rules:\n{CORE_TAILORING_RULES}\nplan:\n{LONG_JSON}\nwrite stage one"
    second = f"Rules:\n{CORE_TAILORING_RULES}\nplan:\n{LONG_JSON}\npolish stage two"
    sent = T.record_prompt({}, first, BLOCKS, 1, "writer")
    rendered = T.render(second, BLOCKS, sent, 2)

    assert CORE_TAILORING_RULES not in rendered and LONG_JSON not in rendered
    assert rendered.endswith("polish stage two"), "stage-specific text is always sent"
    texts = {T.segment_id(t): t for _, t, _ in T.segments(first, BLOCKS)}
    assert _expand(rendered, texts) == second

def test_changed_or_short_text_is_sent_in_full():
    changed = LONG_JSON.replace("x", "y", 1)
    sent = T.record_prompt({}, f"plan:\n{LONG_JSON}\nshort line", [], 1, "writer")
    rendered = T.render(f"plan:\n{changed}\nshort line", [], sent, 2)
    assert changed in rendered and "UNCHANGED" not in rendered

def test_a_stage_never_references_itself():
    prompt = f"plan:\n{LONG_JSON}"
    sent = T.record_prompt({}, prompt, [], 3, "writer")
    assert T.render(prompt, [], sent, 3) == prompt

def test_the_base_resume_and_its_lines_are_never_referenced():
    resume = "Jane Doe\n" + ("- " + "Built a thing that did something measurable " * 12 + "\n") * 3
    blocks = [(T.BASE_RESUME_LABEL, resume), *BLOCKS]
    first = f"Rules:\n{CORE_TAILORING_RULES}\noriginal_resume:\n{resume}\nstage one"
    second = f"Rules:\n{CORE_TAILORING_RULES}\noriginal_resume:\n{resume}\nstage two"
    sent = T.record_prompt({}, first, blocks, 1, "writer")
    rendered = T.render(second, blocks, sent, 2)
    assert resume in rendered, "the source resume is always delivered whole"
    assert CORE_TAILORING_RULES not in rendered, "other blocks still dedupe"
    texts = {T.segment_id(t): t for _, t, _ in T.segments(first, blocks)}
    assert _expand(rendered, texts) == second

def test_the_assistants_own_answer_is_referenced_when_embedded_unchanged():
    answer = {"resume": {"summary": "s" * 500}}
    sent = T.record_answer({}, answer, 2, "writer")
    prompt = f"draft_resume:\n{T.answer_text(answer)}\npolish it"
    rendered = T.render(prompt, [], sent, 3)
    assert "your own answer" in rendered and T.answer_text(answer) not in rendered

# ── Integration: a realistic run through real OAuth + MCP ────────────────────

@pytest.fixture
def connector(monkeypatch):
    monkeypatch.setattr(get_settings(), "allow_assistant_connector", True)

def _tool(client, access, name, **arguments):
    result = _rpc(client, access, "tools/call", {"name": name, "arguments": arguments})["result"]
    assert not result.get("isError"), result
    assert "structuredContent" not in result, "tailoring results are text-only"
    [content] = result["content"]
    return json.loads(content["text"]), content["text"]

def _canonical_prompt(db_sessions, run_id: str) -> str:
    with db_sessions() as db:
        return str(db.get(ExternalTailoringStep, run_id).request.get("prompt") or "")

def _drive(client, access, db_sessions, job_id, blocks, *, resume_at: int | None = None):
    """Answer every stage; return each delivered result and the canonical prompts."""
    answers = {"job_intent_analyzer": JOB_INTENT, "resume_positioning_planner": POSITIONING_PLAN,
               "resume_positioning_auditor": AUDIT_PASS}
    state, raw = _tool(client, access, "start_agent_tailoring", job_id=job_id)
    deliveries = [("start", state, raw)]
    seen_texts: dict[str, str] = {}      # segment id -> text, as the assistant has it
    while state.get("status") == "waiting_for_agent":
        assert len(deliveries) < 30
        stage = state["current_stage"]
        canonical = _canonical_prompt(db_sessions, state["run_id"])
        delivered = stage["request"]["prompt"]
        # LOSSLESS: every marker names text the assistant already has, and
        # expanding them reproduces the graph's canonical prompt exactly.
        assert _expand(delivered, seen_texts) == canonical, stage["agent"]
        for sid, text, _label in T.segments(canonical, blocks):
            seen_texts[sid] = text
        if resume_at is not None and len(deliveries) == resume_at:
            # A resumption read (e.g. a new conversation) forgets everything
            # earlier and returns the stage whole.
            state, raw = _tool(client, access, "get_agent_tailoring_stage", run_id=state["run_id"])
            deliveries.append(("get", state, raw))
            assert "UNCHANGED" not in state["current_stage"]["request"]["prompt"]
            seen_texts = {sid: t for sid, t, _ in T.segments(canonical, blocks)}
            resume_at = None
            continue
        answer = copy.deepcopy(answers.get(stage["agent"], FIXTURE))
        seen_texts[T.segment_id(T.answer_text(answer))] = T.answer_text(answer)
        state, raw = _tool(client, access, "submit_agent_tailoring_stage",
                           run_id=state["run_id"], version=stage["version"], output=answer)
        deliveries.append(("submit", state, raw))
    return deliveries

@pytest.fixture
def realistic_run(client, connector, register, db_sessions, monkeypatch):
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    monkeypatch.setattr(pipeline, "SessionLocal", db_sessions)
    monkeypatch.setattr(layout, "SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.integrations.external_tailoring.SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.career_tools.SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.profile.career_profile.SessionLocal", db_sessions)
    monkeypatch.setattr("app.services.applications.tailoring.SessionLocal", db_sessions)
    monkeypatch.setattr(pipeline, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("backend inference")))
    monkeypatch.setattr(layout, "generate_text", lambda **kw: (_ for _ in ()).throw(AssertionError("backend inference")))
    owner, user_id = register("transport@example.com")
    base = render_resume_text(FIXTURE["resume"])
    _save_resume(db_sessions, user_id, base)
    job_id = _job(db_sessions, user_id, title="Operations Analyst", description=JD)
    access = _connect(client, owner)["access_token"]
    blocks = T.known_blocks({"base_resume": base, "job_description": JD})
    return client, access, db_sessions, job_id, base, blocks

def test_a_realistic_run_is_lossless_compact_and_within_budget(realistic_run):
    client, access, db_sessions, job_id, base, blocks = realistic_run
    deliveries = _drive(client, access, db_sessions, job_id, blocks)
    final = deliveries[-1][1]
    assert final["status"] == "completed" and final["pdf_url"]

    texts = [raw for _, _, raw in deliveries]
    assert all("\n" not in raw for raw in texts), "compact JSON: no indentation or line breaks"
    stages = [s for _, s, _ in deliveries if s.get("status") == "waiting_for_agent"]
    assert "stage_map" in stages[0] and all("stage_map" not in s for s in stages[1:])
    assert all("output_schema" not in s["current_stage"]["request"] for s in stages)

    prompts = [s["current_stage"]["request"]["prompt"] for s in stages]
    # The rulebook is never sent whole more than once. (Its long paragraphs
    # also appear in the planner prompt, so even its first appearance may
    # reference those paragraphs line by line — losslessly, as `_drive` checks.)
    assert sum(p.count(CORE_TAILORING_RULES) for p in prompts) <= 1
    assert sum(p.count("UNCHANGED the SwiftFit tailoring rulebook") for p in prompts) >= 2
    # THE BASE RESUME IS NEVER A MARKER: every stage that embeds it writes from
    # it, so it is delivered whole each time (see `ALWAYS_FULL_LABELS`).
    assert not any(f"UNCHANGED {T.BASE_RESUME_LABEL}" in p for p in prompts)
    assert sum(p.count(base.strip()) for p in prompts) >= 2, "resume sent to every stage that embeds it"

    total = sum(len(raw) for raw in texts)
    assert total <= BUDGET_CHARS, f"tailoring payload grew to {total:,} chars (budget {BUDGET_CHARS:,})"
    assert total <= BASELINE_CHARS * 0.6

def test_after_a_resumption_read_only_what_it_delivered_is_referenced(realistic_run):
    client, access, db_sessions, job_id, _base, blocks = realistic_run
    # Resume in a "new conversation" at the polisher-sized middle of the run;
    # `_drive` itself proves every later marker names text from the full read
    # or later, never from before it.
    deliveries = _drive(client, access, db_sessions, job_id, blocks, resume_at=4)
    assert [kind for kind, _, _ in deliveries].count("get") == 1
    assert deliveries[-1][1]["status"] == "completed"
