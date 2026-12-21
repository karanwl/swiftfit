"""The page count is a CEILING; five bullets per role is the allocation.

THE RUN THAT PROMPTED THIS, 2026-09-17: a two-page account with a three-role
history shipped 10/9/7 bullets at 1.97 pages. Every stage chose the page over
the aim, because every stage was told to:

- the writer's contract said "aim for 2 pages, filled to 95-99% ... a real
  target and not a suggestion" and called five "guides, not entitlements",
  so it drafted 8/8/6;
- the lint's cut budget was priced against the page alone, so every "cut the
  N that add least" carried "this is a REALLOCATION and not a cut: every line
  freed here has to be spent", and the one finding that said "cut to 5" was
  unranked and fell below the polisher's cap - the polisher ADDED two;
- the fill pass was routed on the page being short, told the gap was ten
  bullets, and added two more to a role already at eight; the accept gate
  counted pages, density and growth, never a role.

Owner's rule, 2026-09-18: "even if it's 1.3 pages, that's fine. I don't want
extra content just for the sake of it."
"""

from __future__ import annotations

from copy import deepcopy

from app.services.resumes.tailoring.pipeline import (
    _cut_budget,
    _trim_fill_to_aim,
    lint_draft_resume,
    needs_fill,
    prioritize_findings,
    resume_filler_node,
)
from app.services.resumes.tailoring.prompts.prompts import polish_length_contract
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages import findings

TWO_PAGES = {**resume_shape.default_shape(), "mode": "auto", "max_pages": 2}

PROOF = [
    "Automated daily reporting that previously took 45 minutes of manual work each day.",
    "Built a hybrid retrieval pipeline across 1.96 million postings with pgvector and LLM reranking.",
    "Piloted the tool with one manager before expanding the rollout to nine coordinators.",
    "Cut close from 6 days to 2 by rebuilding the reconciliation in Power Automate.",
    "Resolved 2-3 API and data-validation issues per week across the internal applications.",
]
DUTIES = [
    "Gathered requirements from operations users and management for internal tools.",
    "Participated in iterative development and refinement of internal tools.",
    "Documented routing, planning and reporting workflows for future maintenance.",
    "Developed and maintained Python backend functionality for internal applications.",
    "Translated business requirements into backend workflows and validation logic.",
    "Wrote SQL queries to retrieve, validate and prepare data for reporting.",
    "Used Git and GitHub for source control, change management and code reviews.",
    "Created technical documentation for application features and REST APIs.",
    "Worked on application deployment, database infrastructure and containerization.",
    "Supported the wider operations team with ad hoc requests and questions.",
]


def _roles_at(counts: list[int], *, proof_each: int = 1) -> dict:
    """Three roles carrying the given counts, one proof bullet each by default -
    the evidence profile of the real run (7 of 32)."""
    roles = []
    for i, n in enumerate(counts):
        bullets = [f"{PROOF[i]}"] * min(proof_each, n)
        bullets += [f"{DUTIES[(i * 4 + j) % len(DUTIES)]} ({i}.{j})" for j in range(n - len(bullets))]
        roles.append({
            "title": f"Engineer {i}", "company": f"Employer {i}", "location": "Toronto, ON",
            "dates": f"20{20 + i} - 20{21 + i}", "bullets": bullets,
        })
    return {"resume": {
        "name": "A", "contact": ["a@example.com"], "summary": "Software developer.",
        "experience": roles, "projects": {"section_title": "", "items": []},
        "education": [], "certifications": [], "extra_sections": [],
        "section_order": ["summary", "experience"],
    }}


class _Runtime:
    run_id = "test-run"
    shape = TWO_PAGES
    risk_notes = ""

    def __init__(self, reply=None):
        self._reply = reply
        self.calls: list = []
        self.artifacts: dict = {}
        self.events: list = []

    def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
        self.calls.append((agent, stable_prefix, variable_suffix))
        return deepcopy(self._reply)

    def artifact(self, name, data, kind="json"):
        self.artifacts[name] = data
        return data

    def event(self, *args, **kwargs):
        self.events.append(args)


def _state(draft, reply=None):
    return {
        "runtime": _Runtime(reply),
        "base_resume": "the original resume, with more bullets than the draft kept",
        "job_description": "a posting",
        "draft_resume": draft,
    }


# ── Routing: the page being short is not, by itself, a reason to fill ────────

def test_a_two_page_account_with_every_role_over_the_aim_gets_no_fill_pass():
    state = _state(_roles_at([8, 9, 7]))
    assert needs_fill(state) == "complete_run"
    said = " ".join(str(e) for e in state["runtime"].events)
    assert "at or over its 5-bullet aim (8/9/7)" in said
    assert "ships at the length its evidence produces" in said


def test_a_role_below_the_aim_on_a_short_page_still_gets_the_fill_pass():
    assert needs_fill(_state(_roles_at([3, 5, 5]))) == "resume_filler"


# ── The lint: bullets above the aim are always a cut, never a reallocation ───

def test_bullets_above_the_aim_are_in_the_cut_budget_whatever_the_page_measures():
    draft = _roles_at([8, 9, 7])
    # 3 + 4 + 2 above an aim of 5, on a page nowhere near its two-page floor.
    assert _cut_budget(draft, TWO_PAGES) >= 9


def test_an_allocation_cut_on_an_under_filled_two_page_account_is_a_cut():
    findings = lint_draft_resume(_roles_at([8, 9, 7]), None, shape=TWO_PAGES, base_resume="", job_description="")
    allocation = [f for f in findings if "the allocation rule gives" in f or "is the aim" in f]
    assert len(allocation) == 3, allocation
    assert not any("REALLOCATION" in f for f in allocation), (
        "an under-filled page used to turn every cut into 'spend the freed lines'"
    )
    assert any("Employer 2: 7 bullets where 5 is the aim" in f for f in allocation)


def test_the_density_remedy_names_the_lines_above_the_aim():
    findings = lint_draft_resume(_roles_at([8, 9, 7]), None, shape=TWO_PAGES, base_resume="", job_description="")
    density = next(f for f in findings if f.startswith("EVIDENCE DENSITY"))
    assert "above the per-role aim" in density
    assert "do not delete a line unless a supported line takes its place" not in density


def test_the_aim_finding_is_ranked_with_the_other_cut_findings():
    aim = "Employer 2: 7 bullets where 5 is the aim - a sixth or seventh is earned only when every bullet proves something"
    noise = [f"Employer {i}: the first bullet carries no measurable outcome while 1 later bullet(s) do" for i in range(12)]
    handed = prioritize_findings(noise + [aim])
    assert aim in handed, "the one finding that says 'cut to 5' was falling below the cap"


# ── The fill pass: a role at its aim takes nothing, mechanically ─────────────

def test_a_fill_that_adds_past_the_aim_is_trimmed_before_it_is_judged():
    draft = _roles_at([8, 3, 5])
    filled = deepcopy(draft)
    filled["resume"]["experience"][0]["bullets"] += [PROOF[3], DUTIES[9]]           # 8 -> 10
    filled["resume"]["experience"][1]["bullets"] += [DUTIES[8], PROOF[3], DUTIES[9], PROOF[4]]  # 3 -> 7
    trimmed, dropped = _trim_fill_to_aim(draft, filled, TWO_PAGES)
    roles = trimmed["resume"]["experience"]
    assert [len(r["bullets"]) for r in roles] == [8, 5, 5]
    assert dropped == 4
    # The draft's own eight are not this pass's to cut.
    assert roles[0]["bullets"] == draft["resume"]["experience"][0]["bullets"]
    # Under the aim the duties go before the proof.
    assert PROOF[3] in roles[1]["bullets"] and PROOF[4] in roles[1]["bullets"]
    assert DUTIES[8] not in roles[1]["bullets"] and DUTIES[9] not in roles[1]["bullets"]


def test_the_filler_node_ships_the_trimmed_document_and_says_so():
    draft = _roles_at([3, 5, 5])
    reply = deepcopy(draft)
    reply["resume"]["experience"][0]["bullets"] += [PROOF[3], PROOF[4], DUTIES[9]]  # asked for 2, wrote 3
    state = _state(draft, reply)
    out = resume_filler_node(state)
    assert [len(r["bullets"]) for r in out["final_resume"]["resume"]["experience"]] == [5, 5, 5]
    assert any("past the per-role aim" in str(e) for e in state["runtime"].events)
    assert state["runtime"].artifacts["fill_shortfall"]["headroom"] == 2


# ── The prompts: nowhere is the page a target ────────────────────────────────

def test_the_polish_contract_names_the_bullets_above_the_aim():
    contract = polish_length_contract(1.7, 2, 9, aim_excess=9, aim=5)
    assert "1.7" not in contract or "CEILING" in contract
    assert "9 of those are bullets above the 5-per-role aim" in contract
    assert "Never add a line to reach the page" in contract
    assert "95-99%" not in contract


def test_the_under_fill_lint_is_silent_when_every_role_is_at_its_aim():
    at_aim = lint_draft_resume(_roles_at([5, 5, 5]), None, shape=TWO_PAGES, base_resume="", job_description="")
    assert not [f for f in at_aim if "fills only about" in f]
    short = lint_draft_resume(_roles_at([3, 5, 5]), None, shape=TWO_PAGES, base_resume="", job_description="")
    finding = [f for f in short if "fills only about" in f]
    assert finding and "against an aim of 5" in finding[0] and "owed nothing" in finding[0]
