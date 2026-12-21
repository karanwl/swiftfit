"""Bounded, source-backed evidence exchanges on an already full resume page.

A full page is not necessarily the best page. Only propose a trade when a
source bullet proves a planned JD term missing from the printed document and
a weaker planned entry contains a generic bullet that can pay for it. The
model suggests ONE pair; the caller validates every condition before shipping.
"""
from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from app.services.resumes.tailoring import depth_allocation
from app.services.resumes.tailoring.prompts.prompts import plan_entry_allocation
from app.services.resumes.tailoring.stages.quality import judge_bullet

_NOISE = frozenset({"the", "and", "for", "with", "through", "from", "into", "using",
                    "that", "this", "are", "was", "were", "along", "llm", "apis",
                    "agent", "agents", "application", "engineering", "tools", "tooling",
                    "production", "workflow", "workflows", "framework", "frameworks"})


def words(value: str) -> set[str]:
    return {token[:-1] if token.endswith("s") and len(token) > 5 and not token.endswith("ss") else token
            for token in re.findall(r"[a-z][a-z0-9]+", str(value or "").lower())
            if len(token) > 3 and token not in _NOISE}


def _document(candidate: dict[str, Any]) -> dict[str, Any]:
    return candidate.get("resume") if isinstance(candidate.get("resume"), dict) else candidate


def entries(candidate: dict[str, Any], plan: dict[str, Any]) -> list[dict[str, Any]]:
    doc = _document(candidate)
    result: list[dict[str, Any]] = []
    for kind, rows, plans in (
        ("role", doc.get("experience") or [], plan.get("role_plan") or []),
        ("project", (doc.get("projects") or {}).get("items") or []
         if isinstance(doc.get("projects"), dict) else [], plan.get("project_plan") or []),
    ):
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("company") if kind == "role" else row.get("name") or row.get("title") or "")
            matched = depth_allocation.match_entry_by_name(name, str(row.get("title") or "") if kind == "role" else "", plans)
            priority = depth_allocation.match_priority_by_name(name, str(row.get("title") or "") if kind == "role" else "", plans)
            if name and priority is not None and matched and plan_entry_allocation(matched) not in {"omit", "header"}:
                result.append({"kind": kind, "name": name, "priority": priority, "row": row})
    return result


def _printed_bullets(candidate: dict[str, Any]) -> str:
    doc = _document(candidate)
    projects = doc.get("projects") or {}
    items = projects.get("items") or [] if isinstance(projects, dict) else []
    return " ".join(str(bullet) for row in (doc.get("experience") or []) + items
                    if isinstance(row, dict) for bullet in row.get("bullets") or [])


def covered_terms(candidate: dict[str, Any], plan: dict[str, Any], source: str) -> set[str]:
    """Supported planned phrases evidenced in bullets, not skills padding."""
    text = _printed_bullets(candidate).lower()
    source_words = words(source)
    result = set()
    for item in plan.get("term_map") or []:
        if not isinstance(item, dict) or item.get("support") not in {"direct", "transferable"}:
            continue
        if item.get("placement") not in {"bullet", "both"}:
            continue
        tokens = words(item.get("print_as") or item.get("term") or "")
        if len(tokens) < 2 or len(tokens & source_words) < 2:
            continue
        key = str(item.get("term") or item.get("print_as") or "")
        if tokens <= words(text):
            result.add(key)
    for kind in ("role_plan", "project_plan"):
        for item in plan.get(kind) or []:
            if not isinstance(item, dict):
                continue
            for theme in item.get("unique_themes") or []:
                tokens = words(str(theme).replace("_", " "))
                if len(tokens) >= 2 and tokens <= source_words and tokens <= words(text):
                    result.add("theme:" + str(theme))
    return result


def proposal(candidate: dict[str, Any], plan: dict[str, Any], source: str,
             source_candidates: list[str]) -> dict[str, Any] | None:
    """Choose one supported missing theme and one weaker, non-proof donor."""
    containers = entries(candidate, plan)
    if len(containers) < 2:
        return None
    page_words = words(_printed_bullets(candidate))
    source_words = words(source)
    planned = []
    for item in plan.get("term_map") or []:
        if not isinstance(item, dict) or item.get("support") not in {"direct", "transferable"}:
            continue
        if item.get("placement") not in {"bullet", "both"}:
            continue
        tokens = words(item.get("print_as") or item.get("term") or "")
        if len(tokens) < 2 or not tokens <= source_words or tokens <= page_words:
            continue
        planned.append((item, tokens))
    lead_words = words(" ".join(str(term) for term in plan.get("top_third_must_signal") or []))
    # A planned production-agent integration should beat a merely adjacent
    # ingestion detail even if both are truthful and unprinted. Rank by the
    # plan's top-third signals and the source bullet's support for that term,
    # not by arbitrary term_map insertion order.
    planned.sort(key=lambda pair: (
        max((len(words(line.partition(": ")[2]) & lead_words)
             for line in source_candidates
             if len(pair[1] & words(line.partition(": ")[2])) >= 2), default=0),
        len(pair[1]),
    ), reverse=True)
    for target in sorted(containers, key=lambda e: e["priority"]):
        if len(target["row"].get("bullets") or []) >= 8:
            continue
        plan_rows = plan.get("role_plan" if target["kind"] == "role" else "project_plan") or []
        matched = depth_allocation.match_entry_by_name(target["name"],
            str(target["row"].get("title") or "") if target["kind"] == "role" else "", plan_rows)
        local_planned = list(planned)
        for theme in (matched or {}).get("unique_themes") or []:
            tokens = words(str(theme).replace("_", " "))
            if len(tokens) >= 2 and tokens <= source_words and not tokens <= page_words:
                local_planned.append(({"term": "theme:" + str(theme), "print_as": str(theme)}, tokens))
        for item, tokens in local_planned:
            for line in source_candidates:
                label, sep, bullet = line.partition(": ")
                if not sep or label.casefold() != target["name"].casefold():
                    continue
                # The source bullet must prove the actual planned capability,
                # not merely be an unrelated fact from the same employer.
                if len(tokens & words(bullet)) < 2 or tokens <= page_words:
                    continue
                if any(words(bullet) == words(str(existing)) for existing in target["row"].get("bullets") or []):
                    continue
                donors = [e for e in containers if e["priority"] > target["priority"]
                          for b in e["row"].get("bullets") or []
                          if not judge_bullet(str(b)).is_proof
                          and (e["kind"] != "project" or len(e["row"].get("bullets") or []) > 2)]
                if not donors:
                    continue
                donor = max(donors, key=lambda e: e["priority"])
                weak = next(b for b in donor["row"]["bullets"] if not judge_bullet(str(b)).is_proof)
                return {"term": item.get("term"), "print_as": item.get("print_as"),
                        "source_bullet": bullet, "target": {"kind": target["kind"], "name": target["name"]},
                        "donor": {"kind": donor["kind"], "name": donor["name"], "bullet": weak}}
    return None


def _same_entry(chosen: Any, offered: dict[str, Any]) -> bool:
    """Whether a model-returned entry names the entry the offer preselected.

    The pair itself is chosen mechanically, so the response's job is to name it
    back — not to re-derive it. An exact echo of the offer is accepted, and so
    is a response that names the same entry in the same section, because a model
    routinely returns `{"name": "...", "kind": "role"}` or drops a field rather
    than echoing the object byte for byte. A response naming a DIFFERENT entry
    is refused: that is the model re-picking the trade, which this pass never
    delegates.
    """
    if chosen is None:
        return True     # absent fields mean "the preselected pair", not a re-pick
    if not isinstance(chosen, dict):
        return False
    kind = str(chosen.get("kind") or "").strip().lower()
    if kind and offered.get("kind") and kind != offered["kind"]:
        return False
    name = str(chosen.get("name") or "").strip()
    if not name:
        return True
    return name.casefold() == str(offered.get("name") or "").casefold()


def apply(candidate: dict[str, Any], offer: dict[str, Any], response: dict[str, Any],
          plan: dict[str, Any], source: str) -> dict[str, Any] | None:
    """Apply only the preselected one-for-one trade, never a wholesale rewrite."""
    if not isinstance(response, dict):
        return None
    donor, target = offer["donor"], offer["target"]
    if not _same_entry(response.get("remove"), donor) or not _same_entry(response.get("target"), target):
        return None
    new_bullet = str(response.get("add") or "").strip()
    if len(new_bullet) < 35 or new_bullet in str(_document(candidate)):
        return None
    # Source-constrained paraphrase; this is not semantic truth verification.
    bullet_words = words(new_bullet)
    source_bullet_words = words(offer["source_bullet"])
    if (not bullet_words
            or len(bullet_words & source_bullet_words) < max(2, len(bullet_words) // 2)
            or len(bullet_words - source_bullet_words) > 3):
        # A fluent paraphrase may add a connector; a new technical claim
        # carrying several new content words needs its own source evidence.
        return None
    before_entries = entries(candidate, plan)
    result = deepcopy(candidate)
    after_entries = entries(result, plan)
    before_donor = next((e for e in before_entries if e["kind"] == donor["kind"] and e["name"] == donor["name"]), None)
    after_donor = next((e for e in after_entries if e["kind"] == donor["kind"] and e["name"] == donor["name"]), None)
    after_target = next((e for e in after_entries if e["kind"] == target["kind"] and e["name"] == target["name"]), None)
    if not before_donor or not after_donor or not after_target or after_donor is after_target:
        return None
    bullets = after_donor["row"].get("bullets") or []
    if donor["bullet"] not in bullets:
        return None
    bullets.remove(donor["bullet"])
    after_target["row"].setdefault("bullets", []).append(new_bullet)
    term_key = str(offer["term"])
    if term_key in covered_terms(candidate, plan, source) or term_key not in covered_terms(result, plan, source):
        return None
    return result
