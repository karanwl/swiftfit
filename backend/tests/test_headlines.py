"""Headlines: model-written, checked against the source, switched per section."""

from __future__ import annotations

from copy import deepcopy

from app.services.resumes.tailoring.prompts.headlines import write_headlines
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages import layout
from app.services.resumes.tailoring.stages import findings
from app.services.resumes.tailoring.stages import evidence
from app.services.resumes.tailoring.stages import planning
from app.services.resumes.tailoring import lint
from app.services.resumes.tailoring import fill

BASE_RESUME = """Dana Whitfield
Senior Data Engineer, Northwind Logistics, 2021 - Present
- Built Airflow DAGs loading 40 TB a day into Snowflake with Python.
- Tuned dbt models for carrier billing.
Data Analyst, Northgate Supplies, 2018 - 2021
- Built Tableau dashboards over SQL Server for warehouse teams.
Projects
Lanewise - open-source freight rate explorer in TypeScript and React.
Skills: Python, SQL, Airflow, Snowflake, dbt, Tableau, SQL Server, TypeScript, React
"""

JOB_DESCRIPTION = (
    "We want a data engineer who will own end to end data platform reliability for our "
    "growing marketplace, using Python, Airflow and Snowflake."
)


def _draft() -> dict:
    return {"resume": {
        "name": "Dana Whitfield",
        "experience": [
            {"title": "Senior Data Engineer", "company": "Northwind Logistics", "dates": "2021 - Present",
             "bullets": ["Built Airflow DAGs loading 40 TB a day into Snowflake."]},
            {"title": "Data Analyst", "company": "Northgate Supplies", "dates": "2018 - 2021",
             "bullets": ["Built dashboards for warehouse teams."]},
        ],
        "projects": {"section_title": "Projects", "items": [
            {"name": "Lanewise", "bullets": ["Freight rate explorer."]},
        ]},
    }}


class _Runtime:
    run_id = "headline-test"

    def __init__(self, reply=None, error: Exception | None = None):
        self.reply = reply
        self.error = error
        self.calls: list[tuple[str, str, str]] = []
        self.events: list[tuple] = []

    def call_json_cached(self, agent, stable_prefix, variable_suffix, max_tokens=30000):
        self.calls.append((agent, stable_prefix, variable_suffix))
        if self.error:
            raise self.error
        return self.reply

    def event(self, *args, **kwargs):
        self.events.append(args)


def _write(reply, shape=None, draft=None, runtime=None):
    runtime = runtime or _Runtime(reply)
    return runtime, *write_headlines(
        runtime, draft or _draft(), shape or resume_shape.default_shape(),
        role="Data Engineer", base_resume=BASE_RESUME, job_description=JOB_DESCRIPTION,
        named_tools=["Airflow", "Snowflake"],
    )


def test_writes_checked_headlines_under_jobs_projects_and_the_name():
    _, out, name, report = _write({
        "name_skills": ["Python", "Airflow", "Snowflake", "dbt"],
        "entries": [
            {"id": "experience:0", "headline": "Python · Airflow · Snowflake · 40 TB daily ingest"},
            {"id": "experience:1", "headline": "Tableau · SQL Server · warehouse reporting"},
            {"id": "projects:0", "headline": "TypeScript · React · open-source"},
        ],
    })
    resume = out["resume"]
    assert resume["experience"][0]["subtitle"] == "Python · Airflow · Snowflake · 40 TB daily ingest"
    assert resume["experience"][1]["subtitle"] == "Tableau · SQL Server · warehouse reporting"
    assert resume["projects"]["items"][0]["subtitle"] == "TypeScript · React · open-source"
    assert name == "Data Engineer | Python · Airflow · Snowflake · dbt"
    assert len(report["written"]) == 3 and not report["dropped"]


def test_drops_a_tool_borrowed_from_another_entry():
    # Tableau is in the source — but under the Northgate job, not Northwind.
    _, out, _, report = _write({"name_skills": [], "entries": [
        {"id": "experience:0", "headline": "Airflow · Tableau"},
    ]})
    assert out["resume"]["experience"][0].get("subtitle", "") == ""
    assert "Tableau" in report["dropped"][0]["reason"]


def test_drops_an_unstated_number_and_copied_posting_wording():
    _, out, _, report = _write({"name_skills": [], "entries": [
        {"id": "experience:0", "headline": "Airflow · 90 TB daily ingest"},
        {"id": "experience:1", "headline": "own end to end data platform reliability"},
    ]})
    assert [e.get("subtitle", "") for e in out["resume"]["experience"]] == ["", ""]
    reasons = " ".join(item["reason"] for item in report["dropped"])
    assert "number" in reasons and "posting" in reasons


def test_drops_lines_that_are_not_one_short_line_or_repeat_the_title():
    _, out, _, _ = _write({"name_skills": [], "entries": [
        {"id": "experience:0", "headline": "x" * 120},
        {"id": "experience:1", "headline": "Data Analyst"},
        {"id": "projects:0", "headline": "Line one\nLine two"},
    ]})
    resume = out["resume"]
    assert [e.get("subtitle", "") for e in resume["experience"]] == ["", ""]
    assert resume["projects"]["items"][0].get("subtitle", "") == ""


def test_name_skills_must_be_stated_in_the_source():
    _, _, name, _ = _write({"name_skills": ["Python", "Kubernetes", "Snowflake"], "entries": []})
    assert name == "Data Engineer | Python · Snowflake"
    _, _, none, _ = _write({"name_skills": ["Kubernetes"], "entries": []})
    assert none is None  # the role-only fallback stands


def test_skills_only_writes_a_source_backed_line_without_a_title():
    shape = resume_shape.normalize({"headline_mode": "skills_only"})
    assert resume_shape.headline_for(shape, "Data Engineer") == ""
    runtime, _, name, _ = _write({
        "name_skills": ["Python", "Unstated Tool", "Snowflake"], "entries": [],
    }, shape=shape)
    assert name == "Python · Snowflake"
    assert 'Do not add a role or job title' in runtime.calls[0][1]
    assert 'They print after the role' not in runtime.calls[0][1]
    _, _, missing, _ = _write({"name_skills": ["Unstated Tool"], "entries": []}, shape=shape)
    assert missing is None  # do not fall back to an unwanted job title


def test_a_section_switched_off_gets_no_headlines_and_is_not_asked_for():
    shape = resume_shape.normalize({"entry_headlines": {"projects": False}})
    draft = _draft()
    draft["resume"]["projects"]["items"][0]["subtitle"] = "Written by the model anyway"
    runtime, out, _, _ = _write({"name_skills": [], "entries": [
        {"id": "projects:0", "headline": "TypeScript · React"},
    ]}, shape=shape, draft=draft)
    assert out["resume"]["projects"]["items"][0]["subtitle"] == ""
    assert '"projects:0"' not in runtime.calls[0][2]
    assert '"experience:0"' in runtime.calls[0][2]


def test_name_headline_is_only_written_in_written_mode():
    shape = resume_shape.normalize({"headline_mode": "job_title", "entry_headlines": {"experience": False, "projects": False}})
    runtime, _, name, _ = _write({"name_skills": ["Python"], "entries": []}, shape=shape)
    assert name is None
    assert runtime.calls == []  # nothing to write, no call spent


def test_a_failed_call_ships_the_resume_without_written_headlines():
    runtime = _Runtime(error=RuntimeError("provider down"))
    _, out, name, _ = _write(None, runtime=runtime)
    assert name is None
    assert all(not e.get("subtitle") for e in out["resume"]["experience"])


def test_the_input_draft_is_not_mutated():
    draft = _draft()
    before = deepcopy(draft)
    _write({"name_skills": [], "entries": [{"id": "experience:0", "headline": "Python · Airflow"}]}, draft=draft)
    assert draft == before


def test_shape_defaults_and_vocabulary():
    shape = resume_shape.default_shape()
    assert shape["headline_mode"] == "written"
    assert shape["entry_headlines"] == {"experience": True, "projects": True}
    assert resume_shape.normalize({"entry_headlines": {"experience": "no", "projects": False}})["entry_headlines"] == {
        "experience": True, "projects": False,
    }
    # A mode an account saved stands; only the unset default moved.
    assert resume_shape.normalize({"headline_mode": "job_title"})["headline_mode"] == "job_title"
    assert resume_shape.normalize({"headline_mode": "skills_only"})["headline_mode"] == "skills_only"
    assert [s["key"] for s in resume_shape.vocabulary()["entry_headlines"]] == ["experience", "projects"]


def test_a_completed_run_prints_the_headlines_and_fits_them_on_the_page():
    """End to end through `complete_run_node`: written, priced, rendered."""
    from app.services.resumes.tailoring.pipeline import complete_run_node
    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex
    from tests.test_page_aware_pipeline import _document, _pdf_text, _shape, _state

    state = _state(_document(roles=1, projects=1))
    state["role_title"] = "Data Engineer"
    state["base_resume"] += (
        "\nSoftware Engineer, SwiftFit.app - Migrated the stack to Linux with PostgreSQL 18, Docker and systemd."
        "\nAWS Data Lakehouse - AWS Glue ETL pipelines with PySpark over Amazon S3."
    )
    runtime = state["runtime"]

    def reply(agent, stable_prefix, variable_suffix, max_tokens=30000):
        runtime.calls.append((agent, stable_prefix, variable_suffix))
        if "headline lines" in stable_prefix:
            return {"name_skills": ["Python", "AWS", "PostgreSQL"], "entries": [
                {"id": "experience:0", "headline": "PostgreSQL · Docker · Linux"},
                {"id": "projects:0", "headline": "AWS Glue · PySpark · Amazon S3"},
            ]}
        return None

    runtime.call_json_cached = reply
    result = complete_run_node(state)
    final = normalize_resume_for_latex(result["final_resume"])
    assert final["target_title"] == "Data Engineer | Python · AWS · PostgreSQL"
    lead = next(e for e in final["experience"] if e["company"] == "SwiftFit.app")
    assert lead["subtitle"] == "PostgreSQL · Docker · Linux"
    project = next(i for i in final["additional_sections"][0]["items"] if i["title"] == "AWS Data Lakehouse")
    assert project["subtitle"] == "AWS Glue · PySpark · Amazon S3"
    assert runtime.artifacts["headlines"]["name"] == final["target_title"]
    text, pages = _pdf_text(result["final_resume"], _shape())
    assert "PostgreSQL · Docker · Linux" in text
    assert text.index("Python · AWS") < text.index("a@example.com")
    assert pages == 1


def test_the_headline_pass_has_its_own_provider_contract():
    """Production bug: the pass borrowed `resume_polisher`, whose strict OpenAI
    schema is the whole-resume contract, so the model could never return a
    headline and none ever printed. Its contract must be the headline shape."""
    from app.services.resumes.tailoring.json_output import conforms_to_agent_schema, format_for_agent
    from app.services.resumes.tailoring.prompts.prompts import HEADLINE_AGENT

    schema = format_for_agent(HEADLINE_AGENT)["schema"]
    assert set(schema["properties"]) == {"name_skills", "entries"}
    assert set(schema["properties"]["entries"]["items"]["properties"]) == {"id", "headline"}
    assert conforms_to_agent_schema(HEADLINE_AGENT, {
        "name_skills": ["Python"], "entries": [{"id": "experience:0", "headline": "Python · Airflow"}],
    })


def test_headlines_reach_the_page_through_the_real_openai_call_path():
    """Through `WorkflowRuntime.call_json_cached` with only the provider faked:
    the schema the provider is held to is the headline contract, and the reply
    it permits is the one `write_headlines` applies."""
    import json
    from unittest.mock import Mock, patch

    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout

    runtime = pipeline.WorkflowRuntime(run_id="run-h", user_id=1, provider="openai", model="gpt-5.6-luna", llm_config={})
    runtime.event = Mock()
    sent: dict = {}

    def provider(**kwargs):
        sent.update(kwargs)
        return json.dumps({"name_skills": ["Python", "Snowflake"], "entries": [
            {"id": "experience:0", "headline": "Python · Airflow · Snowflake"},
        ]})

    with patch.object(pipeline, "generate_text", side_effect=provider), patch.object(layout, "generate_text", side_effect=provider), \
         patch.object(pipeline.run_checkpoint, "load", return_value=None), \
         patch.object(pipeline.run_checkpoint, "save", return_value=None), \
         patch.object(pipeline, "_is_cancelled", return_value=False), patch.object(fill, "_is_cancelled", return_value=False), patch.object(lint, "_is_cancelled", return_value=False), patch.object(planning, "_is_cancelled", return_value=False), patch.object(evidence, "_is_cancelled", return_value=False), patch.object(findings, "_is_cancelled", return_value=False), patch.object(layout, "_is_cancelled", return_value=False):
        out, name, _ = write_headlines(
            runtime, _draft(), resume_shape.default_shape(),
            role="Data Engineer", base_resume=BASE_RESUME, job_description=JOB_DESCRIPTION,
        )

    assert sent["json_schema"]["name"] == "resume_headliner"
    assert set(sent["json_schema"]["schema"]["properties"]) == {"name_skills", "entries"}
    assert out["resume"]["experience"][0]["subtitle"] == "Python · Airflow · Snowflake"
    assert name == "Data Engineer | Python · Snowflake"


def _with_subtitles(*subtitles: str, project: str = "") -> dict:
    draft = _draft()
    for entry, subtitle in zip(draft["resume"]["experience"], subtitles):
        entry["subtitle"] = subtitle
    draft["resume"]["projects"]["items"][0]["subtitle"] = project
    return draft


def test_restore_puts_back_headlines_a_later_pass_dropped():
    """Production: the final fill returned entries in the writer's schema; the
    model copied `subtitle` onto the first job and not the second."""
    from app.services.resumes.tailoring.prompts.headlines import restore_headlines

    checked = _with_subtitles("Python · Airflow · Snowflake", "Tableau · SQL Server", project="TypeScript · React")
    rewritten = _with_subtitles("Python · Airflow · Snowflake", "")
    del rewritten["resume"]["projects"]["items"][0]["subtitle"]
    rewritten["resume"]["experience"][1]["bullets"].append("Added by the fill pass.")

    out = restore_headlines(rewritten, checked, resume_shape.default_shape())["resume"]
    assert [e["subtitle"] for e in out["experience"]] == ["Python · Airflow · Snowflake", "Tableau · SQL Server"]
    assert out["projects"]["items"][0]["subtitle"] == "TypeScript · React"
    assert out["experience"][1]["bullets"][-1] == "Added by the fill pass."  # nothing else touched


def test_restore_matches_moved_and_reworded_entries_and_never_ships_an_unchecked_line():
    from app.services.resumes.tailoring.prompts.headlines import restore_headlines

    checked = _with_subtitles("Line A", "Line B")
    moved = _draft()
    moved["resume"]["experience"].reverse()
    out = restore_headlines(moved, checked, resume_shape.default_shape())["resume"]
    assert [e["subtitle"] for e in out["experience"]] == ["Line B", "Line A"]

    reworded = _draft()
    reworded["resume"]["experience"][0]["title"] = "Lead Data Engineer"
    out = restore_headlines(reworded, checked, resume_shape.default_shape())["resume"]
    assert [e["subtitle"] for e in out["experience"]] == ["Line A", "Line B"]

    added = _draft()
    added["resume"]["experience"].append({"title": "Intern", "company": "Elsewhere", "subtitle": "Unchecked claim", "bullets": ["x"]})
    out = restore_headlines(added, checked, resume_shape.default_shape())["resume"]
    assert out["experience"][2]["subtitle"] == ""


def test_restore_keeps_a_switched_off_section_off():
    from app.services.resumes.tailoring.prompts.headlines import restore_headlines

    shape = resume_shape.normalize({"entry_headlines": {"experience": False}})
    leaked = _with_subtitles("A model copied this", "and this")
    out = restore_headlines(leaked, _draft(), shape)["resume"]
    assert [e["subtitle"] for e in out["experience"]] == ["", ""]


def test_a_completed_run_keeps_every_headline_through_a_rewriting_pass(monkeypatch):
    """End to end: a later model pass returns the document without headlines
    (the writer's schema has no field for them) and they still ship."""
    from app.services.resumes.tailoring import pipeline
    from app.services.resumes.tailoring.stages import layout
    from app.services.resumes.tailoring.prompts.headlines import entry_lists
    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex
    from tests.test_page_aware_pipeline import _document, _state

    state = _state(_document(roles=1, projects=1))
    state["role_title"] = "Data Engineer"
    state["base_resume"] += (
        "\nSoftware Engineer, SwiftFit.app - Migrated the stack to Linux with PostgreSQL 18, Docker and systemd."
        "\nData Analyst, Northwind Analytics - automated reporting."
        "\nAWS Data Lakehouse - AWS Glue ETL pipelines with PySpark over Amazon S3."
    )
    runtime = state["runtime"]

    def reply(agent, stable_prefix, variable_suffix, max_tokens=30000):
        runtime.calls.append((agent, stable_prefix, variable_suffix))
        if agent == "resume_headliner":
            return {"name_skills": [], "entries": [
                {"id": "experience:0", "headline": "PostgreSQL · Docker · Linux"},
                {"id": "experience:1", "headline": "Automated reporting"},
                {"id": "projects:0", "headline": "AWS Glue · PySpark · Amazon S3"},
            ]}
        return None

    runtime.call_json_cached = reply

    def rewrite_without_headlines(runtime, state, final_resume, shape, verdict, budget):
        stripped = deepcopy(final_resume)
        for entries in entry_lists(stripped["resume"]).values():
            for entry in entries:
                entry.pop("subtitle", None)
        return stripped

    monkeypatch.setattr(pipeline, "_exchange_full_page_evidence", rewrite_without_headlines)
    monkeypatch.setattr(fill, "_exchange_full_page_evidence", rewrite_without_headlines)
    monkeypatch.setattr(lint, "_exchange_full_page_evidence", rewrite_without_headlines)
    monkeypatch.setattr(planning, "_exchange_full_page_evidence", rewrite_without_headlines)
    monkeypatch.setattr(evidence, "_exchange_full_page_evidence", rewrite_without_headlines)
    result = pipeline.complete_run_node(state)
    final = normalize_resume_for_latex(result["final_resume"])
    subtitles = {e["company"]: e["subtitle"] for e in final["experience"]}
    assert subtitles["SwiftFit.app"] == "PostgreSQL · Docker · Linux"
    assert subtitles["Northwind Analytics"] == "Automated reporting"
    project = next(i for i in final["additional_sections"][0]["items"] if i["title"] == "AWS Data Lakehouse")
    assert project["subtitle"] == "AWS Glue · PySpark · Amazon S3"
    assert "Automated reporting" in runtime.latex
