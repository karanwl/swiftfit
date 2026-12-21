"""Conservative checks on model-written career evidence.

Only chronology and exact duplicates are corrected mechanically. Ambiguous claims are
reported for a writing pass rather than silently reassigned or rewritten.
"""
from __future__ import annotations

import re
from typing import Any

_MONTHS = {name: index for index, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1
)}
_DATE = re.compile(r"(?<!\w)(?:(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|sept|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+)?((?:19|20)\d{2})(?!\w)", re.I)
_PRESENT = re.compile(r"\b(?:present|current|now|ongoing|today)\b", re.I)
_BOLD = re.compile(r"\*\*(.*?)\*\*")
_LABEL = re.compile(r"^(?:[A-Z][\w/& -]{1,35}|\d[\d,.]*(?:%|x|×)?\s+[^:]{1,35}):\s+")
_START = re.compile(r"^(?:built|rebuilt|created|developed|designed|led|managed|analyzed|analysed|automated|implemented|improved|reduced|increased|delivered|launched|optimized|optimised|coordinated|maintained|supported|established|produced|introduced|streamlined|conducted|drove|grew|cut|saved|worked|partnered|collaborated|used|wrote|migrated|replaced|shipped|added|documented|translated|trained|reconciled|investigated|negotiated|consolidated|builds|rebuilds|creates|develops|designs|leads|manages|analyzes|automates|implements|improves|delivers|coordinates|supports|maintains)\b", re.I)
_CLAUSE_HYPHEN = re.compile(r"[a-z0-9]-(?:not|including|ruling|but|while|which|because|drove)\b", re.I)
_TENSE_COLLISION = re.compile(r"\b(?:built|created|developed|designed|led|managed|implemented|delivered|replaced|shipped|added|used)\s+and\s+(?:build|create|develop|design|lead|manage|implement|deliver|replace|ship|add|use|operates?|evaluates?)\b", re.I)
_GENERIC_TAIL = re.compile(r"\b(?:resolving business challenges|through debugging and problem-solving|supporting human.centred experiences|to address business challenges(?: and goals)?(?: in daily operations)?)\b", re.I)
_METRIC = re.compile(r"(?<![\w])(?:[$£€]\s*)?\d[\d,.]*\+?(?:\s*(?:%|x|×|hours?|minutes?|days?|customers?|tokens?))?(?![\w])", re.I)
# Only distinctive shared facts qualify as evidence of migration. Common resume
# vocabulary (including verbs) must not assign an accomplishment to an owner.
_CLAIM_STOP = set("a an the and or for from with into through using used built created developed led managed delivered improved supported worked on to of in by at as is was were that this their our new system systems team teams data work project projects role business customer customers user users process processes report reports".split())


def _claim_terms(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9]+", _BOLD.sub(r"\1", text).casefold())
            if len(word) >= 3 and word not in _CLAIM_STOP and not word.isdigit()}


def _same_source_owner(output_owner: str, source_owner: str) -> bool:
    kind, _, name = output_owner.partition(" ")
    return (source_owner.startswith(kind + " ") and bool(name)
            and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", source_owner, re.I) is not None)


def _claim_overlap(bullet: str, source: str) -> bool:
    claim, original = _claim_terms(bullet), _claim_terms(source)
    shared = claim & original
    return len(shared) >= 3 and len(shared) >= 0.7 * min(len(claim), len(original))


def _date_key(dates: Any) -> tuple[int, int, int, int] | None:
    text = str(dates or "")
    found = [(int(year), _MONTHS.get((month or "")[:3].lower(), 0)) for month, year in _DATE.findall(text)]
    if not found:
        return None
    start = found[0]
    end = (9999, 12) if _PRESENT.search(text) else found[-1]
    return (*end, *start)


def normalize_experience_order(draft: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Sort only dated role slots, keeping undated entries in their original slots.

    No role is added, omitted or edited. Unknown dates must not be guessed from
    the model's ordering or from the target job's posting date.
    """
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    if not isinstance(resume, dict) or not isinstance(resume.get("experience"), list):
        return draft, False
    roles = resume["experience"]
    slots = [i for i, role in enumerate(roles) if isinstance(role, dict) and _date_key(role.get("dates"))]
    ordered = sorted((roles[i] for i in slots), key=lambda role: _date_key(role.get("dates")), reverse=True)
    result = list(roles)
    for i, role in zip(slots, ordered):
        result[i] = role
    if result == roles:
        return draft, False
    changed = {**resume, "experience": result}
    return ({**draft, "resume": changed} if resume is not draft else changed), True


def _plain(text: Any) -> str:
    return " ".join(_BOLD.sub(r"\1", str(text or "")).lower().strip(" .;•-\t").split())


def editorial_findings(draft: dict[str, Any]) -> list[str]:
    """Point the polisher at repeated evidence and obviously broken sentences.

    Never infer ownership from an identical metric alone: the same result can be
    cited in a summary and a project, or two distinct achievements share a number.
    """
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    if not isinstance(resume, dict):
        return []
    entries = [(f"role {r.get('company') or r.get('title') or '?'}", r) for r in resume.get("experience") or [] if isinstance(r, dict)]
    projects = resume.get("projects") or {}
    entries += [(f"project {p.get('name') or '?'}", p) for p in (projects.get("items") if isinstance(projects, dict) else projects) or [] if isinstance(p, dict)]
    findings: list[str] = []
    seen: dict[str, str] = {}
    prior: list[tuple[str, set[str]]] = []
    metric_owners: dict[str, tuple[str, set[str]]] = {}
    summary_metrics = {m.group().lower().replace(" ", "") for m in _METRIC.finditer(
        _BOLD.sub(r"\1", str(resume.get("summary") or ""))
    ) if re.search(r"[%$£€×x]", m.group())}
    for owner, entry in entries:
        for bullet in entry.get("bullets") or []:
            if not isinstance(bullet, str) or not bullet.strip():
                continue
            plain = _plain(bullet)
            words = set(re.findall(r"[a-z0-9]+", plain)) - {"the", "and", "with", "for", "from", "that", "using", "into"}
            duplicate = seen.get(plain) if len(plain) >= 25 else None
            if not duplicate and len(words) >= 6:
                # Require a shared number and strong lexical overlap. Generic
                # action verbs alone do not imply that two results are the same.
                numbers = {w for w in words if any(c.isdigit() for c in w)}
                for previous_owner, previous_words in prior:
                    if numbers & previous_words and len(words & previous_words) / len(words | previous_words) >= 0.76:
                        duplicate = previous_owner
                        break
            if duplicate:
                findings.append(f'{owner}: repeated bullet (exact or near-identical) already under {duplicate} ("{bullet[:90]}") — keep this achievement once under its true source entry; never transfer project work into employment.')
            else:
                seen[plain] = owner
            prior.append((owner, words))
            body = _BOLD.sub(r"\1", bullet).strip(" •-\t")
            for match in _METRIC.finditer(body):
                metric = match.group().lower().replace(" ", "")
                if not re.search(r"[%$£€×x]", metric):
                    continue
                if metric in summary_metrics:
                    findings.append(f'{owner}: result {metric} repeats the summary — state the measured accomplishment once in its source bullet and keep the summary focused on the professional identity.')
                previous = metric_owners.get(metric)
                if previous and not duplicate:
                    findings.append(f'{owner}: result {metric} also appears under {previous[0]} — reconcile the source facts and express this accomplishment once, without deleting distinct evidence or changing its owner.')
                else:
                    metric_owners[metric] = (owner, words)
            if _CLAUSE_HYPHEN.search(body):
                findings.append(f'{owner}: clauses are joined with a hyphen ("{body[:90]}") — rewrite with natural punctuation and retain both facts.')
            if _TENSE_COLLISION.search(body):
                findings.append(f'{owner}: mixed verb tenses ("{body[:90]}") — follow the source entry tense and rewrite the entire clause.')
            if _GENERIC_TAIL.search(body):
                findings.append(f'{owner}: generic posting filler ("{body[:90]}") — rewrite the supported action naturally, never add an unsupported outcome.')
            if re.search(r"\bsee\s+(?:the\s+)?[^.;]+\bproject\b", body, re.I):
                findings.append(f'{owner}: bullet mentions another entry ("{body[:90]}") — keep each fact under its own source role or project; rewrite without the cross-reference.')
            if _LABEL.match(body):
                findings.append(f'{owner}: bullet starts with a pasted label ("{body[:90]}") — rewrite as a natural action sentence without changing the fact or owner.')
            # Restrict this heuristic to short fragments: long source-led prose
            # may legitimately start with a noun and carry a verb later.
            if 3 <= len(body.split()) <= 9 and not _START.match(body) and not re.search(r"\b(?:built|created|led|used|reduced|increased|delivered|developed|improved|managed|designed|analyzed|automated)\b", body, re.I):
                findings.append(f'{owner}: short bullet may lack an action verb ("{body[:90]}") — rewrite the source fact as a grammatical action sentence without dropping its evidence.')
    return findings


def source_bullet_records(base_resume: str) -> list[tuple[str, str, str]]:
    """Best-effort owner-aware bullet inventory from the frozen prompt input.

    A heading may contain the employer or have the employer on a subtitle line.
    Unparseable text yields no attribution claim rather than a guessed owner.
    """
    records: list[tuple[str, str, str]] = []
    section = heading = subtitle = ""
    had_bullets = False
    for line in base_resume.splitlines():
        text = line.strip()
        if text.upper() in {"EXPERIENCE", "WORK EXPERIENCE", "EMPLOYMENT", "PROJECTS", "PERSONAL PROJECTS"}:
            section = "project" if "PROJECT" in text.upper() else "role"
            heading, subtitle, had_bullets = "", "", False
            continue
        if text.upper() in {"EDUCATION", "SKILLS", "TECHNICAL SKILLS", "CERTIFICATIONS", "AWARDS"}:
            section = heading = subtitle = ""
            continue
        bullet = re.match(r"^\s*[-*•]\s+(.+)", line)
        if bullet and section and heading:
            had_bullets = True
            records.append((section, f"{heading} {subtitle}".strip(), bullet.group(1)))
        elif text and section and (not heading or had_bullets):
            heading, subtitle, had_bullets = text, "", False
        elif text and section:
            subtitle = f"{subtitle} {text}".strip()
    return records


def source_claim_findings(draft: dict[str, Any], base_resume: str) -> list[str]:
    """Flag obvious owner and qualifier changes against the frozen source text.

    This is intentionally conservative: ambiguous headings/numbers are left to
    the source-aware editor, not assigned to an employer by a fuzzy matcher.
    """
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    if not isinstance(resume, dict) or not base_resume.strip():
        return []
    output: list[tuple[str, str]] = []
    projects = resume.get("projects") or {}
    project_items = projects.get("items") if isinstance(projects, dict) else projects
    for kind, entries in (("role", resume.get("experience") or []), ("project", project_items or [])):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = str((entry.get("company") or "") if kind == "role" else (entry.get("name") or entry.get("title") or "")).strip()
            if len(name) >= 4:
                output.extend((f"{kind} {name}", str(b)) for b in entry.get("bullets") or [] if isinstance(b, str))
    findings: list[str] = []
    metric_sources: dict[str, list[tuple[str, str]]] = {}
    source = [(f"{kind} {heading}", text)
              for kind, heading, text in source_bullet_records(base_resume)]
    for source_owner, source_bullet in source:
        for match in _METRIC.finditer(source_bullet):
            metric = match.group().lower().replace(" ", "")
            metric_sources.setdefault(metric, []).append((source_owner, source_bullet))
    for owner, bullet in output:
        # Metrics are not the only portable facts: a named technique or system
        # can be copied into a different role without carrying a number. Flag
        # only strong lexical matches whose source owner is unambiguous. If this
        # entry also states the claim, the overlap alone cannot establish theft.
        if not any(_same_source_owner(owner, source_owner) and _claim_overlap(bullet, text)
                   for source_owner, text in source):
            foreign = [(source_owner, text) for source_owner, text in source
                       if not _same_source_owner(owner, source_owner) and _claim_overlap(bullet, text)]
            if foreign:
                names = ", ".join(sorted({source_owner for source_owner, _ in foreign}))
                findings.append(f'{owner}: source attribution mismatch for claim "{bullet[:90]}": the frozen base resume states it under {names}, not this entry. Rewrite the bullet under its actual source owner; never move or erase the fact to silence this finding.')
        for match in _METRIC.finditer(_BOLD.sub(r"\1", bullet)):
            metric = match.group().lower().replace(" ", "")
            owners = metric_sources.get(metric, [])
            if not owners:
                continue
            own = [text for source_owner, text in owners if _same_source_owner(owner, source_owner)]
            if not own and all(not _same_source_owner(owner, other) for other, _ in owners):
                names = ", ".join(sorted({other for other, _ in owners}))
                findings.append(f'{owner}: source attribution mismatch for {metric}: the frozen base resume states it under {names}, not this entry. Rewrite the bullet under its actual source owner; never move or erase the fact to silence this finding.')
                continue
            best_issues: list[str] | None = None
            for original in own:
                qualifier_groups = {
                    "backtest": r"\b(?:backtest\w*|replay(?:ed|ing)? historical)\b",
                    "offline": r"\b(?:offline|held.out)\b",
                    "benchmark": r"\bbenchmark\w*\b",
                    "estimate": r"\b(?:estimat\w*|projected)\b",
                    "approximate": r"\b(?:about|approximately|roughly|circa|approx\.?)\b|~",
                    "up to": r"\b(?:up to|at most|no more than)\b",
                }
                lost = [name for name, pattern in qualifier_groups.items()
                        if re.search(pattern, original, re.I) and not re.search(pattern, bullet, re.I)]
                source_saved = bool(re.search(r"\b(?:saved|saving|eliminat\w*|cut)\b", original, re.I))
                output_took = bool(re.search(r"\b(?:took|taking|required)\b", bullet, re.I))
                dimensions = {
                    "distance": r"\b(?:distance|mileage|miles?|kilomet(?:er|re)s?|km)\b",
                    "duration": r"\b(?:duration|latency|travel time|minutes?|hours?|days?|seconds?)\b",
                    "cost": r"\b(?:cost|spend|expenditure|dollars?|budget)\b",
                    "accuracy": r"\b(?:accuracy|precision|recall)\b",
                    "volume": r"\b(?:throughput|volume|transactions?|postings?|customers?|users?)\b",
                }
                source_dims = {name for name, pattern in dimensions.items() if re.search(pattern, original, re.I)}
                output_dims = {name for name, pattern in dimensions.items() if re.search(pattern, bullet, re.I)}
                specific = {"distance", "duration", "cost", "accuracy"}
                incompatible = bool(source_dims & specific and output_dims & specific
                                    and not (source_dims & output_dims & specific))
                switched = bool(source_dims and output_dims and
                                (incompatible or not source_dims & output_dims))
                issues = lost + (["time saved became time taken"] if source_saved and output_took else [])
                issues += ["measured dimension changed"] if switched else []
                if not issues:
                    best_issues = None  # another original bullet explains this same number
                    break
                if best_issues is None or len(issues) < len(best_issues):
                    best_issues = issues
            if best_issues:
                findings.append(f'{owner}: {metric} lost its source framing ({", ".join(best_issues)}). Rewrite the same contribution with its original qualifier and direction, not as an unqualified operational result.')
    return findings


def copied_jd_findings(draft: dict[str, Any], base_resume: str, job_description: str) -> list[str]:
    """Catch long posting phrases copied into prose without a source counterpart.

    A named skill is not prose, and ordinary shared terminology is too short to
    establish copying. This is a high-confidence floor, not a semantic judge of
    all possible JD-like writing.
    """
    if not job_description.strip() or not base_resume.strip():
        return []

    def words(text: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", _BOLD.sub(r"\1", text).casefold())

    jd = words(job_description)
    source = words(base_resume)
    if len(jd) < 7:
        return []
    jd_phrases = {tuple(jd[i:i + 7]) for i in range(len(jd) - 6)}
    source_phrases = {tuple(source[i:i + 7]) for i in range(len(source) - 6)}
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else draft
    if not isinstance(resume, dict):
        return []
    lines = [("summary", str(resume.get("summary") or ""))]
    projects = resume.get("projects") or {}
    project_items = projects.get("items") if isinstance(projects, dict) else projects
    for kind, entries in (("role", resume.get("experience") or []), ("project", project_items or [])):
        for entry in entries:
            if isinstance(entry, dict):
                name = entry.get("company") if kind == "role" else entry.get("name")
                lines.extend((f"{kind} {name or '?'}", bullet) for bullet in entry.get("bullets") or []
                             if isinstance(bullet, str))
    findings = []
    for owner, line in lines:
        tokens = words(line)
        for i in range(len(tokens) - 6):
            phrase = tuple(tokens[i:i + 7])
            if phrase in jd_phrases and phrase not in source_phrases:
                findings.append(f'{owner}: copied JD phrase "{" ".join(phrase)}" is not stated in the source resume; rewrite from the candidate\'s actual facts rather than pasting posting prose.')
                break
    return findings


def editorial_repair_improves(before: list[str], after: list[str]) -> bool:
    """Require fewer defects without exchanging one for a new factual defect."""
    factual = ("source attribution mismatch", "lost its source framing",
               "repeated bullet", "result ")
    return (len(after) < len(before)
            and all(finding in before for finding in after
                    if any(marker in finding for marker in factual)))


def preserves_editorial_evidence(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """A repair cannot make a defect disappear by dropping an entry or bullet.

    Model revisions may rewrite and add supported text, but may not discard the
    page's existing role/project identities, bullet slots or distinct numbers.
    Page-budget selection occurs separately and cannot masquerade as a repair.
    """
    def entries(page: dict[str, Any]) -> dict[tuple[str, str, str], dict[str, Any]]:
        resume = page.get("resume") if isinstance(page.get("resume"), dict) else page
        if not isinstance(resume, dict):
            return {}
        projects = resume.get("projects") or {}
        items = projects.get("items") if isinstance(projects, dict) else projects
        result = {}
        for kind, rows in (("role", resume.get("experience")), ("project", items)):
            if not isinstance(rows, list):
                continue
            for entry in rows:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("company") if kind == "role" else entry.get("name") or "").strip().casefold()
                title = str(entry.get("title") if kind == "role" else "").strip().casefold()
                dates = str(entry.get("dates") or "").strip().casefold()
                key = (kind, name, f"{title}|{dates}")
                if key in result:
                    return {}  # ambiguous identity: never bless a lossy revision
                result[key] = entry
        return result

    old, new = entries(before), entries(after)
    if not old or old.keys() != new.keys():
        return False
    for key, entry in old.items():
        prior = [str(b) for b in entry.get("bullets") or [] if str(b).strip()]
        revised = [str(b) for b in new[key].get("bullets") or [] if str(b).strip()]
        if len(revised) < len(prior):
            return False
        old_metrics = {m.group().lower().replace(" ", "")
                       for bullet in prior for m in _METRIC.finditer(bullet)}
        new_metrics = {m.group().lower().replace(" ", "")
                       for bullet in revised for m in _METRIC.finditer(bullet)}
        if not old_metrics <= new_metrics:
            return False  # numbers may not migrate between roles or projects
    return True
