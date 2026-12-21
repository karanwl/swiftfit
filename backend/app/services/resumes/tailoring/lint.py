from __future__ import annotations
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, TypedDict
from app.services.resumes.tailoring import depth_allocation
from app.services.resumes.tailoring.prompts.prompts import (build_fill_prompt, build_project_restore_prompt, build_simple_polish_prompt, build_single_stage_tailoring_prompt, fill_source_evidence, fill_headroom, plan_entry_allocation, plan_entry_priority, plan_entry_unique_themes)
from app.services.resumes.tailoring.rendering.layout_fit import fit_layout, page_verdict, skills_group_lines
from app.services.resumes.tailoring.rendering.rendering import (DEFAULT_FONT_SIZE_PT, DEFAULT_MARGIN_IN, available_sections, build_resume_latex, normalize_resume_for_latex)
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages.layout import (ONE_PAGE_FILL_TARGET, RetryableTailoringStageError, TYPOGRAPHY_SPACING_STEP, TailoringCancelled, WorkflowRuntime, _FIT_MIN_ROLE_BULLETS, _adjust_typography_to_floor, _fit_rank, _is_cancelled, _may_cut, _measure, _named_list, _project_label, _project_plan_assignments, _role_depth_entries, _role_label, _role_match_score, _role_plan_assignments, _steps, fit_to_budget)
from app.services.resumes.tailoring.stages.planning import (_RESTORABLE_RELEVANCE, _planned_project_rank, _planned_role_rank, _restore_planned_project, _source_project_bullets, enforce_role_plan)
from app.services.resumes.tailoring.stages.evidence import (_LINT_SKILL_STOPWORDS, _exchange_full_page_evidence, _fill_density_rejected, _final_fill_source_supported, _is_generic_screening_term, _lifted_jd_phrase_salvage, _number_forms, _numbers_are_sourced, _phrase_present, _project_depth_entries, _prune_lifted_jd_phrase_skills, _skill_word_supported, _skill_words, measure_fill)
from app.services.resumes.tailoring.stages.findings import (_LINT_BOLD_RE, _SKILL_LIFTED_PHRASE_RE, _cut_budget, _evidence_findings, _is_generic_skill_item, _named_products_in, _names_a_capability, _screening_term_findings, _section_plan, _shipping_pins, _skills_shape_findings, _word_contains)

logger = logging.getLogger(__name__)

_LINT_METRIC_UNITS = (
    r"%|percent|percentage[- ]point|pp\b"
    r"|[kKmM]\b|bn\b|billion|million|thousand"
    r"|hours?|hrs?\b|minutes?|mins?\b|seconds?|secs?\b|days?|weeks?|months?|quarters?|years?"
    r"|fte|people|persons?|staff|employees?|members?|engineers?|analysts?|drivers?|reports?"
    r"|customers?|clients?|users?|accounts?|vendors?|suppliers?|stores?|sites?|markets?|regions?"
    r"|countries|teams?|tickets?|orders?|deliveries|shipments?|invoices?|records?|rows?|files?"
    r"|systems?|applications|apps?|servers?|models?|datasets?|projects?|releases?|deployments?"
    r"|miles?|km\b|kilometres?|kilometers?|tonnes?|tons?|units?|items?|skus?"
    r"|x\b|times|fold|bps\b"
)

_LINT_NON_COUNT_S = (
    r"was|is|as|its|this|his|hers|theirs|ours|yours|less|across|plus|versus"
    r"|various|numerous|previous|serious|obvious|continuous|anonymous|business"
    r"|thus|whereas|perhaps|always|sometimes|towards|upwards|onwards|hours"
)

_LINT_SPELLED_NUMBER = (
    r"(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty"
    r"|fifty|sixty|seventy|eighty|ninety|hundred|dozen)"
)

_LINT_NUMBER = r"(?:\d[\d,.]*(?:\s*[-–—]\s*\d[\d,.]*)?\+?|" + _LINT_SPELLED_NUMBER + r")"

_LINT_METRIC_RE = re.compile(
    # A currency amount, in either order: "$1.2M", "1.2M USD", "USD 40,000".
    r"[$£€]\s*\d[\d,.]*"
    r"|\d[\d,.]*\s*(?:usd|cad|eur|gbp)\b"
    # A number and a unit, with up to two intervening words.
    rf"|(?<![A-Za-z0-9])(?<!-){_LINT_NUMBER}\s*(?:[A-Za-z][\w-]*\s+){{0,2}}(?:{_LINT_METRIC_UNITS})"
    # A number and whatever plural noun it counts.
    rf"|(?<![A-Za-z0-9/])(?<!-){_LINT_NUMBER}\s+(?:[A-Za-z][\w-]*\s+){{0,2}}"
    rf"(?!(?:{_LINT_NON_COUNT_S})\b)[a-z][a-z-]{{2,}}s\b"
    # A dimension written as a compound adjective: "24-bed unit", "220-seat".
    rf"|(?<![A-Za-z0-9])(?<!-)\d[\d,.]*\s*-\s*[a-z]{{3,}}\b"
    # "a team of 5", "across 12 of the regions" — the noun precedes the count.
    # Spelled too: "a team of five" is the shape a source resume actually uses,
    # and it was the one form of this pattern the detector could not read.
    rf"|\bof\s+(?:\d[\d,.]*|{_LINT_SPELLED_NUMBER})\b"
    # An explicit before/after movement: "from 6 days to 2", "from 4.2s to 900ms".
    r"|\bfrom\s+\S*\d\S*\s+(?:\w+\s+){0,2}to\s+\S*\d",
    re.IGNORECASE,
)

def _first_word(text: str) -> str:
    match = re.match(r"[A-Za-z']+", str(text or "").strip())
    return match.group(0).lower() if match else ""

def _experience_bullet_lists(draft: dict[str, Any]) -> list[tuple[str, list[str]]]:
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    out = []
    for item in (resume or {}).get("experience") or []:
        if isinstance(item, dict):
            bullets = [str(b) for b in (item.get("bullets") or []) if str(b or "").strip()]
            out.append((str(item.get("company") or item.get("title") or "role"), bullets))
    return out

LINT_COMFORTABLE_FONT_PT = 9.0

def _bullet_is_thin(text: str) -> bool:

    body = _LINT_BOLD_RE.sub(r"\1", str(text or ""))
    if _LINT_METRIC_RE.search(body):
        return False
    # A capitalised word after the opening verb usually names a real system,
    # tool, team or artifact — the thing that makes a duty concrete.
    return not re.search(r"\b(?!I\b)[A-Z][A-Za-z0-9+/.#-]{1,}", body[body.find(" ") + 1:] if " " in body else "")

_LINT_PASSIVE_RE = re.compile(
    r"\b(?:was|were|is|are|be|been|being|get|gets|got|has been|have been|had been)\s+"
    r"(?:\w+ed|built|made|done|kept|held|written|given|taken|shown|seen|sent|set|put|brought|found|driven|chosen|run|led|met)\b",
    re.IGNORECASE,
)

_LINT_ARTIFACT_OPENERS = {
    "dashboard", "dashboards", "report", "reports", "reporting", "analysis", "requirements", "data",
    "tool", "tools", "system", "systems", "workflow", "workflows", "metrics", "documentation",
    "process", "processes", "automation", "pipeline", "pipelines", "platform",
}

_LINT_PASSENGER_OPENERS = {"helped", "supported", "assisted", "worked", "participated", "responsible"}

_LINT_WELD_RE = re.compile(
    r";|,\s+and\s+(?:used|collaborated|documented|wrote|created|developed|debugged|built|"
    r"maintained|coordinated|automated|analyzed|analysed|delivered|managed|led|ran|designed|"
    r"implemented|supported|refined|resolved|trained|prepared|produced)\b",
    re.I,
)

_LINT_CLICHE_PATTERNS = (
    "improving efficiency", "improved efficiency", "improving operational efficiency",
    "supporting operations", "supported decision making", "enabling teams", "helping stakeholders",
    "providing visibility", "enhanced visibility", "streamlining processes", "streamlined operations",
    "optimized workflows",
)

_LINT_STAKEHOLDER_WHY = ("requirement", "validat", "priorit", "feedback", "confirm", "align", "assumption")

_LINT_INFORMAL_PATTERNS = (
    " got automated", " got built", " got tracked", " got done", " got made",
    "ran through me", "refined on their feedback",
)

_LINT_TITLE_LEVEL_WORDS = {
    "senior", "junior", "lead", "principal", "staff", "associate", "intern",
    "entry", "level", "new", "grad", "graduate", "mid", "with", "iii",
}

_LINT_GENERIC_SUMMARY_WORDS = frozenset(
    "experience experienced background professional professionals career years year work working "
    "works worked role roles position job jobs team teams teamwork member members company companies "
    "organization organisation organizations business businesses industry industries client clients "
    "customer customers stakeholder stakeholders environment environments culture people staff "
    "skills skilled ability abilities strong proven track record results result driven focused "
    "detail oriented passionate motivated dedicated committed successful success excellent quality "
    "high level levels senior junior lead leading leader leadership manage managing management "
    "manager support supporting supported help helping deliver delivering delivered provide "
    "providing provided ensure ensuring ensured improve improving improved develop developing "
    "developed build building built create creating created drive driving across within through "
    "including such that this these those with from into over under about their they them there "
    "have having been being will would could should more most other others than then when where "
    "which while also both each every some many much well best better good great new current "
    "responsible responsibilities requirements required require qualifications preferred plus "
    "opportunity opportunities looking seeking join joining candidate candidates applicant "
    "position positions apply application time full part remote hybrid onsite office".split()
)

def _summary_term_counts(text: str) -> "Counter[str]":

    counts: Counter[str] = Counter()
    for word in re.findall(r"[a-z][a-z-]{3,}", str(text or "").lower()):
        stem = word.rstrip("s")
        if word in _LINT_GENERIC_SUMMARY_WORDS or stem in _LINT_GENERIC_SUMMARY_WORDS:
            continue
        counts[stem] += 1
    return counts

def _summary_subject_terms(text: str) -> set[str]:
    return set(_summary_term_counts(text))

def _summary_missed_requirements(
    summary: str, job_description: str, bullets: list[str], *, limit: int = 3
) -> list[str]:

    jd_counts = _summary_term_counts(job_description)
    if not jd_counts:
        return []
    proven = _summary_subject_terms(" ".join(bullets))
    named = _summary_subject_terms(_LINT_BOLD_RE.sub(r"\1", summary))
    missed = sorted(
        (stem for stem, count in jd_counts.items()
         if count >= 2 and stem in proven and stem not in named),
        key=lambda stem: (-jd_counts[stem], stem),
    )[:limit]
    if not missed:
        return []
    # QUOTE THE POSTING'S OWN WORD. The stems these are matched on are produced
    # by `rstrip("s")`, which is fine as a key and unreadable as a quotation -
    # it turns "analysis" into "analysi" and "process" into "proces". A finding
    # that misspells the requirement it is naming reads as a broken check, and
    # the polisher is being asked to put that word on the page.
    surface: dict[str, str] = {}
    for word in re.findall(r"[a-z][a-z-]{3,}", str(job_description or "").lower()):
        surface.setdefault(word.rstrip("s"), word)
    quoted = ", ".join(f'"{surface.get(stem, stem)}"' for stem in missed)
    plural = len(missed) > 1
    return [
        f"the posting asks repeatedly for {quoted}, and the bullets on this page already prove "
        f"{'them' if plural else 'it'} — but the summary never mentions "
        f"{'any of them' if plural else 'it'}. That intersection is the whole reason the opening "
        f"exists, and a recruiter who cannot see it in the first two sentences assumes it is not "
        f"there. Work the strongest one or two in as the WORK that proves them, not as capability "
        f"words. Make room by cutting a lower-priority clause — the differentiator first, then the "
        f"domain — never by lengthening the summary or appending a list."
    ]

_SUMMARY_ABSTRACT_NOUN_RE = re.compile(
    r"\b\w{4,}(?:tions?|ments?|ances?|ences?|ility|ities|ship|ships|ness|acy|acies|ism|isms)\b",
    re.IGNORECASE,
)

def _summary_bridges_to_posting(summary: str, job_description: str) -> bool:

    # Does the opening already name what this posting is about? Reuses the
    # subject-term vocabulary the summary-coverage check is built on, so the
    # two agree about what "connected to this posting" means.
    # UNKNOWN IS NOT PROVEN. This suppresses an honesty finding, so it may only
    # return True when the bridge is affirmatively VISIBLE; with no posting to
    # compare against there is nothing to see, and the finding stands.
    if not job_description.strip():
        return False
    jd_terms = {stem for stem, count in _summary_term_counts(job_description).items() if count >= 2}
    return bool(jd_terms and len(_summary_subject_terms(summary) & jd_terms) >= 2)

def _sentence_is_anchored(sentence: str) -> bool:

    from app.services.resumes.tailoring.stages.quality import _NAMED_RE

    return bool(_LINT_METRIC_RE.search(sentence) or _NAMED_RE.search(sentence))

def _summary_compressed_sentences(summary: str, *, limit: int = 2) -> list[str]:

    body = _LINT_BOLD_RE.sub(r"\1", str(summary or "")).strip()
    if not body:
        return []
    findings: list[str] = []
    for sentence in re.split(r"(?<=[.;])\s+", body):
        sentence = sentence.strip()
        if not sentence:
            continue
        words = len(sentence.split())
        abstracts = sorted({
            m.group(0).lower() for m in _SUMMARY_ABSTRACT_NOUN_RE.finditer(sentence)
            if m.group(0).lower() not in _LINT_GENERIC_SUMMARY_WORDS
        })
        # AN ANCHOR BUYS THREE ABSTRACTIONS, NOT ANY NUMBER OF THEM. The
        # anchor exemption exists because reconciliation, migration and
        # variance ARE the subject matter here, and a sentence naming a real
        # system or figure alongside them is the honest case the earlier
        # version of this check kept flagging. A FOURTH ends the exemption:
        # measured on a shipped summary, "eliminating 45 minutes of daily
        # manual report compilation" let one digit launder `coordination,
        # development, automation, compilation` through as concrete writing.
        # One number does not make four abstractions picturable; it only
        # proves the writer had something concrete available and spent the
        # sentence on nouns anyway.
        if len(abstracts) >= 4 or (len(abstracts) >= 3 and not _sentence_is_anchored(sentence)):
            findings.append(
                f'the summary sentence "{sentence[:70]}" stacks the abstract nouns {abstracts[:4]} '
                f"— that is two ideas welded into one clause, and a reader can picture none of it. "
                f"Say the smaller number of things in words a person would use out loud: name the "
                f"work, the system, and what changed. Remove material rather than rearranging it."
            )
        elif words >= 35:
            # THE WHOLE SUMMARY'S BUDGET, SPENT IN ONE BREATH. The rulebook asks
            # for 35-55 words across two or three sentences and tells the writer
            # to keep each under about 30; this is deliberately set at the top of
            # that range rather than at the advice, the same way the summary
            # word-count check above fires at 1.8x its target. A lint that
            # restates the guidance fires on sentences a person would read
            # happily — the reference resume in `test_a_page_filling_resume_
            # passes_every_rule` carries a perfectly readable 31-word one. What
            # is not defensible is a single sentence that has consumed the
            # entire section's budget on its own.
            findings.append(
                f'the summary spends its whole budget on one {words}-word sentence '
                f'("{sentence[:70]}") — the section is 35-55 words across two or three of them, so '
                f"this one is carrying everything and the reader loses the claim halfway. Split it, "
                f"or drop whichever of the domain, the figure, or the differentiator it is carrying."
            )
        if len(findings) >= limit:
            break
    return findings[:limit]

_SUMMARY_BARE_SERIES_RE = re.compile(
    r"\b([A-Za-z][\w-]*(?:\s+[\w-]+){0,2})\s*,\s*"
    r"([A-Za-z][\w-]*(?:\s+[\w-]+){0,2})\s*,\s*(?:(?:and|or)\s+)?"
    r"([A-Za-z][\w-]*(?:\s+[\w-]+){0,2})\b"
)

_SUMMARY_GERUND_RE = re.compile(r"\b\w{3,}ing\b", re.IGNORECASE)

def _is_capability_item(item: str) -> bool:

    return bool(_SUMMARY_ABSTRACT_NOUN_RE.search(item) or _SUMMARY_GERUND_RE.search(item))

def _summary_stacked_capability_list(summary: str, *, limit: int = 1) -> list[str]:

    body = _LINT_BOLD_RE.sub(r"\1", str(summary or "")).strip()
    if not body:
        return []
    findings: list[str] = []
    for sentence in re.split(r"(?<=[.;])\s+", body):
        match = _SUMMARY_BARE_SERIES_RE.search(sentence.strip())
        if not match:
            continue
        items = [i.strip() for i in match.groups()]
        # AT LEAST TWO OF THE THREE HAVE TO BE CAPABILITY WORDS. A series of
        # concrete nouns — "warehouse staff, drivers, and vendors" — is a
        # person naming who they dealt with, and the rulebook's complaint was
        # never about commas. Requiring the capability shape is what keeps this
        # from becoming a ban on the English list.
        if sum(1 for i in items if _is_capability_item(i)) < 2:
            continue
        findings.append(
            f'the summary sentence "{sentence.strip()[:70]}" is a stacked capability list — '
            f"{items} in a row. The rulebook bans this SHAPE, not these words: three capabilities "
            f"side by side name what the candidate can do and show none of it being done. Keep the "
            f"one that would decide THIS hire, show it as the work that proves it, and DROP the "
            f"other two outright rather than rewording them."
        )
        if len(findings) >= limit:
            break
    return findings[:limit]

_SUMMARY_POSTING_PREAMBLE_RE = re.compile(
    r"^\s*(?:for|in|toward|towards)\s+(?:this|these|the|that)?\s*"
    r"[a-z][a-z\s/-]{0,40}?\b(?:work|roles?|positions?|jobs?|openings?|functions?)\s*,",
    re.IGNORECASE,
)

_AGENTIVE_NOUN_RE = re.compile(
    r"^[a-z-]{3,}(?:er|or|ist|yst|ian|ant|ent|ee|man|woman|smith|wright)s?$", re.IGNORECASE
)

_NOT_A_PERSON = frozenset("""
for nor other another over under after ever never either neither whether further however moreover
together order number matter quarter center centre later water paper power proper member current
recent different excellent consistent independent permanent present content percent department
management development improvement requirement environment equipment document agreement assignment
achievement engagement deployment procurement component instrument important relevant significant
compliant redundant abundant constant instant distant elegant vibrant brilliant sooner longer larger
higher lower better
""".split())

_PERSON_NOUNS = frozenset("""
nurse chef clerk cook guard aide lead head graduate apprentice veteran paralegal attorney chief staff
executive associate principal architect mechanic medic paramedic surgeon deputy chair fellow intern
counsel secretary midwife pilot cadet marshal steward technologist
""".split())

_CATEGORY_NOUNS = frozenset("""
professional generalist expert individual candidate person contributor resource talent
""".split())

_EMPTY_MODIFIERS = frozenset("""
experienced experience business results-focused results-driven results-oriented technology technical
seasoned dedicated motivated dynamic corporate general versatile accomplished skilled proven strong
highly detail-oriented hardworking passionate driven capable qualified talented
""".split())

_IDENTITY_GLUE = frozenset("a an the and or of in with for this that these those our their my".split())

_SUMMARY_SPAN_IDENTITY_RE = re.compile(
    r"^\s*(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|a|an)\s+"
    r"(?:years?|decades?)\b",
    re.IGNORECASE,
)

_SUMMARY_TOPIC_SUBJECT_RE = re.compile(
    r"^\s*(?:the\s+|an?\s+)?([A-Za-z][\w-]*(?:\s+[\w-]+){0,4}\s+"
    r"(?:work|experience|background|expertise|exposure|knowledge|capabilities|skills|skill\s+set|history))"
    r"\s+(?:draws|draw|spans|span|covers|cover|includes|include|combines|combine|reflects|reflect|"
    r"demonstrates|demonstrate|brings|bring|supports|support|informs|inform|underpins|underpin|"
    r"extends|extend|applies|apply|translates|translate|sits|sit|is|are|was|were|has|have|"
    r"ranges|range|blends|blend|maps|map|define|defines)\b",
    re.IGNORECASE,
)

_SUMMARY_PERSONAL_PRONOUN_RE = re.compile(
    r"\b(?:i|me|my|mine|myself|we|us|our|ours|ourselves|you|your|yours|yourself|yourselves|"
    r"he|him|his|himself|she|her|hers|herself|they|them|their|theirs|themselves)\b",
    re.IGNORECASE,
)

def _summary_perspective_contract(summary: str, candidate_name: str) -> list[str]:
    """Require a name-free, pronoun-free third-person professional summary."""

    body = _LINT_BOLD_RE.sub(r"\1", str(summary or "")).strip()
    if not body:
        return []

    findings: list[str] = []
    name = " ".join(str(candidate_name or "").split())
    if name:
        name_pattern = re.compile(
            r"\b" + r"\s+".join(re.escape(part) for part in name.split()) + r"\b",
            re.IGNORECASE,
        )
        if name_pattern.search(body):
            findings.append(
                f'the professional summary repeats the candidate\'s name, "{name}". The name already '
                f"appears in the resume header and must never appear in the summary. Open directly "
                f"with the supported functional identity and preserve every underlying fact."
            )

    # Uppercase US is the country abbreviation, not the first-person object
    # pronoun. Keep that common resume phrase ("US operations") out of the
    # voice finding while still catching ordinary "us".
    pronouns = sorted({
        match.group(0).lower()
        for match in _SUMMARY_PERSONAL_PRONOUN_RE.finditer(body)
        if match.group(0) != "US"
    })
    if pronouns:
        findings.append(
            f"the professional summary uses personal pronouns {pronouns}. Write in third person with "
            f"personal pronouns completely omitted. Open directly with the supported functional "
            f"identity, use clean verb-led continuations, and preserve every underlying fact."
        )
    return findings

def _opening_names_a_person(opening: str) -> bool:
    """Is there a human being in the first few words, named as an occupation?

    Five words, because the identity is the SUBJECT and a subject that has not
    appeared by the fifth word is not the subject. Permissive by construction:
    an unrecognised occupation passes, since a false negative here costs a
    finding nobody needed and a false positive argues with a good page.
    """

    if _SUMMARY_SPAN_IDENTITY_RE.match(opening):
        return True
    words = re.findall(r"[A-Za-z-]+", opening)[:6]
    for index, word in enumerate(words):
        lowered = word.lower()
        if lowered in _CATEGORY_NOUNS:
            # A category is an identity when something functional modifies it.
            modifiers = [
                w.lower() for w in words[:index]
                if w.lower() not in _EMPTY_MODIFIERS and w.lower() not in _IDENTITY_GLUE
            ]
            return bool(modifiers)
        if lowered in _NOT_A_PERSON:
            continue
        if lowered in _PERSON_NOUNS or _AGENTIVE_NOUN_RE.match(lowered):
            return True
    return False

def _summary_opening_contract(summary: str) -> list[str]:
    """One gate for the whole opening, with the known shapes as its diagnosis.

    The two shape detectors this replaced ran as peers of every other lint, so
    each could only ever catch its own sentence. Here they are subordinate: the
    contract decides PASS or FAIL, and the shapes only choose which sentence to
    print. An opening that fails in a way nobody has catalogued still fails.
    """

    body = _LINT_BOLD_RE.sub(r"\1", str(summary or "")).strip()
    if not body:
        return []
    opening = re.split(r"(?<=[.;])\s+", body)[0].strip()
    if _SUMMARY_POSTING_PREAMBLE_RE.match(opening):
        reason = (
            "it opens by announcing the kind of role the page was written for, which leaves the "
            "sentence with no subject at all - the reader is holding ONE resume and already knows "
            "which job they posted"
        )
    elif (topic := _SUMMARY_TOPIC_SUBJECT_RE.match(opening)) is not None:
        reason = (
            f'"{topic.group(1).strip()}" is what performs the verb, so the work is the subject and '
            f"the candidate has disappeared from their own opening"
        )
    elif not _opening_names_a_person(opening):
        reason = (
            "the first words name no defensible identity - no real job title, no function stated as "
            "something a person has done, and no functional category the page could defend "
            "(\"Supply chain and operations professional\" is an identity; \"Business professional\" is not)"
        )
    else:
        return []
    return [
        f"the summary's opening fails the opening contract: {reason}. The opening has to do four "
        f"things at once - a PERSON is the subject, named by an identity the ORIGINAL RESUME states "
        f"(a real title, or work-and-span like \"Six years building the reporting two operations "
        f"teams ran on\"), CHOSEN for this posting rather than defaulted, and never the target title "
        f"unless the source supports it. Say it aloud in the first person: if \"I am ...\" is not "
        f"English, or says nothing, or is not true, rewrite the first noun phrase. Keep the evidence "
        f"exactly as it is - this is a repair to the subject of one sentence."
    ]

_SUMMARY_TENURE_RE = re.compile(r"^\d+\+?\s*(?:years?|yrs?|months?|decades?)$", re.IGNORECASE)

_SUMMARY_DIGITS_RE = re.compile(r"\d[\d,.]*")

def _summary_proof_figures(summary: str) -> list[str]:
    """The figures the HOOK's ONE FIGURE rule governs.

    DIGITS ONLY, and that is not the same rule the bullets get. A bullet
    proves something with "a team of five" as surely as with "a team of 5", so
    `_LINT_METRIC_RE` counts both. A summary cannot be turned into a statistics
    line by the word "two": "ending 45 minutes of compilation across two
    distribution sites" carries ONE figure and a scope qualifier, and counting
    the qualifier made the reference resume fail its own guard. Same reason
    tenure is excluded - "how many" and "how long" are not what changed.
    """

    plain = _LINT_BOLD_RE.sub(r"\1", str(summary or ""))
    return [
        f for f in _LINT_METRIC_RE.findall(plain)
        if re.search(r"\d", f) and not _SUMMARY_TENURE_RE.match(f.strip())
    ]

def _figure_digits(figure: str) -> set[str]:

    return {n.replace(",", "").rstrip(".0") or n.replace(",", "")
            for n in _SUMMARY_DIGITS_RE.findall(figure)}

def _summary_figure_discipline(summary: str, draft: dict[str, Any]) -> list[str]:
    """The HOOK's two figure rules, neither of which anything had ever counted.

    "ONE FIGURE... a second turns the opening into a statistics line", and
    "nothing may appear here that the bullets below do not carry". Both are
    stated plainly in the rulebook and both shipped unmeasured, which is the
    same class of hole as "Operations professional" - a rule with no counter is
    a suggestion.

    ORPHANS ARE REPORTED FIRST because they are the dangerous half. The
    rulebook's own measurement: three of every four manufactured numbers on
    these pages appeared in the summary or in the line it was compressing, and
    a figure with no bullet under it is exactly that shape - nothing on the page
    defends it and an interviewer asks about it first.

    MATCHED ON DIGITS, NOT ON SURFACE FORM. Comparing the phrases directly
    called "from 8 to 5" an orphan while the bullet underneath said "from 8
    business days to 5", and reported 15% of pages instead of the true 2%.
    """

    figures = _summary_proof_figures(summary)
    if not figures:
        return []
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    body = " ".join(
        [str(b) for item in (resume or {}).get("experience") or [] if isinstance(item, dict)
         for b in (item.get("bullets") or [])]
        + [str(b) for item in (((resume or {}).get("projects") or {}).get("items") or [])
           if isinstance(item, dict) for b in (item.get("bullets") or [])]
    )
    findings: list[str] = []
    page_digits = {n.replace(",", "").rstrip(".0") or n.replace(",", "")
                   for n in _SUMMARY_DIGITS_RE.findall(body)}
    orphans = [f for f in figures if not _figure_digits(f) <= page_digits]
    if orphans and body:
        findings.append(
            f"the summary states {orphans} and no bullet on this page carries that number. The "
            f"summary is a compression of the page beneath it, so a figure with nothing under it is "
            f"either a number the writer produced here - the single most common place these resumes "
            f"invent one - or real evidence that got cut from the bullets. Restore the bullet that "
            f"proves it, or take the figure out of the summary; never leave it standing alone."
        )
    if len(figures) >= 2:
        findings.append(
            f"the summary carries {len(figures)} proof figures {figures} where the rule is ONE. A "
            f"second number turns the opening into a statistics line and spends what the bullets are "
            f"for - the reader meets the same evidence twice and reads the page once. Keep the one "
            f"that would decide THIS hire and let the others land in the bullets that produced them."
        )
    return findings

def _positioning_findings(draft: dict[str, Any]) -> list[str]:
    """Check the writer's declared positioning against the page it produced.

    THE EVIDENCE HALF OF THE IDENTITY RULE LIVES HERE, and it could not live
    anywhere else. "Challenge each functional noun and ask whether the page
    proves it" cannot be run by matching the identity's own words: a synthesised
    identity names the CATEGORY its evidence instantiates, so "Supply chain and
    operations professional" is correct on a page saying transportation
    planning, ERP inventory and routing, where "supply" and "chain" appear
    nowhere. The declaration closes that gap - the writer names the evidence
    ITSELF, in the page's own vocabulary, and those words can be looked for.

    Silent when the writer declared nothing, so a stale prompt, a repaired JSON
    payload, or a polish pass that dropped the object costs findings rather
    than producing false ones.
    """

    positioning = draft.get("positioning")
    if not isinstance(positioning, dict):
        return []
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else {}
    summary = _LINT_BOLD_RE.sub(r"\1", str((resume or {}).get("summary") or "")).strip()
    if not summary:
        return []
    page = " ".join(
        [str(b) for item in (resume or {}).get("experience") or [] if isinstance(item, dict)
         for b in (item.get("bullets") or [])]
        + [str(b) for item in (((resume or {}).get("projects") or {}).get("items") or [])
           if isinstance(item, dict) for b in (item.get("bullets") or [])]
        + [str(i) for group in (((resume or {}).get("skills") or {}).get("groups") or [])
           if isinstance(group, dict) for i in (group.get("items") or [])]
    ).lower()
    findings: list[str] = []

    # 1. A title the writer itself listed as off-limits, used anyway.
    lowered_summary = summary.lower()
    claimed = [
        str(term).strip() for term in (positioning.get("avoid") or [])
        if str(term).strip() and str(term).strip().lower() in lowered_summary
    ]
    if claimed:
        findings.append(
            f"the summary claims {claimed}, which this run's own positioning listed under `avoid` as a "
            f"title the source does not establish. The writer identified the appropriation and then "
            f"made it. Remove the term and open on the functional identity it chose instead."
        )

    # 2. The identity was declared and then not used.
    identity = str(positioning.get("functional_identity") or "").strip()
    if identity:
        nouns = [w for w in re.findall(r"[a-z]{3,}", identity.lower()) if w not in _IDENTITY_GLUE]
        opening = {w for w in re.findall(r"[a-z]+", lowered_summary)[:14]}
        if nouns and not any(n in opening or n.rstrip("s") in {o.rstrip("s") for o in opening} for n in nouns):
            findings.append(
                f'the positioning chose "{identity}" and the summary opens on none of it. The decision '
                f"and the sentence have to be the same decision - either open on the identity that was "
                f"selected, or select the identity the opening actually argues."
            )

    # 3. Evidence named for the identity that the page does not carry.
    # STEMMED TO SIX CHARACTERS, because the writer names its evidence in the
    # summary's vocabulary and the page states it in the bullets' - "workflow
    # automation" against "Automated ... in Power Automate" is the same fact
    # and shares no whole word. Six characters joins automation/automate/
    # automated and reporting/reports without joining unrelated stems.
    # ANY word, not all: one supported term rescues the item, so the check
    # fails open like every other identity test here.
    missing = []
    for item in (positioning.get("evidence") or [])[:6]:
        stems = [w[:6] for w in re.findall(r"[a-z]{4,}", str(item).lower())
                 if w not in _LINT_SKILL_STOPWORDS and w not in _EMPTY_MODIFIERS]
        if stems and not any(stem in page for stem in stems):
            missing.append(str(item).strip()[:60])
    if missing:
        findings.append(
            f"the positioning rests the identity on {missing}, and no bullet, project or skills item "
            f"on this page carries it. A synthesised identity is only as defensible as the evidence "
            f"under it: put the proof on the page, or narrow the identity until what remains is proved."
        )
    return findings

def _summary_posting_preamble(summary: str) -> list[str]:
    """The preamble shape in the sentences AFTER the opening.

    The opening is the contract's, and reporting the same sentence twice would
    hand the polisher two findings for one repair. A preamble is worth catching
    wherever it appears, though - it is the tailoring machinery left visible on
    the page - so this keeps the sentences the contract does not read.
    """

    body = _LINT_BOLD_RE.sub(r"\1", str(summary or "")).strip()
    for sentence in re.split(r"(?<=[.;])\s+", body)[1:]:
        sentence = sentence.strip()
        if _SUMMARY_POSTING_PREAMBLE_RE.match(sentence):
            return [
                f'the summary sentence "{sentence[:70]}" opens by announcing the kind of role the '
                f"page was written for. The reader is holding ONE resume and already knows which "
                f"job they posted, so a \"for this sort of work\" preamble tells them nothing and "
                f"shows them the tailoring. State what the candidate has done; the relevance is the "
                f"reader's to notice."
            ]
    return []

_LINT_SUPPORTING_ROLE_BULLETS = 2

_LINT_RELEVANT_ROLE_BULLETS = 4

def _title_identity_words(title: str) -> set[str]:

    return {
        w.rstrip("s")
        for w in re.findall(r"[a-z]{3,}", str(title or "").lower())
        if w not in _LINT_TITLE_LEVEL_WORDS
    }

def _page_roles(draft: dict[str, Any]) -> list[tuple[str, int]]:
    """Every titled role on the page, in page order, with the bullets it kept."""

    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    return [
        (str(item.get("title") or "").strip(),
         len([b for b in (item.get("bullets") or []) if str(b or "").strip()]))
        for item in (resume or {}).get("experience") or []
        if isinstance(item, dict) and str(item.get("title") or "").strip()
    ]

def summary_identity_source(summary: str, draft: dict[str, Any]) -> str:
    """Which of the page's own identities the summary opened with.

    "recent" (the latest title and no other), "earlier" (an earlier title),
    "both", "functional" (a synthesised functional identity - "Automation and AI
    professional"), or "unnamed" (work-and-span, or a project-derived opening).
    Only the first is ever suspect, and only ever as a distribution.

    Public and separate from the lint because it is the COUNT. The lint below
    fires on one narrow case; this classifies every page, including the ones
    that are fine, so a prompt change to the identity step can be read as a
    distribution over stored rounds rather than as a defect rate.
    """

    body = _LINT_BOLD_RE.sub(r"\1", str(summary or "")).strip()
    roles = _page_roles(draft)
    if not body or not roles:
        return "unnamed"
    opening = {w.rstrip("s") for w in re.findall(r"[a-z]+", body.lower())[:12]}
    named = [
        n for n, (title, _) in enumerate(roles)
        if _title_identity_words(title) and _title_identity_words(title) <= opening
    ]
    if not named:
        # A CATEGORY-HEADED IDENTITY IS COUNTED, NOT JUDGED. "Supply chain and
        # operations professional" is a legitimate synthesised identity, so it
        # is not a defect - but it is the behaviour the identity step is meant
        # to move, and a value that is never counted cannot be seen to move.
        # Separated from "unnamed", which is the work-and-span opening.
        opening_words = re.findall(r"[A-Za-z-]+", body)[:6]
        if any(w.lower() in _CATEGORY_NOUNS for w in opening_words):
            return "functional"
        return "unnamed"
    if named == [0]:
        return "recent"
    return "earlier" if 0 not in named else "both"

def _summary_opening_identity(summary: str, draft: dict[str, Any]) -> list[str]:
    """The opening identity is a SELECTION; this asks whether it was made.

    The HOOK's step 2 tells the writer to choose the opening identity from the
    several the source supports, by which one's evidence carries the overlap.
    The way that instruction fails is by not being followed at all: identity is
    read off the top of a reverse-chronological resume and the current title
    ships, whatever the page underneath it went on to argue.

    THE PAGE ITSELF IS THE EVIDENCE, which is what makes this measurable
    without a second opinion - the same construction `_summary_missed_requirements`
    uses. Bullet allocation is where the writer recorded its own judgement of
    where this candidate's case for this posting sits, and the rulebook's scale
    reads that judgement back ("a supporting role earns 1-3", "a highly
    relevant role earns UP TO 4-6"). A page that gave the most recent role a
    supporting role's depth, gave an earlier one a relevant role's depth, and
    then opened as the most recent role has contradicted itself, and the reader
    meets the contradiction in the first four words.

    DELIBERATELY NARROW. It stays silent on the near-tie - four bullets against
    five is a ranking the writer is entitled to make - because the identity
    branch above it once fired on every career-change page it saw and was
    worth nothing for it. Only the split the rulebook itself calls
    supporting-versus-relevant fires, and only where the summary named the
    latest title and no other.
    """

    roles = _page_roles(draft)
    if len(roles) < 2 or summary_identity_source(summary, draft) != "recent":
        return []
    title, bullets = roles[0]
    if bullets > _LINT_SUPPORTING_ROLE_BULLETS:
        return []
    best_title, best_bullets = max(roles[1:], key=lambda r: r[1])
    if best_bullets < _LINT_RELEVANT_ROLE_BULLETS:
        return []
    return [
        f'the summary opens as the most recent role ("{title}") while the page put its case somewhere '
        f'else: that role carries {bullets} bullet(s) here and "{best_title}" carries {best_bullets}. '
        f"The opening identity is a CHOICE among the identities this source supports, not the title at "
        f"the top of the resume - and the bullets have already decided which evidence answers this "
        f"posting. Open from the identity that owns that evidence: the earlier role by its own name, or "
        f"the function these roles share stated with the candidate's real span behind it. Change nothing "
        f"below - every employment title and date stays exactly as written."
    ]

_LINT_RISK_STOPWORDS = frozenset(
    "the a an and or of to for with from was were had has been being took take taking while during "
    "due because since so that this then them they i my me we our year years month months time role "
    "job work working on in at as it its had have".split()
)

def _unsourced_numbers(draft: dict[str, Any], base_resume: str) -> list[str]:

    if not base_resume.strip():
        return []
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    if not isinstance(resume, dict):
        return []
    from app.services.resumes.tailoring.stages.quality import all_bullets

    sourced = _number_forms(base_resume)
    seen: dict[str, str] = {}
    for text in [str(resume.get("summary") or "")] + [t for _s, t in all_bullets(draft)]:
        body = _LINT_BOLD_RE.sub(r"\1", str(text))
        for number in _number_forms(body):
            if number not in sourced and number not in seen:
                seen[number] = body
    if not seen:
        return []
    shown = "; ".join(f'"{n}" in "{t[:64]}"' for n, t in list(seen.items())[:3])
    return [
        f"{len(seen)} number(s) on the page that the original resume never states: {shown}. "
        f"Every figure must be one the candidate can point to on their own resume - a hedge "
        f"sharpened into a percentage, a total divided into a count, and a figure computed from two "
        f"others are all manufactured. Restate the numbers the source actually gives, or drop the "
        f"figure and keep the work."
    ]

def _unsupported_skills(draft: dict[str, Any], base_resume: str) -> list[str]:

    if not base_resume.strip():
        return []
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    if not isinstance(resume, dict):
        return []

    source = _skill_words(base_resume)
    from app.services.resumes.tailoring.stages.quality import all_bullets

    page = _skill_words(
        " ".join(
            [str(resume.get("summary") or "")] + [text for _s, text in all_bullets(draft)]
        )
    )
    known = source | page

    def supported(word: str) -> bool:
        return _skill_word_supported(word, known)

    unsupported = [
        str(item)
        for group in _named_list(resume, "skills", "groups")
        if isinstance(group, dict)
        for item in (group.get("items") or [])
        if (found := _skill_words(item)) and not any(supported(w) for w in found)
    ]
    if not unsupported:
        return []
    shown = ", ".join(f'"{item}"' for item in unsupported[:5])
    return [
        f"{len(unsupported)} skills item(s) appear nowhere in the original resume: {shown}. "
        f"A skill the source does not support is the cheapest thing on the page to invent and the "
        f"first thing an interviewer tests. If the posting asks for it and the candidate has not "
        f"done it, that is a gap and it stays a gap - remove the item rather than softening it "
        f"with \"(basic)\"."
    ]

def _compact_page(shape: dict[str, Any] | None) -> bool:
    """Is this the one-page, no-summary shape?

    A SHAPE, NOT A TYPOGRAPHY. This used to be the same fact as "the owner's
    compact pins" — the pipeline silently squeezed a no-summary one-pager to
    9.5pt/0.3in/0.95 — and the two meanings were carried by one function. The
    saved Resume Shape typography is a hard constraint now (see
    `_shipping_pins`), so the branch that says "this page has no summary to
    anchor it" has to be askable without also asking for a type size.
    """
    shape = shape or resume_shape.default_shape()
    return resume_shape.max_pages(shape) == 1 and "summary" in resume_shape.hidden_section_keys(shape)

_SKILLS_DEPTH_ABSTRACT_OPTIONS = frozenset({
    "lakehouse", "data lakehouse", "data warehouse", "technical documentation",
})

def _skills_depth_candidates(
    draft: dict[str, Any], base_resume: str, job_description: str,
    positioning_plan: dict[str, Any] | None = None,
) -> list[str]:
    """Source-stated named skills linked to direct or transferable requirements but absent from Skills."""

    if not base_resume.strip() or not job_description.strip():
        return []
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    listed = [
        str(item).strip() for group in _named_list(resume, "skills", "groups")
        if isinstance(group, dict) for item in (group.get("items") or []) if str(item).strip()
    ]
    term_map = (positioning_plan or {}).get("term_map") or []
    direct_entries = [
        entry for entry in term_map
        if isinstance(entry, dict)
        and str(entry.get("support") or "").lower() == "direct"
        and _phrase_present(str(entry.get("term") or ""), job_description)
    ]
    bullet_terms = [
        str(entry.get("term") or "") for entry in direct_entries
        if str(entry.get("placement") or "").lower() == "bullet"
    ]
    # A GENERIC TERM NEVER LICENSES A JD-WIDE PRODUCT SCAN, WHEN A TERM_MAP
    # EXISTS TO JUDGE. "APIs" being `direct` says the candidate's source
    # genuinely uses APIs; it says nothing about WHICH product, so it must
    # not open a scan of the entire posting for any named product the
    # posting happens to mention elsewhere (see `_is_generic_screening_term`)
    # — that is exactly how an unrelated "WhatsApp Business API" reached a
    # page whose candidate never used it. A SPECIFIC direct term ("Spark",
    # "AWS", "CI/CD") still opens the scan, because it genuinely narrows
    # what a match means. Without a supplied term_map at all there is no
    # per-term genericity to judge, so the scan stays unconditional exactly
    # as before — `_word_contains(name, base_resume)` below is still the
    # gate that keeps an unstated product off the page in that path.
    gate_on_specificity = bool(term_map)
    specific_direct_entries = [
        entry for entry in direct_entries
        if not _is_generic_screening_term(str(entry.get("term") or ""))
    ]
    direct_names = (
        [
            name for name in _named_products_in(job_description)
            if not any(_word_contains(name, term) for term in bullet_terms)
        ]
        if (specific_direct_entries or not gate_on_specificity) else []
    )
    # TRANSFERABLE EVIDENCE CAN NAME A REAL PRODUCT TOO. A term marked
    # `transferable` (evaluated, compared, prototyped, or an abstraction over
    # the JD's ask) still has `source_evidence` naming what the candidate
    # actually did, and when that evidence names a real product ("evaluated
    # LangChain and LangGraph") the product itself belongs in Skills exactly
    # as a `direct` one's evidence would — only the term_map's honest support
    # label differs, not whether the named product deserves a slot.
    transferable_entries = [
        entry for entry in term_map
        if isinstance(entry, dict)
        and str(entry.get("support") or "").lower() == "transferable"
        and _phrase_present(str(entry.get("term") or ""), job_description)
    ]
    evidence_names = [
        name for entry in direct_entries + transferable_entries
        for evidence in [str(entry.get("source_evidence") or "")]
        for name in sorted(
            _named_products_in(evidence), key=lambda skill: evidence.lower().find(skill.lower())
        )
    ]
    candidates: list[str] = []
    for name in direct_names + evidence_names:
        if name.lower() in _SKILLS_DEPTH_ABSTRACT_OPTIONS:
            continue
        if not _word_contains(name, base_resume):
            continue
        if _is_generic_skill_item(name) or _names_a_capability(name) or _is_generic_screening_term(name):
            continue
        if any(_word_contains(name, item) for item in listed + candidates):
            continue
        # AWS S3 and Amazon S3 name the same service; keep the source's more
        # recognizable spelling rather than proposing an extra line of alias.
        if name.lower().startswith("aws ") and any(
            item.lower() == "amazon " + name[4:].lower() for item in listed + candidates
        ):
            continue
        candidates.append(name)
    return candidates

def _skills_depth_finding(
    draft: dict[str, Any], shape: dict[str, Any], base_resume: str, job_description: str,
    positioning_plan: dict[str, Any] | None = None,
) -> str:
    """Check a compact Skills section's grouping and supported omissions.

    Seven one-line groups create too many headings even when the items are
    good. An expansion finding still requires omitted skills named by both
    source and posting; the page's own rendered capacity, never an item count,
    decides how many of them the list can carry.
    """

    if (resume_shape.max_pages(shape) != 1
            or "summary" not in resume_shape.hidden_section_keys(shape)
            or "skills" in resume_shape.hidden_section_keys(shape)):
        return ""
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    groups = resume.get("skills") if isinstance(resume, dict) else None
    if isinstance(groups, dict):
        groups = groups.get("groups") or []
    groups = [g for g in (groups or []) if isinstance(g, dict)]
    if not groups:
        return ""
    measured = skills_group_lines(
        draft,
        layout=_shipping_pins(shape),
        section_order=resume_shape.enabled_section_keys(shape),
        hidden_sections=resume_shape.hidden_section_keys(shape),
    )
    lines = sum(count for _label, count in measured)
    if len(measured) > 5:
        return (
            f"SKILLS GROUPING: Skills uses {len(measured)} groups for {lines} printed lines. "
            "On this one-page resume without a summary, organize the supported named skills "
            "into the fewest coherent groups the items need. Merge related "
            "one-line groups and let some groups wrap to a second line, never a third. Preserve "
            "their useful named items; do not merge unrelated domains under a vague heading or "
            "delete skills merely to make a group one line. Keep the whole resume on one page."
        )
    overlong = [label for label, count in measured if count > 2]
    if overlong:
        return (
            f"SKILLS GROUPING: group(s) {overlong} occupy more than two printed lines. "
            "Redistribute their supported named items across coherent groups, "
            "each at most two lines. Keep every useful supported item and the whole "
            "resume on one page; the page's measured capacity, not an item count, "
            "decides how many that is."
        )
    item_count = sum(len(group.get("items") or []) for group in groups)
    # NO COUNT GATE. `if item_count >= 36: return ""` stopped asking for the
    # supported skills the posting names exactly when a rich source had the
    # most of them to offer, which is the opposite of what the finding is for.
    # Whether the list can carry one more item is a question about printed
    # lines and the page's rendered capacity, and that is already measured
    # above; the source and posting are what decide whether the item exists.
    if not base_resume.strip() or not job_description.strip():
        return ""

    candidates = _skills_depth_candidates(draft, base_resume, job_description, positioning_plan)
    if not candidates:
        return ""
    shown = ", ".join(f'"{name}"' for name in candidates[:12])
    return (
        f"SKILLS DEPTH: the one-page resume has {item_count} Skills items in {lines} printed "
        f"line(s), while the original resume supports these omitted named skills tied to direct "
        f"posting needs: "
        f"{shown}. Recheck these against the original and posting, then add only the distinct named tools or "
        f"techniques that strengthen this application. A shared capability phrase still belongs in "
        f"a bullet when the fixed positioning plan says so; use a concrete source-stated technique "
        f"for Skills. Rank by this posting's requirements and the source's own evidence, and "
        f"keep every distinct supported item the page can print, with no group "
        f"over two lines. Do not add synonyms, generic capability "
        f"labels, or source-only tools the posting does not call for; if the JD-related "
        f"inventory runs out, a shorter focused section is correct. Keep the whole resume on one page."
    )

def _reallocation_clause(budget: int | None, excess: int) -> str:
    """What an allocation cut does to the page, when the page cannot afford it.

    An allocation finding says a role is holding more of the page than it has
    earned. That is true whether or not the page is full — but on a full page
    the lines it frees are not white space to be given up, they are space to be
    SPENT on evidence the page has not used. Left unsaid, "cut the 4 that add
    least" reads as a licence to return a shorter document, and a polish pass
    that has also been told to fix nine weak bullets takes it.
    """

    if budget is None or excess <= budget:
        return ""
    if budget <= 0:
        return (
            " The page does not fill its budget as it stands, so this is a REALLOCATION and not a "
            "cut: every line freed here has to be spent on the strongest evidence the original "
            "resume states and this page has not used."
        )
    return (
        f" The page can afford to LOSE only {budget} of them: spend the rest of the space on the "
        f"strongest evidence the original resume states and this page has not used — another "
        f"role's best bullet, a project that proves something this page does not."
    )

def _role_plan_findings(draft: dict[str, Any], plan: dict[str, Any] | None) -> list[str]:
    """The planner's keep / trim / header / omit decision, held against the page.

    THE RULEBOOK ALREADY SAID ROLES MAY BE OMITTED, AND IT DID NOT HAPPEN.
    "You may omit whole roles ... the source's role count is not a target"
    sat in the writer's rules while, over 78 harness runs on twelve
    profiles, the shipped page carried every source role in 77 of them —
    the four-role `gap_and_short_stints` profile kept all four every time.
    A permission is not a decision. The decision is now made once, by the
    planner, which sees the whole source against the fixed job intent and
    the page budget; this is what makes that decision cost something to
    ignore.
    """

    entries = (plan or {}).get("role_plan") if isinstance(plan, dict) else None
    if not isinstance(entries, list):
        return []
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    roles = [r for r in (resume.get("experience") or []) if isinstance(r, dict)]
    # ONE ENTRY, ONE ROLE, exactly as `enforce_role_plan` executes it: two roles at
    # a shared employer must not both be reported against the first entry for that
    # company, and a single entry must not tell the model to remove two jobs.
    matched: dict[int, list[Any]] = {}
    for role_index, assigned in enumerate(_role_plan_assignments(roles, plan)):
        if assigned is not None:
            matched.setdefault(id(assigned), []).append(roles[role_index])
    findings: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        decision = plan_entry_allocation(entry)
        if decision not in {"keep", "trim", "header", "omit"}:
            continue
        who = " — ".join(str(entry.get(k) or "").strip() for k in ("title", "employer") if entry.get(k)) or "an unnamed role"
        reason = str(entry.get("reason") or "").strip()
        why = f" ({reason})" if reason else ""
        matches = matched.get(id(entry), [])
        if decision == "omit" and matches:
            findings.append(
                f"{who}: the positioning plan decided this role is OMITTED{why} and it is on the page — "
                f"remove the whole role, header included. The plan weighed it against the page budget "
                f"already; keeping it spends the space that decision reserved for stronger evidence."
            )
        elif decision == "header" and matches:
            carried = sum(len([b for b in (r.get("bullets") or []) if str(b or "").strip()]) for r in matches)
            if carried:
                findings.append(
                    f"{who}: the positioning plan decided HEADER ONLY{why} and it carries {carried} "
                    f"bullet(s) — keep the title, employer and dates and drop the bullets."
                )
        elif decision in {"keep", "trim"} and not matches:
            findings.append(
                f"{who}: the positioning plan decided to {decision.upper()} this role{why} and it is not "
                f"on the page — restore it from the original resume, "
                + ("with its strongest evidence." if decision == "keep" else "with 1-3 of its strongest bullets.")
            )
    return findings

def _protected_term_words(plan_entry: dict[str, Any] | None, plan: dict[str, Any] | None) -> set[str]:
    """Words this ONE entry may not lose its only bullet naming (task-4, (f)).

    Two sources, both plan-decided rather than guessed: the entry's own
    `unique_themes` (what only it proves — see `SELECTION_PRIORITY_ENFORCEMENT`)
    and the plan's `term_map` entries marked `direct`/`transferable` (the
    keyword contract every other pass already treats as settled). Neither is
    a blanket protection on the whole bullet text — a bullet is "protected"
    only in the sense that the allocation lint's weakest-bullet EXAMPLE must
    not point at it while a genuinely weaker, unprotected bullet exists on the
    same entry; see `_weakest_example` for where this is applied.
    """

    words: set[str] = set()
    for theme in plan_entry_unique_themes(plan_entry):
        words |= {w for w in re.findall(r"[a-z0-9]+", theme.lower()) if len(w) > 2}
    for term_entry in (plan or {}).get("term_map") or []:
        if not isinstance(term_entry, dict):
            continue
        if str(term_entry.get("support") or "").strip().lower() in {"direct", "transferable"}:
            for field in ("term", "print_as"):
                value = str(term_entry.get(field) or "")
                words |= {w for w in re.findall(r"[a-z0-9]+", value.lower()) if len(w) > 2}
    return words

def _weakest_example(
    bullets: list[str], verdicts: list, protected_words: set[str],
) -> str | None:
    """The bullet the allocation lint's finding NAMES as an example to cut.

    Prefers a non-proof bullet that does NOT carry a protected term/theme word
    over one that does, whenever an unprotected non-proof bullet also exists —
    task-4 (f): "never nominate a bullet carrying a planned direct/
    transferable term or the entry's unique theme when another non-proof
    bullet exists". This changes only WHICH EXAMPLE THE FINDING PRINTS, never
    the finding's count or whether it fires: a role with unproven bullets is
    still told so, and the polisher still decides what to actually cut.
    """

    non_proof = [text for text, verdict in zip(bullets, verdicts) if not verdict.is_proof]
    if not non_proof:
        return None
    if not protected_words:
        return non_proof[0]

    def is_protected(text: str) -> bool:
        words = {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}
        return bool(words & protected_words)

    unprotected = [text for text in non_proof if not is_protected(text)]
    return unprotected[0] if unprotected else non_proof[0]

def lint_draft_resume(
    draft: dict[str, Any],
    job_analysis: dict[str, Any] | None = None,
    risk_notes: str = "",
    shape: dict[str, Any] | None = None,
    *,
    base_resume: str = "",
    job_description: str = "",
    positioning_plan: dict[str, Any] | None = None,
) -> list[str]:

    shape = resume_shape.normalize(shape) if shape else resume_shape.default_shape()
    # Roles already told to cut, so the evidence pass does not say it again.
    # Local to this call: `lint_draft_resume` runs concurrently across tailoring
    # runs and module-level state would leak one user's roles into another's.
    _ROLE_ALLOCATION_FLAGGED: set[str] = set()
    from app.services.resumes.tailoring.stages.quality import judge_bullet
    findings: list[str] = []
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    if not isinstance(resume, dict):
        return findings

    # THE SELECTION FIRST: which roles are on the page decides what every
    # allocation and evidence finding below is measuring.
    findings.extend(_role_plan_findings(draft, positioning_plan))
    findings.extend(_project_plan_findings(draft, positioning_plan))
    from app.services.resumes.tailoring.stages.editorial_safety import editorial_findings, source_claim_findings, copied_jd_findings
    findings.extend(editorial_findings(draft))
    findings.extend(source_claim_findings(draft, base_resume))
    findings.extend(copied_jd_findings(draft, base_resume, job_description))
    # ...and the user's own explicit entry caps sit above that selection: they
    # are the one instruction the writer may not weigh against relevance.
    findings.extend(_entry_limit_findings(draft, shape, positioning_plan))

    roles = _experience_bullet_lists(draft)
    role_entries = [item for item in (resume.get("experience") or []) if isinstance(item, dict)]
    for (role_name, bullets), role_entry in zip(roles, role_entries):
        # A supporting role can legitimately have one bullet when it has no
        # headline; ask for depth only when the new headline makes the thin
        # entry visually prominent. Do not change the older allocation rule.
        if len(bullets) == 1 and str(role_entry.get("subtitle") or "").strip():
            findings.append(
                f"{role_name}: only one experience bullet remains. A headline is a scan line, "
                "not a replacement for work evidence. Add a second distinct fact from this "
                "role in the original resume if it exists; never invent a second accomplishment "
                "or copy a bullet from another role to fill the page."
            )
        if len(bullets) >= 3:
            openers = [_first_word(b) for b in bullets]
            consecutive = sorted({a for a, b in zip(openers, openers[1:]) if a and a == b})
            if consecutive:
                findings.append(f"{role_name}: consecutive bullets open with the same word {consecutive} — reorder or reword one of each pair.")
            overused = sorted({word for word in openers if word and openers.count(word) >= 3})
            if overused:
                findings.append(f"{role_name}: the opener(s) {overused} start 3+ bullets — vary a couple, without forcing grammar.")

    summary = str(resume.get("summary") or "")

    # ── The summary's own length, MEASURED IN TYPESET LINES ──
    #
    # The rulebook has always said a summary must never be short enough to set
    # as a single line under its own ruled heading, because that reads as a
    # fragment rather than a section. Nothing checked it, and over 37 tailored
    # resumes the rule was broken 37 times — mean 17 words, every one of them
    # under the stated floor. A rule that is stated and never enforced is a
    # rule the model is free to average away, and this one is cheap to measure:
    # the fitter already knows how many lines the paragraph takes.
    if summary.strip():
        from app.services.resumes.tailoring.rendering.layout_fit import fit_layout, summary_lines

        words = len(_LINT_BOLD_RE.sub(r"\1", summary).split())
        try:
            shipping_layout = fit_layout(
                draft,
                section_order=resume_shape.enabled_section_keys(shape) or None,
                hidden_sections=resume_shape.hidden_section_keys(shape) or None,
                max_pages=resume_shape.max_pages(shape),
                hold=_shipping_pins(shape),
            )
        except Exception:
            shipping_layout = None
        lines = summary_lines(
            draft, shipping_layout,
            section_order=resume_shape.enabled_section_keys(shape) or None,
            hidden_sections=resume_shape.hidden_section_keys(shape) or None,
        )
        target = resume_shape.budget(shape, "summary", "summary_words")
        if lines <= 1:
            findings.append(
                f"the summary sets as a single typeset line ({words} words) — under its own ruled heading "
                f"that reads as a fragment, not a section. Take it to about {target} words: keep the honest "
                f"identity it opens with, then add the ONE supported strength or proof point most relevant to "
                f"this posting. Do not pad it with adjectives or a list of capabilities."
            )
        elif words > target * 1.8:
            findings.append(
                f"the summary runs {words} words against a target of about {target} — it has become a "
                f"paragraph. Keep the identity and the single strongest relevant proof; move the rest into "
                f"the bullets, where evidence belongs."
            )

    # `groups` is still read further down, by the role-title echo check.
    # NO SKILLS-COUNT FINDING. There was one here: "N items exceed the 36-item
    # ceiling ... remove the weakest or redundant items". It was a quota wearing
    # a lint's clothes — it asked a pass to delete supported, JD-relevant
    # evidence because a NUMBER said so, on a document whose length and density
    # are already measured in printed lines by the fitter and the final rendered
    # verdict. The Skills findings that remain are about the section's form
    # (`_skills_shape_findings`) and about supported items the source states and
    # the page omits (`_skills_depth_finding`), and neither has a count target.
    groups = _named_list(resume, "skills", "groups")
    findings.extend(_skills_shape_findings(resume, base_resume, job_description, positioning_plan))
    depth_finding = _skills_depth_finding(draft, shape, base_resume, job_description, positioning_plan)
    if depth_finding:
        findings.append(depth_finding)

    projects = _named_list(resume, "projects", "items")
    for project in projects:
        if isinstance(project, dict):
            name = project.get("name") or "untitled"
            bullets = [b for b in (project.get("bullets") or []) if str(b or "").strip()]
            if len(bullets) == 1:
                # ONE BULLET IS NOT A SHORTER PROJECT, IT IS A FRAGMENT. The
                # rulebook reads "a project is shown at full depth or not at
                # all"; the old check here fired only when that single bullet
                # also proved nothing, which let a heading plus one stack-list
                # line stand — measured on run bc5e84cc (2026-09-22), where a
                # two-bullet project shipped beside a one-bullet one and read as
                # a page that ran out of room halfway through the section.
                #
                # The remedy is one of two, and the second is not a failure: a
                # project the source only supports one line for is a project to
                # omit, not a project to pad. This section has no count target.
                findings.append(
                    f'project "{name}" carries ONE bullet — a project is shown at full depth or '
                    f"not at all, and a heading plus a single line reads as unfinished next to "
                    f"its neighbours. Add the second fact the original resume states for it, or "
                    f"drop the project entirely; a project given one bullet to keep the section "
                    f"alive is the padding this rulebook forbids everywhere else."
                )
            elif len(bullets) == 0:
                findings.append(
                    f'project "{name}" has a heading and no bullets — drop it.'
                )

    # ── Two source bullets pretending to be one ──
    #
    # Measured over 18 runs: every welded bullet on the shipped page was
    # already in the writer's draft, and the source had 8-9 bullets against a
    # cap of 6. The writer kept the count by fusing unrelated lines with a
    # semicolon ("...saving 5 hours per week; collaborated through Git/GitHub,
    # version control, and code reviews"). The cap is a choice; this makes
    # the alternative visible.
    for role_name, bullets in roles:
        welded = [b for b in bullets if _LINT_WELD_RE.search(b)]
        if welded:
            findings.append(
                f'{role_name}: {len(welded)} bullet(s) weld two contributions into one ("{welded[0][:70]}") - '
                f"split the stronger one back out and drop the weaker; a semicolon or \"; and\" joining "
                f"unrelated work keeps the bullet count and loses the reader."
            )

    for role_name, bullets in roles:
        stubs = [b for b in bullets if len(b.split()) < 8]
        if stubs:
            findings.append(
                f'{role_name}: {len(stubs)} bullet(s) under 8 words (e.g. "{stubs[0][:60]}") — add the missing specifics (system, action, outcome) or merge them away.'
            )
        if len(bullets) >= 3:
            first_has_metric = bool(_LINT_METRIC_RE.search(bullets[0]))
            later_metrics = sum(1 for b in bullets[1:] if _LINT_METRIC_RE.search(b))
            if not first_has_metric and later_metrics:
                findings.append(
                    f"{role_name}: the first bullet carries no measurable outcome while {later_metrics} later bullet(s) do — recruiters decide at bullet 1; lead with the role's strongest, most posting-relevant proof."
                )

    all_bullets = [b for _, bullets in roles for b in bullets]

    for role_name, bullets in roles:
        for bullet in bullets:
            opener = _first_word(bullet)
            if opener in _LINT_ARTIFACT_OPENERS:
                findings.append(
                    f'{role_name}: bullet makes the artifact the subject ("{bullet[:60]}") — the candidate must be the actor: "Built the {opener} that...", "Analyzed...".'
                )
            elif opener in _LINT_PASSENGER_OPENERS:
                findings.append(
                    f'{role_name}: bullet opens with the passenger verb "{opener}" ("{bullet[:60]}") — replace with an ownership verb naming what the candidate actually did.'
                )
    for text in [summary] + all_bullets:
        lower = str(text).lower()
        cliches = [pat for pat in _LINT_CLICHE_PATTERNS if pat in lower]
        if cliches:
            findings.append(
                f'cliché tail(s) {cliches} in: "{str(text)[:70]}" — replace with the concrete change (what decision got easier, which manual effort ended, what number moved).'
            )

    for role_name, bullets in roles:
        for bullet in bullets:
            # A NUMBER NEAR THE FRONT IS ONLY A DEFECT WHEN IT IS THE CLAIM.
            # This used to fire on any metric in the first 18 characters, which
            # also catches the number that merely SIZES the object of the verb
            # — "Analyzed 18 months of delivery exceptions and found 3 root
            # causes behind 60% of late loads" opens with a scope and closes
            # with proof, which is exactly the shape the rulebook asks for.
            # The rule it enforces is "let proof land near the end", so the
            # test is whether proof lands there: a metric up front with another
            # at the close is a well-built line, not a front-loaded one.
            body = str(bullet)
            tail = body[int(len(body) * 0.6):]
            if (
                _LINT_METRIC_RE.search(body[:18])
                and not _LINT_METRIC_RE.search(tail)
                and len(body.split()) > 8
            ):
                findings.append(
                    f'{role_name}: a metric LEADS this bullet and nothing measurable closes it ("{body[:60]}") — establish the work and the why first, land the number at the end.'
                )
            lower = str(bullet).lower()
            if "stakeholder" in lower and not any(k in lower for k in _LINT_STAKEHOLDER_WHY):
                findings.append(
                    f'{role_name}: bare stakeholder mention ("{str(bullet)[:60]}") — say why it mattered: gathering requirements, validating assumptions, resolving priorities, confirming fit.'
                )

    for text in [summary] + all_bullets:
        match = _LINT_PASSIVE_RE.search(str(text))
        if match:
            findings.append(
                f'passive construction "{match.group(0)}" in: "{str(text)[:80]}" — rewrite active, with the candidate or their work as the doer.'
            )

    for text in [summary] + all_bullets:
        lower = f" {str(text).lower()}"
        hits = [pat.strip() for pat in _LINT_INFORMAL_PATTERNS if pat in lower]
        if hits:
            findings.append(f'informal/ungrammatical construction(s) {hits} in: "{str(text)[:90]}" — rewrite in plain professional register (active voice, no "got X").')

    # ── How many bullets carry a visual anchor at all ──
    #
    # The rulebook asks for one bold span on "the strongest roughly-half of
    # bullets", and nothing measured either end. Both ends are real: a page
    # with no anchors gives a six-second skim nothing to land on, and a page
    # where four bullets in five are anchored has no anchors at all — the eye
    # cannot pick a highlight out of a highlighted page. Measured over 35
    # resumes: one carried none, and the mean was 77% of bullets anchored.
    anchored = sum(1 for b in all_bullets if _LINT_BOLD_RE.search(b))
    if len(all_bullets) >= 5:
        if anchored == 0:
            findings.append(
                f"not one of the {len(all_bullets)} bullets carries a bold anchor — a recruiter "
                f"skimming for six seconds has nothing to land on. Bold ONE short span (2-6 words) "
                f"on the strongest roughly-half of the bullets: the number or the outcome that must "
                f"survive the skim, never a bare tool name."
            )
        elif anchored > len(all_bullets) * 0.65:
            findings.append(
                f"{anchored} of {len(all_bullets)} bullets are bolded — past about half, the "
                f"anchors stop being anchors because the eye cannot pick a highlight out of a "
                f"highlighted page. Keep the ones sitting on the strongest numbers and outcomes "
                f"and unbold the rest."
            )

    bold_spans = _LINT_BOLD_RE.findall(summary) + [span for b in all_bullets for span in _LINT_BOLD_RE.findall(b)]
    if bold_spans:
        seen_spans = {span.strip().lower() for span in bold_spans}
        if len(seen_spans) < len(bold_spans):
            findings.append("two bolded anchors say essentially the same thing — anchor distinct signals or drop one.")

    role_title = str((job_analysis or {}).get("role_title") or "").strip()
    if role_title:
        significant = [w for w in re.findall(r"[A-Za-z]{4,}", role_title.lower()) if w not in ("with", "senior", "junior")]
        page_text = " ".join([summary] + all_bullets + [str(g.get("title") or "") for g in groups if isinstance(g, dict)]).lower()
        if significant and not any(word in page_text for word in significant):
            findings.append(
                f'the posting\'s title "{role_title}" is echoed nowhere (summary, bullets, or a skills-group title) — echo it once where honest; both the ATS screen and the recruiter look for it.'
            )

    if role_title and summary.strip():
        role_words = {
            w.rstrip("s")
            for w in re.findall(r"[a-z]{3,}", role_title.lower())
            if w not in _LINT_TITLE_LEVEL_WORDS
        }
        opening_words = {w.rstrip("s") for w in re.findall(r"[a-z]+", summary.lower())[:10]}
        if role_words and not (role_words & opening_words):
            # DOES THE CANDIDATE ACTUALLY HAVE THIS IDENTITY? This finding used
            # to end "...must appear inside the summary's first ~10 words" for
            # everyone, which on a career change is an instruction to claim the
            # target title — the exact thing the TRUTH and STORY rules forbid by
            # name ("Never call the candidate a 'systems analyst' ... unless the
            # source supports that identity"). Two rules in direct conflict, and
            # this is the one that arrives as an actionable finding, so it won.
            # A teacher applying for Data Analyst I was told to open her summary
            # by calling herself one.
            #
            # The source resume settles it. Where it uses the posting's own role
            # words, the candidate has that background and burying it is a real
            # defect. Where it does not, the summary is RIGHT to open with the
            # honest identity, and the only fair ask is that the connection to
            # this posting be visible early rather than left to the reader.
            source_lower = (base_resume or "").lower()
            claims_identity = bool(base_resume) and all(
                word in source_lower for word in role_words
            )
            opening = (
                f'the summary opens with a different identity than the posting hires for '
                f'("{role_title}")'
            )
            if claims_identity:
                findings.append(
                    f"{opening}, and the original resume shows this candidate HAS that background — "
                    f"its role words belong inside the summary's first ~10 words, with their real "
                    f"experience qualifying the claim rather than replacing it."
                )
            elif not _summary_bridges_to_posting(summary, job_description):
                # ONLY WHEN THE BRIDGE IS ACTUALLY MISSING. Measured over 30
                # tailored resumes, this branch fired on 40% of pages - every
                # career-change pair - because "the posting's role words are not
                # in the first ten words" is ALWAYS true when the candidate does
                # not hold the title, which is exactly the case the rulebook
                # tells the writer to open with the honest identity. So a page
                # doing the right thing was handed a finding saying "do NOT
                # claim it": an instruction not to do the thing it was not
                # doing, while the actionable half (make the bridge visible)
                # was buried behind it and often already satisfied -
                # "Mathematics teacher ... applying experience in coordinating
                # processes and documenting outcomes to project support" needs
                # nothing. What is left is the case worth a finding: an honest
                # opening with no visible connection to the posting at all.
                findings.append(
                    f"{opening}, and the original resume does not support that title — so do NOT "
                    f"claim it. Keep the honest background in the opening words, and make the bridge "
                    f"to this posting visible in the same sentence: name the capability or subject "
                    f"matter this candidate genuinely has that the posting asks for, in the "
                    f"posting's own vocabulary, rather than leaving the reader to infer it."
                )

    # ── IS THE SUMMARY ABOUT THE CANDIDATE, OR FOR THIS POSTING? ──
    #
    # The rulebook's first HOOK rule is "do not describe the candidate, position
    # them", and the failure it names is a summary that would sit unchanged on
    # forty applications. That is measurable in exactly one honest way: a
    # summary written FOR a posting inevitably shares subject-matter vocabulary
    # with it — the function, the systems, the domain. One that shares none was
    # written from the resume alone.
    #
    # DELIBERATELY A FLOOR, NOT A TARGET. Two shared terms is a very low bar,
    # and it has to stay low: the ALIGNMENT and "don't LOOK optimized" rules
    # forbid mirroring JD phrasing, so a check that rewarded overlap would be
    # arguing with them. This only fires on a summary with no visible connection
    # to the posting at all, which is the defect, not a style preference.
    jd_body = (job_description or "").strip()
    if summary.strip() and len(jd_body) >= 200:
        shared = _summary_subject_terms(_LINT_BOLD_RE.sub(r"\1", summary)) & _summary_subject_terms(jd_body)
        if len(shared) < 2:
            findings.append(
                "the summary shares almost no subject-matter vocabulary with this posting "
                f"({'nothing' if not shared else 'only ' + repr(sorted(shared)[0])}) — it describes the "
                "candidate instead of positioning them for THIS job, so it would read the same on any "
                "application. Open with the function being hired for, then the one thing this candidate "
                "has actually done that sits closest to it, in the posting's own words. Do not fix this "
                "by pasting the posting's phrases in: the connection has to be real evidence from the "
                "resume, named in the posting's vocabulary."
            )
        else:
            # ── ...AND WHAT IT LEFT OUT ──
            #
            # The floor above only asks whether the opening was written for
            # this posting AT ALL. It is the coverage question that the
            # complaint about these summaries was actually about, and the two
            # are mutually exclusive by construction: a summary sharing fewer
            # than two terms has no opening to reorder, so telling it which
            # requirement it missed would bury the finding that matters.
            findings.extend(_summary_missed_requirements(summary, jd_body, all_bullets))

    # ── Did it stay readable under the word budget? ──
    #
    # Independent of the posting, so it runs whether or not a JD was passed:
    # a welded sentence is unreadable on its own terms.
    findings.extend(_summary_compressed_sentences(summary))

    # ── Did it stay a sentence rather than a shape? ──
    #
    # Also posting-independent, and deliberately separate from the readability
    # check above: a stacked list and a form-letter preamble are both perfectly
    # readable, which is exactly why the compression check cannot see them.
    findings.extend(_summary_stacked_capability_list(summary))

    # ── THE OPENING CONTRACT ──
    #
    # One gate covering every way the first noun phrase can be wrong, in place
    # of the four rules that had accreted here one shipped defect at a time.
    candidate_name = str(resume.get("name") or "").strip()
    findings.extend(_summary_perspective_contract(summary, candidate_name))
    findings.extend(_summary_opening_contract(summary))
    findings.extend(_summary_posting_preamble(summary))
    findings.extend(_summary_figure_discipline(summary, draft))
    findings.extend(_positioning_findings(draft))

    # ── Was the opening identity chosen, or read off the top of the resume? ──
    #
    # Posting-independent too, and it has to be: the question is whether the
    # summary's identity agrees with where THIS PAGE put its own evidence,
    # which the draft answers on its own.
    findings.extend(_summary_opening_identity(summary, draft))

    if risk_notes.strip():
        page_text = " ".join([summary] + all_bullets).lower()
        for line in risk_notes.splitlines():
            note = line.split(":", 1)[-1] if ":" in line else line
            content = [
                w for w in re.findall(r"[a-z]{4,}", note.lower()) if w not in _LINT_RISK_STOPWORDS
            ]
            if content and not any(word in page_text for word in content):
                findings.append(
                    "the candidate explained a resume risk (employment gap or short-stint run) that the draft never "
                    f'addresses — work their explanation in honestly and briefly where it fits: "{note.strip()[:120]}"'
                )

    # ── Allocation: how much space each role and project actually took ──
    #
    # SECTION BUDGET, SPENT BY PLAN PRIORITY (task-4, USER DECISION 2026-09-25).
    # This used to compare every role's count to the SAME flat per-entry cap,
    # whatever the plan thought of that role — production run 4648b28c is the
    # proof: a plan priority-1 role at 7 bullets was told to cut to 5 while a
    # priority-5 `trim` role sat at 2, even though the section (7+4+2=13) was
    # comfortably inside its 15-bullet budget (3 roles x depth 5). The
    # allocation lint fires only when `depth_allocation.allocate_section`
    # (see that module for the algorithm and its exact backward-compatible
    # fallback) says an entry is still over its ALLOWANCE — its own depth,
    # topped up by slack a same-section, lower-priority entry left unused, up
    # to `depth_allocation.HARD_ENTRY_CEILING`. With no usable plan priority
    # (fewer than two ranked entries in the section) the allowance IS the flat
    # depth for every entry, so this is a strict generalization: every finding
    # this used to raise it still raises, unchanged, on an unranked draft.
    role_cap = resume_shape.budget(shape, "experience", "role_bullets")
    chosen = shape.get("mode") == "custom"
    # THE SAME BUDGET THE EVIDENCE FINDINGS ARE CAPPED BY. An allocation
    # finding is the other half of the cut pressure on a polish pass — one real
    # run was told to cut four bullets off its longest role and fix nine weak
    # ones on top of that — and a role capped at 4-6 bullets is an argument
    # about where the page goes, never an argument for less page.
    allocation_budget = _cut_budget(draft, shape)

    # THE AIM IS FIVE; SIX AND SEVEN ARE EARNED. Owner's rule (2026-09-18):
    # "aim for 5, occasionally go to 7." On a page, occasionally means the
    # entry has proof for every line - a sixth bullet that names no system
    # and no number is the tail the reader stops reading at. Under the
    # section-budget rule, "earned" also includes slack a lower-priority
    # sibling role left unused — `role_allocation.allowance(index)` below is
    # that number, `role_target` (still the flat depth) unchanged as the
    # THRESHOLD for the "occasionally earned" finding, which is deliberately
    # NOT plan-aware: a sixth bullet is still only earned by carrying proof,
    # whether the room for it came from the entry's own depth or from a
    # sibling's slack — the plan prices HOW MUCH ROOM exists, never whether an
    # occupied slot still has to earn its place with evidence.
    role_target = resume_shape.target(shape, "experience", "role_bullets")
    role_entries = _role_depth_entries(resume, positioning_plan)
    role_allocation = depth_allocation.allocate_section(role_entries, role_target)
    # Without a usable ranking, retain the old auto ceiling (7) and the
    # separate aim (5); only a ranked section spends its aim as a pool.
    if not role_allocation.ranked:
        role_allocation = depth_allocation.allocate_section(role_entries, role_cap)
    role_dicts = [r for r in (resume.get("experience") or []) if isinstance(r, dict)]
    role_plan_matches = _role_plan_assignments(role_dicts, positioning_plan)
    for role_index, (role_name, bullets) in enumerate(roles):
        role_allowance = role_allocation.allowance(role_index)
        role_protected_words = _protected_term_words(
            role_plan_matches[role_index] if role_index < len(role_plan_matches) else None, positioning_plan,
        )
        if not role_allocation.ranked and role_target < len(bullets) <= role_allowance:
            verdicts = [judge_bullet(b) for b in bullets]
            unproven = [v.text for v in verdicts if not v.is_proof]
            if unproven:
                example = _weakest_example(bullets, verdicts, role_protected_words) or unproven[0]
                findings.append(
                    f"{role_name}: {len(bullets)} bullets where {role_target} is the aim - a sixth or "
                    f"seventh is earned only when every bullet proves something, and "
                    f"{len(unproven)} here do not (e.g. \"{example[:60]}\"). Cut to {role_target}, "
                    f"dropping the ones that name no system and no number."
                )
                _ROLE_ALLOCATION_FLAGGED.add(role_name)
        if len(bullets) > role_allowance:
            verdicts = [judge_bullet(b) for b in bullets]
            proof = sum(1 for v in verdicts if v.is_proof)
            weakest_example = _weakest_example(bullets, verdicts, role_protected_words)
            excess = len(bullets) - role_allowance
            detail = f' (weakest look like: "{weakest_example[:60]}")' if weakest_example else ""
            if role_allocation.ranked and role_allowance > role_cap:
                # A CAP-LIKE NUMBER, NOT THE STATED DEPTH. This role's own
                # allowance grew past the flat cap on slack from a
                # lower-priority sibling, so "the candidate asked for N"
                # would misname the reason it may carry this many.
                source = (
                    f"the section's plan-funded allowance is {role_allowance} bullets "
                    f"(slack from a lower-priority role in this section, {role_allocation.by_key[role_index].funded_by_slack} borrowed)"
                )
            else:
                source = (
                    f"the candidate asked for {resume_shape.depth_of(shape, 'experience')} roles ({role_allowance} bullets)"
                    if chosen else "the allocation rule gives a highly relevant role 4-6"
                )
            # ONE INSTRUCTION, not two findings for one edit. Over-length and
            # duty-heavy have the same fix — cut the lines that prove nothing —
            # and a polish pass handed the same job twice does it once and
            # treats the rest of the list as noise.
            evidence = (
                f" Only {proof} of them prove anything, so the cut is already chosen for you:"
                f" keep the ones carrying a number or a named system and what changed about it."
                if proof < len(bullets) - excess else ""
            )
            findings.append(
                f"{role_name}: {len(bullets)} bullets — {source}."
                f"{evidence} Cut the {excess} that add least{detail}. A role's tail dilutes the "
                f"evidence its opening bullets earned. Cut means cut: do not merge two bullets to keep both."
                f"{_reallocation_clause(allocation_budget, excess)}"
            )
            _ROLE_ALLOCATION_FLAGGED.add(role_name)

    project_target = resume_shape.target(shape, "projects", "project_bullets")
    project_entries = _project_depth_entries(resume, positioning_plan)
    project_allocation = depth_allocation.allocate_section(project_entries, project_target)
    if not project_allocation.ranked:
        project_allocation = depth_allocation.allocate_section(
            project_entries, resume_shape.budget(shape, "projects", "project_bullets")
        )
    project_dicts = [p for p in projects if isinstance(p, dict)]
    project_plan_matches = _project_plan_assignments(project_dicts, positioning_plan)
    for project_index, project in enumerate(projects):
        if isinstance(project, dict):
            count = len([b for b in (project.get("bullets") or []) if str(b or "").strip()])
            project_allowance = project_allocation.allowance(project_index)
            project_protected_words = _protected_term_words(
                project_plan_matches[project_index] if project_index < len(project_plan_matches) else None,
                positioning_plan,
            )
            if not project_allocation.ranked and project_target < count <= project_allowance:
                name = project.get("name") or "untitled"
                project_bullets = [str(b) for b in (project.get("bullets") or []) if str(b or "").strip()]
                project_verdicts = [judge_bullet(b) for b in project_bullets]
                unproven = [text for text, verdict in zip(project_bullets, project_verdicts) if not verdict.is_proof]
                if unproven:
                    project_example = (
                        _weakest_example(project_bullets, project_verdicts, project_protected_words) or unproven[0]
                    )
                    findings.append(
                        f'project "{name}" has {count} bullets where {project_target} is the aim - a sixth or '
                        f"seventh is earned only when every bullet proves something, and {len(unproven)} "
                        f'here do not (e.g. "{project_example[:60]}"). Cut to {project_target}.'
                    )
                    _ROLE_ALLOCATION_FLAGGED.add(f'project "{name}"')
            if count > project_allowance:
                name = project.get("name") or "untitled"
                proven = sum(
                    1 for b in (project.get("bullets") or [])
                    if str(b or "").strip() and judge_bullet(str(b)).is_proof
                )
                if project_allocation.ranked and project_allowance > resume_shape.budget(shape, "projects", "project_bullets"):
                    carries = (
                        f"projects carry {project_allowance} here (slack from a lower-priority "
                        f"project in this section, {project_allocation.by_key[project_index].funded_by_slack} borrowed)"
                    )
                else:
                    carries = f"projects carry {project_allowance}"
                findings.append(
                    f'project "{name}" has {count} bullets — {carries}, and only '
                    f"{proven} of these prove anything. Keep the ones showing evidence the work "
                    f"experience does not already prove, and cut the rest."
                    f"{_reallocation_clause(allocation_budget, count - project_allowance)}"
                )
                _ROLE_ALLOCATION_FLAGGED.add(f'project "{name}"')

    # ── Evidence decay: strong opening, duty-list tail ──
    for role_name, bullets in roles:
        if len(bullets) >= 6:
            head, tail = bullets[:3], bullets[-3:]
            head_proof = sum(1 for b in head if _LINT_METRIC_RE.search(b))
            tail_thin = sum(1 for b in tail if _bullet_is_thin(b))
            if head_proof >= 2 and tail_thin == len(tail):
                findings.append(
                    f"{role_name}: the first bullets carry proof and the last {len(tail)} carry none — "
                    f'the role decays into a duty list (e.g. "{tail[-1][:60]}"). Cut them, or give each the '
                    f"system, action and outcome that made the opening bullets worth reading."
                )

    # ── The same evidence claimed twice ──
    project_bullets = [
        str(b) for project in projects if isinstance(project, dict)
        for b in (project.get("bullets") or []) if str(b or "").strip()
    ]
    for role_name, bullets in roles:
        for bullet in bullets:
            for other in project_bullets:
                shared = _duplicate_claim(bullet, other)
                if shared:
                    findings.append(
                        f'{role_name}: this bullet and a project bullet bill the same evidence ({shared}) — '
                        f"a project earns its space only by adding proof the employment history does not already carry. "
                        f"Keep it where it is strongest and refocus or cut the other."
                    )
                    break

    # ── Sections the candidate asked to leave out ──
    for key in resume_shape.hidden_section_keys(shape):
        if _section_has_content(draft, key):
            findings.append(
                f'the candidate asked for no "{key}" section and the draft has one — remove it entirely '
                f"rather than shortening it, and do not fold its content into another section."
            )

    # ── Does the page state a number the source never gave? ──
    findings.extend(_unsourced_numbers(draft, base_resume))

    # ── Does the skills list claim anything the source never says? ──
    findings.extend(_unsupported_skills(draft, base_resume))

    # ── Does the page print the terms a keyword screen reads, and only those? ──
    findings.extend(_screening_term_findings(draft, positioning_plan, base_resume))

    # ── Are these the certificates this posting cares about? ──
    findings.extend(_certification_findings(draft, base_resume, job_description))

    # Role selection belongs to the writer: a gap between selected jobs does
    # not establish missing hiring evidence or require restoring an entry.

    # ── Does the page carry evidence, or describe a job? ──
    findings.extend(_evidence_findings(draft, _ROLE_ALLOCATION_FLAGGED, shape))

    # ── Length: what this will actually print as ──
    findings.extend(_length_findings(draft, shape))
    return findings

_LINT_DUP_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "from", "into", "across", "their", "this",
    "them", "than", "then", "were", "was", "are", "its", "his", "her", "our", "out",
    "per", "over", "under", "using", "used", "use", "new", "all", "more", "less",
    "same", "each", "also", "while", "which", "when", "where", "have", "has", "had",
})

def _content_words(text: str) -> set[str]:
    body = _LINT_BOLD_RE.sub(r"\1", str(text or "")).lower()
    return {w for w in re.findall(r"[a-z]{3,}", body) if w not in _LINT_DUP_STOPWORDS}

def _metric_tokens(text: str) -> set[str]:
    body = _LINT_BOLD_RE.sub(r"\1", str(text or ""))
    return {re.sub(r"\s+", " ", m.group(0)).strip().lower() for m in _LINT_METRIC_RE.finditer(body)}

def _duplicate_claim(left: str, right: str) -> str:

    shared_metrics = _metric_tokens(left) & _metric_tokens(right)
    if not shared_metrics:
        return ""
    shared_words = _content_words(left) & _content_words(right)
    if len(shared_words) < 3:
        return ""
    metric = sorted(shared_metrics)[0]
    context = ", ".join(sorted(shared_words)[:3])
    return f'"{metric}" with the same subject: {context}'

def _section_has_content(draft: dict[str, Any], key: str) -> bool:

    from app.services.resumes.tailoring.rendering.rendering import _render_section_lines, normalize_resume_for_latex

    try:
        return bool(_render_section_lines(key, normalize_resume_for_latex(draft)))
    except Exception:
        return False

_CERT_GENERIC_WORDS = frozenset({
    "certificate", "certificates", "certification", "certifications", "certified",
    "licence", "licences", "license", "licenses", "licensed", "credential", "credentials",
    "professional", "associate", "associates", "specialist", "practitioner", "expert",
    "fundamentals", "foundation", "foundations", "essentials", "basics", "basic",
    "level", "advanced", "intermediate", "beginner", "course", "courses", "program",
    "programme", "training", "badge", "exam", "issued", "expires", "expiry", "valid",
    "and", "the", "for", "with", "from", "part", "inc",
})

_CERT_HEADING_WORDS = frozenset({
    "certifications", "certification", "certificates", "certificate", "credentials",
    "licenses", "licences", "license", "licence", "and", "other", "additional",
    "professional", "training", "courses", "awards",
})

_CERT_BLOCK_ENDERS = (
    "experience", "employment", "education", "skills", "projects", "summary",
    "profile", "objective", "awards", "publications", "languages", "interests",
    "volunteer", "activities", "references", "achievements", "training",
)

_CERT_MAX_WORDS = 12

_CERT_BULLET_RE = re.compile(r"^[\s•·*\-–—+.]+")

def _cert_terms(text: str) -> set[str]:

    words = re.findall(r"[a-z0-9+#]{2,}", str(text or "").lower())
    return {word for word in words if word not in _CERT_GENERIC_WORDS and not word.isdigit()}

def _is_cert_heading(line: str) -> bool:

    words = re.findall(r"[a-z]+", line.strip().strip(":").lower())
    if not 1 <= len(words) <= 4:
        return False
    if not any(word.startswith("certific") or word.startswith("licen") or word == "credentials" for word in words):
        return False
    return all(word in _CERT_HEADING_WORDS for word in words)

def _cert_acronyms(cert: str) -> set[str]:

    text = str(cert or "")
    if text.upper() == text:
        return set()
    return {token.lower() for token in re.findall(r"\b[A-Z][A-Z0-9]{1,6}\b", text)}

def _draft_certifications(draft: dict[str, Any]) -> list[str]:

    from app.services.resumes.tailoring.rendering.rendering import normalize_resume_for_latex

    try:
        return [cert for cert in normalize_resume_for_latex(draft)["certifications"] if str(cert).strip()]
    except Exception:
        return []

def _source_certifications(base_resume: str) -> list[str]:

    lines = str(base_resume or "").splitlines()
    for index, line in enumerate(lines):
        if not _is_cert_heading(line):
            continue
        entries: list[str] = []
        for candidate in lines[index + 1:]:
            body = _CERT_BULLET_RE.sub("", candidate).strip()
            if not body or len(body.split()) > _CERT_MAX_WORDS:
                break
            lowered = body.lower().rstrip(":")
            if lowered.split(" ")[0] in _CERT_BLOCK_ENDERS or _is_cert_heading(body):
                break
            # One line can hold several: "PMP | ITIL Foundation | Six Sigma".
            for part in re.split(r"\s*[;|]\s*|\s{3,}", body):
                part = part.strip(" ,;")
                if part and _cert_terms(part):
                    entries.append(part)
            if len(entries) >= 12:
                break
        if entries:
            return entries
    return []

def _certification_findings(draft: dict[str, Any], base_resume: str, job_description: str) -> list[str]:

    kept = _draft_certifications(draft)
    source_terms = _cert_terms(base_resume)
    posting_terms = _cert_terms(job_description)
    findings: list[str] = []

    if kept and source_terms:
        base_text = " ".join(str(base_resume).lower().split())
        invented = []
        for cert in kept:
            terms = _cert_terms(cert)
            if not terms or " ".join(str(cert).lower().split()) in base_text:
                continue
            if len(terms & source_terms) * 2 < len(terms):
                invented.append(cert)
        if invented:
            findings.append(
                f"certification(s) {invented} are not in the original resume — remove them. Choosing WHICH "
                f"certificates to keep is the writer's call; adding one is fabrication, and a credential the "
                f"candidate cannot produce ends the interview."
            )

    if kept and posting_terms:
        unrelated = [cert for cert in kept if _cert_terms(cert) and not (_cert_terms(cert) & posting_terms)]
        if unrelated:
            findings.append(
                f"certification(s) {unrelated} share no language with this posting — confirm each one still "
                f"earns its line (a licence this work requires, or the recognized standard in this field, can "
                f"go unmentioned in the JD that assumes it) and cut the ones that do not. Order the survivors "
                f"most relevant first, worded exactly as the original resume states them."
            )

    if posting_terms:
        kept_terms = [_cert_terms(cert) for cert in kept]
        for cert in _source_certifications(base_resume):
            terms = _cert_terms(cert)
            overlap = terms & posting_terms
            # One shared word is a coincidence when the name has several — but
            # not when the shared word is the credential's own acronym. A JD
            # that says "CPA" has named "Certified Public Accountant (CPA)"
            # however little else the two strings have in common.
            if not overlap or (len(overlap) < 2 and len(terms) > 1 and not (overlap & _cert_acronyms(cert))):
                continue
            if any(terms & existing for existing in kept_terms):
                continue
            findings.append(
                f'the posting asks for "{cert}" — the original resume states it and this draft dropped it. '
                f"Restore it, worded exactly as the original does: a named requirement the candidate actually "
                f"holds is the cheapest line on this page."
            )
    return findings

def _length_findings(draft: dict[str, Any], shape: dict[str, Any] | None = None) -> list[str]:

    from app.services.resumes.tailoring.rendering.layout_fit import fit_layout

    shape = shape or resume_shape.default_shape()
    pages = resume_shape.max_pages(shape)
    try:
        fit = fit_layout(
            draft,
            section_order=resume_shape.enabled_section_keys(shape) or None,
            hidden_sections=resume_shape.hidden_section_keys(shape) or None,
            max_pages=pages,
            hold=_shipping_pins(shape),
        )
    except Exception:  # a malformed draft is the schema's problem, not length's
        logger.warning("lint.length_estimate_failed", exc_info=True)
        return []

    # LENGTH IS ONE FINDING AT A TIME — the chain in `_length_only` is ordered
    # by severity and stops at the first that fires, because telling a writer to
    # cut AND to add is telling them nothing. THE DEFECTS ARE NOT LENGTH, so
    # they are appended unconditionally: a resume can be exactly one page and
    # still print a URL off the right edge.
    return _length_only(draft, shape, fit, pages) + _defect_findings(draft, fit)

def _project_plan_findings(draft: dict[str, Any], plan: dict[str, Any] | None) -> list[str]:
    """The planner's keep / trim / omit decisions, held against the projects.

    The project-side twin of `_role_plan_findings`. `project_plan` is the
    planner's selection of supporting evidence, and a later pass that restores
    an omitted project — or drops one it chose to keep — has overruled the only
    pass that read the whole source against the posting. The deterministic half
    is `enforce_plan_omissions`; this is the half a model can still act on.
    """

    entries = (plan or {}).get("project_plan") if isinstance(plan, dict) else None
    if not isinstance(entries, list):
        return []
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    projects = _named_list(resume, "projects", "items") if isinstance(resume, dict) else []
    # ONE ENTRY, ONE PROJECT. The admission is one-to-one, so a short entry that
    # containment would let answer for several projects is reported against the
    # single best match rather than telling the model to delete all of them.
    matched: dict[int, list[Any]] = {}
    for project_index, assigned in enumerate(_project_plan_assignments(projects, plan)):
        if assigned is not None:
            matched.setdefault(id(assigned), []).append(projects[project_index])
    findings: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        decision = plan_entry_allocation(entry)
        if decision not in {"keep", "trim", "omit"}:
            continue
        name = str(entry.get("name") or "").strip() or "an unnamed project"
        reason = str(entry.get("reason") or "").strip()
        why = f" ({reason})" if reason else ""
        matches = matched.get(id(entry), [])
        if decision == "omit" and matches:
            findings.append(
                f'project "{name}": the positioning plan decided OMIT{why} and it is on the page — '
                f"remove the whole project, title included. The plan weighed it against the other "
                f"evidence already; keeping it spends the space that decision reserved for stronger "
                f"material. Its facts do not move to another entry."
            )
        elif decision in {"keep", "trim"} and not matches:
            findings.append(
                f'project "{name}": the positioning plan decided to {decision.upper()}{why} and it is '
                f"not on the page — restore it from the original resume with "
                + ("its distinct supported depth." if decision == "keep"
                   else "only its strongest evidence.")
            )
    return findings

def _entry_limit_findings(
    draft: dict[str, Any],
    shape: dict[str, Any],
    plan: dict[str, Any] | None = None,
) -> list[str]:
    """What the user's explicit entry caps still require of this draft.

    The deterministic half is `enforce_entry_limits`, which runs on the finished
    document; this is the half a model can still act on, and it names the same
    entries that pass would remove. Stated as an edit to make, never as a floor
    to reach: the aim is FEWER supported entries, never invented ones.
    """

    body = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    if not isinstance(body, dict):
        return []
    findings: list[str] = []

    cap = resume_shape.max_entries(shape, "experience")
    roles = body.get("experience")
    roles = list(roles) if isinstance(roles, list) else []
    if cap is not None and len(roles) > cap:
        drop = sorted(
            range(len(roles)),
            key=lambda index: (_planned_role_rank(roles[index], plan), index),
            reverse=True,
        )[: len(roles) - cap]
        names = ", ".join(_role_label(roles[index], index) for index in sorted(drop))
        findings.append(
            f"the candidate asked for at most {cap} work role(s) and this draft prints {len(roles)} — "
            f"remove {names} whole, header included, rather than compressing every role. "
            f"An omitted role's facts never move to another entry."
        )

    cap = resume_shape.max_entries(shape, "skills")
    groups = _named_list(body, "skills", "groups")
    if cap is not None and len(groups) > cap:
        findings.append(
            f"the candidate asked for at most {cap} skill group(s) and this draft prints {len(groups)} — "
            f"keep the groups that answer the posting's screening terms and fold the rest into those "
            f"or drop them. Do not invent items to refill a group."
        )

    cap = resume_shape.max_entries(shape, "projects")
    projects = _named_list(body, "projects", "items")
    if cap == 0 and projects:
        findings.append(
            "the candidate asked for no projects — remove the Projects section entirely rather than "
            "leaving a heading over it."
        )
    elif cap is not None and len(projects) > cap:
        drop = sorted(
            range(len(projects)),
            key=lambda index: (_planned_project_rank(projects[index], plan), index),
            reverse=True,
        )[: len(projects) - cap]
        names = ", ".join(_project_label(projects[index]) for index in sorted(drop))
        findings.append(
            f"the candidate asked for at most {cap} project(s) and this draft prints {len(projects)} — "
            f"drop {names} whole, or fold their one distinct fact into a stronger entry. "
            f"Do not compress every project to keep them all."
        )
    return findings

def _length_only(
    draft: dict[str, Any], shape: dict[str, Any], fit: dict[str, Any], pages: int
) -> list[str]:
    from app.services.resumes.tailoring.rendering.layout_fit import LINT_LENGTH_TOLERANCE, estimate_pages

    budget_text = "one page" if pages == 1 else f"{pages} pages"

    if not fit["fits"]:
        over = fit["estimated_pages"]
        return [
            f"the resume runs about {over:.1f} pages and does not fit on {budget_text} at any readable size — "
            f"cut the weakest supported evidence until it does, starting with the longest role's tail "
            f"and any project repeating employment evidence. Shortening wording alone will not close "
            f"a gap this size."
        ]

    if not _compact_page(shape) and fit["font_size_pt"] < LINT_COMFORTABLE_FONT_PT:
        default_pages = estimate_pages(draft)
        return [
            f"the resume only reaches {budget_text} at {fit['font_size_pt']:.2f}pt — at normal size it runs "
            f"about {default_pages:.2f} pages. That is bought with type size, not editing, and a reader "
            f"sees it: cut roughly {max(1, round((default_pages - pages) * 45))} lines of the weakest evidence "
            f"so it holds at a comfortable size."
        ]

    if fit["estimated_pages"] < LINT_LENGTH_TOLERANCE:
        # QUANTIFIED, because the vague version of this finding demonstrably did
        # nothing: "add the supported evidence that was left out" sat in the
        # polisher's prompt while a real resume shipped at 83.8% of a page. The
        # fill pass is what acts on a shortfall now; this remains so that a
        # draft still short AFTER that pass says so in the run's own record,
        # and so the polisher knows the length is a known state rather than
        # something to tidy.
        from app.services.resumes.tailoring.rendering.layout_fit import fill_shortfall

        # THE PAGE IS A CEILING. A page under 75% of it is short only where a
        # role is short of its aim; with every role at five, this is the
        # length the evidence produces and there is nothing to say.
        room = fill_headroom(draft, shape)
        if room["headroom"] <= 0:
            return []
        short = fill_shortfall(
            draft,
            {
                **fit,
                "section_order": resume_shape.enabled_section_keys(shape) or None,
                "hidden_sections": resume_shape.hidden_section_keys(shape) or None,
            },
            max_pages=pages,
        )
        ask = min(room["headroom"], short["bullets"]) or room["headroom"]
        counts = "/".join(str(c) for c in room["counts"])
        return [
            f"the resume fills only about {fit['estimated_pages'] / pages:.0%} of {budget_text} at the selected "
            f"layout and its roles carry {counts} bullets against an aim of {room['cap']} — restore up to {ask} of the "
            f"strongest bullets the original resume states for the roles below the aim, or give the strongest bullets "
            f"the specifics (system, action, outcome) they are missing. The page itself is owed nothing: never invent "
            f"material to fill space, and if the original genuinely supports nothing more, leave it short."
        ]
    return []

def _defect_findings(draft: dict[str, Any], fit: dict[str, Any]) -> list[str]:

    from app.services.resumes.tailoring.rendering.layout_fit import layout_findings

    findings: list[str] = []
    for finding in layout_findings(draft, fit):
        if finding["kind"] == "overflow" and not finding["fixable_by_layout"]:
            token = finding["tokens"][0]
            findings.append(
                f'"{token[:60]}" is a single unbreakable word wider than the text column, so it prints '
                f"past the right margin at every readable layout. Shorten it — a bare domain instead of a "
                f"full path, or the project name instead of the link."
            )
        elif finding["kind"] == "summary_too_short":
            findings.append(
                "the summary sets as a single line under its own ruled heading, which reads as a fragment "
                "rather than a section. Either write it out to at least two full lines of real content — the "
                "background and one thing this candidate has actually done that the posting wants — or drop "
                "the section entirely. Do not pad it with adjectives to reach the length."
            )
    return findings
