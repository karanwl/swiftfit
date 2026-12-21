"""Section depth budget, spent by positioning-plan priority.

USER DECISION (binding, 2026-09-25). A Resume Shape depth on a bulleted
section — experience `role_bullets`, projects `project_bullets` — used to be a
PER-ENTRY cap: every role, however strongly it fit the posting, was held to
the same number as every other role in the section. That is what production
run 4648b28c hit: the plan's own priority-1 role (SwiftFit, the strongest
match for the posting) carried 7 bullets, a priority-5 `trim` role (Northgate)
carried 2, and the allocation lint told the polisher to cut SwiftFit down to
5 — the section's OTHER two roles were nowhere near their own cap. The section
was 13 of 15 possible bullets full; the rule that fired had no idea, because it
never looked at the section, only at the one entry in front of it.

THE RULE THIS MODULE IMPLEMENTS. A section's bullet budget is
`depth x number of entries in that section`, not `depth` repeated per entry.
The positioning plan's cross-section `priority` (role_plan / project_plan,
lower number is stronger; see `plan_entry_priority` in prompts.py) decides who
spends the section's total: a higher-priority entry may exceed its own
per-entry depth ONLY with slack that a lower-priority entry in the SAME
section leaves unused, the section total never exceeds its budget, and no
single entry may exceed the hard ceiling (`HARD_ENTRY_CEILING`, 8 bullets)
regardless of how much slack exists. Roles and projects are separate sections
with separate budgets — a role's slack can never fund a project's excess or
the reverse, because they are not competing for the same page space in the
sense this rule prices; `fit_to_budget`'s whole-entry, cross-section pricing
is the mechanism for that trade, not this one.

WITH NO USABLE PLAN PRIORITY, THIS MODULE REPRODUCES TODAY'S BEHAVIOR EXACTLY:
every entry's allowance is its own per-entry depth, full stop — see
`allocate_section` for the precise fallback condition (`ranked` below). This is
what makes the change backward compatible for every draft the planner never
ranked, an older stored plan, or a malformed one.

WHY ONE MODULE FOR EVERY ENFORCEMENT SITE. Before this, "how many bullets may
this entry carry" was answered independently in the allocation lint, the fill
pass's post-write trim, the length-fitter's overflow trim, and the fill
prompt's headroom estimate — four independent implementations of what should
be one number. A change to any one of them (as this task makes) had to be
made in all four or the pipeline would contradict itself: the lint saying an
entry is not over-cap while the fitter still trims it back to the old flat
depth. This module is the one place the rule lives; every site — the pipeline.py
allocation lint, `_trim_fill_to_aim`, `fit_to_budget`'s overflow trim, and
prompts.py's `fill_headroom`/`fill_source_evidence` — calls into it rather
than re-deriving the arithmetic.

`pipeline.py` MATCHES ENTRIES TO PLAN PRIORITIES; THIS MODULE DOES NOT, for two
of the three call sites. The lint and the fitter already have `_role_plan_assignments`/
`_project_plan_assignments` — precise, tested, edge-case-aware matchers (exact
title beats containment, dates confirm but never veto, one plan entry claims
at most one drafted entry) — and this module takes their OUTPUT
(`Entry(priority=...)`), never re-derives it. `prompts.py`'s `fill_headroom`/
`fill_source_evidence` have no access to those matchers (`prompts.py` cannot
import from `pipeline.py`; the import runs the other way), so this module
supplies a SEPARATE, deliberately simpler matcher (`match_priority_by_name`)
for that one context — a prompt hint sizing how much room to mention, not a
truth-enforcement decision, so name/company containment is an adequate bar
where `pipeline.py`'s enforcement sites use the fuller matcher.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

#: No single entry may carry more than this many bullets, however much slack
#: a section's lower-priority entries leave unused. A section budget large
#: enough to fund it (five roles at "brief" depth, for instance) still cannot
#: turn one role into a listing that dwarfs every other entry on the page.
HARD_ENTRY_CEILING = 8


@dataclass(frozen=True)
class Entry:
    """One bulleted entry (a role or a project) as this module needs to see it.

    `key` is any hashable identity stable across the calls in one allocation
    (a matched-list index is enough; callers that already have a
    `_proof_containers`-style key may use that instead). `count` is the
    entry's CURRENT bullet count — what it already carries, not a request.
    `priority` is the plan's cross-section rank for this entry (lower is
    stronger), or `None` when the plan does not rank it.
    """

    key: Any
    count: int
    priority: int | None = None


@dataclass(frozen=True)
class Allocation:
    """The result for one entry: what it may keep or grow to, and why.

    `allowance` is the number of bullets this entry may carry under the
    section's budget — the number every enforcement site (lint, trim, fitter)
    should compare `count` against instead of a flat depth. `funded_by_slack`
    is the amount of `allowance` that came from OTHER entries' unused depth,
    for callers that want to explain the number rather than just enforce it.
    """

    key: Any
    allowance: int
    funded_by_slack: int


@dataclass(frozen=True)
class SectionAllocation:
    """The whole section's result: budget, ranked spending order, per-entry
    allocations keyed the same way the input `Entry`s were keyed, and whether
    a usable plan priority existed at all (the backward-compatibility switch
    every caller needs to know it flipped)."""

    budget: int
    depth: int
    ranked: bool
    by_key: dict[Any, Allocation]

    def allowance(self, key: Any) -> int:
        result = self.by_key.get(key)
        return result.allowance if result is not None else self.depth


def section_budget(depth: int, entry_count: int) -> int:
    """The section's total bullet budget: depth times the entries it holds.

    Zero entries is zero budget — there is nothing to spend it on — which
    matters only so a caller never divides by an entry count of zero.
    """

    return max(0, int(depth)) * max(0, int(entry_count))


def allocate_section(entries: list[Entry], depth: int) -> SectionAllocation:
    """Split one section's budget across its entries by plan priority.

    THE FALLBACK CONDITION, STATED ONCE. A plan priority is "usable" for this
    allocation only when AT LEAST TWO entries in the section state one —
    a single ranked entry among unranked siblings has nothing to be ranked
    AGAINST, and reusing `plan_entry_outranks`'s own null-comparison rule
    (unranked or tied ranks fall back to the caller's default order) here
    would silently let one stray `priority: 1` on an otherwise-unplanned
    section redistribute bullets no comparison actually justified. With fewer
    than two ranked entries, every entry's allowance is exactly its own depth
    — today's behavior, unchanged, and `ranked` is reported `False` so a
    caller can log or test the distinction.

    With a usable ranking, preserve each entry's existing count up to the
    hard eight-bullet ceiling. If the current section is over budget, assign
    the unavoidable cut to the weakest entry first; otherwise never trim a
    current bullet merely to reserve speculative growth elsewhere. Distribute
    ACTUAL remaining budget to stronger entries first. Growth past depth is
    funded only when a weaker sibling is below depth. The sum of allowances
    can never exceed the section budget. Unranked entries sort last; ties
    preserve the original entry order.
    """

    depth = max(0, int(depth))
    if not entries:
        return SectionAllocation(budget=0, depth=depth, ranked=False, by_key={})

    budget = section_budget(depth, len(entries))
    ranked_count = sum(1 for entry in entries if entry.priority is not None)
    usable = ranked_count >= 2

    if not usable:
        by_key = {entry.key: Allocation(key=entry.key, allowance=depth, funded_by_slack=0) for entry in entries}
        return SectionAllocation(budget=budget, depth=depth, ranked=False, by_key=by_key)

    # Preserve existing bullets whenever the section fits. On overflow,
    # charge the least relevant entry first; this is a section budget, not
    # three independent five-bullet minima. Future growth may only use ACTUAL
    # spare space, not a hypothetical donor's space twice.
    spend_order = sorted(range(len(entries)), key=lambda index: (
        entries[index].priority if entries[index].priority is not None else float("inf"), index,
    ))
    allowances: dict[Any, int] = {
        entry.key: min(max(0, entry.count), HARD_ENTRY_CEILING) for entry in entries
    }
    overflow = max(0, sum(allowances.values()) - budget)
    for index in reversed(spend_order):
        if not overflow:
            break
        key = entries[index].key
        reduction = min(allowances[key], overflow)
        allowances[key] -= reduction
        overflow -= reduction

    spare = max(0, budget - sum(allowances.values()))
    for position, index in enumerate(spend_order):
        if not spare:
            break
        entry = entries[index]
        # Borrowing beyond depth requires a WEAKER sibling that is actually
        # short of its own depth, not a stronger entry's unused room.
        weaker_short = any(
            entries[other].count < depth and
            (entries[other].priority is None or
             (entry.priority is not None and entries[other].priority > entry.priority))
            for other in spend_order[position + 1:]
        )
        ceiling = HARD_ENTRY_CEILING if weaker_short else depth
        grant = min(spare, max(0, ceiling - allowances[entry.key]))
        allowances[entry.key] += grant
        spare -= grant

    funded: dict[Any, int] = {
        entry.key: max(0, allowances[entry.key] - depth) for entry in entries
    }
    by_key = {
        entry.key: Allocation(
            key=entry.key, allowance=allowances[entry.key], funded_by_slack=funded[entry.key],
        )
        for entry in entries
    }
    return SectionAllocation(budget=budget, depth=depth, ranked=True, by_key=by_key)


def lowest_priority_first(entries: list[Entry]) -> list[Entry]:
    """`entries`, ordered WEAKEST plan priority first — the cut order for an
    overflow trim that must give something up before touching an entry the
    plan values more.

    Ranked entries sort by priority ascending-is-strongest, so DESCENDING
    priority NUMBER comes first (a 5 is weaker than a 1, and goes first). An
    UNRANKED entry is treated as weaker than every ranked one — a plan that
    ranked some of the section and left this entry out did not vouch for it —
    so unranked entries come first of all. Ties (equal priority, or every
    entry unranked) keep the input order, which callers should already have
    sorted by their own tie-break (document order, tail-first, ...).
    """

    def sort_key(indexed: tuple[int, Entry]) -> tuple[int, float, int]:
        index, entry = indexed
        if entry.priority is None:
            return (0, 0.0, index)   # weakest tier of all: unranked
        return (1, -float(entry.priority), index)   # ranked, weaker (higher number) first

    return [entry for _index, entry in sorted(enumerate(entries), key=sort_key)]


# ── The `prompts.py`-side matcher: name/company containment only ──────────
#
# `fill_headroom`/`fill_source_evidence` cannot import `pipeline.py`'s
# `_role_plan_assignments`/`_project_plan_assignments` (the import direction
# runs the other way — `pipeline.py` imports FROM `prompts.py`), and this is
# a sizing hint for a prompt, not a truth-enforcement decision, so a simpler
# containment match is an adequate bar here even though it is not the fuller
# title/date/employer matcher `pipeline.py`'s enforcement sites use.

_NOISE_WORDS = frozenset({
    "the", "a", "an", "and", "of", "at", "for", "to", "in", "on", "inc", "llc", "ltd", "corp", "co",
})


def _name_key(text: Any) -> set[str]:
    return {
        word for word in re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower()).split()
        if word and word not in _NOISE_WORDS
    }


def _entry_name_keys(plan_entry: dict[str, Any]) -> set[str]:
    parts: set[str] = set()
    for field in ("name", "company", "employer", "title"):
        value = plan_entry.get(field) if isinstance(plan_entry, dict) else None
        if value:
            parts |= _name_key(value)
    return parts


def _name_contains(a: set[str], b: set[str]) -> bool:
    return bool(a) and bool(b) and (a <= b or b <= a)


def match_entry_by_name(
    entry_name: str, entry_secondary: str, plan_entries: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """The single plan entry naming this role/project, matched by containment.

    `entry_name` is the role's company (or a project's name); `entry_secondary`
    is the role's title, tried when the company alone does not resolve a
    match (a plan entry can name a role by its title). Each plan entry needs
    `name`/`company`/`title` fields (whichever the caller's plan shape uses;
    every one present is checked) reduced to the same word set. A plan entry
    matches when either set contains the other and both are non-empty — the
    same tolerant, order-independent test `_word_contains`-style code in
    `pipeline.py` already uses for names — and the match is required to be
    UNIQUE among the plan entries offered: an ambiguous name (two plan
    entries whose keys both contain the drafted entry's) resolves to `None`
    rather than guessing, matching the "no usable priority" backward-
    compatible fallback in `allocate_section`.

    Public so a caller that needs more than the priority (a `unique_themes`
    read, for instance) is not left re-implementing this match against a
    private name-key helper.
    """

    primary_key = _name_key(entry_name)
    secondary_key = _name_key(entry_secondary)
    if not primary_key and not secondary_key:
        return None

    matches: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for plan_entry in plan_entries:
        if not isinstance(plan_entry, dict):
            continue
        candidate_keys = _entry_name_keys(plan_entry)
        if _name_contains(primary_key, candidate_keys) or (
            secondary_key and _name_contains(secondary_key, candidate_keys)
        ):
            if id(plan_entry) not in seen_ids:
                seen_ids.add(id(plan_entry))
                matches.append(plan_entry)
    return matches[0] if len(matches) == 1 else None


def match_priority_by_name(
    entry_name: str, entry_secondary: str, plan_entries: list[dict[str, Any]],
) -> int | None:
    """The plan priority for one role/project, matched by name containment.

    A thin wrapper over `match_entry_by_name` for the common case a caller
    only needs the rank, not the whole matched entry.
    """

    entry = match_entry_by_name(entry_name, entry_secondary, plan_entries)
    if entry is None:
        return None
    value = entry.get("priority")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value
