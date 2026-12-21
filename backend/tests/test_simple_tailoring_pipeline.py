import pytest

from app.services.resumes.tailoring.pipeline import (
    analyze_job_intent_node,
    lint_draft_resume,
    plan_and_write_resume_node,
    plan_positioning_node,
    positioning_gate_node,
    resume_polisher_node,
    resume_tailoring_graph,
)
from app.services.resumes.tailoring.prompts.prompts import (
    DEFAULT_TAILORING_PROMPT,
    build_job_intent_prompt,
    build_positioning_audit_prompt,
    build_positioning_plan_prompt,
    build_simple_polish_prompt,
    build_single_stage_tailoring_prompt,
)
from app.services.resumes.tailoring.stages import findings

SAMPLE_RESUME = {
    "resume": {
        "name": "Taylor Candidate",
        "contact": ["taylor@example.com"],
        "summary": "Operations analyst.",
        "skills": {"section_title": "Skills", "groups": []},
        "experience": [
            {"title": "Operations Analyst", "company": "Acme", "location": "Toronto, ON",
             "dates": "2022-Present", "bullets": ["Rebuilt the weekly reporting pack."]},
        ],
        "projects": {"section_title": "Projects", "items": []},
        "education": [],
        "certifications": [],
        "extra_sections": [],
        "section_order": ["summary"],
    }
}

JOB_INTENT = {
    "header_title": "Operations Analyst",
    "role_family": "Operations business analysis",
    "reader_classification": "operations business analyst",
    "primary_function": "Improve operational performance through data and process analysis",
    "primary_workflow": [
        {"step": "analyze operational performance", "outcome": "prioritized workflow changes"},
    ],
    "decision_criteria": ["operational analysis", "tested process improvements"],
    "secondary_context": ["customer service domain"],
    "ranked_themes": [
        {"id": "kpi_reporting", "theme": "KPI reporting", "priority": 1, "jd_evidence": ["reports"]},
    ],
    "domain_context": ["customer service"],
    "required_outputs": ["dashboards"],
    "named_tools": ["Excel"],
    "screening_terms": [
        {"term": "Excel", "aliases": [], "kind": "tool", "required": True},
    ],
}

POSITIONING_PLAN = {
    "desired_reader_classification": "operations business analysis",
    "literal_recent_title": "Operations Coordinator",
    "target_title": "Business Analyst",
    "functional_identity": "operations and systems professional",
    "identity_type": "synthesized_functional",
    "lead_story": "operational reporting, workflow analysis, and tested system changes",
    "evidence": ["live operations dashboard", "requirements gathering and testing"],
    "avoid": ["Business Analyst"],
    "theme_evidence": [{
        "theme_id": "kpi_reporting",
        "support": "direct",
        "source_evidence": ["live operations dashboard"],
        "use": "lead",
    }],
    "primary_function_support": "direct",
    "primary_function_evidence": ["live operations dashboard", "requirements gathering and testing"],
    "primary_function_bridge": "analyzes operational reporting and carries workflow changes through testing",
    "de_emphasize": [{"focus": "fleet routing", "reason": "not part of the target work"}],
    "top_third_must_signal": ["reporting", "workflow analysis"],
    "top_third_must_not_lead_with": ["fleet", "routing"],
    "section_strategy": ["lead with reporting evidence"],
    "role_plan": [
        {"employer": "Acme", "title": "Operations Analyst",
         "dates": "2024 - 2026", "decision": "keep", "reason": "carries the reporting evidence"},
    ],
    "term_map": [
        {"term": "Excel", "support": "direct", "source_evidence": "Excel reporting",
         "print_as": "Excel", "placement": "both"},
    ],
    "gaps": ["call-center experience"],
}

AUDIT_PASS = {
    "pass": True,
    "expected_reader_classification": "operations business analysis",
    "perceived_reader_classification": "operations business analysis",
    "primary_function_visible": True,
    "dominant_signal_matches_primary_function": True,
    "top_third_signals": ["reporting"],
    "conflicting_signals": [],
    "findings": [],
}

class FakeRuntime:
    tailoring_prompt = DEFAULT_TAILORING_PROMPT
    run_id = "test-run"
    risk_notes = ""
    shape = None

    def __init__(self, replies=None):
        self.calls = []
        self.artifacts = {}
        self.replies = replies or {
            "job_intent_analyzer": JOB_INTENT,
            "resume_positioning_planner": POSITIONING_PLAN,
            "plan_and_write_tailored_resume": SAMPLE_RESUME,
            "resume_polisher": SAMPLE_RESUME,
            "resume_positioning_auditor": AUDIT_PASS,
        }

    def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
        self.calls.append((agent, stable_prefix, variable_suffix, max_tokens))
        reply = self.replies[agent]
        if isinstance(reply, list):
            return reply.pop(0)
        return reply

    def artifact(self, name, data, kind="json"):
        self.artifacts[name] = data
        return data

    def event(self, *args, **kwargs):
        return None

def test_tailoring_freezes_job_intent_and_positioning_before_writing_then_audits_the_page():
    runtime = FakeRuntime()
    state = {
        "runtime": runtime,
        "base_resume": "Taylor Candidate\nOperations Analyst at Acme",
        "job_description": "Seeking an operations analyst who improves reporting.",
        "company": "Example Co",
        "role_title": "Operations Analyst",
    }

    analyzed = analyze_job_intent_node(state)
    planned = plan_positioning_node({**state, **analyzed})
    written = plan_and_write_resume_node({**state, **analyzed, **planned})
    polished = resume_polisher_node({**state, **analyzed, **planned, **written})
    gated = positioning_gate_node({**state, **analyzed, **planned, **written, **polished})

    assert [call[0] for call in runtime.calls] == [
        "job_intent_analyzer",
        "resume_positioning_planner",
        "plan_and_write_tailored_resume",
        "resume_polisher",
        "resume_positioning_auditor",
    ]
    assert "Taylor Candidate" not in "".join(runtime.calls[0][1:3])
    assert "Taylor Candidate" in runtime.calls[1][1]
    assert "fixed_job_intent" in runtime.calls[2][2]
    assert "fixed_positioning_plan" in runtime.calls[2][2]
    assert gated["final_resume"]["positioning"]["functional_identity"] == (
        "operations and systems professional"
    )

def test_writer_corrects_its_own_source_metric_before_polishing():
    from copy import deepcopy

    base = ("EXPERIENCE\nAcme | Operations Analyst\n"
            "- Automated reporting, saving about 45 minutes daily in offline tests.\n")
    wrong = deepcopy(SAMPLE_RESUME)
    wrong["resume"]["experience"][0]["bullets"] = [
        "Automated reporting, saving 45 minutes daily in production."
    ]
    fixed = deepcopy(wrong)
    fixed["resume"]["experience"][0]["bullets"] = [
        "Automated reporting, saving about 45 minutes daily in offline tests."
    ]
    runtime = FakeRuntime()
    runtime.replies["plan_and_write_tailored_resume"] = [wrong, fixed]
    state = {
        "runtime": runtime, "base_resume": base,
        "job_description": "Operations reporting analyst", "company": "Acme",
        "role_title": "Operations Analyst", "positioning_plan": POSITIONING_PLAN,
    }
    written = plan_and_write_resume_node(state)
    assert written["draft_resume"]["resume"]["experience"][0]["bullets"] == fixed["resume"]["experience"][0]["bullets"]
    assert runtime.artifacts["writer_editorial_check"]["accepted"]
    assert [call[0] for call in runtime.calls] == [
        "plan_and_write_tailored_resume", "plan_and_write_tailored_resume"]

def test_polisher_local_edit_propagates_provider_rate_limit():
    from copy import deepcopy
    from fastapi import HTTPException

    malformed = deepcopy(SAMPLE_RESUME)
    malformed["resume"]["experience"][0]["bullets"] = [
        "Reporting: Rebuilt the weekly reporting pack."]
    failure = HTTPException(status_code=429, detail="rate limited")

    class LimitedRuntime(FakeRuntime):
        def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
            if self.calls:
                raise failure
            return super().call_json_cached(agent, stable_prefix, variable_suffix, max_tokens)

    runtime = LimitedRuntime()
    runtime.replies["resume_polisher"] = malformed
    with pytest.raises(HTTPException) as caught:
        resume_polisher_node({
            "runtime": runtime, "draft_resume": malformed,
            "base_resume": "EXPERIENCE\nAcme | Analyst\n- Rebuilt the weekly reporting pack.",
            "job_description": "Operations reporting analyst",
        })
    assert caught.value is failure

def test_polisher_rewrites_malformed_bullet_before_fitter_can_cut_it():
    from copy import deepcopy

    source_bullet = "Automated the weekly reporting pack, saving 45 minutes daily."
    malformed = deepcopy(SAMPLE_RESUME)
    malformed["resume"]["experience"][0]["bullets"] = ["Reporting: " + source_bullet]
    malformed["resume"]["skills"]["groups"] = [{"title": "Data", "items": ["SQL"]}]
    fixed = deepcopy(malformed)
    fixed["resume"]["experience"][0]["bullets"] = [source_bullet, "Built SQL dashboards."]
    runtime = FakeRuntime()
    runtime.replies["resume_polisher"] = [malformed, fixed]
    state = {
        "runtime": runtime, "draft_resume": malformed,
        "base_resume": "TECHNICAL SKILLS\nData: SQL\nEXPERIENCE\nAcme | Operations Analyst\n- " + source_bullet + "\n- Built SQL dashboards.",
        "job_description": "Reporting automation and analytics.",
    }
    result = resume_polisher_node(state)
    assert result["final_resume"]["resume"]["experience"][0]["bullets"] == [source_bullet, "Built SQL dashboards."]
    assert runtime.artifacts["polisher_editorial_check"]["accepted"]
    assert [call[0] for call in runtime.calls][-2:] == ["resume_polisher", "resume_polisher"]
    assert "pasted label" in runtime.calls[-1][2]
    assert "Automated the weekly reporting pack" in runtime.calls[-1][2]

def test_polisher_reports_unresolved_critical_bullet_without_final_editorial_stage():
    from copy import deepcopy

    malformed = deepcopy(SAMPLE_RESUME)
    malformed["resume"]["experience"][0]["bullets"] = [
        "Reporting: Rebuilt the weekly reporting pack."]
    runtime = FakeRuntime()
    runtime.replies["resume_polisher"] = [malformed, malformed]
    state = {
        "runtime": runtime, "draft_resume": malformed,
        "base_resume": ("EXPERIENCE\nAcme | Operations Analyst\n"
                        "- Rebuilt the weekly reporting pack.\n"),
        "job_description": "Operations reporting analyst",
    }
    result = resume_polisher_node(state)
    assert result["editorial_warnings"]
    assert runtime.artifacts["polisher_unresolved_bullets"]["findings"][0]["code"] == "pasted_label"
    assert [call[0] for call in runtime.calls] == ["resume_polisher", "resume_polisher"]

def test_polisher_rejects_rewrite_that_trades_prose_for_project_metric_theft():
    from copy import deepcopy

    malformed = deepcopy(SAMPLE_RESUME)
    malformed["resume"]["experience"][0]["bullets"] = [
        "Reporting: Automated weekly reporting, saving about 45 minutes daily."]
    malformed["resume"]["skills"]["groups"] = [{"title": "Data", "items": ["SQL"]}]
    stolen = deepcopy(malformed)
    stolen["resume"]["experience"][0]["bullets"] = [
        "Automated weekly reporting, saving about 45 minutes daily and raising throughput 32x."]
    stolen["resume"]["skills"]["groups"] = []
    runtime = FakeRuntime()
    runtime.replies["resume_polisher"] = [malformed, stolen]
    state = {
        "runtime": runtime, "draft_resume": malformed,
        "base_resume": ("TECHNICAL SKILLS\nData: SQL\nEXPERIENCE\nAcme | Analyst\n"
                        "- Automated weekly reporting, saving about 45 minutes daily.\n"
                        "PROJECTS\nPersonal Pipeline\n- Raised throughput 32x using SQL."),
        "job_description": "Reporting automation and SQL.",
    }
    result = resume_polisher_node(state)
    assert not runtime.artifacts["polisher_editorial_check"]["accepted"]
    assert "32x" not in " ".join(result["final_resume"]["resume"]["experience"][0]["bullets"])

def test_positioning_repair_rejects_new_project_metric_under_employer():
    from copy import deepcopy

    draft = deepcopy(SAMPLE_RESUME)
    stolen = deepcopy(draft)
    stolen["resume"]["experience"][0]["bullets"].append(
        "Cut travel distance 25.6% in live operations."
    )
    failed_audit = {
        **AUDIT_PASS, "pass": False, "primary_function_visible": False,
        "findings": ["Lead with reporting evidence."],
    }
    runtime = FakeRuntime({
        "resume_positioning_auditor": [failed_audit, AUDIT_PASS],
        "resume_positioning_repair": stolen,
    })
    state = {
        "runtime": runtime, "final_resume": draft, "draft_resume": draft,
        "base_resume": ("EXPERIENCE\nAcme | Analyst\n- Rebuilt the weekly reporting pack.\n"
                        "PROJECTS\nRouting Test\n- Cut travel distance 25.6% in backtests.\n"),
        "job_description": "Operations analyst", "job_intent": JOB_INTENT,
        "positioning_plan": POSITIONING_PLAN,
    }
    result = positioning_gate_node(state)
    assert result["final_resume"]["resume"]["experience"][0]["bullets"] == draft["resume"]["experience"][0]["bullets"]
    assert any("source attribution mismatch" in item for item in runtime.artifacts["positioning_repair_rejected"]["editorial_findings"])

def test_exact_repeated_posting_reuses_candidate_blind_job_intent(db_sessions, monkeypatch):
    from app.services.jobs import job_intent_cache

    monkeypatch.setattr(job_intent_cache, "SessionLocal", db_sessions)

    class CacheableRuntime(FakeRuntime):
        def __init__(self, run_id):
            super().__init__()
            self.run_id = run_id

        def _options_for_agent(self, _agent):
            return {"provider": "anthropic", "model": "claude-sonnet-test"}

    state = {
        "base_resume": "A different resume is intentionally irrelevant to this pass",
        "job_description": "Seeking an operations analyst who improves reporting.",
        "company": "Example Co",
        "role_title": "Operations Analyst",
    }
    first = CacheableRuntime("first-run")
    second = CacheableRuntime("second-run")

    first_result = analyze_job_intent_node({**state, "runtime": first})
    second_result = analyze_job_intent_node({**state, "runtime": second})

    assert [call[0] for call in first.calls] == ["job_intent_analyzer"]
    assert second.calls == []
    assert second_result == first_result
    assert second.artifacts["job_intent"] == JOB_INTENT

def test_job_intent_cache_key_changes_with_prompt_or_model():
    from app.services.jobs.job_intent_cache import key_for

    baseline = key_for("anthropic", "claude-sonnet", "posting A")
    assert key_for("anthropic", "claude-sonnet", "posting B") != baseline
    assert key_for("anthropic", "claude-sonnet-next", "posting A") != baseline
    assert key_for("anthropic", "claude-sonnet", "posting A", reasoning=True) != baseline
    assert key_for("anthropic", "claude-sonnet", "posting A", base_url="https://other.example") != baseline

def test_production_graph_cannot_bypass_the_positioning_contract_or_final_gate():

    edges = {(edge.source, edge.target) for edge in resume_tailoring_graph.get_graph().edges}
    assert ("supervisor", "analyze_job_intent") in edges
    assert ("analyze_job_intent", "plan_positioning") in edges
    assert ("plan_positioning", "plan_and_write_tailored_resume") in edges
    assert ("resume_polisher", "positioning_gate") in edges
    assert ("resume_filler", "positioning_gate") in edges
    assert ("positioning_gate", "complete_run") in edges
    assert ("resume_polisher", "complete_run") not in edges
    assert ("resume_filler", "complete_run") not in edges

def test_tailoring_passes_long_job_description_untouched_to_every_writing_stage_that_needs_it():
    runtime = FakeRuntime()
    job_description = "Opening requirements\n" + ("x" * 13000) + "\nFINAL REQUIREMENT MARKER"
    state = {
        "runtime": runtime,
        "base_resume": "Taylor Candidate\nOperations Analyst at Acme",
        "job_description": job_description,
        "company": "Example Co",
        "role_title": "Operations Analyst",
    }

    analyzed = analyze_job_intent_node(state)
    planned = plan_positioning_node({**state, **analyzed})
    written = plan_and_write_resume_node({**state, **analyzed, **planned})
    resume_polisher_node({**state, **analyzed, **planned, **written})

    calls = {agent: prefix + suffix for agent, prefix, suffix, _ in runtime.calls}
    assert job_description in calls["job_intent_analyzer"]
    assert job_description in calls["plan_and_write_tailored_resume"]
    assert job_description in calls["resume_polisher"]
    assert job_description not in calls["resume_positioning_planner"]

def test_job_intent_prompt_is_candidate_blind_by_construction():

    prefix, suffix = build_job_intent_prompt(
        "Analyze call volume and customer satisfaction, then improve workflows.",
        "Teleperformance",
        "Business Analyst",
    )
    prompt = prefix + suffix
    assert "You have no candidate information" in prompt
    assert "candidate resume" not in suffix.lower()
    assert "reader_classification" in prefix

@pytest.mark.parametrize(
    ("role", "secondary_signal"),
    [
        ("Customer Support Lead", "largest sales metric"),
        ("Financial Controls Analyst", "most technical engineering project"),
        ("Clinical Program Coordinator", "highest-volume administrative duty"),
    ],
)
def test_relevance_precedes_impressive_secondary_evidence_across_role_families(
    role, secondary_signal
):

    job_prefix, _ = build_job_intent_prompt("A role-specific posting", "Example", role)
    plan_prefix, _ = build_positioning_plan_prompt(
        "Candidate resume", JOB_INTENT, "Example", role
    )
    combined = job_prefix + plan_prefix
    assert "RELEVANCE BEFORE IMPRESSIVENESS" in combined
    assert "RELEVANCE OUTRANKS PROOF STRENGTH" in combined
    assert "unquantified direct or genuinely transferable fact outranks" in combined
    # These role/signal pairs are deliberately unrelated to the production
    # incident: the policy must be about priority, never one domain's nouns.
    assert role not in combined
    assert secondary_signal not in combined

def test_teleperformance_logistics_drift_forces_a_repair_and_reaudit():

    wrong = {"resume": {
        "name": "Sam Rivera",
        "summary": (
            "Operations and systems professional who analyzed transportation "
            "workflows and built routing solutions that cut fleet travel distance by 25.6%."
        ),
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Logistics", "items": ["Routing", "Fleet planning", "Delivery tracking", "Inventory"]},
        ]},
        "experience": [{"title": "Operations Coordinator", "company": "Northgate", "bullets": [
            "Analyzed transportation workflows for 3 drivers covering roughly 40 daily deliveries.",
            "Built a live operations dashboard for dispatch, warehouse, and management.",
        ]}],
        "projects": {"section_title": "Projects", "items": [
            {"name": "Smart Logistics Routing and Delivery Management Platform", "bullets": [
                "Built an automated routing engine with Google OR-Tools.",
            ]},
        ]},
        "section_order": ["summary", "skills", "experience", "projects"],
    }}
    repaired = {"resume": {
        **wrong["resume"],
        "summary": (
            "Operations and systems professional who built KPI reporting, "
            "analyzed workflows, and carried operational tools through requirements, testing, and rollout."
        ),
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Analysis and Process", "items": [
                "Operational reporting", "KPI dashboards", "Workflow analysis", "Requirements gathering",
            ]},
        ]},
        "projects": {"section_title": "Projects", "items": [
            {"name": "Power Automate Workflow Automation", "bullets": [
                "Replaced a manual Excel workflow with a validated Microsoft Planner pipeline.",
            ]},
        ]},
    }}
    failed_audit = {
        # A broad "looks adjacent" verdict cannot override the two concrete
        # gates. This simulates a permissive reviewer so pipeline code, not
        # prompt obedience alone, protects the primary function.
        "pass": True,
        "expected_reader_classification": "operations business analysis",
        "perceived_reader_classification": "logistics and transportation operations",
        "primary_function_visible": False,
        "dominant_signal_matches_primary_function": False,
        "top_third_signals": ["transportation workflows", "routing", "fleet"],
        "conflicting_signals": ["logistics project leads the project section"],
        "findings": [
            "The summary and first project make fleet routing the center of gravity; lead with reporting, workflow analysis, requirements, and testing instead."
        ],
    }
    runtime = FakeRuntime({
        "resume_positioning_auditor": [failed_audit, AUDIT_PASS],
        "resume_positioning_repair": repaired,
    })
    state = {
        "runtime": runtime,
        "base_resume": "Sam Rivera; Operations Coordinator; transportation, dashboards, requirements, UAT",
        "job_description": "Business Analyst analyzing call-center KPIs and improving workflows.",
        "job_intent": JOB_INTENT,
        "positioning_plan": POSITIONING_PLAN,
        "draft_resume": wrong,
        "final_resume": wrong,
    }

    result = positioning_gate_node(state)

    assert [call[0] for call in runtime.calls] == [
        "resume_positioning_auditor",
        "resume_positioning_repair",
        "resume_positioning_auditor",
    ]
    summary = result["final_resume"]["resume"]["summary"].lower()
    assert "reporting" in summary and "requirements" in summary
    assert not any(term in summary for term in ("transportation", "fleet", "routing", "warehouse"))
    assert result["positioning_audit"]["pass"] is True
    repair_prompt = runtime.calls[1][1] + runtime.calls[1][2]
    assert "logistics and transportation operations" in repair_prompt
    assert "fixed_positioning_plan" in repair_prompt

WRONG_POOL_AUDIT = {
    "pass": False,
    "expected_reader_classification": "operations business analysis",
    "perceived_reader_classification": "logistics and transportation operations",
    "primary_function_visible": False,
    "dominant_signal_matches_primary_function": False,
    "top_third_signals": ["routing", "fleet"],
    "conflicting_signals": [],
    "findings": ["Fleet routing is the page's center of gravity."],
}

def _drift_state(runtime, plan=POSITIONING_PLAN):
    page = {"resume": {
        "name": "Sam Rivera",
        "summary": "Operations coordinator who built routing solutions that cut fleet travel distance.",
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Logistics", "items": ["Routing", "Fleet planning"]},
        ]},
        "experience": [{"title": "Operations Coordinator", "company": "Northgate", "bullets": [
            "Analyzed transportation workflows for 3 drivers.",
        ]}],
        "section_order": ["summary", "skills", "experience"],
    }}
    return {
        "runtime": runtime,
        "base_resume": "Sam Rivera; Operations Coordinator; transportation, routing",
        "job_description": "Business Analyst analyzing call-center KPIs and improving workflows.",
        "job_intent": JOB_INTENT,
        "positioning_plan": plan,
        "draft_resume": page,
        "final_resume": page,
    }

def test_positioning_audits_the_chronological_page_that_completion_will_ship():
    recent = {"company": "SwiftFit", "title": "Engineer", "dates": "2024 - Present",
              "bullets": ["Improved ranking metrics."]}
    older = {"company": "Northgate", "title": "Coordinator", "dates": "2021 - 2023",
             "bullets": ["Turned dispatcher feedback into a live workflow."]}
    page = {"resume": {"summary": "Applied data engineer", "experience": [older, recent]}}
    repaired = {"resume": {"summary": "Applied data engineer connecting customer workflows to solutions",
                           "experience": [older, recent]}}

    class ChronologyRuntime(FakeRuntime):
        def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
            self.calls.append((agent, stable_prefix, variable_suffix, max_tokens))
            if agent == "resume_positioning_repair":
                return repaired
            assert agent == "resume_positioning_auditor"
            # The apparent fix of moving an older role first is undone at completion.
            # The audit must never see that unshippable order, on either pass.
            assert variable_suffix.index('"company":"SwiftFit"') < variable_suffix.index('"company":"Northgate"')
            return AUDIT_PASS if "connecting customer workflows to solutions" in variable_suffix else WRONG_POOL_AUDIT

    runtime = ChronologyRuntime()
    result = positioning_gate_node({**_drift_state(runtime), "draft_resume": page, "final_resume": page})

    assert [role["company"] for role in result["final_resume"]["resume"]["experience"]] == ["SwiftFit", "Northgate"]
    assert [call[0] for call in runtime.calls] == [
        "resume_positioning_auditor", "resume_positioning_repair", "resume_positioning_auditor",
    ]
    repair_prompt = runtime.calls[1][1]
    assert "Do not put an older role above a newer one" in repair_prompt
    assert "Do not move an older role's bullets into another employer's role" in repair_prompt

def test_promoting_an_older_role_alone_cannot_pass_the_positioning_gate():
    recent = {"company": "SwiftFit", "dates": "2024 - Present", "bullets": ["Improved ranking metrics."]}
    older = {"company": "Northgate", "dates": "2021 - 2023", "bullets": ["Built a dispatcher workflow."]}
    page = {"resume": {"summary": "Applied data engineer", "experience": [recent, older]}}
    promoted = {"resume": {"summary": "Applied data engineer", "experience": [older, recent]}}

    class ChronologyRuntime(FakeRuntime):
        def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
            self.calls.append((agent, stable_prefix, variable_suffix, max_tokens))
            if agent == "resume_positioning_repair":
                return promoted
            assert agent == "resume_positioning_auditor"
            return (AUDIT_PASS if variable_suffix.index('"company":"Northgate"') <
                    variable_suffix.index('"company":"SwiftFit"') else WRONG_POOL_AUDIT)

    runtime = ChronologyRuntime()
    result = positioning_gate_node({**_drift_state(runtime), "draft_resume": page, "final_resume": page})

    assert result["positioning_audit"]["pass"] is False
    assert len([call for call in runtime.calls if call[0] == "resume_positioning_repair"]) == 2
    assert [role["company"] for role in runtime.artifacts["positioning_repair_retry"]["experience"]] == [
        "SwiftFit", "Northgate",
    ]

def test_a_repair_that_still_reads_as_the_wrong_pool_delivers_the_best_page():
    # A qualitative audit miss must not discard the usable document or trigger
    # another full run. Keep its real failed verdict visible in the result.
    runtime = FakeRuntime({
        "resume_positioning_auditor": [WRONG_POOL_AUDIT, WRONG_POOL_AUDIT, WRONG_POOL_AUDIT],
        "resume_positioning_repair": _drift_state(None)["draft_resume"],
    })
    state = _drift_state(runtime)

    result = positioning_gate_node(state)

    assert result["positioning_audit"]["pass"] is False
    assert result["final_resume"]["resume"] == state["final_resume"]["resume"]
    assert runtime.artifacts["positioning_best_effort"]["selected"] == "repair_retry"
    assert [call[0] for call in runtime.calls] == [
        "resume_positioning_auditor",
        "resume_positioning_repair",
        "resume_positioning_auditor",
        "resume_positioning_repair",
        "resume_positioning_auditor",
    ]
    # The page and each audit remain available for review, not as a hard error.
    assert "positioning_repair" in runtime.artifacts
    assert runtime.artifacts["positioning_audit_after_repair"] is WRONG_POOL_AUDIT
    # Both passes stay readable side by side.
    assert runtime.artifacts["positioning_repair_retry"] == runtime.artifacts["positioning_repair"]
    assert runtime.artifacts["positioning_audit_after_repair_retry"] is WRONG_POOL_AUDIT

def test_best_effort_selects_stronger_audit_not_just_latest_edit():
    first = {"resume": {"summary": "First repair", "experience": [{"company": "Northgate", "bullets": ["Built workflow."]}]}}
    second = {"resume": {"summary": "Second repair", "experience": [{"company": "Northgate", "bullets": ["Built workflow."]}]}}
    stronger = {**WRONG_POOL_AUDIT, "primary_function_visible": True}
    runtime = FakeRuntime({
        "resume_positioning_auditor": [WRONG_POOL_AUDIT, stronger, WRONG_POOL_AUDIT],
        "resume_positioning_repair": [first, second],
    })

    result = positioning_gate_node(_drift_state(runtime))

    assert result["final_resume"]["resume"]["summary"] == "First repair"
    assert result["positioning_audit"] is stronger
    assert runtime.artifacts["positioning_best_effort"]["selected"] == "repair"

def test_a_repair_that_moved_the_page_still_gets_its_one_retry():
    # The trigger is the FAILURE, not a page comparison. Run b9463cd0's repair
    # moved the phrase it used for the candidate pool while leaving the empty
    # summary standing, so "the page changed" is not the question the gate may
    # ask — it is whether the page passed.
    moved = _drift_state(None)["draft_resume"]
    moved["resume"]["summary"] = (
        "Operations coordinator who analyzes call-center reporting and carries workflow changes through testing."
    )
    runtime = FakeRuntime({
        "resume_positioning_auditor": [WRONG_POOL_AUDIT, WRONG_POOL_AUDIT, WRONG_POOL_AUDIT],
        "resume_positioning_repair": moved,
    })
    state = _drift_state(runtime)

    result = positioning_gate_node(state)

    assert result["positioning_audit"]["pass"] is False
    assert [call[0] for call in runtime.calls] == [
        "resume_positioning_auditor",
        "resume_positioning_repair",
        "resume_positioning_auditor",
        "resume_positioning_repair",
        "resume_positioning_auditor",
    ]
    # Exactly one retry: the second pass exists, a third does not.
    assert "positioning_repair_retry" in runtime.artifacts

def test_an_unsupported_plan_does_not_pay_for_a_repair_it_cannot_pass():
    # The planner already reported no direct or transferable evidence for the
    # primary function, and the auditor cannot mark it visible without one.
    runtime = FakeRuntime({
        "resume_positioning_auditor": [WRONG_POOL_AUDIT],
        "resume_positioning_repair": None,
    })
    state = _drift_state(runtime, plan={**POSITIONING_PLAN, "primary_function_support": "unsupported"})

    result = positioning_gate_node(state)

    assert result["final_resume"] == state["final_resume"]
    assert result["positioning_audit"] is WRONG_POOL_AUDIT
    assert [call[0] for call in runtime.calls] == ["resume_positioning_auditor"]
    assert runtime.artifacts["positioning_audit"] is WRONG_POOL_AUDIT

def test_an_unsupported_plan_still_ships_when_the_auditor_passes_the_page():
    # The planner's support level decides whether a failure is worth repairing,
    # never whether a passing page ships.
    runtime = FakeRuntime({"resume_positioning_auditor": [AUDIT_PASS]})
    state = _drift_state(runtime, plan={**POSITIONING_PLAN, "primary_function_support": "unsupported"})

    result = positioning_gate_node(state)

    assert result["positioning_audit"] is AUDIT_PASS
    assert [call[0] for call in runtime.calls] == ["resume_positioning_auditor"]

def _draft(summary: str) -> dict:
    return {"resume": {
        "summary": summary,
        "skills": {"groups": [{"title": "Analysis", "items": ["a", "b", "c", "d"]}]},
        "experience": [{"title": "Analyst", "company": "Co", "bullets": [
            "Analyzed telecom billing workflows across three regions, and cut invoice disputes 30% in 2024",
            "Built the reconciliation model in SQL that closed a $2M reporting gap for finance",
        ]}],
    }}

def _identity_findings(summary: str, role_title: str) -> list[str]:
    findings = lint_draft_resume(_draft(summary), {"role_title": role_title, "company": "X"})
    return [f for f in findings if "different identity" in f]

def test_summary_leading_with_wrong_identity_is_flagged():
    assert _identity_findings(
        "Data engineer with five years building ETL platforms and cloud pipelines for retail analytics teams.",
        "Senior Systems Analyst",
    )

def test_summary_opening_with_posting_identity_is_clean():
    assert not _identity_findings(
        "Business systems analyst with six years modernizing billing workflows, including a 30% cut in invoice disputes.",
        "Senior Systems Analyst",
    )

def test_identity_buried_past_the_first_ten_words_still_flags():
    assert _identity_findings(
        "Detail focused professional with a decade of operations experience who now works as a systems analyst in telecom.",
        "Systems Analyst",
    )

def test_identity_check_skips_titles_of_only_level_words_and_blank_inputs():
    assert not _identity_findings("Data engineer with five years building ETL platforms.", "Senior Associate")
    assert not _identity_findings("Data engineer with five years building ETL platforms.", "")
    assert not _identity_findings("", "Systems Analyst")

def test_identity_rules_reach_both_llm_stages():
    writer = "".join(build_single_stage_tailoring_prompt("RESUME", "JD", "TelCo", "Systems Analyst", ""))
    polish = "".join(build_simple_polish_prompt("RESUME", "JD", "{}", ["finding"]))
    # RE-PINNED 2026-09-14 to the adopted rulebook. What this test protects is
    # STRUCTURAL and unchanged: the identity rules must reach the writer AND the
    # polisher, because a polisher that has not read them will quietly undo the
    # writer's positioning decision.
    for needle in (
        # WHICH identity, and that it is a selection over evidence rather than
        # the title read off the top of a reverse-chronological page.
        "Use a supported literal title or synthesized functional identity",
        "Prefer a functional identity when the historical title obscures",
        "Never adopt an unsupported target title",
        "Keep historical employment titles unchanged",
        # The identity must be clear without prescribing the sentence pattern.
        "Make the chosen identity and connection to this job clear in the opening",
        "Omit the candidate's name, personal pronouns",
    ):
        assert needle in writer
        assert needle in polish
        assert needle in DEFAULT_TAILORING_PROMPT

# ── Run b9463cd0 (2026-09-22): the empty-summary deadlock ────────────────────
#
# The audit that ended that run, as the model actually returned it: findings
# are OBJECTS naming the issue, the visible signal and the smallest truthful
# repair. The page carried no summary, the repair was handed a finding it was
# told not to act on (the rulebook permits omitting a summary; a custom shape
# forbids reintroducing one), the repaired page came back unchanged with the
# same finding, and the gate told the user their resume lacked automation work
# that the resume states.
EMPTY_SUMMARY_AUDIT = {
    "pass": False,
    "expected_reader_classification": "business process automation engineering",
    "perceived_reader_classification": "software engineering in investment and logistics",
    "primary_function_visible": False,
    "dominant_signal_matches_primary_function": False,
    "top_third_signals": ["investment education", "portfolio advisory"],
    "conflicting_signals": [],
    "findings": [{
        "issue": (
            "The page does not visibly establish a unified process-automation-engineering identity because the summary is empty."
        ),
        "visible_signal": (
            "Aesop's first bullet leads with automation for an investment education and portfolio advisory business."
        ),
        "smallest_truthful_repair": (
            "Add a concise summary framing the candidate as a process automation software engineer who builds "
            "Python workflows, integrations, validation, and production support."
        ),
    }],
}

def _incident_page(summary: str) -> dict:
    return {"resume": {
        "name": "Sam Rivera",
        "summary": summary,
        "skills": {"section_title": "Skills", "groups": [
            {"title": "Automation", "items": ["Python", "REST APIs", "SQL", "Git"]},
        ]},
        "experience": [{
            "title": "Software Engineer Intern", "company": "Aesop Strategies",
            "bullets": [
                "Automated a data-validation workflow that flags invalid records before downstream processing.",
                "Built and integrated REST APIs that exchange data between applications and third-party services.",
            ],
        }],
        "section_order": ["summary", "skills", "experience"],
    }}

def _incident_state(runtime):
    page = _incident_page("")
    return {
        "runtime": runtime,
        "base_resume": (
            "Sam Rivera; Software Engineer Intern at Aesop Strategies; automated a data-validation workflow; "
            "built and integrated REST APIs"
        ),
        "job_description": (
            "Junior business process automation engineering: build and maintain integrations and automation "
            "workflows that eliminate manual work."
        ),
        "job_intent": JOB_INTENT,
        "positioning_plan": POSITIONING_PLAN,
        "draft_resume": page,
        "final_resume": page,
    }

def test_run_b9463cd0_is_repaired_instead_of_called_unreachable():
    # THE SECOND AUDIT IS NOT THE FIRST ONE REPEATED — it is what the run
    # actually recorded: the pool phrase MOVED ("Backend integration and
    # AI-enabled software engineering" became "Software engineer focused on
    # AI/LLM platforms, logistics") while the empty-summary finding survived.
    # A retry gated on "the page or the classification changed" would skip this
    # run; gating it on the failure is what catches it.
    drifted_audit = {
        **EMPTY_SUMMARY_AUDIT,
        "perceived_reader_classification": "software engineer focused on AI/LLM platforms and logistics",
    }
    repaired_page = _incident_page(
        "Process automation software engineer who builds Python workflows, integrations, validation, and "
        "production support, with the finance domain kept secondary."
    )
    runtime = FakeRuntime({
        "resume_positioning_auditor": [EMPTY_SUMMARY_AUDIT, drifted_audit, AUDIT_PASS],
        # The first repair returns the page it was given — what the run's second
        # audit shows: the same finding about the same document.
        "resume_positioning_repair": [_incident_page(""), repaired_page],
    })
    state = _incident_state(runtime)

    result = positioning_gate_node(state)

    assert [call[0] for call in runtime.calls] == [
        "resume_positioning_auditor",
        "resume_positioning_repair",
        "resume_positioning_auditor",
        "resume_positioning_repair",
        "resume_positioning_auditor",
    ]
    assert result["positioning_audit"]["pass"] is True
    assert "process automation" in result["final_resume"]["resume"]["summary"].lower()

    first_repair = runtime.calls[1][1]
    second_repair = runtime.calls[3][1] + runtime.calls[3][2]
    # The rulebook line that licensed the omission no longer wins a finding.
    assert "FINDING OUTRANKS THE OPTIONAL-SUMMARY GUIDANCE" in first_repair
    # The second pass knows it is looking at its own failed work...
    assert "A PREVIOUS REPAIR ALREADY RAN" not in first_repair
    assert "A PREVIOUS REPAIR ALREADY RAN" in second_repair
    # ...and is handed the finding that survived it, under its DRIFTED pool.
    assert EMPTY_SUMMARY_AUDIT["findings"][0]["issue"] in second_repair
    assert "AI/LLM platforms and logistics" in second_repair
    # A changed prompt is what keeps the checkpoint from serving the failed
    # repair back to the second call.
    assert runtime.calls[1][1] != runtime.calls[3][1]

def test_a_dict_finding_remains_available_on_a_best_effort_resume():
    runtime = FakeRuntime({
        "resume_positioning_auditor": [EMPTY_SUMMARY_AUDIT],
        "resume_positioning_repair": None,
    })
    state = _incident_state(runtime)
    state["positioning_plan"] = {**POSITIONING_PLAN, "primary_function_support": "unsupported"}

    result = positioning_gate_node(state)

    assert result["positioning_audit"] is EMPTY_SUMMARY_AUDIT
    assert result["positioning_audit"]["findings"][0]["issue"] == EMPTY_SUMMARY_AUDIT["findings"][0]["issue"]
    assert result["positioning_audit"]["findings"][0]["smallest_truthful_repair"].startswith("Add a concise summary")

def test_the_auditor_is_told_which_sections_the_candidate_dropped():
    hidden_summary = {
        "mode": "custom",
        "max_pages": 1,
        "sections": [
            {"key": "summary", "enabled": False, "depth": "standard"},
            {"key": "skills", "enabled": True, "depth": "standard"},
            {"key": "experience", "enabled": True, "depth": "standard"},
        ],
    }
    prefix, _ = build_positioning_audit_prompt(
        {"resume": {}}, JOB_INTENT, POSITIONING_PLAN, shape=hidden_summary
    )
    assert "Sections in the document, in this order: skills, experience" in prefix
    assert "Deliberately absent: summary" in prefix
    assert "must never be named as the reason the page fails" in prefix
    # A kept section is still held to carrying content.
    assert "A section that IS in the document must be present and carry content" in prefix

def test_an_unchosen_shape_does_not_narrow_the_audit():
    prefix, _ = build_positioning_audit_prompt({"resume": {}}, JOB_INTENT, POSITIONING_PLAN)
    assert "THE CANDIDATE'S OWN STRUCTURE" not in prefix
    # A shape nobody chose cannot hide anything: `hidden_section_keys` is empty
    # until the mode is "custom", and the audit block follows the same rule.
    auto = {"mode": "", "max_pages": 1, "sections": [
        {"key": "summary", "enabled": False, "depth": "standard"},
    ]}
    prefix, _ = build_positioning_audit_prompt(
        {"resume": {}}, JOB_INTENT, POSITIONING_PLAN, shape=auto
    )
    assert "THE CANDIDATE'S OWN STRUCTURE" not in prefix
