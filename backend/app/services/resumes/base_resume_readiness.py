"""Is the base resume in shape to tailor from, and the approved edits that get it there.

Two halves, both deterministic — no model call anywhere in this file:

* `review(resume, ...)` checks the base resume (the structured document the
  editor draws, `normalize_resume_for_latex`'s shape) against the readiness
  rules below and returns findings. Each finding points at the exact field
  (`ref`, the path `resume_evidence` and `quality.review` already use) and,
  where the rules say the person must decide, carries the question to ask.

* `preview_changes` / `apply_changes` turn an assistant's proposed edits into
  a reviewable, signed preview and then save ONLY the ones the person approved
  or edited. The assistant drafts; it never decides. Every proposal is marked
  new / reworded / removed / moved beside the original wording, and a draft
  that introduces a number or a tool found neither in the resume nor in the
  material the person supplied is refused before it is ever shown.

THE CHECKS ARE HEURISTICS AND SAY SO. They catch the mechanical failures
(missing dates, mixed separators, "Label:" prefixes, a number printed twice,
a skill no bullet backs) reliably. The judgement calls — whether two claims
contradict each other, whether a scope claim is defensible — are surfaced as
questions for the person, never resolved by rewording.
"""

from __future__ import annotations

import re
from copy import deepcopy
from datetime import date
from typing import Any, Iterator

from fastapi import HTTPException

#: The rules, as the person states them. Returned with every review so the
#: assistant works from the same text the checks implement.
RULES = """\
1. Clear structure. Standard section names (Work Experience, Projects, Skills, Education, Certifications). Every role and education entry has a one-line header, "Title - Company — Month Year - Month Year" or "- Present". Separators are the same throughout, and no entry is missing dates.
2. Current roles and projects expanded, with the person's approval. If a current role or main project has too few bullets to survive trimming, or lacks bullets for skills the target jobs ask for, ask targeted questions: what they built, which tools they used, the scale, the result and how it was measured. Draft new bullets only from the answers, the existing resume, or material the person supplies (portfolio, README, job description). Mark each draft as new or reworded beside the original; the person approves, edits or rejects each one. Nothing unapproved is saved, and no fact, number or tool is ever invented.
3. Jobs and projects kept apart. Personal, course and freelance projects sit under Projects with a plain-English name and their type (for example "Udacity"). No project is tied to an employer unless the employer owned the work.
4. One accomplishment per bullet. One sentence of about 15-35 words with one result, starting with a past-tense action verb. Bullets packing two or three accomplishments are flagged to split.
5. Each fact under the entry where it happened. No "see Project X" cross-references, no duplicate bullets; no accomplishment appears under more than one job or project.
6. Numbers stated once, with their basis. Every number appears once on the page, summary included, with a unit, a clear direction (saved or reduced, not "took"), a baseline, and how it was measured (measured, backtest, estimate, benchmark). A number missing that context becomes a question for the person.
7. Every skill shown in a bullet. The skills section is a fixed list of specific tools with one name each, each appearing by the same name in at least one bullet. Tools used in bullets but missing from the list get added. Listed skills with no bullet behind them are flagged: ask for a real example or remove the skill.
8. Clean language. No "Label:" bullet prefixes, clauses joined with hyphens, first person, or tense changes within a bullet. Spelling and number formats consistent throughout; internal codenames replaced with plain descriptions.
9. No contradictions and defensible claims. No two claims contradict each other. Years of experience match the dates. Every scope or number claim is one the person can explain in an interview. Anything doubtful goes back to the person as a question and is never quietly reworded.
10. Complete enough to tailor from, and accurate. Covers the main kinds of work the target jobs ask for (building, reliability, data, collaboration, ownership). Each core skill is shown in more than one bullet; each main role has enough bullets to survive trimming. Length is fine, repetition isn't. Contact details match the SwiftFit account."""

#: Severity, in the order a reader should deal with them.
#:   fix     — mechanical; the assistant can propose the fix directly.
#:   ask     — needs a fact or a decision only the person has.
#:   suggest — style; worth proposing, not blocking.
SEVERITIES = ("fix", "ask", "suggest")

STANDARD_SECTION_NAMES = ("Work Experience", "Projects", "Skills", "Education", "Certifications")

#: A bullet under a current role or main project, below this, is cut first
#: when a tailored page is trimmed — so the entry disappears from the page.
MIN_MAIN_BULLETS = 4
MIN_BULLET_WORDS = 15
MAX_BULLET_WORDS = 35

_MONTHS = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
_DATE_RANGE = re.compile(
    rf"^\s*({_MONTHS})\s+(\d{{4}})\s*([-–—]|to)\s*(?:({_MONTHS})\s+(\d{{4}})|(Present|Current|Now))\s*$",
    re.I,
)
_DASHES = re.compile(r"\s*([-–—]|\bto\b)\s*")

_TARGETED_QUESTIONS = (
    "What did you build or change there?",
    "Which tools or systems did you use?",
    "How big was it — users, volume, team, budget?",
    "What was the result, and how was it measured (measured, backtest, estimate, benchmark)?",
)

#: First words that are a past-tense action verb without ending in "-ed".
_IRREGULAR_PAST = {
    "built", "led", "ran", "wrote", "drove", "made", "grew", "won", "cut", "set", "taught", "brought",
    "sold", "took", "gave", "found", "held", "kept", "met", "shipped", "spoke", "began", "chose",
    "drew", "fought", "flew", "forecast", "laid", "lent", "oversaw", "overhauled", "rebuilt",
    "rewrote", "split", "spun", "stood", "upheld", "won", "put", "read", "sent", "spent", "thought",
    "told", "understood", "withdrew", "undertook", "co-led", "co-wrote", "co-founded",
}
#: "-ed" words that are not a past-tense action ("Seed", "Speed").
_NOT_PAST = {"need", "seed", "speed", "feed", "bleed", "breed", "deed", "red", "bed", "shed"}

_LABEL_PREFIX = re.compile(r"^\s*[A-Z][\w&/ ,'()+.-]{0,40}:\s+\S")
_HYPHEN_CLAUSE = re.compile(r"\S\s+[-–—]\s+\S|\S—\S|\S--\S")
_FIRST_PERSON = re.compile(r"\b(?:I|I'm|I've|I'd|me|my|mine|myself|we|our|ours|us)\b")
_CROSS_REF = re.compile(r"\bsee\s+(?:project|above|below|the\s+\w+\s+project|section)\b|\(see\b", re.I)
_SPLIT_SIGNAL = re.compile(
    r";|\.\s+[A-Z]|,\s+and\s+(?:then\s+)?\w+ed\b|\band\s+(?:also\s+)?(?:built|led|created|designed|developed|"
    r"launched|implemented|reduced|increased|improved|delivered|automated|managed)\b",
)
_NUMBER = re.compile(
    r"(?<![\w.])(?:[$€£]\s?)?\d[\d,]*(?:\.\d+)?\s?(?:%|percent|x\b|k\b|m\b|M\b|K\b|\+)?",
)
_YEAR = re.compile(r"^(?:19|20)\d{2}$")
_DIRECTION = re.compile(
    r"\b(?:reduc|cut|sav|lower|decreas|increas|improv|grew|grow|rais|boost|accelerat|shorten|eliminat|"
    r"from\s+\S+\s+to|faster|fewer|less|more|higher|down|up)\w*",
    re.I,
)
_VAGUE_VERB = re.compile(r"\btook\b|\btaking\b", re.I)
_YEARS_CLAIM = re.compile(r"\b(\d{1,2})\+?\s*(?:years|yrs)\b", re.I)

#: Work the target jobs ask for, and the words that show it.
_WORK_KINDS = {
    "building": re.compile(r"\b(?:built|developed|implemented|designed|created|engineered|launched|shipped|prototyped)\b", re.I),
    "reliability": re.compile(r"\b(?:reliab\w*|uptime|monitor\w*|test\w*|incident\w*|latency|error\w*|on-call|resilien\w*|validat\w*|qa)\b", re.I),
    "data": re.compile(r"\b(?:data|sql|analytic\w*|report\w*|dashboard\w*|pipeline\w*|metric\w*|database\w*|etl)\b", re.I),
    "collaboration": re.compile(r"\b(?:stakeholder\w*|partner\w*|collaborat\w*|cross-functional|team\w*|mentor\w*|trained|present\w*|coordinat\w*)\b", re.I),
    "ownership": re.compile(r"\b(?:led|owned|drove|managed|spearheaded|initiated|directed|ran|oversaw|established)\b", re.I),
}

_PROJECT_HINTS = re.compile(
    r"\b(?:personal|side|course|capstone|bootcamp|udacity|coursera|udemy|edx|freelance|self[- ]employed|"
    r"hackathon|portfolio|open[- ]source|independent|academic|thesis)\b|\bproject\b",
    re.I,
)

#: Specific tools a bullet can name. Not exhaustive and not meant to be: a
#: tool outside it is still checked the other way round (listed skill must
#: appear in a bullet). This only drives "used in a bullet, missing from the
#: list", where a false positive would ask the person to list a non-tool.
KNOWN_TOOLS = (
    "Python", "Java", "JavaScript", "TypeScript", "Go", "Rust", "C#", "C++", "Ruby", "PHP", "Kotlin", "Swift",
    "Scala", "R", "SQL", "PostgreSQL", "MySQL", "SQLite", "MongoDB", "Redis", "Elasticsearch", "Snowflake",
    "BigQuery", "Redshift", "dbt", "Airflow", "Spark", "Kafka", "Pandas", "NumPy", "scikit-learn", "PyTorch",
    "TensorFlow", "LangChain", "LangGraph", "OpenAI API", "FastAPI", "Django", "Flask", "Express", "Node.js",
    "React", "Next.js", "Vue", "Angular", "Svelte", "Tailwind CSS", "GraphQL", "REST", "Docker", "Kubernetes",
    "Terraform", "Ansible", "Jenkins", "GitHub Actions", "GitLab CI", "CircleCI", "AWS", "AWS S3", "AWS Lambda",
    "EC2", "Azure", "GCP", "Google Cloud", "Firebase", "Vercel", "Fly.io", "Heroku", "Linux", "Git",
    "Power BI", "Tableau", "Looker", "Excel", "Power Automate", "Microsoft Planner", "SharePoint", "Salesforce",
    "HubSpot", "Jira", "Confluence", "Figma", "SAP", "NetSuite", "QuickBooks", "Zapier", "Selenium",
    "Playwright", "Cypress", "Jest", "pytest", "OR-Tools", "SQLAlchemy", "Celery", "RabbitMQ", "Grafana",
    "Prometheus", "Datadog", "Sentry", "Stripe", "Twilio", "Shopify", "WordPress",
)

#: Upper-case words that are ordinary acronyms, not internal codenames.
_COMMON_ACRONYMS = {
    "API", "APIS", "SQL", "AWS", "GCP", "CI", "CD", "UI", "UX", "QA", "ETL", "KPI", "KPIS", "CRM", "ERP", "SaaS",
    "B2B", "B2C", "ML", "AI", "LLM", "LLMS", "NLP", "SLA", "SLAS", "SDK", "HTTP", "REST", "JSON", "CSV", "PDF",
    "HR", "IT", "US", "USA", "UK", "EU", "CEO", "CTO", "CFO", "VP", "PM", "MVP", "ROI", "SEO", "OKR", "OKRS",
    "GDPR", "HIPAA", "SOC", "ISO", "PCI", "IOS", "SMS", "DNS", "VPN", "LAN", "SSO", "OAUTH", "RBAC", "TDD",
    "OOP", "MBA", "BSC", "MSC", "BA", "BS", "MS", "PHD", "GPA", "S3", "EC2", "IAM", "VPC", "GPU", "CPU", "RAM",
    "SSD", "IOT", "AR", "VR", "B.SC", "R&D", "P&L", "ATS", "RPA", "BI", "DB", "OS", "PR", "PRS", "QC",
}

_SPELLING_PAIRS = (
    ("optimis", "optimiz"), ("organis", "organiz"), ("analys", "analyz"), ("prioritis", "prioritiz"),
    ("standardis", "standardiz"), ("utilis", "utiliz"), ("modernis", "moderniz"), ("customis", "customiz"),
    ("colour", "color"), ("behaviour", "behavior"), ("centre", "center"), ("licence", "license"),
    ("modelling", "modeling"), ("travelled", "traveled"), ("catalogue", "catalog"),
)


# ── Addressing ───────────────────────────────────────────────────────────────


def at(resume: Any, ref: list[Any]) -> Any:
    node = resume
    for key in ref:
        if isinstance(node, dict) and isinstance(key, str):
            node = node.get(key)
        elif isinstance(node, list) and isinstance(key, int) and 0 <= key < len(node):
            node = node[key]
        else:
            return None
    return node


def _entries(resume: dict[str, Any]) -> Iterator[tuple[list[Any], dict[str, Any], str]]:
    """Every entry that can carry bullets: (ref, entry, kind)."""

    for i, item in enumerate(resume.get("experience") or []):
        if isinstance(item, dict):
            yield ["experience", i], item, "role"
    for s, section in enumerate(resume.get("additional_sections") or []):
        for i, item in enumerate((section or {}).get("items") or []):
            if isinstance(item, dict):
                yield ["additional_sections", s, "items", i], item, "project"
    for i, item in enumerate(resume.get("education") or []):
        if isinstance(item, dict):
            yield ["education", i], item, "education"
    for s, section in enumerate(resume.get("extra_sections") or []):
        for i, item in enumerate((section or {}).get("items") or []):
            if isinstance(item, dict):
                yield ["extra_sections", s, "items", i], item, "extra"


def _bullets(resume: dict[str, Any]) -> Iterator[tuple[list[Any], str, dict[str, Any], str]]:
    for ref, entry, kind in _entries(resume):
        for j, bullet in enumerate(entry.get("bullets") or []):
            text = str(bullet or "").strip()
            if text:
                yield [*ref, "bullets", j], text, entry, kind


def entry_label(entry: dict[str, Any]) -> str:
    title = str(entry.get("title") or entry.get("degree") or entry.get("heading") or "").strip()
    org = str(entry.get("company") or entry.get("school") or entry.get("subtitle") or entry.get("subheading") or "").strip()
    return " — ".join(part for part in (title, org) if part)


def _where(resume: dict[str, Any], ref: list[Any]) -> str:
    """The role, project or education entry a ref sits in, by name."""

    entry_refs = [r for r, _, _ in _entries(resume)]
    for cut in range(len(ref), 0, -1):
        if ref[:cut] in entry_refs:
            entry = at(resume, ref[:cut])
            return entry_label(entry) if isinstance(entry, dict) else ""
    return str(ref[0]) if ref else ""


def _skill_items(resume: dict[str, Any]) -> Iterator[tuple[list[Any], str]]:
    for g, group in enumerate(resume.get("skills") or []):
        if not isinstance(group, dict):
            continue
        for i, item in enumerate(group.get("items") or []):
            text = str(item or "").strip()
            if text:
                yield ["skills", g, "items", i], text


def _mentions(text: str, name: str) -> bool:
    return re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text, re.I) is not None


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9][\w'+#./-]*", text)


def _is_past_action(word: str) -> bool:
    lower = word.lower().strip(",.;:")
    if lower in _IRREGULAR_PAST:
        return True
    return lower.endswith("ed") and lower not in _NOT_PAST and len(lower) > 3


def _numbers(text: str) -> list[str]:
    out = []
    for match in _NUMBER.finditer(text):
        raw = match.group(0).strip()
        digits = re.sub(r"[^\d.]", "", raw)
        if not digits or _YEAR.match(digits):
            continue
        out.append(raw)
    return out


def _numbers_with_units(text: str) -> list[tuple[str, str]]:
    """Each number and its unit: a symbol on it, else the next word, singular."""

    out = []
    for match in _NUMBER.finditer(text):
        raw = match.group(0).strip()
        digits = re.sub(r"[^\d.]", "", raw)
        if not digits or _YEAR.match(digits):
            continue
        symbol = re.findall(r"[%$€£]|percent|x\b|k\b|m\b", raw, re.I)
        if symbol:
            unit = "%" if symbol[0].lower() == "percent" else symbol[0].lower()
        else:
            word = re.match(r"\s*([A-Za-z]+)", text[match.end():])
            unit = word.group(1).lower().rstrip("s") if word else ""
        out.append((raw, unit))
    return out


def _all_have_units(text: str) -> bool:
    """Every number carries a unit: a symbol on it, or a word right after it."""

    for match in _NUMBER.finditer(text):
        raw = match.group(0).strip()
        digits = re.sub(r"[^\d.]", "", raw)
        if not digits or _YEAR.match(digits):
            continue
        if re.search(r"[%$€£xkKmM+]|percent", raw):
            continue
        if re.match(r"\s*[A-Za-z]", text[match.end():]):
            continue
        return False
    return True


def _number_key(raw: str) -> str:
    """The value a number states, so "25%" and "25 percent" are one number."""

    digits = re.sub(r"[^\d.]", "", raw).rstrip(".")
    if "." in digits:
        digits = digits.rstrip("0").rstrip(".")
    return digits


def _parse_month_year(month: str, year: str) -> date | None:
    try:
        index = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"].index(month[:3].lower())
    except ValueError:
        return None
    return date(int(year), index + 1, 1)


# ── The review ───────────────────────────────────────────────────────────────


def _finding(rule: int, severity: str, code: str, message: str, *, ref: list[Any] | None = None,
             resume: dict[str, Any] | None = None, text: str = "", ask: str | list[str] = "") -> dict[str, Any]:
    finding: dict[str, Any] = {"rule": rule, "severity": severity, "code": code, "message": message}
    if ref is not None:
        finding["ref"] = ref
        if resume is not None:
            where = _where(resume, ref)
            if where:
                finding["where"] = where
    if text:
        finding["text"] = text
    if ask:
        finding["ask"] = ask
    return finding


def review(
    resume: dict[str, Any] | None,
    *,
    account_email: str = "",
    hidden_sections: list[str] | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Every readiness finding for one base resume, worst first."""

    resume = resume or {}
    today = today or date.today()
    hidden = set(hidden_sections or [])
    findings: list[dict[str, Any]] = []
    add = findings.append

    if not resume or not (resume.get("experience") or resume.get("education") or resume.get("additional_sections")):
        add(_finding(1, "fix", "empty", "There is no resume content to review. Ask the person for their resume first."))
        return _summary(findings)

    # 1 ── Structure: section names, headers, dates, separators.
    skills_title = str(resume.get("skills_section_title") or "Skills").strip()
    if resume.get("skills") and skills_title not in STANDARD_SECTION_NAMES:
        add(_finding(1, "fix", "section_name", f'Rename the skills section "{skills_title}" to "Skills".',
                     ref=["skills_section_title"], text=skills_title))
    for s, section in enumerate(resume.get("additional_sections") or []):
        heading = str((section or {}).get("heading") or "").strip()
        if heading and heading not in STANDARD_SECTION_NAMES:
            add(_finding(1, "fix", "section_name", f'Rename the "{heading}" section to "Projects".',
                         ref=["additional_sections", s, "heading"], text=heading))
    for s, section in enumerate(resume.get("extra_sections") or []):
        title = str((section or {}).get("title") or "").strip()
        if title and title not in STANDARD_SECTION_NAMES:
            add(_finding(1, "ask", "section_name",
                         f'"{title}" is not a standard section. Fold it into Work Experience, Projects, Skills, '
                         "Education or Certifications, or confirm it should stay.",
                         ref=["extra_sections", s, "title"], text=title,
                         ask=f'Should "{title}" become one of the standard sections, or stay as it is?'))

    separators: dict[str, list[list[Any]]] = {}
    for section, title_key, org_key, label in (("experience", "title", "company", "role"),
                                               ("education", "degree", "school", "education entry")):
        for i, entry in enumerate(resume.get(section) or []):
            if not isinstance(entry, dict):
                continue
            ref = [section, i]
            for key, name in ((title_key, "title" if section == "experience" else "degree"),
                              (org_key, "company" if section == "experience" else "school")):
                if not str(entry.get(key) or "").strip():
                    add(_finding(1, "ask", "missing_header_part", f"This {label} has no {name}.",
                                 ref=[*ref, key], resume=resume, ask=f"What is the {name} for this {label}?"))
            dates = str(entry.get("dates") or "").strip()
            if not dates:
                add(_finding(1, "ask", "missing_dates", f"This {label} has no dates.", ref=[*ref, "dates"],
                             resume=resume, ask="What month and year did it start and end (or is it current)?"))
                continue
            if not _DATE_RANGE.match(dates):
                add(_finding(1, "fix" if re.search(r"\d{4}", dates) else "ask", "date_format",
                             f'Dates "{dates}" are not "Month Year - Month Year" or "Month Year - Present".',
                             ref=[*ref, "dates"], resume=resume, text=dates,
                             ask="" if re.search(_MONTHS, dates, re.I) and re.search(r"\d{4}", dates)
                             else "Which month did this start and end?"))
            dash = _DASHES.search(dates)
            if dash:
                separators.setdefault(dash.group(1).lower(), []).append([*ref, "dates"])
    if len(separators) > 1:
        common = max(separators, key=lambda key: len(separators[key]))
        for sep, refs in separators.items():
            if sep == common:
                continue
            for ref in refs:
                add(_finding(1, "fix", "mixed_separator",
                             f'Date separator "{sep}" differs from the "{common}" used elsewhere.',
                             ref=ref, resume=resume, text=str(at(resume, ref) or "")))

    # 2 / 10 ── Current roles and main projects have enough to survive trimming.
    projects = [(ref, entry) for ref, entry, kind in _entries(resume) if kind == "project"]
    roles = [(ref, entry) for ref, entry, kind in _entries(resume) if kind == "role"]
    main = [(ref, entry, "role") for ref, entry in roles
            if re.search(r"present|current|now", str(entry.get("dates") or ""), re.I)]
    if not main and roles:
        main = [(*roles[0], "role")]
    main += [(ref, entry, "project") for ref, entry in projects[:2]]
    for ref, entry, kind in main:
        count = len([b for b in entry.get("bullets") or [] if str(b or "").strip()])
        if count < MIN_MAIN_BULLETS:
            add(_finding(2, "ask", "thin_entry",
                         f"This {'current role' if kind == 'role' else 'main project'} has {count} bullet"
                         f"{'' if count == 1 else 's'}; it needs at least {MIN_MAIN_BULLETS} to survive trimming. "
                         "Ask, then draft new bullets only from the answers or material they supply.",
                         ref=ref, resume=resume, ask=list(_TARGETED_QUESTIONS)))

    # 3 ── Jobs and projects kept apart.
    companies = {str(entry.get("company") or "").strip().lower() for _, entry in roles} - {""}
    for ref, entry in roles:
        blob = f"{entry.get('title') or ''} {entry.get('company') or ''}"
        if _PROJECT_HINTS.search(blob):
            add(_finding(3, "ask", "project_under_jobs",
                         "This looks like a personal, course or freelance project listed as a job.",
                         ref=ref, resume=resume, text=entry_label(entry),
                         ask="Was this paid employment, or should it move to Projects (and what type: personal, course, freelance)?"))
    for ref, entry in projects:
        subtitle = str(entry.get("subtitle") or "").strip()
        if not subtitle:
            add(_finding(3, "ask", "project_type", "This project has no type (for example Personal, Udacity, Freelance).",
                         ref=[*ref, "subtitle"], resume=resume, text=str(entry.get("title") or ""),
                         ask=f'What kind of project was "{entry.get("title") or "this"}" — personal, course (which one), freelance, or for an employer?'))
        blob = f"{entry.get('title') or ''} {subtitle}".lower()
        for company in companies:
            if company and len(company) > 2 and company in blob:
                add(_finding(3, "ask", "project_tied_to_employer",
                             f"This project is tied to {company.title()}.", ref=ref, resume=resume,
                             ask=f"Did {company.title()} own this work? If not, the employer name should come off the project."))
        title = str(entry.get("title") or "")
        # All-caps names are caught by the codename check below; this catches
        # the camelCase ones ("ProjFlux") it cannot tell from an acronym.
        if re.search(r"[a-z][A-Z]", title) and len(title.split()) <= 2:
            add(_finding(3, "suggest", "project_name", f'"{title}" may be a codename; give it a plain-English name.',
                         ref=[*ref, "title"], resume=resume, text=title,
                         ask=f'What is "{title}" in plain words?'))

    # 4 / 5 / 8 ── Bullet by bullet.
    seen: dict[str, list[Any]] = {}
    all_text_parts = [str(resume.get("summary") or "")]
    for ref, text, entry, kind in _bullets(resume):
        if ref[0] in hidden:
            continue
        all_text_parts.append(text)
        words = _words(text)
        if _LABEL_PREFIX.match(text):
            add(_finding(8, "fix", "label_prefix", 'Drop the "Label:" prefix and start with the action.',
                         ref=ref, resume=resume, text=text))
        if _FIRST_PERSON.search(text):
            add(_finding(8, "fix", "first_person", "Remove first person (I, my, we, our).", ref=ref, resume=resume, text=text))
        if _HYPHEN_CLAUSE.search(text):
            add(_finding(8, "fix", "hyphen_clause", "Clauses are joined with a dash; make it one clean sentence.",
                         ref=ref, resume=resume, text=text))
        if _CROSS_REF.search(text):
            add(_finding(5, "fix", "cross_reference",
                         "Cross-reference; state the fact under the entry where it happened instead.",
                         ref=ref, resume=resume, text=text))
        if kind in {"role", "project"}:
            if words and not _is_past_action(words[0]):
                add(_finding(4, "suggest", "verb", f'Start with a past-tense action verb, not "{words[0]}".',
                             ref=ref, resume=resume, text=text))
            if len(words) < MIN_BULLET_WORDS or len(words) > MAX_BULLET_WORDS:
                add(_finding(4, "suggest", "length",
                             f"{len(words)} words; aim for {MIN_BULLET_WORDS}-{MAX_BULLET_WORDS} with one result.",
                             ref=ref, resume=resume, text=text))
            if _SPLIT_SIGNAL.search(text):
                add(_finding(4, "suggest", "split", "Looks like more than one accomplishment; split it into separate bullets.",
                             ref=ref, resume=resume, text=text))
        key = re.sub(r"[^a-z0-9 ]", "", text.lower())
        key = re.sub(r"\s+", " ", key).strip()
        for other_key, other_ref in seen.items():
            a, b = set(key.split()), set(other_key.split())
            if a and b and (key == other_key or len(a & b) / len(a | b) >= 0.8):
                add(_finding(5, "fix", "duplicate",
                             f'Same accomplishment as a bullet under "{_where(resume, other_ref)}"; keep it only where it happened.',
                             ref=ref, resume=resume, text=text))
                break
        seen.setdefault(key, ref)

    # 6 ── Numbers: once on the page, with unit, direction, baseline and basis.
    places: dict[str, list[tuple[list[Any], str]]] = {}
    summary = str(resume.get("summary") or "")
    sources: list[tuple[list[Any], str]] = [(["summary"], summary)] if summary else []
    sources += [(ref, text) for ref, text, _, _ in _bullets(resume) if ref[0] not in hidden]
    for ref, text in sources:
        for raw, unit in _numbers_with_units(text):
            # Value AND unit: "3 years" and "3 months" are two facts, not one
            # number printed twice.
            places.setdefault(f"{_number_key(raw)} {unit}", []).append((ref, raw))
    for value, hits in places.items():
        if len(hits) > 1:
            add(_finding(6, "fix", "number_repeated",
                         f'"{hits[0][1]}" appears {len(hits)} times; state it once, under the entry where it happened.',
                         ref=hits[1][0], resume=resume, text=str(at(resume, hits[1][0]) or "")))
    for ref, text in sources:
        nums = _numbers(text)
        if not nums:
            continue
        missing = []
        if not _all_have_units(text):
            missing.append("a unit")
        if _VAGUE_VERB.search(text) or not _DIRECTION.search(text):
            missing.append("a clear direction (saved, reduced, increased)")
        if not re.search(r"\bfrom\b.+\bto\b|\bbaseline\b|\bvs\.?\b|\bversus\b|\bprevious\b|\bbefore\b|\bper\b", text, re.I):
            missing.append("a baseline")
        if not re.search(r"\bmeasured\b|\bbacktest\w*|\bbenchmark\w*|\bestimat\w*", text, re.I):
            missing.append("how it was measured")
        if missing:
            add(_finding(6, "ask", "number_context",
                         f"{', '.join(nums)} lacks {', '.join(missing)}.", ref=ref, resume=resume, text=text,
                         ask=f"For {', '.join(nums)}: compared with what baseline, and was it measured, a backtest, a benchmark or an estimate?"))

    # 7 / 10 ── Skills backed by bullets, and tools in bullets listed.
    bullet_text = [text for ref, text, _, _ in _bullets(resume) if ref[0] not in hidden]
    listed = list(_skill_items(resume))
    for ref, skill in listed:
        if re.search(r"[/(]|,|\band\b|&", skill):
            add(_finding(7, "fix", "skill_one_name", f'"{skill}" packs several names; list one tool per item.',
                         ref=ref, text=skill))
            continue
        backing = sum(1 for text in bullet_text if _mentions(text, skill))
        if backing == 0:
            add(_finding(7, "ask", "skill_unbacked", f'"{skill}" is listed but no bullet shows it.', ref=ref, text=skill,
                         ask=f'Where did you use {skill}? Give a real example to add as a bullet, or remove it from Skills.'))
        elif backing == 1:
            add(_finding(10, "suggest", "skill_shown_once", f'"{skill}" is shown in only one bullet; a core skill should appear in more than one.',
                         ref=ref, text=skill, ask=f"Is {skill} a core skill? If so, where else did you use it?"))
    listed_names = [skill for _, skill in listed]
    for tool in KNOWN_TOOLS:
        if any(_mentions(text, tool) for text in bullet_text) and not any(
            _mentions(name, tool) or _mentions(tool, name) for name in listed_names
        ):
            add(_finding(7, "fix", "tool_not_listed", f'"{tool}" is used in a bullet but missing from Skills; add it.',
                         ref=["skills"], text=tool))

    # 8 ── Consistency: spelling, number formats, codenames.
    corpus = " ".join(all_text_parts)
    for british, american in _SPELLING_PAIRS:
        if re.search(british, corpus, re.I) and re.search(american, corpus, re.I):
            add(_finding(8, "fix", "spelling_mixed",
                         f'Both "{british}-" and "{american}-" spellings appear; pick one throughout.'))
    if re.search(r"\d\s?%", corpus) and re.search(r"\d\s+percent", corpus, re.I):
        add(_finding(8, "fix", "number_format_mixed", 'Both "%" and "percent" appear; use one format.'))
    if re.search(r"\b\d{1,3},\d{3}\b", corpus) and re.search(r"(?<![\d,])\d{4,}(?![\d,])", re.sub(r"\b(?:19|20)\d{2}\b", "", corpus)):
        add(_finding(8, "fix", "number_format_mixed", 'Thousands are written both with and without commas; use one format.'))
    titles = " ".join(str(entry.get("title") or entry.get("heading") or "") for _, entry, _ in _entries(resume))
    for token in sorted(set(re.findall(r"\b[A-Z][A-Z0-9]{2,}\b", f"{corpus} {titles}"))):
        if token not in _COMMON_ACRONYMS and not any(token.lower() == tool.lower() for tool in KNOWN_TOOLS):
            add(_finding(8, "ask", "codename", f'"{token}" may be an internal codename.', text=token,
                         ask=f'What is "{token}"? A reader outside the company needs a plain description.'))

    # 9 ── Contradictions and years of experience.
    autos = {m.group(1).lower() for m in re.finditer(r"\bautomatically\s+(\w+)", corpus, re.I)}
    nevers = {m.group(1).lower() for m in re.finditer(r"\b(?:never|manually)\s+(\w+)", corpus, re.I)}
    for verb in sorted(autos & nevers):
        add(_finding(9, "ask", "contradiction",
                     f'One claim says it "automatically {verb}" and another says it "never/manually {verb}".',
                     ask=f'Which is true about how it {verb}? Both can\'t stand.'))
    starts, ends = [], []
    for _, entry in roles:
        match = _DATE_RANGE.match(str(entry.get("dates") or ""))
        if not match:
            continue
        start = _parse_month_year(match.group(1), match.group(2))
        end = today if match.group(6) else _parse_month_year(match.group(4) or "", match.group(5) or "0")
        if start and end:
            starts.append(start)
            ends.append(end)
    claim = _YEARS_CLAIM.search(summary)
    if claim and starts:
        span = (max(ends) - min(starts)).days / 365.25
        claimed = int(claim.group(1))
        if claimed > span + 1:
            add(_finding(9, "ask", "years_mismatch",
                         f"Summary claims {claimed}+ years; the listed roles span about {span:.0f}.",
                         ref=["summary"], text=summary,
                         ask=f"The dates show about {span:.0f} years. Is there experience missing, or should the claim change?"))

    # 10 ── Coverage of the kinds of work target jobs ask for.
    work = " ".join(bullet_text)
    missing_kinds = [kind for kind, pattern in _WORK_KINDS.items() if not pattern.search(work)]
    if missing_kinds:
        add(_finding(10, "ask", "coverage",
                     f"No bullet shows {', '.join(missing_kinds)} work.",
                     ask=[f"Can you give a real example of {kind} work, where it happened, and its result?" for kind in missing_kinds]))
    if account_email:
        # `normalize_resume_for_latex` makes contact a dict (email, phone,
        # location, links); an older document may still hold a list.
        contact = resume.get("contact")
        contact_text = _resume_text(contact) if isinstance(contact, (dict, list)) else str(contact or "")
        emails = re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", contact_text)
        email_ref = ["contact", "email"] if isinstance(contact, dict) else ["contact"]
        if not emails:
            add(_finding(10, "fix", "contact_email", f"No email in the contact line; the account email is {account_email}.",
                         ref=email_ref))
        elif account_email.lower() not in {email.lower() for email in emails}:
            add(_finding(10, "ask", "contact_email",
                         f"Contact email {emails[0]} differs from the SwiftFit account email {account_email}.",
                         ref=email_ref, text=emails[0],
                         ask=f"Should the resume use {account_email} (your SwiftFit email) instead of {emails[0]}?"))

    return _summary(findings)


def _summary(findings: list[dict[str, Any]]) -> dict[str, Any]:
    findings.sort(key=lambda f: (SEVERITIES.index(f["severity"]), f["rule"]))
    for index, finding in enumerate(findings, start=1):
        finding["id"] = f"F{index}"
    counts = {severity: sum(1 for f in findings if f["severity"] == severity) for severity in SEVERITIES}
    return {
        "ready_to_tailor": counts["fix"] == 0 and counts["ask"] == 0,
        "counts": counts,
        "findings": findings,
    }


# ── Proposed changes ─────────────────────────────────────────────────────────

CHANGE_OPS = ("replace", "add_bullet", "remove", "add_skill", "move_to_projects")
#: Where a draft's content came from. `user_answer` and `user_material` need
#: the person's words or the material quoted in `source`.
BASES = ("user_answer", "user_material", "existing_resume")
_KIND_FOR_OP = {"replace": "reworded", "add_bullet": "new", "remove": "removed",
                "add_skill": "new", "move_to_projects": "moved"}


def _bad(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=message)


def _resume_text(resume: dict[str, Any]) -> str:
    parts: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, str):
            parts.append(node)

    walk(resume)
    return "\n".join(parts)


def _invented(text: str, *, evidence: str) -> list[str]:
    """Numbers and known tools in `text` that `evidence` never states."""

    have = {_number_key(raw) for raw in _numbers(evidence)}
    problems = [f'the number "{raw}"' for raw in _numbers(text) if _number_key(raw) not in have]
    problems += [f'the tool "{tool}"' for tool in KNOWN_TOOLS
                 if _mentions(text, tool) and not _mentions(evidence, tool)]
    return problems


def _string_ref(resume: dict[str, Any], ref: Any) -> list[Any]:
    if not isinstance(ref, list) or not ref or not all(isinstance(k, (str, int)) and not isinstance(k, bool) for k in ref):
        raise _bad("Each change needs a ref: the path from review_base_resume, e.g. [\"experience\", 0, \"bullets\", 1].")
    return ref


def normalize_changes(resume: dict[str, Any], changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate proposals against the CURRENT resume; return them in display form.

    Refuses rather than adjusts: a stale `original`, an unknown ref, two
    changes to one field, or a draft that states a number or tool the
    evidence does not.
    """

    if not changes:
        raise _bad("Propose at least one change.")
    if len(changes) > 40:
        raise _bad("Propose at most 40 changes at a time.")
    ids: set[str] = set()
    touched: set[str] = set()
    everything = _resume_text(resume)
    shown: list[dict[str, Any]] = []
    for change in changes:
        cid = str(change.get("id") or "").strip()
        if not cid or cid in ids:
            raise _bad("Every change needs a unique id.")
        ids.add(cid)
        op = change.get("op")
        if op not in CHANGE_OPS:
            raise _bad(f"Change {cid}: op must be one of {', '.join(CHANGE_OPS)}.")
        basis = change.get("basis") or "existing_resume"
        if basis not in BASES:
            raise _bad(f"Change {cid}: basis must be one of {', '.join(BASES)}.")
        source = str(change.get("source") or "").strip()
        if basis != "existing_resume" and not source:
            raise _bad(f"Change {cid}: quote the person's answer or the material it came from in source.")
        text = str(change.get("text") or "").strip()
        original = str(change.get("original") or "")
        ref = change.get("ref")
        item: dict[str, Any] = {"id": cid, "op": op, "kind": _KIND_FOR_OP[op], "basis": basis}
        if source:
            item["source"] = source
        if change.get("reason"):
            item["reason"] = str(change["reason"])[:300]

        if op in {"replace", "remove"}:
            ref = _string_ref(resume, ref)
            current = at(resume, ref)
            if not isinstance(current, str):
                raise _bad(f"Change {cid}: {ref} is not a text field on the current resume. Review it again.")
            if current != original:
                raise _bad(f"Change {cid}: original does not match the current text at {ref}. Review the resume again.")
            if op == "replace":
                if not text or text == current:
                    raise _bad(f"Change {cid}: give replacement text that differs from the original.")
            elif not isinstance(at(resume, ref[:-1]), list):
                raise _bad(f"Change {cid}: only list items (a bullet, skill, contact or certification) can be removed.")
            item.update(ref=ref, original=current, proposed=text if op == "replace" else "")
        elif op == "add_bullet":
            ref = _string_ref(resume, ref)
            entry = at(resume, ref)
            if not isinstance(entry, dict) or not any(ref == r for r, _, _ in _entries(resume)):
                raise _bad(f"Change {cid}: ref must point at an entry (a role, project or education item).")
            if not text:
                raise _bad(f"Change {cid}: give the new bullet's text.")
            item.update(ref=ref, original="", proposed=text, where=entry_label(entry))
        elif op == "add_skill":
            if not text:
                raise _bad(f"Change {cid}: give the skill name.")
            if any(_mentions(name, text) and _mentions(text, name) for _, name in _skill_items(resume)):
                raise _bad(f'Change {cid}: "{text}" is already in Skills.')
            item.update(ref=["skills"], original="", proposed=text, group=str(change.get("group") or ""))
        else:  # move_to_projects
            ref = _string_ref(resume, ref)
            if len(ref) != 2 or ref[0] != "experience" or not isinstance(at(resume, ref), dict):
                raise _bad(f"Change {cid}: move_to_projects takes a role ref like [\"experience\", 2].")
            entry = at(resume, ref)
            project_type = str(change.get("project_type") or "").strip()
            if not text or not project_type:
                raise _bad(f"Change {cid}: give the project's plain-English name in text and its type in project_type.")
            if str(entry.get("title") or "") != original:
                raise _bad(f"Change {cid}: original must be the role's current title. Review the resume again.")
            item.update(ref=ref, original=entry_label(entry), proposed=f"{text} ({project_type})", project_type=project_type)
            item["name"] = text

        key = repr(item["ref"]) if op in {"replace", "remove", "move_to_projects"} else f"{op}:{cid}"
        if key in touched:
            raise _bad(f"Change {cid}: another change already targets {item['ref']}; combine them.")
        touched.add(key)

        if op in {"replace", "add_bullet", "add_skill", "move_to_projects"}:
            invented = _invented(item["proposed"], evidence=f"{everything}\n{source}\n{original}")
            if invented:
                raise _bad(
                    f"Change {cid} introduces {', '.join(invented)}, which neither the resume nor the quoted "
                    "source states. Ask the person for it and quote their answer in source; never invent it."
                )
            if op != "add_skill":
                item["checks"] = _draft_checks(item["proposed"]) if op != "move_to_projects" else []
        shown.append(item)
    return shown


def _draft_checks(text: str) -> list[str]:
    """The readiness rules a single draft line already breaks."""

    notes = []
    words = _words(text)
    if words and not _is_past_action(words[0]):
        notes.append("does not start with a past-tense action verb")
    if words and not (MIN_BULLET_WORDS <= len(words) <= MAX_BULLET_WORDS):
        notes.append(f"{len(words)} words (aim for {MIN_BULLET_WORDS}-{MAX_BULLET_WORDS})")
    if _LABEL_PREFIX.match(text):
        notes.append('has a "Label:" prefix')
    if _FIRST_PERSON.search(text):
        notes.append("uses first person")
    if _HYPHEN_CLAUSE.search(text):
        notes.append("joins clauses with a dash")
    return notes


def apply_decisions(
    resume: dict[str, Any],
    changes: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """The resume with only approved or edited changes applied.

    Every change needs a decision; a missing one is an error, not a default.
    Refs are all relative to the resume that was REVIEWED, so they are
    resolved to objects first and mutated afterwards — no index shifts.
    """

    by_id = {str(d.get("id") or ""): d for d in decisions or []}
    unknown = set(by_id) - {c["id"] for c in changes}
    if unknown:
        raise _bad(f"Decisions name changes that were not proposed: {', '.join(sorted(unknown))}.")
    missing = [c["id"] for c in changes if c["id"] not in by_id]
    if missing:
        raise _bad(
            f"The person has not decided on {', '.join(missing)}. Every change needs approve, edit or reject."
        )

    updated = deepcopy(resume)
    applied: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    removals: dict[int, tuple[list[Any], list[int]]] = {}
    moves: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for change in changes:
        decision = by_id[change["id"]]
        verdict = decision.get("decision")
        if verdict not in {"approve", "edit", "reject"}:
            raise _bad(f"Change {change['id']}: decision must be approve, edit or reject.")
        if verdict == "reject":
            rejected.append({"id": change["id"], "kind": change["kind"]})
            continue
        text = change.get("proposed", "")
        if verdict == "edit":
            if change["op"] == "remove":
                raise _bad(f"Change {change['id']}: a removal can only be approved or rejected.")
            text = str(decision.get("text") or "").strip()
            if not text:
                raise _bad(f"Change {change['id']}: an edit needs the person's text.")
        op = change["op"]
        if op == "replace":
            parent = at(updated, change["ref"][:-1])
            parent[change["ref"][-1]] = text
        elif op == "add_bullet":
            entry = at(updated, change["ref"])
            entry.setdefault("bullets", [])
            entry["bullets"] = [*(entry.get("bullets") or []), text]
        elif op == "add_skill":
            groups = updated.setdefault("skills", [])
            label = change.get("group") or ""
            target = next((g for g in groups if isinstance(g, dict) and (g.get("label") or "") == label), None)
            if target is None:
                target = next((g for g in groups if isinstance(g, dict)), None) if not label else None
            if target is None:
                target = {"label": label, "items": []}
                groups.append(target)
            target["items"] = [*(target.get("items") or []), text]
        elif op == "remove":
            # Resolved to the list OBJECT now, deleted after every other change,
            # so neither a removal nor a move shifts another change's index.
            parent = at(updated, change["ref"][:-1])
            removals.setdefault(id(parent), (parent, []))[1].append(change["ref"][-1])
        else:
            entry = at(updated, change["ref"])
            name = text if verdict == "edit" else change["name"]
            moves.append((entry, {
                "title": name,
                "subtitle": change["project_type"],
                "dates": entry.get("dates") or "",
                "bullets": list(entry.get("bullets") or []),
            }))
        applied.append({"id": change["id"], "kind": change["kind"], "edited": verdict == "edit"})

    for parent, indexes in removals.values():
        for index in sorted(set(indexes), reverse=True):
            del parent[index]

    if moves:
        moved_ids = {id(entry) for entry, _ in moves}
        updated["experience"] = [e for e in updated.get("experience") or [] if id(e) not in moved_ids]
        sections = updated.setdefault("additional_sections", [])
        if not sections:
            sections.append({"heading": "Projects", "items": []})
        sections[0]["items"] = [*(sections[0].get("items") or []), *(project for _, project in moves)]
    return updated, applied, rejected
