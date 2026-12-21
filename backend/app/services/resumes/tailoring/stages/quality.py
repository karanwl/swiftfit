

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from app.services.resumes.tailoring.pipeline import _LINT_BOLD_RE, _LINT_METRIC_RE

#: Abstract nouns that name a GENERIC BENEFIT rather than a result. A bullet
#: ending in one of these has substituted a purpose for an outcome — the reader
#: learns what the work was meant to achieve and never whether it did.
#:
#: Matched as the head of a trailing purpose clause, not anywhere in the line:
#: "reduced manual work" as the thing that happened is fine, "to reduce manual
#: work" hanging off the end is the pattern. The old linter kept a fixed list of
#: whole phrases ("improving efficiency", "providing visibility"), which any
#: paraphrase walked straight through — and did: "used to reduce manual work and
#: improve decisions" shipped in a summary while the ban list sat right there.
_ABSTRACT_BENEFITS = r"""
    efficienc\w+ | visibilit\w+ | consistenc\w+ | alignment | collaborat\w+
  | accurac\w+ | productivit\w+ | decision[- ]?making | decisions | operations
  | performance | impact | value | insights? | outcomes? | transparenc\w+
  | knowledge[- ]transfer | best[- ]practices | continuous[- ]improvement
  | communication | awareness | oversight | governance | compliance
  | reliabilit\w+ | scalabilit\w+ | usabilit\w+ | quality | standards?
  | workflows? | processes | procedures | operational\s+\w+ | business\s+\w+
"""

#: The connectors that introduce a purpose clause at the end of a bullet.
_PURPOSE_LEAD = (
    r"to|for|toward|towards|so\s+as\s+to|in\s+order\s+to|"
    r"supporting|enabling|improving|ensuring|driving|helping|allowing|"
    r"maintaining|promoting|facilitating|providing|increasing|enhancing"
)

#: NO DIGIT BETWEEN THE CONNECTOR AND THE NOUN. `(?:\w+\s+){0,2}` used to allow
#: any two words there, and `business\s+\w+` is in the benefit list to catch
#: "for business outcomes" — so "Reduced month-end close from 8 to 6 BUSINESS
#: DAYS by templating 40 recurring entries" was read as a bullet ending in an
#: abstract purpose clause. That is the strongest line on that page, and the
#: polisher was being told its result was filler and to remove it. A measured
#: noun is never the abstract benefit this is looking for, so a number anywhere
#: between the connector and the noun disqualifies the match.
FILLER_TAIL_RE = re.compile(
    rf",?\s+(?:{_PURPOSE_LEAD})\s+(?:(?!\d)\w+\s+){{0,2}}(?:{_ABSTRACT_BENEFITS})\b[^.]*\.?\s*$",
    re.IGNORECASE | re.VERBOSE,
)

#: A stacked capability list — "tools, integrations, and reporting capabilities".
#: The rulebook bans these in the summary and the ban was string-matched against
#: nothing; this catches the SHAPE.
#: Trailing `[\w-]+` rather than `\w+` so the quote does not stop mid-word:
#: "AI, automation, and data" clipped out of "data-driven workflow solutions"
#: made a correct finding read like a broken one.
STACKED_LIST_RE = re.compile(
    r"\b[\w-]+,\s+[\w-]+(?:\s+[\w-]+)?,\s+and\s+[\w-]+(?:\s+[\w-]+){0,2}\b",
    re.IGNORECASE,
)

#: A named thing: a capitalised word mid-sentence, an acronym, a product. This
#: is what separates "Built planning tools" from "Built the dispatch board in
#: Power Automate".
_NAMED_RE = re.compile(r"(?<![.!?]\s)(?<!^)\b(?!I\b|The\b|A\b|An\b)[A-Z][A-Za-z0-9+./#-]{1,}")

#: Verbs describing a CHANGE the candidate caused. A bullet with a named system
#: and one of these is evidence even without a number; one with neither is a
#: description of responsibilities.
#:
#: SPELLED OUT AS VERB FORMS, not `deliver\w+`-style stems. The stem version
#: matched the NOUN "delivery", so in a logistics resume every line mentioning a
#: delivery counted as stating a change and the evidence rate came out nearly
#: double what it was. "automation", "shipping" and "migration" are the same
#: trap in other domains.
_CHANGE_VERBS = (
    r"cut|cutting|reduced|reducing|eliminated|eliminating|removed|removing|"
    r"saved|saving|raised|raising|grew|growing|increased|increasing|doubled|"
    r"halved|shortened|shortening|accelerated|accelerating|replaced|replacing|"
    r"migrated|migrating|consolidated|consolidating|automated|automating|"
    r"launched|launching|shipped|rebuilt|rebuilding|recovered|recovering|"
    r"unblocked|resolved|resolving|fixed|fixing|prevented|preventing|"
    r"stopped|stopping|ended|ending|delivered|freed|freeing|turned"
)

#: ...and only where the word is actually a VERB. Position is a better test than
#: any dictionary here, because the rulebook already dictates the shape these
#: bullets take: an ownership verb opens the line, and proof lands at the end in
#: a trailing clause — "Automated the weekly report, cutting four hours".
#: So a change verb counts at the start of the bullet, or right after a comma,
#: "and", or "which/that". Anywhere else it is almost always a noun.
_CHANGE_RE = re.compile(
    rf"(?:^|[,;]\s+|\band\s+|\bwhich\s+|\bthat\s+)(?:{_CHANGE_VERBS})\b",
    re.IGNORECASE,
)

#: A stated before/after. Evidence with no digit in it: "plans deliveries from
#: real-time travel data instead of driver intuition" tells a recruiter exactly
#: what changed, and no number would make it clearer.
_CONTRAST_RE = re.compile(
    r"\b(instead of|rather than|in place of|previously|used to|"
    r"down from|up from|replacing (?:a|an|the)|from [\w$%.,]+ to [\w$%.,]+)\b",
    re.IGNORECASE,
)


def _body(text: str) -> str:
    return _LINT_BOLD_RE.sub(r"\1", str(text or "")).strip()


@dataclass(frozen=True)
class BulletVerdict:
    text: str
    has_metric: bool
    names_system: bool
    states_change: bool
    shows_contrast: bool
    filler_tail: str

    @property
    def is_proof(self) -> bool:

        return self.has_metric or (
            self.names_system and (self.states_change or self.shows_contrast)
        )

    @property
    def is_interchangeable(self) -> bool:

        return not self.has_metric and not self.names_system


def judge_bullet(text: str) -> BulletVerdict:
    body = _body(text)
    tail = FILLER_TAIL_RE.search(body)
    # A TAIL CARRYING A NUMBER IS A RESULT, NOT A PURPOSE. The pattern looks
    # for a connector followed by an abstract benefit, and "increasing forecast
    # ACCURACY from 71% to 86%" matches it — while being the strongest thing on
    # that line. The digit guard inside the pattern only covers the words
    # BETWEEN the connector and the noun; the figure usually lands after it.
    # Whether the bullet says what actually happened is the whole question this
    # measure asks, and a number after the noun answers it.
    if tail and re.search(r"\d", tail.group(0)):
        tail = None
    return BulletVerdict(
        text=body,
        has_metric=bool(_LINT_METRIC_RE.search(body)),
        names_system=bool(_NAMED_RE.search(body)),
        states_change=bool(_CHANGE_RE.search(body)),
        shows_contrast=bool(_CONTRAST_RE.search(body)),
        filler_tail=tail.group(0).strip(" ,.") if tail else "",
    )


@dataclass(frozen=True)
class QualityReport:
    bullets: int
    proof: int
    filler: int
    interchangeable: int
    #: DEFAULTED, BECAUSE THE TWO READERS COUNT DIFFERENT THINGS. `measure`
    #: counts verdicts and never fills this in; `review` counts the markers it
    #: actually put on the page, where a bullet with no proof and nothing named
    #: is one marker and needs a name. See `review`.
    no_proof: int = 0

    @property
    def evidence_density(self) -> float:

        return self.proof / self.bullets if self.bullets else 0.0

    @property
    def filler_rate(self) -> float:
        return self.filler / self.bullets if self.bullets else 0.0

    def summary(self) -> str:
        return (
            f"{self.proof}/{self.bullets} bullets carry evidence "
            f"({self.evidence_density:.0%}), {self.filler} end in an abstract "
            f"purpose clause, {self.interchangeable} could be anyone's"
        )


def all_bullets(draft: dict[str, Any]) -> list[tuple[str, str]]:

    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    out: list[tuple[str, str]] = []
    for role in (resume or {}).get("experience") or []:
        if isinstance(role, dict):
            name = str(role.get("company") or role.get("title") or "role")
            for bullet in role.get("bullets") or []:
                if str(bullet or "").strip():
                    out.append((name, str(bullet)))
    projects = ((resume or {}).get("projects") or {})
    for project in (projects.get("items") if isinstance(projects, dict) else []) or []:
        if isinstance(project, dict):
            name = f'project "{project.get("name") or "untitled"}"'
            for bullet in project.get("bullets") or []:
                if str(bullet or "").strip():
                    out.append((name, str(bullet)))
    return out


def measure(draft: dict[str, Any]) -> QualityReport:
    verdicts = [judge_bullet(text) for _section, text in all_bullets(draft)]
    return QualityReport(
        bullets=len(verdicts),
        proof=sum(1 for v in verdicts if v.is_proof),
        filler=sum(1 for v in verdicts if v.filler_tail),
        interchangeable=sum(1 for v in verdicts if v.is_interchangeable),
    )


# ── The same judge, addressed to the editor ──────────────────────────────────
#
# `measure` above answers "how good is this draft" for the tailoring graph, over
# the bullets the graph writes. The editor asks a different question about the
# same bullets — WHICH ONE, so it can put a marker on that row — and it asks it
# about the whole document, including the education and custom sections the
# pipeline's metric deliberately ignores.
#
# THE METRIC ABOVE MUST NOT MOVE. `all_bullets` and `measure` are the tailoring
# A/B baseline, and a 40-run round only shifts evidence density by about a
# point; widening their input would silently re-base every comparison already
# recorded against them. So this is a SECOND READER of `judge_bullet`, not a
# change to the first.
#
# REFS COME FROM THE PLAN, not from a second walk of the resume dict. Every
# bullet the canvas can draw is an item in a `bullets` block and already carries
# the path it writes back to — so reading them off the plan is what makes a
# finding land on the row the user is looking at, and keeps this honest about
# hidden sections: a bullet in a section the user has switched off is not on
# their resume and must not be marked up.

#: Worst first. A row carrying three markers reads as a scolding and gets
#: ignored, so each bullet reports the most serious thing true of it.
_FINDING_ORDER = ("interchangeable", "no_proof", "filler")

_FINDING_LABELS = {
    "interchangeable": "Could be anyone's",
    "no_proof": "Says what you did, not what changed",
    "filler": "Ends in a purpose, not a result",
}


@dataclass(frozen=True)
class Finding:


    ref: list[Any]
    kind: str
    label: str
    detail: str


def _finding_for(ref: list[Any], verdict: BulletVerdict) -> Finding | None:

    kinds = []
    if verdict.is_interchangeable:
        kinds.append("interchangeable")
    elif not verdict.is_proof:
        kinds.append("no_proof")
    if verdict.filler_tail:
        kinds.append("filler")
    if not kinds:
        return None
    kind = min(kinds, key=_FINDING_ORDER.index)
    # THE DETAIL HAS TO MATCH THE LABEL IT SITS UNDER. A bullet can be both
    # interchangeable and filler-tailed, and quoting the tail under "could be
    # anyone's" reads as though cutting four words would fix a line that needs
    # rewriting. The tail is quoted only when the tail IS the finding — where a
    # person can see those words in their own sentence and delete them.
    detail = {
        "interchangeable": "No number, and nothing named",
        "no_proof": "Names the work, never the result",
        "filler": f"“{verdict.filler_tail}”",
    }[kind]
    return Finding(ref=list(ref), kind=kind, label=_FINDING_LABELS[kind], detail=detail)


def plan_bullets(
    resume: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
) -> list[tuple[list[Any], str]]:

    from app.services.resumes.tailoring.rendering import document

    plan = document.resume_plan(resume, section_order, hidden_sections)
    out: list[tuple[list[Any], str]] = []
    for section in document.visible_sections(plan):
        for group in document.printable_groups(section):
            for block in document.printable_blocks(group):
                if block["kind"] != "bullets":
                    continue
                for item in document.printable_items(block):
                    ref = item.get("ref")
                    if ref:
                        out.append((list(ref), document.runs_text(item["runs"])))
    return out


def review(
    resume: dict[str, Any],
    *,
    section_order: list[str] | None = None,
    hidden_sections: list[str] | None = None,
) -> tuple[QualityReport, list[Finding]]:

    verdicts = [(ref, judge_bullet(text)) for ref, text in
                plan_bullets(resume, section_order=section_order, hidden_sections=hidden_sections)]
    found = [_finding_for(ref, verdict) for ref, verdict in verdicts]
    findings = [finding for finding in found if finding is not None]

    # THESE COUNT THE MARKERS, NOT THE VERDICTS — and that is the whole
    # difference between this and `measure`.
    #
    # `_finding_for` gives a bullet ONE finding, the most severe of the kinds it
    # earns, because quoting a purpose tail under "could be anyone's" reads as
    # though cutting four words would fix a line that needs rewriting. Counting
    # the verdicts instead published a breakdown of categories that were never
    # marked: a real eight-bullet resume reported "2 end in a purpose rather
    # than a result" with ZERO such markers on the page — both of those bullets
    # were interchangeable too and had been marked as that — while the two
    # `no_proof` markers it did draw had no line in the panel at all.
    #
    # The page these numbers appear under promises "a count, over a denominator
    # you can verify by looking at your own page". That is only true if the
    # counts enumerate the markers, so they do.
    #
    # `bullets` and `proof` stay totals over the verdicts: they are the
    # headline, not a marker, and a bullet carrying evidence is marked by the
    # absence of anything.
    counted = Counter(finding.kind for finding in findings)
    report = QualityReport(
        bullets=len(verdicts),
        proof=sum(1 for _ref, v in verdicts if v.is_proof),
        filler=counted["filler"],
        interchangeable=counted["interchangeable"],
        no_proof=counted["no_proof"],
    )
    return report, findings
