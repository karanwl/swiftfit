from __future__ import annotations
import logging
import json
import re
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, TypedDict
from sqlalchemy import func, select
from sqlalchemy import update as sa_update
from app.db import SessionLocal
from app.models.tables import AgentArtifact, AgentEvent, AgentRun, User
from app.services.resumes.tailoring import depth_allocation
from app.services.resumes.tailoring.prompts.prompts import (CORE_TAILORING_RULES, DEFAULT_TAILORING_PROMPT, build_fill_prompt, build_project_restore_prompt, build_simple_polish_prompt, build_single_stage_tailoring_prompt, fill_source_evidence, fill_headroom, plan_entry_allocation, plan_entry_loss, plan_entry_priority, plan_entry_unique_themes)
from app.services.resumes.tailoring.json_output import conforms_to_agent_schema, format_for_agent
from app.services.resumes.tailoring.rendering import layout_policy
from app.services.resumes.tailoring.rendering.layout_fit import fit_layout, page_verdict
from app.services.resumes.tailoring.rendering.rendering import (DEFAULT_FONT_SIZE_PT, DEFAULT_LINE_SPACING, DEFAULT_MARGIN_IN, available_sections, build_resume_latex)
from app.services.runs import run_checkpoint
from app.services.llm import STRICT_JSON, extract_json, generate_text, json_candidates, resolve_llm_options
from app.services.runs.agent_events import next_agent_event_sequence
from app.services.resumes.resume_storage import save_application_resume_latex

logger = logging.getLogger(__name__)

JSON_REPAIR_PREVIEW_CHARS = 24000

FINAL_OUTPUT_INSTRUCTION = (
    "\n\nFINAL OUTPUT: Return exactly one complete JSON object matching the output schema. "
    "Keep every supported fact the task requires; be concise only in presentation. "
    "Do not include alternatives, commentary, markdown, a second JSON object, or text after the final brace."
)

class ResumeGraphState(TypedDict, total=False):

    runtime: WorkflowRuntime
    base_resume: str
    job_description: str
    company: str
    role_title: str
    job_intent: dict[str, Any]
    positioning_plan: dict[str, Any]
    positioning_audit: dict[str, Any]
    job_analysis: dict[str, Any]
    draft_resume: dict[str, Any]
    final_resume: dict[str, Any]
    editorial_warnings: list[str]
    #: Set by `resume_filler_node` when it accepted a fill. Recorded on the run
    #: rather than acted on: the filler is the last pass, so nothing downstream
    #: needs to be told the length was deliberate.
    filled: bool
    strategy: dict[str, Any]
    mcp_servers: dict[str, Any]

class TailoringCancelled(Exception):
    pass

class ExternalStagePending(BaseException):
    """The graph reached an MCP-owned model call and published its work order.

    This deliberately does not derive from Exception: several existing optional
    model passes catch Exception to fall back, which must never treat an external
    assistant handoff as a failed provider call and silently skip a stage.
    """

class RetryableTailoringStageError(RuntimeError):
    """A required model pass did not complete and the queued run must retry.

    The worker already owns bounded retries, leases, and backoff. Swallowing
    this error inside a node used to mark a shorter pipeline as completed,
    making output quality depend on how busy the provider happened to be.

    `reset_after` carries the provider's own stated recovery delay when the
    failure was a rate limit, so the worker can defer the run to the reset
    instant instead of re-racing into the same token window on a 2-4s backoff.
    """

    def __init__(
        self,
        stage: str,
        reason: str,
        *,
        reset_after: float | None = None,
        feedback: str | None = None,
    ) -> None:
        self.stage = stage
        self.reason = reason
        self.reset_after = reset_after
        #: For an agent-executed run: the correction the assistant is sent with
        #: the re-issued stage, in place of the generic "was rejected (reason)".
        self.feedback = feedback
        super().__init__(f"{stage} could not complete: {reason}")

def _is_cancelled(run_id: str) -> bool:

    with SessionLocal() as session:
        row = session.execute(
            select(AgentRun.status, AgentRun.cancel_requested_at).where(AgentRun.id == run_id)
        ).first()
        if row is None:
            return False
        return row.status == "cancelled" or row.cancel_requested_at is not None

STAGE_TASK_BY_AGENT = {
    "job_intent_analyzer": "tailor_writing",
    "resume_positioning_planner": "tailor_writing",
    "plan_and_write_tailored_resume": "tailor_writing",
    # The filler WRITES — it restores evidence the draft cut — so it follows
    # the user's writing model, not the polisher's. Sending an additive pass to
    # a model chosen for cheap editing is how the restored bullets come back
    # worse than the ones they sit beside.
    "resume_filler": "tailor_writing",
    # The surgical selection repair also WRITES — it restores a required entry
    # the writer dropped — so it follows the writing model, not the polisher's.
    "resume_writer_repair": "tailor_writing",
    "resume_polisher": "tailor_polish",
    # Headlines are short edits on a finished page: the polishing model.
    "resume_headliner": "tailor_polish",
    "resume_positioning_auditor": "tailor_polish",
    "resume_positioning_repair": "tailor_writing",
    "resume_exact_fit": "tailor_polish",
    "extended_single_shot_writer": "tailor_writing",
    "extended_length_revision": "tailor_writing",
}

JSON_ERROR_WINDOW_CHARS = 120

def _initial_json_token_budget(agent: str, opts: dict[str, Any], variable_suffix: str, max_tokens: int) -> int:
    """Leave room for one answer, not several, on non-reasoning OpenAI passes.

    The Responses API's JSON-object mode has returned two full objects in one
    completion even when the task says JSON only. A 30k output budget lets a
    ~5k-character resume repeat several times. Reasoning calls retain their
    full budget because hidden thinking also consumes output tokens; a failed
    compact attempt can still regenerate with the caller's original budget.
    """
    if opts["provider"] != "openai" or opts["reasoning"]:
        return max_tokens
    if agent == "resume_positioning_planner":
        return min(max_tokens, 6000)
    # Polisher and filler both return an entire resume. The filler was
    # previously left at 30k and returned three ~6k-character resumes in one
    # answer. Size the FIRST attempt to its input draft rather than the entire
    # prompt (which also holds a long JD and positioning plan). The repair
    # attempt still has the original max_tokens if this cuts off a real answer.
    if agent in {"resume_filler", "resume_polisher"} and max_tokens >= 30000:
        draft = variable_suffix.rsplit("\ndraft_resume:\n", 1)[-1]
        if draft == variable_suffix:
            draft = variable_suffix.rsplit("\nvisible_resume:\n", 1)[-1]
        return min(max_tokens, max(4000, len(draft) // 2 + 1500))
    return max_tokens

def _json_error_window(exc: json.JSONDecodeError) -> str:

    doc, pos = exc.doc or "", exc.pos or 0
    return doc[max(0, pos - JSON_ERROR_WINDOW_CHARS) : pos + JSON_ERROR_WINDOW_CHARS]

@dataclass
class WorkflowRuntime:

    run_id: str
    user_id: int
    provider: str
    model: str
    llm_config: dict[str, Any]
    external_executor: bool = False
    tailoring_prompt: str = DEFAULT_TAILORING_PROMPT
    risk_notes: str = ""
    #: The user's chosen length/section structure, already normalized. Read
    #: once at run start with the persona and risk notes — the graph holds no
    #: session, so a node cannot go and fetch it later.
    shape: dict[str, Any] = field(default_factory=dict)
    api_key: str | None = None
    base_url: str | None = None
    reasoning: bool = True
    sequence: int = 0
    #: The fencing token of the claim that owns this run. A run executed through
    #: `work_queue.claim` carries the worker's `claimed_by` and a bumped
    #: `lease_epoch`; a run executed directly (the eval harness, tests) carries
    #: neither. Terminal status writes route through `run_state` with these, so a
    #: zombie worker that lost its lease cannot overwrite the new owner.
    claimed_by: str | None = None
    lease_epoch: int = 0
    #: PASSES THAT DID NOT RUN, retained in the result contract for historical
    #: runs and for any non-required future stages.
    #:
    #: Required stages are no longer fail-open. A provider timeout or 429 in
    #: polish/fill raises `RetryableTailoringStageError`, and the durable worker
    #: requeues the whole run. This field remains useful evidence for old runs,
    #: but a newly completed tailoring run should always carry an empty list.
    #: That distinction is material: over 90 graded runs, certificate selection
    #: was 69% correct at the writer and 85% after the polisher.
    #:
    #: Only genuine FAILURES belong here. A fill pass rejected for overshooting
    #: or for dropping evidence is the guard working exactly as designed, and
    #: recording that as degradation would bury the signal in normal operation.
    degraded: list[dict[str, str]] = field(default_factory=list)

    def degrade(self, agent: str, reason: str) -> None:

        self.degraded.append({"agent": agent, "reason": reason})
        logger.warning("pipeline.pass_skipped run_id=%s agent=%s reason=%s", self.run_id, agent, reason)

    def event(self, agent: str, status: str, message: str, data: dict[str, Any] | None = None) -> None:

        if self.external_executor:
            from app.services.integrations.external_tailoring import assert_drive_owner
            assert_drive_owner(self.run_id)
        with SessionLocal() as session:
            sequence = next_agent_event_sequence(session, self.run_id)
            session.add(
                AgentEvent(
                    run_id=self.run_id,
                    sequence=sequence,
                    agent=agent,
                    status=status,
                    message=message,
                    data=data or {},
                )
            )
            session.execute(
                sa_update(AgentRun)
                .where(AgentRun.id == self.run_id)
                .values(updated_at=func.now())
                .execution_options(synchronize_session=False)
            )
            session.commit()

    def artifact(self, name: str, data: dict[str, Any], kind: str = "json") -> dict[str, Any]:

        if self.external_executor:
            from app.services.integrations.external_tailoring import assert_drive_owner
            assert_drive_owner(self.run_id)
        with SessionLocal() as session:
            existing = session.scalar(
                select(AgentArtifact).where(AgentArtifact.run_id == self.run_id, AgentArtifact.name == name)
            )
            if existing:
                existing.data = data
                existing.kind = kind
            else:
                session.add(AgentArtifact(run_id=self.run_id, name=name, kind=kind, data=data))
            session.commit()
        return data

    def update_run(self, *, status: str | None = None, error: str | None = None, result: dict[str, Any] | None = None) -> None:

        if self.external_executor:
            from app.services.integrations.external_tailoring import assert_drive_owner
            assert_drive_owner(self.run_id)
        from app.services.runs import run_state

        with SessionLocal() as session:
            # TERMINAL TRANSITIONS ARE FENCED. A `completed`/`failed`/`cancelled`
            # write matches only while this runtime still owns the run; a zombie
            # worker that lost its lease gets zero rows and its result is dropped
            # instead of overwriting the new owner's. Non-terminal writes (result
            # and error alone) stay a plain update: they are data, not a verdict.
            if status in ("completed", "failed", "cancelled"):
                if self.external_executor:
                    from app.services.integrations.external_tailoring import terminal_transition
                    terminal_transition(self.run_id, status=status, error=error or "", result=result)
                else:
                    run_state._terminal_update(
                        session,
                        self.run_id,
                        self.claimed_by,
                        self.lease_epoch,
                        status=status,
                        error=error or "",
                        result=result,
                    )
                return
            if status == "running":
                run_state.set_running(session, self.run_id, self.claimed_by, self.lease_epoch)
                return

            run = session.get(AgentRun, self.run_id)
            if not run:
                return
            if error is not None:
                run.error = error
            if result is not None:
                run.result = result
            session.commit()

    def save_resume_latex(self, latex: str) -> None:
        if self.external_executor:
            from app.services.integrations.external_tailoring import assert_drive_owner
            assert_drive_owner(self.run_id)
        with SessionLocal() as session:
            save_application_resume_latex(session, self.run_id, latex)
            session.commit()

    def _retry_log_callback(self, payload: dict[str, Any]) -> None:

        self.event(
            "llm",
            "retry_more_tokens",
            f"Retrying with {payload.get('retry_max_tokens')} tokens because the prior response was too short or had no answer.",
            payload,
        )

    def _record_call(self, agent: str, raw: str, *, repair: bool = False) -> dict[str, Any]:

        parsed = extract_json(raw, repair=repair)
        if not isinstance(parsed, dict):
            parsed = {"items": parsed}
        self.event(agent, "completed", "Completed", {"keys": sorted(parsed.keys())})
        return parsed

    def _salvage_conforming_answer(
        self, agent: str, text: str, opts: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Recover a schema-conforming complete JSON answer from ``text``.

        Model replies sometimes append garbage or a truncated repeated copy
        after an otherwise complete, valid answer (leaked chat-template
        tokens, orphaned patch fragments, etc.). `json_candidates` finds every
        complete top-level JSON value in the reply; when the agent has a
        strict output schema, the last candidate that conforms to it is the
        model's final answer and no repair call is needed. When the agent has
        no schema (`conforms_to_agent_schema` returns ``None``), salvage is
        never attempted and the caller falls back to the existing repair flow.
        """

        candidates = json_candidates(text)
        if not candidates:
            return None
        chosen: Any = None
        chosen_index: int | None = None
        for index, candidate in enumerate(candidates):
            conforms = conforms_to_agent_schema(agent, candidate)
            if conforms is None:
                return None
            if conforms:
                chosen = candidate
                chosen_index = index
        if chosen_index is None:
            return None
        opts = opts or {}
        logger.warning(
            "pipeline.call_json.salvaged agent=%s provider=%s model=%s candidates=%s chosen_index=%s raw_chars=%s",
            agent,
            opts.get("provider"),
            opts.get("model"),
            len(candidates),
            chosen_index,
            len(text or ""),
        )
        parsed = chosen if isinstance(chosen, dict) else {"items": chosen}
        self.event(agent, "completed", "Completed", {"keys": sorted(parsed.keys())})
        return parsed

    def _record_call_with_repair(self, agent: str, raw: str, full_prompt: str, max_tokens: int) -> dict[str, Any]:

        try:
            return self._record_call(agent, raw, repair=True)
        except json.JSONDecodeError as exc:
            opts = self._options_for_agent(agent)
            logger.warning(
                "pipeline.call_json.invalid_json agent=%s provider=%s model=%s raw_chars=%s error=%s near=%r",
                agent,
                opts["provider"],
                opts["model"],
                len(raw or ""),
                exc,
                _json_error_window(exc),
            )
            salvaged = self._salvage_conforming_answer(agent, raw, opts)
            if salvaged is not None:
                return salvaged
            # A repeated answer is not a broken *example* to show the model:
            # copying the first 24k characters of a 60k reply often cuts off
            # halfway through another JSON value and encourages yet another
            # repetition. Re-run the original contract without that transcript.
            previous_response = (
                "" if exc.msg == "Extra data" else
                f"\nInvalid previous response:\n{str(raw or '')[:JSON_REPAIR_PREVIEW_CHARS]}"
            )
            repair_prompt = f"""{STRICT_JSON}
Your previous response was invalid. Answer the original task exactly once as one JSON value.
Do not repeat the answer or append any text after the closing brace.
Keep the result compact, escape quotes inside strings, and close every object and array.

Original task:
{full_prompt}{previous_response}"""
            repair_raw = generate_text(
                provider=opts["provider"],
                model=opts["model"],
                message=repair_prompt,
                max_tokens=max_tokens,
                api_key=opts["api_key"],
                base_url=opts["base_url"],
                system_message=f"You are the {agent} in an agentic resume tailoring system, repairing malformed JSON output. {STRICT_JSON}",
                json_mode=True,
                json_schema=format_for_agent(agent) if opts["provider"] == "openai" else None,
                reasoning=opts["reasoning"],
            )
            # repair=True here as well. The retry used to be parsed STRICTLY,
            # so a model that reproduced its own stray quote one character
            # over (which is what a repair prompt showing it the bad text
            # tends to do) failed the run without ever reaching the lenient
            # parser that would have accepted it.
            try:
                return self._record_call(agent, repair_raw, repair=True)
            except json.JSONDecodeError as repair_exc:
                logger.warning(
                    "pipeline.call_json.repair_failed agent=%s provider=%s model=%s raw_chars=%s repair_chars=%s error=%s near=%r",
                    agent,
                    opts["provider"],
                    opts["model"],
                    len(raw or ""),
                    len(repair_raw or ""),
                    repair_exc,
                    _json_error_window(repair_exc),
                )
                salvaged = self._salvage_conforming_answer(agent, repair_raw, opts)
                if salvaged is None:
                    salvaged = self._salvage_conforming_answer(agent, raw, opts)
                if salvaged is not None:
                    return salvaged
                # RETRYABLE, NOT TERMINAL. A malformed reply that even the
                # repair prompt could not rescue is a provider outcome, not a
                # verdict about this resume: the same stage succeeds on a
                # second attempt at least as often as the first one did. The
                # old 502 ended the run here and handed the user "the AI
                # returned malformed JSON"; the worker's bounded retry is the
                # mechanism that already exists for exactly this, so the stage
                # requeues instead.
                raise RetryableTailoringStageError(
                    agent, "malformed_json_after_repair",
                ) from repair_exc

    def _options_for_agent(self, agent: str) -> dict[str, Any]:

        if self.external_executor:
            return {"provider": "external_mcp", "model": "assistant", "api_key": None,
                    "base_url": None, "reasoning": False}
        task = STAGE_TASK_BY_AGENT.get(agent, "")
        if task and ((self.llm_config or {}).get("taskModels") or {}).get(task):
            return resolve_llm_options(self.llm_config, task=task)
        return {
            "provider": self.provider,
            "model": self.model,
            "api_key": self.api_key,
            "base_url": self.base_url,
            "reasoning": self.reasoning,
        }

    def _cached_call_plan(self, agent: str, stable_prefix: str, variable_suffix: str) -> dict[str, Any]:
        """Everything `call_json_cached` sends, plus the checkpoint key it binds.

        Shared with `discard_cached_pass` so a rejected answer is dropped under
        exactly the key it was saved under.
        """

        opts = self._options_for_agent(agent)
        # The last instruction the model sees must describe the output, not a
        # copied draft (or a job description with its own embedded directions).
        # Structured Outputs constrains syntax; this tells the model to give
        # exactly one finished answer without dropping evidence to be concise.
        variable_suffix += FINAL_OUTPUT_INSTRUCTION

        system_message = (
            f"You are the {agent} in an agentic resume tailoring system. {STRICT_JSON} "
            "Produce exactly one complete JSON object. Stop immediately after its closing brace; "
            "do not restart, revise, or repeat the answer."
        )
        system_cache_prefix = ""
        sent_stable_prefix = stable_prefix
        # The production Anthropic route can reuse an exact cached SYSTEM prefix
        # across writer, polisher, filler, and repair stages. Move the unchanged
        # shared rulebook there exactly once; candidate facts and stage-specific
        # instructions remain in their original user prompt. The same rulebook
        # becomes stronger, not weaker, at system priority. Other providers keep
        # the byte-for-byte prompt they already receive.
        if opts["provider"] == "anthropic" and CORE_TAILORING_RULES in stable_prefix:
            system_cache_prefix = CORE_TAILORING_RULES
            sent_stable_prefix = stable_prefix.replace(
                CORE_TAILORING_RULES,
                "The shared tailoring rulebook in the system message applies.",
                1,
            )

        # RESUME, DO NOT REPEAT. A required stage that cannot complete requeues
        # the whole run, which is correct — the alternative was shipping a
        # shorter pipeline and calling it done — but it used to mean a timeout
        # in the fill pass discarded five completed passes and their spend, and
        # three such rounds hit WORKER_MAX_ATTEMPTS and reached the user as a
        # failure. The passes that already succeeded are still true.
        #
        # The checkpoint binds the full logical contract AND the system
        # instructions. Relocating the shared rulebook for provider caching must
        # not let a future system-prompt change reuse an answer from an older
        # contract.
        contract_prompt = stable_prefix + variable_suffix
        checkpoint_contract = system_cache_prefix + system_message + contract_prompt
        key = run_checkpoint.step_key(agent, opts["provider"], opts["model"], checkpoint_contract)
        return {
            "opts": opts,
            "variable_suffix": variable_suffix,
            "system_message": system_message,
            "system_cache_prefix": system_cache_prefix,
            "sent_stable_prefix": sent_stable_prefix,
            "contract_prompt": contract_prompt,
            "key": key,
        }

    def discard_cached_pass(self, agent: str, stable_prefix: str, variable_suffix: str) -> None:
        """Forget a pass whose parsed answer the caller rejected.

        Without this, the requeue that a rejection triggers resumes straight
        back into the rejected answer and the retry can never differ.
        """

        key = self._cached_call_plan(agent, stable_prefix, variable_suffix)["key"]
        if self.external_executor:
            # The external replay owner reissues the rejected current request
            # and removes its checkpoint atomically with that transition.
            return
        run_checkpoint.discard(self.run_id, key)

    def call_json_cached(self, agent: str, stable_prefix: str, variable_suffix: str, max_tokens: int = 30000) -> dict[str, Any]:

        if _is_cancelled(self.run_id):
            raise TailoringCancelled(self.run_id)
        plan = self._cached_call_plan(agent, stable_prefix, variable_suffix)
        opts = plan["opts"]
        initial_max_tokens = _initial_json_token_budget(agent, opts, variable_suffix, max_tokens)
        variable_suffix = plan["variable_suffix"]
        system_message = plan["system_message"]
        system_cache_prefix = plan["system_cache_prefix"]
        sent_stable_prefix = plan["sent_stable_prefix"]
        contract_prompt = plan["contract_prompt"]
        key = plan["key"]
        if self.external_executor:
            from app.services.integrations import external_tailoring
            resumed = external_tailoring.checkpoint(self.run_id, key)
            if resumed is None:
                # The prompt already states its output shape, as it does on the
                # Anthropic API route (which sends no separate schema). Repeating
                # a JSON Schema here cost 1-4k characters per stage for nothing;
                # the cache prefix is always empty on this route.
                external_tailoring.publish(
                    self.run_id, key, agent,
                    {"prompt": contract_prompt, "system_message": system_message,
                     "max_output_tokens": max_tokens},
                )
                raise ExternalStagePending(self.run_id)
        else:
            resumed = run_checkpoint.load(self.run_id, key)
        if resumed is not None:
            self.event(
                agent, "completed",
                "Reusing this pass from the previous attempt",
                {"keys": sorted(resumed.keys()), "resumed": True},
            )
            logger.info("pipeline.checkpoint_hit run_id=%s agent=%s", self.run_id, agent)
            return resumed

        self.event(agent, "running", "Calling LLM", {"prompt": contract_prompt})
        raw = generate_text(
            provider=opts["provider"],
            model=opts["model"],
            stable_prefix=sent_stable_prefix,
            variable_suffix=variable_suffix,
            max_tokens=initial_max_tokens,
            api_key=opts["api_key"],
            base_url=opts["base_url"],
            system_message=system_message,
            system_cache_prefix=system_cache_prefix or None,
            cache_key=f"resume-tailor-{agent}-user-{self.user_id}",
            json_mode=True,
            json_schema=format_for_agent(agent) if opts["provider"] == "openai" else None,
            retry_log_callback=self._retry_log_callback,
            reasoning=opts["reasoning"],
        )
        parsed = self._record_call_with_repair(agent, raw, contract_prompt, max_tokens)
        run_checkpoint.save(self.run_id, key, agent, parsed)
        return parsed

def _named_list(resume: dict[str, Any], key: str, inner: str) -> list[Any]:

    value = resume.get(key)
    if isinstance(value, dict):
        value = value.get(inner)
    return list(value) if isinstance(value, list) else []

_ROLE_KEY_NOISE = {"inc", "ltd", "llc", "pvt", "co", "corp", "corporation", "company", "the", "and", "of"}

def _role_key(text: Any) -> set[str]:

    return {w for w in re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower()).split() if w not in _ROLE_KEY_NOISE}

def _role_dates_agree(plan_dates: set[str], role_dates: set[str]) -> bool | None:
    """Do two stated date ranges describe the same stint?

    YEARS DECIDE, and that is the point of reading dates at all: the writer may
    print "Jan 2020 - Dec 2022" where the plan copied the source's "2020 - 2022",
    and a YEAR is what makes two roles a candidate held at one employer different
    jobs. Token containment is the fallback when neither side states a year.
    Returns None when a range is missing, which is "no evidence", not a conflict.
    """

    if not plan_dates or not role_dates:
        return None
    plan_years = {token for token in plan_dates if len(token) == 4 and token.isdigit()}
    role_years = {token for token in role_dates if len(token) == 4 and token.isdigit()}
    if plan_years and role_years:
        return plan_years == role_years
    return plan_dates <= role_dates or role_dates <= plan_dates

def _role_match_score(entry: dict[str, Any], role: dict[str, Any]) -> tuple[int, int, int] | None:
    """How specifically a plan entry names a drafted role; None when it does not.

    THE EMPLOYER IS NOT AN IDENTITY. A candidate can hold two roles at one
    company, and the plan lists each separately, so employer tokens alone let the
    FIRST entry for that employer claim BOTH roles — the planner's per-role
    decisions collapse, and `enforce_role_plan` can remove the role it kept and
    keep the one it omitted. This is the identity rule that stops that:

    - a stated title that CONTRADICTS the drafted role's title is never a match,
      at the same employer or anywhere else: the entry names a sibling role;
    - an EXACT title beats a merely-contained one, so a vague earlier entry
      (`"Data"`) does not steal the role a later exact entry (`"Data Engineer"`)
      names. Containment stays available for the tolerant cases (a stray
      parenthetical or suffix) but it is never as specific as equality;
    - the employer still has to contain-match (the source's parenthetical, the
      page's clean name), still tolerant, still not "shares a word";
    - dates CONFIRM a match but never veto one whose title is exact, because the
      writer is allowed to correct a date the source states badly;
    - a plan entry that states only the employer is still a match (an older
      stored plan), and is scored below one that names the role.

    Returns `(title tier, dates agree, employer stated)`, compared in that order:

    - title tier: 2 exact, 1 proper containment, 0 not stated;
    - dates agree: 1 when both ranges are stated and describe the same stint;
    - employer stated: 1 when both sides name an employer that contain-matches.
    """

    if not isinstance(entry, dict) or not isinstance(role, dict):
        return None

    plan_employer = _role_key(entry.get("employer"))
    role_employer = _role_key(role.get("company"))
    plan_title = _role_key(entry.get("title"))
    role_title = _role_key(role.get("title"))

    employer_ok: bool | None = None
    if plan_employer and role_employer:
        # The shorter name is contained whole in the longer. Not "share a
        # word": "Keystone Guard" and "Acme Security" share one.
        employer_ok = plan_employer <= role_employer or role_employer <= plan_employer
    if employer_ok is False:
        # Two different employers are never the same job.
        return None

    title_tier = 0
    if plan_title:
        if not role_title:
            return None
        if plan_title == role_title:
            title_tier = 2
        elif plan_title <= role_title or role_title <= plan_title:
            title_tier = 1
        else:
            return None

    dates_ok = _role_dates_agree(_role_key(entry.get("dates")), _role_key(role.get("dates")))

    if employer_ok is None:
        # No employer on one side: only the title can identify the role, and a
        # stated range must not contradict it.
        if title_tier == 0 or dates_ok is False:
            return None
        return (title_tier, 1 if dates_ok is True else 0, 0)
    return (title_tier, 1 if dates_ok is True else 0, 1)

def _role_plan_assignments(
    roles: list[Any], plan: dict[str, Any] | None,
) -> list[dict[str, Any] | None]:
    """One plan entry per drafted role, and one role per plan entry.

    THE ASSIGNMENT IS ONE-TO-ONE, WHICH IS WHAT MAKES AN OMIT SAFE. Matching each
    role independently would let one plan entry answer for two roles at a shared
    employer, and executing that entry would delete a job the plan never named.
    Candidates are ranked by how specifically they match (`_role_match_score`),
    then by plan order and document order, so the result is deterministic — and a
    role nothing matches is left unplanned rather than guessed at.
    """

    entries = (plan or {}).get("role_plan") if isinstance(plan, dict) else None
    if not isinstance(entries, list):
        return [None] * len(roles)

    pairs: list[tuple[int, int, int, int, int]] = []
    for entry_index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        for role_index, role in enumerate(roles):
            score = _role_match_score(entry, role)
            if score is not None:
                title_tier, dates_agree, employer_stated = score
                pairs.append((title_tier, dates_agree, employer_stated, entry_index, role_index))
    # MOST SPECIFIC FIRST — exact title before containment, then a confirming
    # date range, then a stated employer — with plan order and document order as
    # the deterministic tie-break. A vague entry can therefore only claim what a
    # more specific entry has not already claimed.
    pairs.sort(key=lambda pair: (-pair[0], -pair[1], -pair[2], pair[3], pair[4]))

    assigned: list[dict[str, Any] | None] = [None] * len(roles)
    used: set[int] = set()
    for _title, _dates, _employer, entry_index, role_index in pairs:
        if assigned[role_index] is not None or entry_index in used:
            continue
        assigned[role_index] = entries[entry_index]
        used.add(entry_index)
    return assigned

def _role_depth_entries(
    resume: dict[str, Any], plan: dict[str, Any] | None,
) -> list["depth_allocation.Entry"]:

    roles = [r for r in (resume.get("experience") or []) if isinstance(r, dict)]
    assignments = _role_plan_assignments(roles, plan)
    return [
        depth_allocation.Entry(
            key=index,
            count=len([b for b in (role.get("bullets") or []) if str(b or "").strip()]),
            priority=plan_entry_priority(assignments[index]),
        )
        for index, role in enumerate(roles)
    ]

_FIT_MIN_ROLE_BULLETS = 2

_FIT_MIN_PROJECT_BULLETS = 2

def _fit_rank(resume: dict[str, Any]) -> list[tuple[int, int, int, str]]:
    """Every cuttable bullet, least worth keeping first.

    Each entry is (tier, page_order, -length, ref) so a stable sort walks the
    roles from the bottom of the page up, and within a role prefers the cut that
    frees the most height.
    """

    from app.services.resumes.tailoring.stages.quality import judge_bullet

    entries: list[tuple[int, int, int, str]] = []

    def consider(ref: str, text: str, order: int) -> None:
        verdict = judge_bullet(text)
        if verdict.is_interchangeable:
            tier = 0          # no number and nothing named: no loss at all
        elif not verdict.is_proof:
            tier = 1          # names the work, not the result
        else:
            tier = 2          # real evidence; only cut when nothing else can go
        entries.append((tier, order, -len(text), ref))

    for index, role in enumerate(resume.get("experience") or []):
        if not isinstance(role, dict):
            continue
        for position, bullet in enumerate(role.get("bullets") or []):
            if str(bullet or "").strip():
                consider(f"experience:{index}:{position}", str(bullet), index)
    projects = resume.get("projects")
    items = projects.get("items") if isinstance(projects, dict) else None
    for index, project in enumerate(items or []):
        if not isinstance(project, dict):
            continue
        for position, bullet in enumerate(project.get("bullets") or []):
            if str(bullet or "").strip():
                # AFTER EVERY EMPLOYMENT BULLET OF THE SAME TIER. A project is
                # the weaker claim, so `order` is offset past the roles.
                consider(
                    f"projects:{index}:{position}", str(bullet),
                    10_000 + index,
                )
    return sorted(entries)

def _drop_bullet(resume: dict[str, Any], ref: str) -> None:
    section, index, position = ref.split(":")
    index, position = int(index), int(position)
    if section == "experience":
        bullets = resume["experience"][index].get("bullets") or []
        if position < len(bullets):
            bullets.pop(position)
    else:
        bullets = resume["projects"]["items"][index].get("bullets") or []
        if position < len(bullets):
            bullets.pop(position)

def _bullet_counts(resume: dict[str, Any]) -> Counter:
    counts: Counter = Counter()
    for index, role in enumerate(resume.get("experience") or []):
        if isinstance(role, dict):
            counts[f"experience:{index}"] = len([
                b for b in (role.get("bullets") or []) if str(b or "").strip()
            ])
    projects = resume.get("projects")
    items = projects.get("items") if isinstance(projects, dict) else None
    for index, project in enumerate(items or []):
        if isinstance(project, dict):
            counts[f"projects:{index}"] = len([
                b for b in (project.get("bullets") or []) if str(b or "").strip()
            ])
    return counts

def _may_cut(ref: str, counts: Counter) -> bool:
    """Whether this entry can still afford to lose the bullet.

    A ROLE KEEPS TWO, A PROJECT KEEPS TWO. One bullet is a summary of a job
    rather than a record of it, and a role the page cannot afford is a role to
    drop whole — which this pass never does. A project has the same floor for a
    different reason: one bullet is not a shorter project, it is a fragment of
    one, and the rulebook says a project is shown at full depth or not at all.
    """

    section, index, _position = ref.split(":")
    floor = _FIT_MIN_ROLE_BULLETS if section == "experience" else _FIT_MIN_PROJECT_BULLETS
    return counts[f"{section}:{index}"] > floor

def _measure(
    draft: dict[str, Any], sections: list[str], hidden: list[str], max_pages: int,
    hold: dict[str, float] | None = None,
) -> float:
    """Pages at the layout the renderer would resolve, or infinity if unmeasurable."""

    try:
        fitted = fit_layout(
            draft,
            section_order=sections or None,
            hidden_sections=hidden or None,
            max_pages=max_pages,
            relax=True,
            hold=hold,
        )
        return float(fitted.get("estimated_pages") or 0.0)
    except Exception:
        logger.warning("pipeline.fit_measure_failed", exc_info=True)
        return float("inf")

def fit_to_budget(
    resume: dict[str, Any],
    *,
    sections: list[str],
    hidden: list[str],
    max_pages: int,
    aim: int,
    hold: dict[str, float] | None = None,
    plan: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Return a resume that fits `max_pages`, and a plain-language list of cuts.

    THE CUTS TRADE EVIDENCE FOR THE PAGE THE USER ASKED FOR, and that trade is
    the user's to know about — so every removal is named in the second value and
    surfaces in the run's events. Nothing here rewrites a line, and nothing here
    removes an entry the document is made of: education and certifications are
    facts, not length.

    THE PLAN PRICES THE WHOLE ENTRIES, ACROSS SECTIONS. `plan` is the
    positioning plan the rest of the run was built on, and its comparable
    `priority` on `role_plan` / `project_plan` is what decides which whole entry
    goes first when the page overflows — so a project carrying a qualification
    nothing else proves survives an unrelated role the planner had already ranked
    weaker. The parameter is optional, and the fallback is NOT section-first: a
    missing or malformed plan orders the whole entries by what each one actually
    carries (the plan's `decision` where it states one, then unique-theme
    coverage, then `judge_bullet` evidence strength) and only then by the tail, so
    neither section is spent before the other on the fitter's own authority.

    WHEN AN ENTRY HAS A HEADLINE, a small balance pass first takes only weak
    surplus bullets from long entries, never proof or either of an entry's last
    two bullets. This pays for the new printed lines before a whole job or
    project is even offered for removal. If there is no slack, the existing
    plan-aware whole-entry and final bullet-cut rules still apply.

    THE PLAN ALSO PRICES BULLETS WITHIN A SECTION (task-4, USER DECISION
    2026-09-25), before any whole entry is on the table. Step 1's "aim" cut is
    each role's `depth_allocation` ALLOWANCE — its own aim, topped up by slack
    a lower-priority sibling role in the SAME section leaves unused — not a
    flat number every role is held to regardless of the plan's own ranking of
    it. See `depth_allocation`'s module docstring for the full rule and the
    production defect (run 4648b28c) it replaces.
    """

    original = resume.get("resume") if isinstance(resume.get("resume"), dict) else resume
    if not isinstance(original, dict):
        return resume, []

    # A FRAGMENT IS NOT A LENGTH PROBLEM, SO THE SWEEP IS NOT INSIDE THE BAIL-OUT
    # BELOW. A project holding one bullet is a document defect that arrives from
    # the WRITER — run bc5e84cc shipped one on a page with room to spare — and a
    # `fit_to_budget` that only looks at documents which overflow would never see
    # it. `complete_run_node` sweeps every document for that reason; this pass
    # only makes sure a cut it makes cannot create one.
    pages = _measure(resume, sections, hidden, max_pages, hold)
    if pages <= max_pages:
        return resume, []

    working = deepcopy(resume)
    doc = working.get("resume") if isinstance(working.get("resume"), dict) else working
    start_pages = pages
    cuts: list[str] = []

    # ── 1. Above the aim ──
    #
    # A role over its aim is holding lines the writer was never asked for. This
    # is the cheapest lever and it is section-neutral: every role is returned to
    # its aim before any whole entry is priced.
    #
    # SECTION-BUDGET AWARE (task-4, USER DECISION 2026-09-25). "Its aim" used
    # to mean the flat depth for every role — cutting a plan priority-1 role
    # back to 5 while a priority-5 role sat at 2 was exactly the production
    # defect (run 4648b28c). The cut here is now each role's
    # `depth_allocation` ALLOWANCE: its own aim, topped up by slack a
    # lower-priority sibling role leaves unused, up to the hard ceiling. A
    # role still over its allowance after that redistribution is holding
    # lines the SECTION, not merely the flat depth, cannot afford — cutting
    # every such role down to its allowance in one pass is what "cuts the
    # lowest-priority entries' excess first" reduces to here: a
    # higher-priority role's excess was, by construction of
    # `depth_allocation.allocate_section`, already covered by slack before a
    # lower-priority role's was, so the only excess reaching this cut at all
    # is excess a lower-priority role's slack could not absorb.
    role_entries_for_fit = _role_depth_entries(doc, plan)
    role_fit_allocation = depth_allocation.allocate_section(role_entries_for_fit, aim)
    for index, role in enumerate(doc.get("experience") or []):
        if not isinstance(role, dict):
            continue
        # THE TAIL IS WHAT GOES, in the document's own order: the rulebook tells
        # the writer to lead each role with its strongest evidence, so position
        # is the ranking this cut has to work from.
        bullets = list(role.get("bullets") or [])
        allowance = role_fit_allocation.allowance(index)
        if len(bullets) > allowance:
            removed = len(bullets) - allowance
            role["bullets"] = bullets[:allowance]
            cuts.append(
                f'{role.get("company") or role.get("title") or f"role {index + 1}"}: '
                f'{removed} bullet(s) above the {allowance}-bullet aim cut'
            )

    if cuts:
        pages = _measure(working, sections, hidden, max_pages, hold)
        if pages <= max_pages:
            return working, cuts

    # Headlines add real printed lines to each job and project. Before spending
    # an entire entry to pay for them, trade surplus *weak* bullets from the
    # longest entries. Keep every role/project at its two-bullet floor and leave
    # proof alone: a headline must not turn another entry into a one-line stub
    # or erase a project merely because its older length allocation knew nothing
    # about the new lines. Without entry headlines retain the existing plan-aware
    # whole-entry order. Re-measure after each cut, never guess the line cost.
    has_entry_headlines = any(
        isinstance(entry, dict) and str(entry.get("subtitle") or "").strip()
        for entries in (doc.get("experience") or [], _named_list(doc, "projects", "items"))
        for entry in entries
    )
    if has_entry_headlines:
        while pages > max_pages:
            counts = _bullet_counts(doc)
            ranked = sorted(
                (
                    (tier, -(counts[f"{ref.rsplit(':', 1)[0]}"] -
                             (_FIT_MIN_ROLE_BULLETS if ref.startswith("experience:") else _FIT_MIN_PROJECT_BULLETS)),
                     order, length, ref)
                    for tier, order, length, ref in _fit_rank(doc)
                    if tier < 2 and _may_cut(ref, counts)
                ),
            )
            if not ranked:
                break
            ref = ranked[0][-1]
            section, index, _position = ref.split(":")
            index = int(index)
            entry = (doc["experience"][index] if section == "experience"
                     else doc["projects"]["items"][index])
            where = (entry.get("company") or entry.get("title") or f"role {index + 1}") if section == "experience" else (
                f'project "{entry.get("name") or "untitled"}"'
            )
            _drop_bullet(doc, ref)
            cuts.append(f"{where}: weak surplus bullet cut to balance the headline lines")
            pages = _measure(working, sections, hidden, max_pages, hold)
        if pages <= max_pages:
            return working, cuts

    # ── 2. Whole entries, priced ACROSS sections ──
    #
    # THE DEFECT THIS REPLACES. The old loop could only drop a project, so on
    # overflow it spent the whole project list before a role could be considered
    # at all — even a role the plan had already decided to omit, and even when
    # the projects it took were the page's strongest evidence for a
    # qualification. The candidates below are BOTH sections ranked against each
    # other by the plan's own comparable priority (and, without one, by what each
    # entry actually carries), taken ONE at a time and re-measured, so the fit
    # stops at the first cut that fits rather than taking a section's worth of
    # evidence to pay for a quarter page.
    #
    # A WHOLE ROLE IS THE BIGGER HAMMER, SO IT IS PRICED, NOT ASSUMED. A role is
    # offered only while more than one remains, and the fallback protects one the
    # plan decided `keep`; every other candidate is dropped one at a time and
    # re-measured, so a fit that a single weak bullet could have bought is not
    # paid for with a section.
    while True:
        candidates = _whole_entry_cut_candidates(doc, plan)
        if not candidates:
            break
        chosen = candidates[0]
        _drop_whole_entry(doc, chosen)
        cuts.append(_whole_entry_cut_message(chosen))
        pages = _measure(working, sections, hidden, max_pages, hold)
        if pages <= max_pages:
            return working, cuts

    # ── 3. The weakest bullets, one at a time, stopping the moment it fits ──
    #
    # EVERY RETURN PATH SWEEPS FIRST. A cut can leave a project on one bullet,
    # and a page that fits with a fragment on it is still a page the rulebook
    # forbids — so the sweep runs before the fit is checked, not only when the
    # loop runs out. One at a time rather than a computed count, because a resume
    # is measured in wrapped LINES: removing a two-line bullet and removing a
    # one-line bullet both count as one, and only a measurement says which was
    # enough.
    cuttable = len(_fit_rank(doc))
    for _attempt in range(cuttable + 1):
        pages, cuts = _drop_fragment_projects(doc, working, sections, hidden, max_pages, cuts, hold)
        if pages <= max_pages:
            return working, cuts
        counts = _bullet_counts(doc)
        # THE LIST IS ALREADY SORTED WEAKEST FIRST, so the first ref its own
        # entry can still afford to lose is the cut. Re-checking against the
        # CURRENT counts matters: removing a bullet changes what the next one
        # may take, and no entry may be driven below its floor.
        ranked = [ref for *_, ref in _fit_rank(doc) if _may_cut(ref, counts)]
        if not ranked:
            break
        ref = ranked[0]
        section, index, position = ref.split(":")
        _drop_bullet(doc, ref)
        if section == "experience":
            role = doc["experience"][int(index)]
            where = role.get("company") or role.get("title") or f"role {int(index) + 1}"
        else:
            project = doc["projects"]["items"][int(index)]
            where = project.get("name") if isinstance(project, dict) else ""
            where = f'project "{where or "untitled"}"'
        cuts.append(f"{where}: weakest bullet cut for length")

    # ── 4. Out of levers ──
    #
    # NOT A FAILURE AND NOT A REASON TO KEEP CUTTING. What is left is a page whose
    # every remaining line is aimed-for evidence, and a person would rather have
    # those lines than a shorter document. Shipping over budget is the lesser
    # defect; the caller reports it. The fragment sweep runs once more first, so
    # the document the caller reports on holds no project the rulebook forbids.
    pages, cuts = _drop_fragment_projects(doc, working, sections, hidden, max_pages, cuts, hold)
    if pages > max_pages:
        return working, cuts + [
            f"still about {pages:.1f} pages after every length cut — "
            f"the remaining bullets all carry evidence"
        ]
    return working, cuts

def _role_label(role: Any, index: int) -> str:
    if not isinstance(role, dict):
        return f"role {index + 1}"
    return " — ".join(
        str(role.get(key) or "").strip() for key in ("title", "company") if role.get(key)
    ) or f"role {index + 1}"

def _project_match_score(entry: dict[str, Any], project: Any) -> tuple[int, int] | None:
    """How specifically a plan entry names a drafted project; None when it does not.

    THE SAME IDENTITY RULE AS THE ROLES. Token containment in either direction
    keeps "Revenue Forecasting Service" matching a page that prints "Revenue
    Forecasting", but containment alone is many-to-one: a one-word entry like
    "Data" is a subset of every project name holding that word, and first-match
    resolution then lets ONE omit entry delete several projects the plan never
    named. The score makes the resolution unique and specific:

    - exact token equality outranks containment (tier 2 against tier 1), and
    - within a tier the entry sharing MORE tokens wins, so "Data Warehouse"
      takes "Data Warehouse Platform" over "Data Lake".

    The caller consumes each entry at most once (`_project_plan_assignments`),
    so even a genuinely ambiguous one-word entry can only ever name one project.
    """

    if not isinstance(entry, dict):
        return None
    name = project.get("name") if isinstance(project, dict) else project
    key = _role_key(name)
    entry_key = _role_key(entry.get("name"))
    if not key or not entry_key:
        return None
    if entry_key == key:
        return (2, len(key))
    if entry_key <= key or key <= entry_key:
        return (1, len(entry_key & key))
    return None

def _project_plan_assignments(
    projects: list[Any], plan: dict[str, Any] | None,
) -> list[dict[str, Any] | None]:
    """One plan entry per drafted project, and one project per plan entry.

    The project-side twin of `_role_plan_assignments`, and it exists for the same
    reason: `project_plan: omit` is executed deterministically, so a single entry
    must never be allowed to remove more than the one project it names.
    """

    entries = (plan or {}).get("project_plan") if isinstance(plan, dict) else None
    if not isinstance(entries, list):
        return [None] * len(projects)

    pairs: list[tuple[int, int, int, int]] = []
    for entry_index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        for project_index, project in enumerate(projects):
            score = _project_match_score(entry, project)
            if score is not None:
                pairs.append((score[0], score[1], entry_index, project_index))
    pairs.sort(key=lambda pair: (-pair[0], -pair[1], pair[2], pair[3]))

    assigned: list[dict[str, Any] | None] = [None] * len(projects)
    used: set[int] = set()
    for _tier, _shared, entry_index, project_index in pairs:
        if assigned[project_index] is not None or entry_index in used:
            continue
        assigned[project_index] = entries[entry_index]
        used.add(entry_index)
    return assigned

def _project_label(project: Any) -> str:
    name = project.get("name") if isinstance(project, dict) else project
    return f'project "{str(name or "untitled")}"'

_WHOLE_ENTRY_CUT_ORDER: dict[str, dict[str, int]] = {
    "experience": {"omit": 0, "header": 1, "trim": 2, "keep": 3},
    "projects": {"omit": 0, "header": 1, "trim": 2, "keep": 3},
}

_UNPLANNED_ENTRY_CUT_ORDER = 2

def _planned_decision(
    entry: dict[str, Any] | None, section: str,
) -> str | None:
    """The recognised decision this plan entry states, or None."""

    decision = plan_entry_allocation(entry)
    return decision if decision in _WHOLE_ENTRY_CUT_ORDER[section] else None

def _entry_evidence_strength(entry: Any) -> tuple[int, int]:
    """How much of this entry is evidence rather than description.

    THE NEUTRAL FALLBACK'S ONLY MEASURE. Without a comparable plan ranking the
    fitter cannot know which section carries this posting's evidence, so it uses
    the one value measure the repository already trusts — `judge_bullet`, the
    same verdict `_fit_rank` ranks individual bullets by. `(proof, substantive)`:
    a proof bullet names a result or a number, a substantive one names the work,
    and an interchangeable one could belong to anyone. The entry with the least
    proof is the cheapest whole cut, WHICHEVER SECTION IT CAME FROM — which is
    what keeps the fallback from being a section preference in disguise.
    """

    from app.services.resumes.tailoring.stages.quality import judge_bullet

    bullets = entry.get("bullets") if isinstance(entry, dict) else None
    proof = 0
    substantive = 0
    for bullet in bullets or []:
        text = str(bullet or "").strip()
        if not text:
            continue
        verdict = judge_bullet(text)
        if verdict.is_proof:
            proof += 1
        if not verdict.is_interchangeable:
            substantive += 1
    return (proof, substantive)

def _whole_entry_cut_candidates(
    doc: dict[str, Any], plan: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Every whole entry the fitter may drop, cheapest hiring value first.

    ONE ORDERING ACROSS BOTH SECTIONS, in two regimes:

    - WHEN EVERY CANDIDATE STATES A `priority`, that single scale is the order.
      It is the planner's own cross-section ranking (1 = strongest), so a role at
      5 yields before a project at 2 whatever the role's employment status,
      recency or tenure. Ties are broken by `unique_themes` — the entry with FEWER
      unique themes goes first, because an entry that alone proves a theme is the
      one whose loss leaves that qualification unproven.
    - WHEN THE RANKING IS PARTIAL OR ABSENT (an older stored plan, a malformed
      one, or no plan at all), NO SECTION GETS PRIORITY. The fallback orders by
      the plan's `decision` where it states one (`omit` before `header` before
      `trim`), then by unique-theme coverage, then by the entry's own evidence
      strength, and only then falls back to the tail. A partial ranking is not a
      comparable one, so no number is invented for the entries that lack it and
      the fitter never decides on its own authority that a project outranks a
      job.

    Roles are offered only while more than one would remain, so the page stays a
    record of employment. A `keep` role is protected in the fallback, and so is
    an unplanned role that carries real evidence — the fallback may only cut a
    job it can show proves nothing, or one the plan itself priced low.

    A `keep` ENTRY IS PROTECTED FROM A WHOLE-ENTRY CUT IN BOTH REGIMES, roles and
    projects alike (production defect, run fe851dcb: a priority-4 `keep` role was
    deleted whole while a comparable global ranking was in force, because the
    `ranked` branch below used `priority` alone and never read `decision` at all —
    the plan's own "print this" was not even consulted). `keep` means the
    planner decided this evidence belongs on the page; `priority` decides ORDER
    among entries the plan is willing to lose (`trim`, `header`, `omit`), never
    whether a `keep` entry is one of them. A `keep` entry that is still too heavy
    for the page is bullet-trimmed by the earlier aim cut and the later
    weakest-bullet sweep, never deleted outright, down to its floor — and a page
    that still overflows with every entry at its floor reports the honest
    overflow (step 4) rather than erasing a kept entry to force a fit.
    """

    pool: list[dict[str, Any]] = []

    def candidate(
        section: str, index: int, label: str, entry: dict[str, Any] | None, body_entry: Any,
    ) -> None:
        pool.append({
            "section": section,
            "index": index,
            "label": label,
            "decision": _planned_decision(entry, section),
            "priority": plan_entry_priority(entry),
            "coverage": len(plan_entry_unique_themes(entry)),
            # THE DOCUMENT'S OWN BULLETS, not the plan entry's: evidence strength
            # is a property of what printed, and the plan states a rank, not text.
            "evidence": _entry_evidence_strength(body_entry),
            "reason": str((entry or {}).get("reason") or "").strip(),
            "loss": plan_entry_loss(entry),
        })

    roles = doc.get("experience") if isinstance(doc.get("experience"), list) else []
    # ONE ENTRY, ONE ENTRY: the same one-to-one resolution the deterministic
    # enforcement uses, so pricing agrees with execution and an ambiguous name
    # cannot claim two candidates' decisions at once.
    role_entries = _role_plan_assignments(roles, plan)
    if len(roles) > 1:
        for index, role in enumerate(roles):
            if isinstance(role, dict):
                candidate(
                    "experience", index, _role_label(role, index),
                    role_entries[index], role,
                )
    projects = _named_list(doc, "projects", "items")
    project_entries = _project_plan_assignments(projects, plan)
    for index, project in enumerate(projects):
        candidate(
            "projects", index, _project_label(project),
            project_entries[index], project,
        )

    # A PROJECT IS THE FINAL TIE-BREAK, NOT THE FIRST MOVE: `_fit_rank` treats a
    # project as the weaker claim, so when decision, coverage and evidence are all
    # equal the project is the safer whole cut — but nothing above this line ever
    # prefers a section. The tail goes before the head inside a section because
    # the writer ranks its own entries strongest-first.
    def section_tiebreak(entry: dict[str, Any]) -> tuple[bool, int]:
        return (entry["section"] != "projects", -entry["index"])

    ranked = bool(pool) and all(entry["priority"] is not None for entry in pool)
    if ranked:
        # `keep` IS NOT MERELY "eligible to print" — the plan already decided
        # this evidence belongs on the page, and that decision is not
        # overridden by a comparable priority number. Only `trim`, `header` and
        # `omit` entries (and any entry the plan left unstated) are offered for
        # a whole-entry cut; priority still orders THAT pool, exactly as before.
        # An entry that could not be resolved to a plan decision at all
        # (`decision is None`, e.g. a role with no matching `role_plan` item) is
        # left offerable, matching the fallback's own treatment of "unplanned".
        rankable = [entry for entry in pool if entry["decision"] != "keep"]
        return sorted(
            rankable,
            key=lambda entry: (
                -entry["priority"],
                entry["coverage"],
                *section_tiebreak(entry),
            ),
        )

    # A WHOLE JOB IS ONLY CUT WITHOUT A PLAN WHEN IT PROVES NOTHING. An
    # unplanned role carrying a metric or a named system has evidence the fitter
    # has no comparable way to rank against a project's, and guessing would be
    # inventing relevance neither the plan nor the posting supplied; a role with
    # no proof bullet at all is the one unambiguous "loses less". A role the plan
    # DID price (`trim`/`header`/`omit`) is cuttable on the plan's authority.
    offerable = [
        entry for entry in pool
        if not (
            entry["section"] == "experience"
            and (
                entry["decision"] == "keep"
                or (entry["decision"] is None and entry["evidence"][0] > 0)
            )
        )
    ]
    if not offerable:
        return []

    def fallback_key(entry: dict[str, Any]) -> tuple[int, int, tuple[int, int]]:
        return (
            _WHOLE_ENTRY_CUT_ORDER[entry["section"]].get(entry["decision"], _UNPLANNED_ENTRY_CUT_ORDER),
            entry["coverage"],
            entry["evidence"],
        )

    # WITHOUT A COMPARABLE RANK, ONLY SOMETHING STRICTLY STRONGER JUSTIFIES A
    # WHOLE-ENTRY CUT. When every candidate is equally valuable there is no
    # "loses less" to appeal to, and deleting employment history (or a page's
    # only strong evidence) to save a page is not a decision the fitter may make
    # on its own authority — it reports the honest overflow instead. This is what
    # keeps the plan-less fallback safe while still letting evidence rank the
    # whole entries against each other across sections.
    strongest = max(fallback_key(entry) for entry in offerable)
    offerable = [entry for entry in offerable if fallback_key(entry) < strongest]
    return sorted(
        offerable,
        key=lambda entry: (*fallback_key(entry), *section_tiebreak(entry)),
    )

def _drop_whole_entry(doc: dict[str, Any], candidate: dict[str, Any]) -> None:
    """Remove the entry this candidate names, whole and nothing else."""

    if candidate["section"] == "experience":
        roles = doc.get("experience")
        if isinstance(roles, list) and candidate["index"] < len(roles):
            roles.pop(candidate["index"])
        return
    items = _named_list(doc, "projects", "items")
    if candidate["index"] < len(items):
        items.pop(candidate["index"])
    _set_project_items(doc, items)

def _whole_entry_cut_message(candidate: dict[str, Any]) -> str:
    """Every cut named for the person whose resume it is, plan pricing included.

    The plan's own `priority` says how expensive the cut was, its `decision` says
    what the planner had already chosen, and its `reason`/`loss` say why the entry
    was priced low and which source evidence disappears. All of it belongs in the
    log, because a cut nobody is told about is a line that vanished.
    """

    parts: list[str] = []
    if candidate.get("priority") is not None:
        parts.append(f"the positioning plan ranked it priority {candidate['priority']}")
    if candidate.get("decision"):
        parts.append(f"decision {str(candidate['decision']).upper()}")
    reason = str(candidate.get("reason") or "").strip()
    if reason:
        parts.append(reason)
    loss = str(candidate.get("loss") or "").strip()
    if loss:
        parts.append(f"the page loses {loss}")
    suffix = f" — {'; '.join(parts)}" if parts else ""
    return f'{candidate["label"]} dropped for length{suffix}'

def _set_project_items(body: dict[str, Any], items: list[Any]) -> None:
    if isinstance(body.get("projects"), dict):
        body["projects"]["items"] = items
    else:
        body["projects"] = items

def _drop_fragment_projects(
    doc: dict[str, Any],
    working: dict[str, Any],
    sections: list[str],
    hidden: list[str],
    max_pages: int,
    cuts: list[str],
    hold: dict[str, float] | None = None,
) -> tuple[float, list[str]]:
    """The fitter's own sweep: drop any fragment a cut just created, re-measure.

    `_may_cut` already refuses to take a project below the floor, so this exists
    for the document that ARRIVED with one — the fitter is not the only caller
    and a page that fits is not swept above. Safe in the direction that matters:
    it never adds a line, and it can only free space.
    """

    projects = doc.get("projects")
    items = projects.get("items") if isinstance(projects, dict) else None
    if items:
        kept: list[Any] = []
        changed = False
        for project in items:
            bullets = [
                b for b in ((project.get("bullets") or []) if isinstance(project, dict) else [])
                if str(b or "").strip()
            ]
            if len(bullets) < _FIT_MIN_PROJECT_BULLETS:
                name = (project.get("name") if isinstance(project, dict) else "") or "untitled"
                cuts = cuts + [
                    f'project "{name}" dropped: one bullet is a fragment, not a project'
                ]
                changed = True
                continue
            kept.append(project)
        if changed:
            projects["items"] = kept
    return _measure(working, sections, hidden, max_pages, hold), cuts

def _layout_phrase(pins: dict[str, Any]) -> str:
    """The saved typography, in the words a person reads in the error."""

    def number(key: str, fallback: float) -> float:
        try:
            return float(pins.get(key))
        except (TypeError, ValueError):
            return fallback

    return (
        f"{number('font_size_pt', 10.0):g}pt type, "
        f"{number('margin_vertical_in', 0.5):.2f}in vertical and "
        f"{number('margin_horizontal_in', 0.5):.2f}in horizontal margins, "
        f"{number('line_spacing', 1.0):.2f} line spacing"
    )

ONE_PAGE_FILL_TARGET = 0.98

TYPOGRAPHY_FONT_STEP_PT = 0.25

TYPOGRAPHY_SPACING_STEP = 0.05

TYPOGRAPHY_MARGIN_STEP_IN = 0.05

TYPOGRAPHY_MAX_CANDIDATES = 240

def _rendered_fill(verdict: dict[str, Any], *, pages: int) -> float | None:
    """The measured fill of an in-bounds document occupying exactly `pages`.

    `None` means the candidate is not a document this run may ship: it could not
    be measured, it printed outside its margins, or it grew past the ceiling.
    Callers use that — not a low number — as "reject this candidate", because a
    candidate that spilled to a second page has not got a fill to compare and
    must never be chosen as the best of a bad set.
    """

    if (
        verdict.get("measurement") != "rendered"
        or not verdict.get("measurement_supported")
        or verdict.get("within_bounds") is False
        or verdict.get("over_budget")
        or verdict.get("measured_page_count") != pages
    ):
        return None
    try:
        return float(verdict.get("last_page_fill_ratio"))
    except (TypeError, ValueError):
        return None

def _steps(start: float, ceiling: float, step: float) -> list[float]:
    """`start`, `start + step`, ... up to `ceiling` inclusive, rounded to 2dp."""

    values: list[float] = []
    value = round(float(start), 2)
    ceiling = round(float(ceiling), 2)
    guard = 0
    while value <= ceiling + 1e-9 and guard < 128:
        values.append(value)
        value = round(value + step, 2)
        guard += 1
    return values

_last_adjustment: dict[str, Any] | None = None

def _adjust_typography_to_floor(
    document: dict[str, Any],
    resolved: dict[str, Any],
    *,
    budget: int,
    target: float = ONE_PAGE_FILL_TARGET,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Open a short page up until it reaches `target`, using every layout axis.

    THE REPLACEMENT FOR REFUSING AN UNDER-FILLED RUN. Every content lever has
    already been spent by the time this runs, so the only honest way to close
    white space without inventing a fact is to make the finished document
    occupy more of the page: loosen the leading, raise the type, and widen the
    margins — in that order, because leading is the change a reader notices
    least and a wider margin is the one they are most likely to have opinions
    about.

    EVERY AXIS IS ONLY EVER OPENED UPWARD, AND ONLY WITHIN WHAT THE READER
    PERMITS. The bounds are `layout_policy`'s own — the same four sliders the
    Resume Shape panel clamps to — so this can never place a document outside a
    setting the user could have chosen themselves, and nothing is ever made
    tighter than the setting that was measured.

    A PIN IS A FLOOR, NOT A CAP. A pinned axis is a number the reader chose, so
    the search never goes BELOW it; it may still open it up toward the permitted
    maximum, because that is the same direction the rest of this adjustment
    moves and a page with white space in it is precisely the case the reader's
    own choice will not have anticipated. Refusing to touch a pinned axis would
    make the whole feature a no-op in practice — the tailor path pins every axis
    it ships (`_shipping_pins`), including the values that never moved off the
    default.

    THE TARGET IS DELIBERATELY UNDER THE CEILING. A candidate is accepted only
    when its RENDERED fill reaches `target` (0.98) while still measuring the
    requested page count and staying inside its margins; the 2% of slack is
    what keeps the page from spilling on the next measurement, and a candidate
    that does spill has no fill to compare and is discarded rather than chosen.
    When nothing reaches the target — a genuinely short document, where even
    14pt at 1.15 leading and the widest permitted margins cannot fill the page —
    the LARGEST fill actually achieved is what ships, never the original white
    space and never a layout that overshot the ceiling.

    Returns `(layout, verdict)` for the chosen setting, or None when no axis
    could be raised at all (every one is already at its ceiling), in which case
    the caller keeps the measured layout and warns as before. Every candidate is
    taken on the rendered page, the same oracle the acceptance gate uses, and
    `_last_adjustment` describes the choice for the run's record.
    """

    global _last_adjustment
    _last_adjustment = None

    bounds = layout_policy._BOUNDS
    budget = max(1, int(budget or 1))

    def axis(key: str, fallback: float) -> tuple[float, float]:
        """(base, permitted maximum) for one layout axis."""

        low, high = bounds[key]
        raw = resolved.get(key)
        base = float(raw) if raw is not None else float(fallback)
        base = max(float(low), min(float(high), base))
        return base, float(high)

    font_base, font_max = axis("font_size_pt", DEFAULT_FONT_SIZE_PT)
    lead_base, lead_max = axis("line_spacing", DEFAULT_LINE_SPACING)
    vmar_base, vmar_max = axis("margin_vertical_in", DEFAULT_MARGIN_IN)
    hmar_base, hmar_max = axis("margin_horizontal_in", DEFAULT_MARGIN_IN)

    # Index 0 of each list is the measured setting itself, so a scope where
    # nothing can be raised still yields the original candidate rather than an
    # empty search.
    fonts = [font_base, *_steps(font_base, font_max, TYPOGRAPHY_FONT_STEP_PT)]
    leadings = [lead_base, *_steps(lead_base, lead_max, TYPOGRAPHY_SPACING_STEP)]
    verticals = [vmar_base, *_steps(vmar_base, vmar_max, TYPOGRAPHY_MARGIN_STEP_IN)]
    horizontals = [hmar_base, *_steps(hmar_base, hmar_max, TYPOGRAPHY_MARGIN_STEP_IN)]

    spent = 0
    #: The fullest candidate seen anywhere, used only when nothing reaches the
    #: target: the best fill that is actually available is what ships.
    overall: tuple[float, dict[str, Any], dict[str, Any]] | None = None
    #: The first (smallest) change that reaches the target. Type is only ever
    #: raised after every leading at the current size has failed, and margins
    #: only after the whole type/leading search has failed, so the first hit is
    #: also the least noticeable one.
    winner: tuple[dict[str, Any], dict[str, Any]] | None = None

    def layout_of(font: float, leading: float, vmar: float, hmar: float) -> dict[str, Any]:
        return {
            **resolved,
            "font_size_pt": font,
            "line_spacing": leading,
            "margin_vertical_in": vmar,
            "margin_horizontal_in": hmar,
        }

    def consider(layout: dict[str, Any], verdict: dict[str, Any]) -> float | None:
        nonlocal overall
        fill = _rendered_fill(verdict, pages=budget)
        if fill is None:
            return None
        if overall is None or fill > overall[0]:
            overall = (fill, layout, verdict)
        return fill

    def run_scope(vmar: float, hmar: float, *, fonts: list[float]) -> tuple[float, dict[str, Any], dict[str, Any]] | None:
        """The first hit in one margin scope, plus that scope's best attempt.

        Leading is loosened first at each type size and type is raised only
        after every leading at that size missed the target, so the first hit is
        the smallest change that works. When no font in the scope reaches the
        target, the scope's own fullest fitting candidate is returned so the
        caller can price a wider margin against it.
        """

        nonlocal spent
        scope_best: tuple[float, dict[str, Any], dict[str, Any]] | None = None
        for font in fonts:
            spilled = False
            for leading in leadings:
                if spent >= TYPOGRAPHY_MAX_CANDIDATES:
                    break
                spent += 1
                layout = layout_of(font, leading, vmar, hmar)
                verdict = page_verdict(document, layout, max_pages=budget)
                fill = consider(layout, verdict)
                if fill is None:
                    if leading > lead_base:
                        # More leading only grows the page further. Once the
                        # BASE leading spills, a larger type size cannot bring
                        # it back, so the scope is over rather than just this
                        # size — the document already fills its ceiling.
                        spilled = leading <= lead_base
                        break
                    continue
                # The loosest leading that still fits is this size's best, so
                # each fitting candidate replaces the last.
                if scope_best is None or fill >= scope_best[0]:
                    scope_best = (fill, layout, verdict)
                if fill >= target:
                    return scope_best
            if spilled:
                break
        return scope_best

    # PHASE 1: leading at each type size, at the margins the document was
    # measured with. This is the whole search whenever the reader's own settings
    # can reach the target, which is the common case.
    hit = run_scope(vmar_base, hmar_base, fonts=fonts)
    if hit is not None and hit[0] >= target:
        winner = (hit[1], hit[2])

    # PHASE 2: the margins, LAST and only when phase 1 could not reach the
    # target — a wider margin is the change a reader is most likely to object
    # to. The vertical margin is tried first because it is the axis that
    # actually buys page height; the horizontal one is tried alone, then both
    # together, because widening it alone mostly rewraps lines.
    #
    # THE TYPE THAT PHASE 1 SETTLED ON IS HELD. Re-searching every type size at
    # every margin would re-render the same pages for a difference the margin
    # already dominates, and it is what drove the candidate budget into the
    # margin phase's own search.
    if winner is None and overall is not None:
        settled_font = float(overall[1].get("font_size_pt") or font_base)
        vertical_steps = [v for v in verticals if v != vmar_base]
        horizontal_steps = [h for h in horizontals if h != hmar_base]

        def margin_scope(vmar: float, hmar: float) -> tuple[dict[str, Any], dict[str, Any]] | None:
            candidate = run_scope(vmar, hmar, fonts=[settled_font])
            if candidate is not None and candidate[0] >= target:
                return candidate[1], candidate[2]
            return None

        for margin in vertical_steps:
            if spent >= TYPOGRAPHY_MAX_CANDIDATES:
                break
            reached = margin_scope(margin, hmar_base)
            if reached is not None:
                winner = reached
                break
        if winner is None:
            for margin in horizontal_steps:
                if spent >= TYPOGRAPHY_MAX_CANDIDATES:
                    break
                reached = margin_scope(vmar_base, margin)
                if reached is not None:
                    winner = reached
                    break
        if winner is None:
            for margin in vertical_steps:
                if spent >= TYPOGRAPHY_MAX_CANDIDATES:
                    break
                reached = margin_scope(margin, margin)
                if reached is not None:
                    winner = reached
                    break

    chosen = winner if winner is not None else (
        (overall[1], overall[2]) if overall is not None else None
    )
    if chosen is None:
        return None

    chosen_fill = _rendered_fill(chosen[1], pages=budget)
    _last_adjustment = {
        "target": target,
        "after_fill": chosen_fill,
        "reached_target": chosen_fill is not None and chosen_fill >= target,
        "renders": spent,
        "before": {
            "font_size_pt": font_base,
            "line_spacing": lead_base,
            "margin_vertical_in": vmar_base,
            "margin_horizontal_in": hmar_base,
        },
        "after": {
            key: float(chosen[0].get(key))
            for key in (
                "font_size_pt", "line_spacing",
                "margin_vertical_in", "margin_horizontal_in",
            )
        },
    }
    return chosen

def _page_gate_failure(
    runtime: WorkflowRuntime,
    final_resume: dict[str, Any],
    shape: dict[str, Any],
    state: ResumeGraphState,
    verdict: dict[str, Any],
    budget: int,
    *,
    pins: dict[str, Any],
    quality: Any = None,
    fill_attempted: bool = False,
) -> tuple[str, str]:
    """Record the measured shortfall, WARN, and return `(detail, kind)`.

    THE NAME IS HISTORICAL: this used to refuse the document and fail the run.
    It now produces a warning, because a density shortfall is a defect in a
    finished resume rather than a reason to throw one away.

    THE DOCUMENT SHIPS ANYWAY, SO THESE ARE WARNINGS, NOT REFUSALS. A run that
    ends here has a finished, renderable resume; what it does not have is a page
    that satisfies the density rule. The user asked for a resume, and the honest
    answer is to hand it over with the measurement attached rather than to throw
    away every pass and every call that produced it.

    `fill_attempted` IS A DEFENSIVE FLOOR, NOT THE PRIMARY SIGNAL. The primary
    signal is still `fill_headroom`/`fill_source_evidence` measured on
    `final_resume` below — and by construction that measurement is always
    taken on the SAME document `_final_fill_candidate` saw (a rejected
    candidate never mutates `final_resume`), so it should already read
    "material remains" whenever a fill attempt actually ran, whatever it was
    rejected for. `fill_attempted` exists for the case where it does not: a
    detector gap (undercounting a source project the way the inline-tech-stack
    title bug once did) must not let the page tell the reader their resume
    "does not state enough material" when the run demonstrably ran a fill
    attempt because it measured otherwise moments earlier. Confidently blaming
    the source is a claim this function can only make when NO attempt was
    made at all — with an attempt made, "we tried and could not place it" is
    the honest ceiling on what this function may say, regardless of what the
    exhaustion heuristic below reports.

    THE THREE ENDINGS ARE STILL DIFFERENT MOVES and must not share a sentence. A
    shortfall with material left in the source is OUR miss — the passes had
    something truthful to place and did not place it — and telling the user
    "your resume lacks experience" there is false and sends them to edit a
    resume that already says it. A shortfall with nothing left in the source is
    theirs to close, and the only useful sentence names the kind of material
    that would close it. A renderer that could not measure is neither.
    """

    artifact = {
        "measurement": verdict.get("measurement"),
        "measured_page_count": verdict.get("measured_page_count"),
        "page_budget": verdict.get("page_budget", budget),
        "page_fill_ratios": verdict.get("page_fill_ratios"),
        "last_page_fill_ratio": verdict.get("last_page_fill_ratio"),
        "over_budget": verdict.get("over_budget"),
        "within_bounds": verdict.get("within_bounds"),
        "measurement_supported": verdict.get("measurement_supported"),
        "unsupported_characters": verdict.get("unsupported_characters") or [],
        "unsupported_samples": verdict.get("unsupported_samples") or [],
        "density_satisfied": False,
        "layout": {key: pins.get(key) for key in (
            "font_size_pt", "margin_vertical_in", "margin_horizontal_in", "line_spacing",
        )},
    }
    runtime.artifact("page_density_verdict", artifact)

    page = "one page" if budget == 1 else f"{budget} pages"
    layout = _layout_phrase(pins)
    measured = verdict.get("measured_page_count")
    last_fill = verdict.get("last_page_fill_ratio")

    unsupported_characters = verdict.get("unsupported_characters") or []
    if verdict.get("measurement") == "rendered" and not verdict.get("measurement_supported") and unsupported_characters:
        # THE RESUME, NOT THE RENDERER. The page rendered, but it contains a
        # character the PDF font cannot print and that has no plain
        # equivalent to fold to. The renderer drops it, so the PDF is missing
        # it and the measurement cannot vouch for the page. Only the user can
        # pick a replacement, so name the character and where it is.
        kind = "measurement"
        named = ", ".join(
            f"'{ch}'" if ch.isprintable() and not ch.isspace() else f"U+{ord(ch):04X}"
            for ch in unsupported_characters[:6]
        )
        samples = [sample for sample in verdict.get("unsupported_samples") or [] if sample]
        where = f' (for example in "{samples[0]}")' if samples else ""
        detail = (
            f"The tailored resume was saved, but it contains characters the PDF font cannot print: {named}"
            f"{where}. They are left out of the PDF, and this run could not confirm that the page fits the "
            f"{page} you asked for. Replace them with plain characters in the editor and check the PDF."
        )
    elif verdict.get("measurement") != "rendered" or not verdict.get("measurement_supported"):
        kind = "measurement"
        detail = (
            "The tailored resume was written and saved, but the PDF renderer failed while measuring it, so "
            f"this run cannot confirm that it fits the {page} you asked for. Check the length in the PDF "
            "yourself; this is a renderer fault rather than a problem with your resume, so report it rather "
            "than editing the resume to compensate."
        )
    elif verdict.get("over_budget") or verdict.get("within_bounds") is False:
        kind = "nonconvergence"
        if verdict.get("within_bounds") is False:
            detail = (
                f"The finished resume still prints outside the {layout} page margins. The document was "
                "saved as written, but it does not fit the paper you chose: open Layout and widen the "
                "margins before tailoring the posting again."
            )
        else:
            detail = (
                f"The finished resume still runs {measured or 'more than ' + str(budget)} pages against the "
                f"{page} ceiling you chose, at the fixed {layout}; every remaining line carries evidence, so "
                "there was nothing truthful left to cut. The document was saved as written — raise the page "
                "ceiling, or set a shallower depth for this document and tailor the posting again, to bring "
                "it inside the ceiling."
            )
    else:
        # The page rendered, inside the ceiling and inside the margins, and it
        # is too EMPTY: the one failure the old pipeline shipped as a success,
        # and now the one it ships as an explicit warning.
        try:
            room = fill_headroom(
                final_resume, shape, state.get("base_resume") or "", state.get("positioning_plan"),
            )
        except Exception:  # a malformed draft is not this gate's problem
            room = {"headroom": 0, "project_opportunity": 0}
        try:
            remaining_evidence = fill_source_evidence(
                final_resume, state.get("base_resume") or "", shape,
                state.get("job_description") or "", state.get("positioning_plan"),
            )
        except Exception:
            remaining_evidence = []
        exhausted = (
            not remaining_evidence
            and int(room.get("headroom") or 0) <= 0
            and int(room.get("project_opportunity") or 0) <= 0
        )
        fill_text = f"{(last_fill or 0):.0%}" if measured else "less than half"
        if exhausted and fill_attempted:
            # THE DEFENSIVE FLOOR FROM THE DOCSTRING. Reaching this branch means
            # a fill attempt ran (so `_final_fill_candidate` measured material
            # moments ago) and the heuristic here now reads none — the two
            # disagree, which is a detector gap, not evidence that the source
            # is actually thin. Confidently blaming the source in that state is
            # exactly the wrong sentence: it sends the reader to add material
            # their resume may already state. Fall back to the honest
            # "we tried and could not place it" ending instead.
            # SAME REASON AS THE `else` BRANCH BELOW NEVER SUGGESTS A BIGGER
            # CEILING: this fires only on an UNDER-filled page too (the
            # over-budget/margin cases are ruled out above), so "raise the
            # page ceiling" would make the white space worse, not better.
            kind = "nonconvergence"
            detail = (
                f"Tailoring could not reach the density this run requires: the saved document occupies "
                f"{fill_text} of the {page} ceiling at the fixed {layout}. A fill attempt ran against your "
                "original resume but could not close the gap. Tailor this posting again, or set a deeper "
                "Resume Shape depth for this document at the same page ceiling — do not raise the page "
                "ceiling, which would only leave more of the page blank."
            )
        elif exhausted:
            kind = "source"
            detail = (
                f"Your original resume does not state enough material to fill the {page} you asked for: the "
                f"saved document occupies {fill_text} of it at the fixed {layout}, and every fact your "
                "resume does state is already on the page. Tailoring cannot invent the missing outcomes. "
                "Add concrete results or scope to your resume in Settings — what you built, for whom, and "
                "what it changed — or choose a different page ceiling or depth, then tailor this posting again."
            )
        else:
            # NOT EXHAUSTED: `room`/`remaining_evidence` above just measured
            # real, usable material still sitting in `base_resume` that this
            # run's passes did not place. "Add material to the resume" is
            # false here specifically — it is the production sentence lead's
            # review caught, because it tells someone whose resume already
            # states the missing evidence to go add evidence it already
            # states. The honest sentence is that THIS RUN left it unused.
            #
            # AND THE PAGE IS UNDER-FILLED, so "raise the page ceiling" is the
            # WRONG lever here too — a second review caught this: a bigger
            # budget on a page that is already too EMPTY only grows the
            # proportion of blank space, it does not help place the unused
            # material. That suggestion belongs to the OVER-BUDGET branch
            # above, where more room is the fix; here the fix is placing what
            # already fits, not making the container bigger. Retry, or a
            # deeper setting within the SAME ceiling, are the only levers that
            # move in the right direction.
            kind = "nonconvergence"
            detail = (
                f"Tailoring could not reach the density this run requires: the saved document occupies "
                f"{fill_text} of the {page} ceiling at the fixed {layout}, and the layout does not open up to "
                "cover the gap. Your original resume still states usable material this run did not place on "
                "the page. Tailor this posting again — another run may place it — or set a deeper Resume "
                "Shape depth for this document, at the same page ceiling, so more of that material is kept."
            )

    runtime.event(
        "complete_run", "warning", detail,
        {
            "kind": kind,
            "page_budget": budget,
            "measured_page_count": measured,
            "last_page_fill_ratio": last_fill,
            "evidence_density": round(float(getattr(quality, "evidence_density", 0.0)), 3),
            "layout": artifact["layout"],
        },
    )
    return detail, kind
