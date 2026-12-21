from __future__ import annotations
import logging
import json
import pathlib
import re
from typing import Any, TypedDict
from app.services.resumes.tailoring.rendering.rendering import (DEFAULT_FONT_SIZE_PT, DEFAULT_MARGIN_IN, available_sections, build_resume_latex)
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.stages.layout import (ONE_PAGE_FILL_TARGET, RetryableTailoringStageError, TYPOGRAPHY_SPACING_STEP, TailoringCancelled, WorkflowRuntime, _FIT_MIN_ROLE_BULLETS, _adjust_typography_to_floor, _fit_rank, _is_cancelled, _may_cut, _measure, _named_list, _role_match_score, _role_plan_assignments, _steps, fit_to_budget)

logger = logging.getLogger(__name__)

_LINT_BOLD_RE = re.compile(r"\*\*([^*\n]{1,80}?)\*\*")

_SKILL_BUCKET_WORDS = {
    "other", "others", "general", "misc", "miscellaneous", "additional",
    "various", "core", "key", "skill", "skills",
}

_SKILL_HEDGE_RE = re.compile(
    r"\b(basics?|familiar(ity)?|beginner|intermediate|advanced|proficient|proficiency"
    r"|exposure|working knowledge|some experience|novice)\b",
    re.I,
)

_SKILL_CREDENTIAL_RE = re.compile(
    r"\b(certificate|certified|certification|licence|license|black belt|green belt|yellow belt"
    # A DEGREE IS THE WORST OF THESE AND WAS THE ONE NOT LISTED. A real run
    # against a Cisco posting whose minimum qualification reads "A Bachelor's
    # degree with 2 years of work experience" printed "Bachelor's degree" as a
    # skills item, three inches above the Education section that already said
    # so. Nobody lists their degree under Skills; a screen matching the phrase
    # is the only reader that benefits, and the recruiter reading it knows
    # exactly what wrote the page.
    # THE QUALIFICATION, NOT THE WORD. A bare "master" matches "Master data",
    # which is an ordinary data-management skill and was flagged as a
    # credential the moment a fixture used it. The degree forms all carry
    # either the possessive or "of"/"degree" behind them.
    r"|(?:bachelor|master|associate)(?:'?s)?\s+(?:degree|of\b)|\bdegree\s+in\b"
    r"|doctorate|ph\.?d|diploma)\b",
    re.I,
)

_SKILL_LIFTED_PHRASE_RE = re.compile(r"^[^A-Z]*$")

_ABSTRACT_CAPABILITY_NOUN_RE = re.compile(
    r"\b(?:strateg\w+|processe?s|methodolog\w+|frameworks?|solutions?|capabilit\w+"
    r"|services|concepts?|principles?|practices?|fundamentals?|awareness|mindset"
    r"|competenc\w+|technologies|approaches?)\b",
    re.I,
)

_NAMED_SKILL_EXCEPTIONS = re.compile(r"\bweb services?\b|\bservice levels?\b|\bproofs? of concept\b", re.I)

_SOFT_SKILL_CLAIM_RE = re.compile(
    r"^(?:strong|excellent|solid|proven|effective|exceptional|demonstrated|"
    r"broad|deep|extensive)[- ]+\S+",
    re.I,
)

_GENERIC_SKILL_ITEMS = frozenset({
    "software engineering", "software development", "web development",
    "full stack development", "backend development", "frontend development",
    "programming", "coding", "communication", "teamwork", "leadership",
    "collaboration", "time management", "attention to detail",
    "data processing", "technology", "technologies", "technical skills",
})

def _names_a_capability(item: str) -> bool:
    """Whether a skills item names the employer's need instead of a thing.

    TWO SHAPES, AND NEITHER IS FIXED BY RE-CASING. `_SKILL_LIFTED_PHRASE_RE`
    in `_skills_shape_findings` reads a lowercase item as the posting's prose;
    this reads a capitalized one as a capability label — "Evaluation
    Strategies", "Benchmarking Processes", "Scalable, Reliable Backend
    Services", "AI/ML Concepts", "Strong Problem Solving". None of them can be
    demonstrated on request, which is the one test a skills item has to pass.
    """

    body = str(item or "").strip()
    if not body:
        return False
    # A GLOSS MARKS A PRODUCT WITH ITS EXPANSION, which is the form the ATS
    # contract asks for ("Third-Party Logistics (3PL)", "Dash (Python
    # Framework)"), so the item is left alone rather than guessed at.
    if "(" in body:
        return False
    if _NAMED_SKILL_EXCEPTIONS.search(body):
        return False
    return bool(_ABSTRACT_CAPABILITY_NOUN_RE.search(body) or _SOFT_SKILL_CLAIM_RE.match(body))

def _is_generic_skill_item(item: str) -> bool:
    """Whether a skills item names the FIELD rather than a thing in it.

    A separate question from `_names_a_capability`, which asks whether an item
    is a capability phrase. "Software Engineering" and "testing" are neither
    capabilities nor products — they are the name of the discipline every other
    item sits in, they are what a reader sees first, and one of them is the
    posting's own degree requirement. Naming a field is not a skill, and a slot
    spent on it is a slot the section cannot spend on a tool the page proves.
    """

    folded = " ".join(str(item or "").replace("(QA)", "qa").lower().split()).strip(" .,")
    return folded in _GENERIC_SKILL_ITEMS

_NAMED_PRODUCTS: tuple[str, ...] = (
    # Languages, frameworks, libraries
    "Python", "TypeScript", "JavaScript", "Node.js", "React", "Next.js",
    "FastAPI", "Pydantic", "pytest", "REST APIs", "GraphQL", "Streamlit",
    "scikit-learn", "pandas", "PySpark", "Rust", "Java", "SQL", "Bash",
    # Data and storage
    "PostgreSQL", "pgvector", "SQLite", "Redis", "MongoDB", "NoSQL", "Parquet",
    "Amazon Redshift", "Redshift", "BigQuery", "Snowflake", "Amazon Athena",
    "Athena", "AWS Glue", "Kafka", "Airflow", "dbt", "Elasticsearch",
    # ── DATA ENGINEERING, AND WHY IT IS ITS OWN BLOCK ──
    #
    # THIS WAS THE GAP, AND IT WAS INVISIBLE FROM THE OUTSIDE. Measured against
    # the Manulife GRO Data posting (2026-09-22) and the candidate's own resume:
    # of the 27 named things that posting calls for, THE SOURCE RESUME STATES 25
    # and this list knew 12. "Spark SQL", "ETL", "Dimensional Modeling", "Data
    # Quality", "Code Review", "Technical Documentation" and the rest were
    # carried by the resume, echoed in the page's own bullets, and unreachable by
    # promotion because the detector had never heard of them. A keyword list is
    # always a vocabulary, and a vocabulary that only knows web infrastructure
    # builds a web-infrastructure skills section whatever the posting says.
    "Spark SQL", "Apache Spark", "PySpark", "ETL", "ELT", "ETL/ELT",
    "Data Pipelines", "Data Pipeline", "Data Processing", "Data Integration",
    "Data Quality", "Data Validation", "Data Modeling", "Data Models", "Data Model",
    "Dimensional Modeling", "Star Schema", "Data Warehousing", "Data Warehouse",
    "Data Lakehouse", "Data Lake", "Data Catalog", "AWS Glue Data Catalog", "Lakehouse",
    "Data Lineage", "Data Governance", "Batch Processing", "Stream Processing",
    "Distributed Processing", "Workflow Orchestration", "SQL Queries",
    "Query Optimization", "Database Design", "Schema Design",
    # Engineering practice — the posting's own "code reviews, testing, debugging,
    # documentation" line, and the candidate states every one of them.
    "Code Review", "Technical Documentation", "Debugging", "Unit Testing",
    "Integration Testing", "Test Automation", "Version Control",
    "Agile", "Scrum", "Kanban", "Data Structures", "Algorithms",
    # Cloud, delivery and operations
    "AWS", "AWS S3", "Amazon S3", "Google Cloud", "Azure", "Docker", "Kubernetes",
    "Terraform", "Linux", "systemd", "Caddy", "Nginx", "Git", "GitHub",
    "GitHub Actions", "GitLab", "CI/CD", "Docker Compose", "pgBackRest",
    # AI and model providers
    "OpenAI", "Anthropic", "Claude", "Gemini", "GPT", "LangChain", "LangGraph",
    "RAG", "Vector Search", "LLaMA", "Hugging Face", "Ollama",
    "OpenRouter", "DeepInfra",
    # Product, analytics and platform tools
    "Power BI", "Tableau", "Looker", "Excel", "Microsoft Excel", "Power Automate",
    "Microsoft Planner", "Salesforce", "HubSpot", "Jira", "Figma",
    "Stripe", "Twilio", "WhatsApp Business API", "Google Analytics", "Meta Ads Manager",
    "Klaviyo", "Shopify", "OAuth", "Datadog", "Grafana", "Prometheus", "Sentry",
    "OpenTelemetry", "SQLAlchemy", "Alembic", "Celery", "Redis Queue",
)

_UNSCANNED_PRODUCTS = frozenset({"go", "r", "dash", "linear"})

_SKILL_PROMOTION_LIMIT = 12

# This module sits under services/resumes/tailoring/stages; the data directory
# remains directly under app/.
_GAZETTEER_PATH = pathlib.Path(__file__).resolve().parents[4] / "data" / "skill_gazetteer.json"

_GAZETTEER_CACHE: dict[str, Any] = {}

def _gazetteer() -> tuple[Any, dict[str, str]]:
    """(compiled pattern, {alias lowercased: canonical name}), loaded once."""

    if "pattern" in _GAZETTEER_CACHE:
        return _GAZETTEER_CACHE["pattern"], _GAZETTEER_CACHE["names"]

    names: dict[str, str] = {}
    pattern = None
    try:
        raw = json.loads(_GAZETTEER_PATH.read_text())
        aliases = {
            str(alias).lower(): str(entry.get("canonical") or alias)
            for alias, entry in (raw.get("aliases") or {}).items()
            if isinstance(entry, dict) and len(str(alias)) >= 3
        }
        names = aliases
        pattern = re.compile(
            r"(?<![\w.+-])(" + "|".join(
                re.escape(alias) for alias in sorted(aliases, key=len, reverse=True)
            ) + r")(?![\w+-])",
            re.IGNORECASE,
        )
    except Exception:               # a missing or malformed gazetteer is not fatal
        logger.warning("pipeline.gazetteer_unavailable", exc_info=True)
    _GAZETTEER_CACHE["pattern"] = pattern
    _GAZETTEER_CACHE["names"] = names
    return pattern, names

def _gazetteer_matches(text: str) -> list[tuple[str, str]]:
    """(canonical, alias) for every O*NET skill this text mentions.

    THE ALIAS TRAVELS WITH THE CANONICAL NAME, and that is not a detail. The
    source-resume gate asks whether the candidate's own resume says the thing —
    and a resume that writes "Power BI" does not contain the string "Microsoft
    Power BI", which is what O*NET calls it. Keeping the alias lets that gate be
    answered by the word the person actually wrote, while the page still prints
    the form a keyword screen matches.
    """

    pattern, names = _gazetteer()
    if pattern is None or not text:
        return []
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for match in pattern.finditer(text):
        alias = match.group(1)
        canonical = names.get(alias.lower())
        if not canonical or canonical in seen:
            continue
        seen.add(canonical)
        found.append((canonical, alias))
    return found

def _word_contains(needle: str, haystack: str) -> bool:
    """`needle` is one of `haystack`'s words, at word boundaries.

    A PLAIN `needle in haystack` WAS A REAL BUG, and the promotion tests caught
    it: "power bi" is a substring of "amazon redshift" — the letters run together
    across a word boundary — so Power BI was silently dropped from the promotion
    list whenever Redshift was also detected. Word boundaries are the difference
    between "this is the same name" and "these letters happen to touch".
    """

    if not (needle or "").strip() or not haystack:
        return False
    return bool(re.search(
        r"(?<![\w.+-])" + re.escape(needle.strip()) + r"(?![\w+-])", haystack, re.I
    ))

def _named_products_in(text: str) -> list[str]:
    """Named skills in `text`: the cross-industry gazetteer, then the tech list.

    TWO SOURCES, AND THE GENERAL ONE GOES FIRST. The gazetteer covers O*NET's
    171 categories; the curated list below covers the modern tooling O*NET does
    not carry (FastAPI, pgvector, Kubernetes, Pytest). A name found by either is
    a candidate — and every caller still requires it to be proven by a bullet AND
    stated by the original resume before it may reach a page, which is what makes
    a wider vocabulary safe rather than reckless.
    """

    # THE FORM THAT PRINTS IS THE CANONICAL ONE WHEN THE TEXT USES IT, otherwise
    # the taxonomy's spelling of what the text does use.
    matches = _gazetteer_matches(text)
    found = [
        canonical if canonical.lower() in text.lower() else alias
        for canonical, alias in matches
    ]
    for product in _NAMED_PRODUCTS:
        # BELT AND BRACES. They are not in the allowlist today; this keeps them
        # out if one is ever added back for a caller that wants a wider match.
        if product.lower() in _UNSCANNED_PRODUCTS:
            continue
        if re.search(rf"(?<![\w.+#-]){re.escape(product)}(?![\w+#-])", text, re.I):
            found.append(product)
    # LONGEST FIRST — specificity wins a contested match, so the taxonomy's
    # "Microsoft Power BI" is reported rather than the curated "Power BI", and
    # "AWS S3" rather than the bare "S3" that also matches inside it.
    found.sort(key=lambda name: (-len(name), text.lower().find(name.lower())))
    deduped: list[str] = []
    for name in found:
        if not any(_word_contains(name, kept) for kept in deduped):
            deduped.append(name)
    return deduped

def _jd_related_skill(item: str, job_description: str, positioning_plan: dict[str, Any] | None) -> bool:
    """A listed skill must name a JD need or a concrete source example of one.

    The planner's evidence connects named implementations such as PySpark to
    the JD's Spark requirement. A source-only tool in an unrelated project has
    no such connection and should remain in that project's bullet.
    """

    if not job_description.strip():
        return True
    if _word_contains(item, job_description):
        return True
    entries = (positioning_plan or {}).get("term_map") or []
    for entry in entries:
        if not isinstance(entry, dict) or str(entry.get("support") or "").lower() != "direct":
            continue
        if not _word_contains(str(entry.get("term") or ""), job_description):
            continue
        if _word_contains(item, str(entry.get("print_as") or "")):
            return True
        evidence = str(entry.get("source_evidence") or "")
        if _word_contains(item, evidence):
            return True
    return False

def _promotion_finding(
    resume: dict[str, Any], base_resume: str, job_description: str = "",
    positioning_plan: dict[str, Any] | None = None,
) -> str:
    """Tools the finished bullets name that Skills does not list.

    THE SOURCE IS CHECKED TOO, and that is the whole safety property: a tool is
    promoted only when the ORIGINAL RESUME also names it, so the new item is a
    restatement of something the candidate already wrote, never an inference
    from the page's own prose. When no source text is available the finding
    stays silent rather than guessing.
    """

    if not str(base_resume or "").strip():
        return ""

    from app.services.resumes.tailoring.stages.quality import all_bullets

    # `lint_draft_resume` hands this the INNER resume, where skills is an object
    # with its groups inside it — `_named_list(resume, "skills", "groups")` reads
    # a top-level `groups` key and would find nothing, which is how a check that
    # cannot see the skills list reports every listed tool as missing.
    skills = resume.get("skills")
    if isinstance(skills, dict):
        groups = [g for g in (skills.get("groups") or []) if isinstance(g, dict)]
    else:
        groups = [
            g for g in _named_list(resume, "skills", "groups") if isinstance(g, dict)
        ]
    listed = {
        str(item).lower()
        for group in groups
        for item in (group.get("items") or [])
    }
    page_text = " ".join(text for _section, text in all_bullets({"resume": resume}))
    if not page_text.strip():
        return ""

    missing = [
        product for product in _named_products_in(page_text)
        if _jd_related_skill(product, job_description, positioning_plan)
        # ALREADY LISTED, IN ANY FORM THAT COVERS IT. A product is covered when
        # the list carries it exactly, carries a longer name containing it
        # ("Amazon S3" covers "S3"), or carries any word it is built from —
        # which is what keeps a listed "AWS" from making "AWS S3" look like a
        # gap. Suggesting a name the reader can already see is how this finding
        # becomes noise, and the polisher is being asked to ADD a row.
        # THE COMPARISON IS BY WORDS, NOT BY SUBSTRING. `product in item` read
        # "power bi" as present inside "amazon redshift" — the letters run
        # together across a word boundary — and silently dropped the item.
        if not any(
            product.lower() == item
            or _word_contains(product, item)
            or _word_contains(item, product)
            or bool(set(product.lower().split()) & set(item.split()))
            for item in listed
        )
        and re.search(
            rf"(?<![\w.+#-]){re.escape(product)}(?![\w+#-])", str(base_resume), re.I
        )
    ]
    if not missing:
        return ""

    shown = ", ".join(f'"{name}"' for name in missing[:_SKILL_PROMOTION_LIMIT])
    more = f" (and {len(missing) - _SKILL_PROMOTION_LIMIT} more)" if len(missing) > _SKILL_PROMOTION_LIMIT else ""
    return (
        f"{len(missing)} JD-related named tool(s) the finished bullets name and the skills list omits: "
        f"{shown}{more}. Each is already proven by a bullet AND stated by the original resume, "
        f"and tied to a JD need, so listing it costs no new claim. Add each to the group whose kind it is, in "
        f"the product's own spelling. On a one-page resume without a summary, use as many "
        f"coherent groups as the supported items need and no more: let a group wrap to a second "
        f"line, never a third, and create another group only for a genuinely distinct domain. "
        f"If the page is full, the room "
        f"comes from the weakest project bullet or the least relevant project — a keyword screen "
        f"parses this list item by item and a recruiter scans it first, while a project's third "
        f"bullet is the thinnest evidence on the page. Add nothing that fails either test: a tool "
        f"no bullet names, or one the original resume does not state, is a claim rather than a "
        f"promotion."
    )

def _skills_shape_findings(
    resume: dict[str, Any], base_resume: str = "", job_description: str = "",
    positioning_plan: dict[str, Any] | None = None,
) -> list[str]:
    """Whether the skills section reads as a section or as a keyword dump.

    THE ATS HALF OF THIS SECTION IS FINE AND IS NOT WHAT THIS CHECKS. The
    exact-term contract (`_screening_term_findings`) puts the posting's own
    surface forms on the page, and measured over 138 shipped sections it does:
    the terms are there. What shipped with them is a section a recruiter reads
    as machine output, and the tells are lexical and per-item rather than
    structural:

        84% of 269 groups were labelled "X & Y" ("Data Analysis & Tools",
             "Tools & Methods", "Project & Process Management") - the
             ampersand is the model declining to choose a taxonomy, and the
             compound label is what lets an unsorted item stay unsorted.
        33% used a bucket noun ("Tools", "Systems", "Methodologies", and one
             actual "Data & Other"), which names a container, not a subject.
        items named the employer's requirement rather than a thing the
             candidate used ("Scalable, Reliable Backend Services",
             "Evaluation Strategies", "AI/ML Concepts", "Strong Problem
             Solving") - see `_names_a_capability`. A reader recognizes this
             as the posting written back, and it is what the user wrote in
             about.
        named tools the bullets prove were left out of the list entirely, so a
             section that should be concrete reads thin while the page names
             Parquet, S3 and systemd in the prose - see `_promotion_finding`.

    EVERY REMEDY HERE IS MERGE, RENAME, MOVE, OR DROP - NEVER ADD, and the
    group-count and group-width checks that used to live here were removed for
    exactly that reason: a count is an instruction to add, and the item a
    writer reaches for when told to fill a row is the posting's sentence. See
    the note where those constants used to be.
    """

    groups = [g for g in _named_list(resume, "skills", "groups") if isinstance(g, dict)]
    if not groups:
        return []

    findings: list[str] = []

    def label_of(group: dict[str, Any]) -> str:
        return str(group.get("title") or "").strip()

    def items_of(group: dict[str, Any]) -> list[str]:
        return [str(i).strip() for i in (group.get("items") or []) if str(i or "").strip()]

    # ── The labels ──
    #
    # NO AMPERSAND RULE. "X & Y" was read as the grouping never being decided;
    # the owner's ideal section pairs domains that way in five of six labels.
    # What is left is the label that names nothing: every word in it is a
    # container ("Other", "Miscellaneous", "Data & Other").
    def names_nothing(label: str) -> bool:
        # PER SIDE OF THE PAIR. "Data & Other" is half a real heading and half
        # a shrug, and requiring EVERY word to be a container let it through
        # because "Data" is a real word. Each side is judged on its own, so
        # "Cloud & Systems" and "Web & Development Tools" — both the owner's —
        # pass, and anything ending in "& Other" does not.
        for side in re.split(r"\s*(?:&|\band\b)\s*", label.lower()):
            words = re.findall(r"[a-z]+", side)
            if words and all(w in _SKILL_BUCKET_WORDS for w in words):
                return True
        return False

    bad_labels = list(dict.fromkeys(
        label_of(g) for g in groups if label_of(g) and names_nothing(label_of(g))
    ))

    # ── The shape ──
    #
    # NO GROUP-COUNT CHECK, and no width check either. Both were here, and both
    # are the mechanism this finding was written to oppose.
    #
    # "Merge or fill them (4-6 each)" got groups padded. "Fewer than four items"
    # flagged correct three-item rows. "Five groups of two lines" flagged every
    # correct one-line group the day the target changed, and the "three-group
    # floor" that replaced it fired on 217 of 259 stored pages — which were
    # sections of one or two real rows, not defects. Every one of those variants
    # is an instruction to MAKE THE SECTION BIGGER, handed to the pass that is
    # then told not to pad it, and the item that fills the space is the
    # posting's own requirement sentence: "Scalable, Reliable Backend Services"
    # arrived in a skills section for exactly this reason. A skills section is
    # the wrong place to enforce a shape, because its correct size is whatever
    # the source's real technology adds up to.
    #
    # What is left is the label, which is a reader's problem rather than a
    # counter's, and the items below, which are judged one at a time on whether
    # they name a thing.
    if bad_labels:
        findings.append(
            "THE SKILLS SECTION IS ORGANIZED FOR THE SCREEN AND NOT FOR THE READER. "
            f"label(s) {bad_labels} do not name one kind of thing — \"X & Y\" is the grouping "
            f"never being decided, and it is where an item that fits neither half hides; a "
            f"container word (\"Tools\", \"Systems\", \"Methods\", \"Other\") says nothing the "
            f"items do not. Give each group ONE concrete noun a reader of this field would use "
            f"(\"Languages\", \"Databases\", \"Cloud Infrastructure\", \"Financial Reporting\"). "
            "The repair is renaming, merging, moving or dropping — do NOT add items to reach a "
            "group size, which is padding this rulebook forbids everywhere else, and do not "
            "remove a supported term the page needs to match the posting."
        )

    # ── The items ──
    leaks: list[str] = []
    hedged = [i for g in groups for i in items_of(g) if _SKILL_HEDGE_RE.search(i)]
    if hedged:
        leaks.append(
            f"{hedged[:4]} carry a proficiency hedge — \"SQL basics\" is a skill the candidate is "
            f"apologizing for. Print the plain name where the source supports the skill and drop "
            f"the item where it does not; an acronym gloss (\"Warehouse Management Systems (WMS)\") "
            f"is not a hedge and stays"
        )

    # EXACT MATCH AGAINST THE CERTIFICATE, NOT SUBSTRING. `in` read the
    # language "R" as part of "IBM Data Analyst Professional Certificate" and
    # flagged it on 27 of 257 sections, and read the "Lean Six Sigma" method
    # as its own Green Belt certificate on 5 more.
    cert_names = {
        re.sub(r"[^a-z0-9]+", " ", str(
            c.get("name") or c.get("title") or "" if isinstance(c, dict) else c
        ).lower()).strip()
        for c in (resume.get("certifications") or [])
    }
    cert_names.discard("")
    credentials = [
        i for g in groups for i in items_of(g)
        if _SKILL_CREDENTIAL_RE.search(i)
        or re.sub(r"[^a-z0-9]+", " ", i.lower()).strip() in cert_names
    ]
    if credentials:
        leaks.append(
            f"{credentials[:3]} are credentials or qualifications rather than skills — a degree "
            f"and a certificate each have their own section, and saying it twice tells the reader "
            f"the page was assembled by matching words. What belongs here is the capability the "
            f"credential covers, where the source shows it in use"
        )

    # NO LABEL-ECHO RULE. An item repeating its heading was read as a list
    # written and never read back; the owner's ideal section opens its last
    # group with "Machine Learning: Machine Learning, Vector Search, LLM
    # Integration", where the general skill is the honest first item and the
    # narrower ones follow it. It caught one group in 257 and contradicts the
    # target.

    # THE WORD, NOT THE AMPERSAND. Measured over the same 257 sections: 24
    # items carry " & " and every one is an established compound name —
    # "Health & Safety Compliance", "Hydraulic & Pneumatic Systems", "Hazard
    # Analysis & Critical Control Points (HACCP)" — which a reader takes as
    # one thing and which splitting would damage. ZERO carry " and ". The
    # spelled word is what a lifted prose phrase uses.
    welded = [i for g in groups for i in items_of(g) if re.search(r"\sand\s", i, re.I)]
    if welded:
        leaks.append(
            f"{welded[:3]} join two skills into one item — \"REST API design and integration\" is "
            f"a phrase, and a parser reads the list item by item. Split it, or keep the one the "
            f"source actually shows"
        )

    # THE GLOSS HID THE CASE. "quality assurance (QA)" is the posting's own
    # lowercase prose with an acronym stapled on, and testing the whole string
    # for an absent capital let the "(QA)" vouch for it - it shipped in four
    # of five real runs next to "Testing" and "Debugging". Judge the words
    # OUTSIDE the parentheses; the gloss itself is legitimate and stays.
    def without_gloss(item: str) -> str:
        return re.sub(r"\([^)]*\)", " ", item).strip()

    lifted = [
        i for g in groups for i in items_of(g)
        if len(without_gloss(i).split()) >= 2 and _SKILL_LIFTED_PHRASE_RE.match(without_gloss(i))
    ]
    if lifted:
        leaks.append(
            f"{lifted[:4]} are lowercase multi-word phrases sitting beside \"Python\" and "
            f"\"PostgreSQL\" — they were lifted out of the posting's prose in the posting's "
            f"sentence case. RE-CASING DOES NOT FIX THIS: title-casing \"test suites\" to "
            f"\"Test Suites\" still leaves the posting's own capability phrase on the page — it "
            f"only hides the tell that gave it away, and a reader still cannot name a tool the "
            f"candidate used from either form. Remove the item, or replace it with the specific "
            f"named tool or technique the ORIGINAL RESUME states for that work — never merely "
            f"change its case"
        )

    # THE TITLE-CASED VERSION OF THE SAME DEFECT, and the one that actually
    # shipped: see `_ABSTRACT_CAPABILITY_NOUN_RE`. The casing rule above reads
    # a lowercased item as copied text; this reads a capitalized one as a
    # capability label, which no amount of re-casing fixes — an item of this
    # shape has to come off the page or be replaced by the named thing the work
    # used.
    capability = [
        i for g in groups for i in items_of(g) if _names_a_capability(i)
    ]
    if capability:
        leaks.append(
            f"{capability[:4]} name what the work achieves or what the employer is hiring for, "
            f"not a thing the candidate used — this is the posting's requirement wearing a "
            f"skills-item costume, and it is the tell a reader recognizes as machine output. A "
            f"capability the item claims is not lost by removing it, because the bullet that "
            f"proves it already carries it. Name the tool or technique the work used, or drop "
            f"the item; do not reword the phrase or move it to a group that fits it better"
        )

    generic = [
        i for g in groups for i in items_of(g) if _is_generic_skill_item(i)
    ]
    if generic:
        leaks.append(
            f"{generic[:4]} name the FIELD rather than a thing in it — that is not a skill, it "
            f"is the heading every other item could sit under, and it is what a reader scanning "
            f"the row reads first. One of them is usually the posting's own degree requirement "
            f"restated. Replace each with the specific tool or technique the work used "
            f"(\"Machine Learning Models\" rather than \"machine learning\", \"Integration "
            f"Testing\" rather than \"testing\"), or drop it and let a named tool the page proves "
            f"take the slot"
        )

    # THE OTHER DIRECTION, AND THE ONE THE USER FOUND. Everything above asks for
    # an item to come off the page; this is the only clause in the section that
    # asks for one to go on, and it is the cheapest correction available — the
    # tool is already in a bullet and already in the source resume.
    promotion = _promotion_finding(resume, base_resume, job_description, positioning_plan)

    parts = leaks + ([promotion] if promotion else [])
    if parts:
        findings.append("skills item(s): " + "; ".join(parts) + ".")

    return findings

def _shipping_pins(shape: dict[str, Any] | None) -> dict[str, float]:
    """The typography every fit and every measurement must be taken at.

    NOBODY MOVES THE TYPE AFTER THE USER HAS CHOSEN IT. Resume Shape now saves
    font size, margins and spacing, and the document that ships has to be the
    document the user configured: the pipeline used to auto-relax typography to
    cover a thin draft (and silently squeeze a no-summary one-pager to
    9.5pt/0.3in), so the page a reader downloaded was never the page the
    settings panel promised. Holding all four numbers at the saved values means
    every measurement — the length lint, the fill shortfall, the emphasis
    guard and the final acceptance verdict — prices the same page the renderer
    will print. Content is the only lever left while the run is being written,
    and the type is never shrunk to make a document fit.

    ONE EXCEPTION, AT THE VERY END (owner's rule): a finished document that
    measured under the density floor may be OPENED UP — line spacing, then font
    size, then margins, each raised only toward the limit the reader's own
    sliders permit — see `_adjust_typography_to_floor` in `complete_run_node`.
    The adjusted numbers are stored as the run's pins, so the page the reader
    downloads is still the page that was measured.
    """

    return resume_shape.selected_layout(shape or resume_shape.default_shape())

_STAPLED_TERM_LEAD_RE = re.compile(
    r"^(?:and\s+)?(?:this\s+\w+|applying|demonstrat\w+|showcas\w+|leverag\w+|utiliz\w+|"
    r"exhibit\w+|reflect\w+|illustrat\w+|evidenc\w+|highlight\w+|underscor\w+|"
    r"in\s+a|using)\b",
    re.I,
)

def _screening_term_findings(
    draft: dict[str, Any], plan: dict[str, Any] | None, base_resume: str
) -> list[str]:
    """Flag unsupported posting terms and terms stapled to bullet tails.

    The source-backed term map guides selection, not an exact-word quota. A
    missing supported phrase is not a defect: requiring each one to print
    produced JD-sounding prose. Before calling a printed term unsupported,
    check the original source too in case the planner misclassified it.
    """

    entries = (plan or {}).get("term_map") if isinstance(plan, dict) else None
    if not isinstance(entries, list) or not entries:
        return []
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    if not isinstance(resume, dict):
        return []

    from app.services.resumes.tailoring.stages.quality import all_bullets

    parts: list[str] = [str(resume.get("summary") or "")]
    parts.extend(text for _s, text in all_bullets(draft))
    skill_parts: list[str] = []
    for group in _named_list(resume, "skills", "groups"):
        if isinstance(group, dict):
            skill_parts.append(str(group.get("title") or ""))
            skill_parts.extend(str(item) for item in (group.get("items") or []))
    parts.extend(skill_parts)
    for project in _named_list(resume, "projects", "items"):
        if isinstance(project, dict):
            parts.append(str(project.get("name") or ""))
    parts.extend(str(cert) for cert in (resume.get("certifications") or []) if not isinstance(cert, dict))
    parts.extend(
        str(cert.get("name") or cert.get("title") or "")
        for cert in (resume.get("certifications") or []) if isinstance(cert, dict)
    )
    for section in resume.get("extra_sections") or []:
        if isinstance(section, dict):
            parts.append(str(section.get("title") or ""))
            for item in section.get("items") or []:
                if isinstance(item, dict):
                    parts.append(str(item.get("heading") or ""))
                    parts.extend(str(b) for b in (item.get("bullets") or []))

    def norm(text: str) -> str:
        # THE TRAILING DOT IS A SENTENCE, NOT PART OF THE NAME. `.` belongs in
        # the token class for "Node.js" and "asp.net", but it also swallowed
        # the full stop: a term at the END of a bullet tokenized as
        # "concepts." and matched nothing, so every screening term that landed
        # last in its sentence was reported as printing nowhere on the page.
        # Inherited with this function; found when the stapled-tail check
        # disagreed with the missing check about the same bullet.
        return " ".join(
            token.rstrip(".")
            for token in re.findall(r"[a-z0-9+#.]+", _LINT_BOLD_RE.sub(r"\1", str(text or "")).lower())
            if token.rstrip(".")
        )

    page = f" {norm(' '.join(parts))} "
    source = f" {norm(base_resume)} "

    def printed(phrase: str, where: str) -> bool:
        needle = norm(phrase)
        return bool(needle) and f" {needle} " in where

    leaked: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        term = str(entry.get("term") or "").strip()
        support = str(entry.get("support") or "").strip().lower()
        if not term:
            continue
        # A supported map entry is eligible evidence, not an instruction to
        # print the JD's spelling or fill a particular section. Positive
        # coverage is an editorial choice; only unsupported claims are linted.
        if support == "unsupported":
            if printed(term, page) and not printed(term, source):
                leaked.append(f'"{term}"')

    # ── The term bolted onto the end of a bullet ──
    #
    # THE CONTRACT ASKED FOR THIS AND GOT IT LITERALLY. "Print it inside the
    # bullet that carries those actions, so the term arrives with its proof"
    # is satisfied, by a model that cannot find such a bullet, by appending
    # the term to the nearest one. A real Cisco run shipped "...a durable
    # PostgreSQL job queue that survives worker restarts, applying operating
    # system fundamentals to reliable service operation" and "...retries, and
    # failure handling, demonstrating networking concepts" - a job queue is
    # not OS fundamentals and API retries are not networking concepts, so the
    # term arrived without the proof the rule was written to guarantee.
    #
    # `quality.FILLER_TAIL_RE` does not see these: it matches a connector
    # followed by an ABSTRACT BENEFIT ("to improve efficiency"), and the
    # payload here is a concrete posting term.
    printed_terms = [
        (str(e.get("print_as") or e.get("term") or "").strip(), str(e.get("term") or "").strip())
        for e in entries
        if isinstance(e, dict) and str(e.get("support") or "").lower() in {"direct", "transferable"}
    ]
    stapled: list[str] = []
    for _section, text in all_bullets(draft):
        # A TRAILING CLAUSE, WHICH MEANS THERE HAS TO BE SOMETHING IN FRONT OF
        # IT. Splitting a comma-less bullet returns the whole bullet, and
        # "Utilized CRM tools to track interactions and manage sales pipeline"
        # then read as a stapled tail - 2 of the 8 shape matches across 2,277
        # real bullets were whole sentences caught this way.
        parts = re.split(r"[;,]", str(text))
        if len(parts) < 2:
            continue
        tail = parts[-1]
        if not _STAPLED_TERM_LEAD_RE.match(tail.strip()) or re.search(r"\d", tail):
            continue
        for shown, term in printed_terms:
            if any(form and printed(form, f" {norm(tail)} ") for form in (shown, term)):
                stapled.append(tail.strip().rstrip("."))
                break

    findings: list[str] = []
    if stapled:
        findings.append(
            f"{len(stapled)} bullet(s) end by NAMING a screening term rather than describing it: "
            f"{'; '.join(repr(t) for t in stapled[:3])}. The term was appended to the nearest "
            f"available line, so it arrives without the proof that placing it in a bullet was "
            f"supposed to supply — a reader sees the posting's vocabulary stapled to someone "
            f"else's sentence, which is worse than the term being absent. Either the bullet is "
            f"already about that work, in which case the term replaces the source's own word for "
            f"it INSIDE the sentence, or no bullet is, in which case the term comes off the page."
        )
    if leaked:
        findings.append(
            f"{len(leaked)} unsupported screening term(s) appear on the page: {', '.join(leaked[:6])}. "
            f"The positioning plan found nothing in the original resume for it and the original "
            f"never says it, which makes it the exact keyword an interviewer tests. Remove it in "
            f"every form rather than softening it; the gap stays a gap."
        )
    return findings

MIN_EVIDENCE_DENSITY = 0.66

FIRST_DRAFT_TARGET_FILL = 0.95

MIN_ROLE_EVIDENCE_DENSITY = 0.5

def _evidence_findings(
    draft: dict[str, Any],
    already_flagged: set[str] | None = None,
    shape: dict[str, Any] | None = None,
) -> list[str]:

    from app.services.resumes.tailoring.stages.quality import all_bullets, judge_bullet, measure

    findings: list[str] = []
    _ROLE_ALLOCATION_FLAGGED = already_flagged or set()
    report = measure(draft)
    if report.bullets == 0:
        return findings

    # DELETION CANNOT REPAIR TWO DEFECTS AT ONCE. The old unconditional "cut
    # them" instruction improved density by 5-6 points, but it also made the
    # first draft sparse; the fill pass then restored lower-density material
    # under a 35% floor. Preserve the strong density-only repair on an already
    # full page, while making an under-filled page trade a weak line for a
    # stronger source fact instead of white space.
    #
    # AND THE FULL-PAGE BRANCH WAS THE SPARSE RESUME. "The page already meets
    # its fill floor. Cut them rather than rewording them" was decided on the
    # page BEFORE the cut, while the size of the cut this same finding asks for
    # decides the page AFTER it. Both numbers are computed right here, three
    # lines apart, and they were never compared: a full 22-bullet draft was
    # told to fix its weakest NINE non-proof bullets by deletion, and a page
    # can afford to lose about one (`trim_budget`). It came back at 84% with
    # thirteen bullets, the fill pass spent two calls trying to buy the page
    # back with duties, the density guard correctly refused both, and the
    # resume shipped a quarter empty. NOTHING DOWNSTREAM CAN UNDO A DELETION:
    # the fill pass asks a model to write evidence that was already judged
    # missing, and 78% of what it writes is duties. The page is lost at the
    # moment it is cut, so the cut is where the budget has to be stated.
    budget = _cut_budget(draft, shape)
    excess = min(budget, _aim_excess(draft, shape)) if budget else 0
    page_bullets = (budget or 0) - excess
    if budget is None:          # unmeasurable: the old unbounded instruction
        remedy = "The page already meets its fill floor. Cut them rather than rewording them."
    elif budget <= 0:
        remedy = (
            "Every role is at or under its bullet aim and the page is below its floor: replace or "
            "strengthen them with the best distinct facts the original resume supports; do not "
            "delete a line unless a supported line takes its place."
        )
    else:
        # The two halves of the budget are named separately because they mean
        # different things to the pass reading this: lines above the aim are
        # the cut the allocation finding already asked for, lines the page can
        # spare are white space it can absorb.
        why = (
            f"{excess} of them sit above the per-role aim and go first"
            if excess and page_bullets
            else "every one of them sits above the per-role aim, and the page is not owed the difference"
            if excess
            else "before it under-fills"
        )
        remedy = (
            f"DELETION BUDGET — at the standard 10pt/0.5in layout this page can lose at most "
            f"{budget} bullet(s) ({why}). Delete the {budget} weakest; every "
            f"further one must be REPLACED with the best distinct fact the original resume "
            f"supports and this page has not used. A deleted line that nothing takes the place "
            f"of is white space at the bottom of the page, and no later pass can buy it back."
        )

    if report.evidence_density < MIN_EVIDENCE_DENSITY:
        need = max(1, int(report.bullets * MIN_EVIDENCE_DENSITY) - report.proof)
        findings.append(
            f"EVIDENCE DENSITY: {report.summary()}. A page where most lines carry no proof reads "
            f"as a job description, not an achievement record — it is the single most common way "
            f"a tailored resume fails. Fix the weakest {need}+ non-proof bullet(s). {remedy} "
            f"Never attach a number the source does not support."
        )

    # Per role, because a strong lead role can hide a duty list underneath it.
    by_section: dict[str, list] = {}
    for section, text in all_bullets(draft):
        by_section.setdefault(section, []).append(judge_bullet(text))
    for section, verdicts in by_section.items():
        if len(verdicts) < 3 or section in _ROLE_ALLOCATION_FLAGGED:
            continue
        proof = sum(1 for v in verdicts if v.is_proof)
        if proof / len(verdicts) < MIN_ROLE_EVIDENCE_DENSITY:
            weakest = next((v.text for v in verdicts if v.is_interchangeable), "")
            example = f' (e.g. "{weakest[:64]}")' if weakest else ""
            findings.append(
                f"{section}: only {proof} of {len(verdicts)} bullets prove anything{example} — "
                f"this role currently reads as a list of duties. Keep the ones a recruiter would "
                f"quote back. {remedy}"
            )

    # Individual lines, capped: a polish pass given twenty near-identical
    # findings treats the whole set as noise and acts on none of them.
    fillers = [v for _s, t in all_bullets(draft) if (v := judge_bullet(t)).filler_tail]
    for verdict in fillers[:3]:
        findings.append(
            f'abstract purpose tail "{verdict.filler_tail[:52]}" in: "{verdict.text[:60]}" — '
            f"the line ends by saying what the work was FOR instead of what it achieved. State "
            f"the actual result, or end at the work itself."
        )

    anyones = [v for _s, t in all_bullets(draft) if (v := judge_bullet(t)).is_interchangeable]
    if len(anyones) > report.bullets / 2:
        findings.append(
            f"{len(anyones)} of {report.bullets} bullets name no system and no number, so they "
            f'would sit unchanged on any resume in this function (e.g. "{anyones[0].text[:60]}"). '
            f"Name the system, the scale, or the result that makes each one THIS candidate's. {remedy}"
        )

    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    summary = str((resume or {}).get("summary") or "")
    from app.services.resumes.tailoring.stages.quality import STACKED_LIST_RE

    match = STACKED_LIST_RE.search(summary)
    if match:
        findings.append(
            f'the summary stacks capabilities ("{match.group(0)[:56]}") — three abstractions in a '
            f"row read as filler and let a reader picture nothing. Name the real background and "
            f"ONE thing this candidate has actually done that the posting wants."
        )
    return findings

def _aim_excess(draft: dict[str, Any], shape: dict[str, Any] | None) -> int:
    """Bullets the draft carries ABOVE the per-role and per-project aim.

    These are deletable whatever the page measures. The page floor exists to
    stop a polish pass returning white space where evidence stood; a sixth
    bullet on a role aimed at five is not evidence the page is owed, it is the
    overshoot the allocation finding is asking to remove.
    """

    shape = shape or resume_shape.default_shape()
    resume = draft.get("resume") if isinstance(draft.get("resume"), dict) else (draft or {})
    if not isinstance(resume, dict):
        return 0
    role_aim = resume_shape.target(shape, "experience", "role_bullets")
    project_aim = resume_shape.target(shape, "projects", "project_bullets")
    excess = 0
    for role in resume.get("experience") or []:
        if isinstance(role, dict):
            excess += max(0, len([b for b in (role.get("bullets") or []) if str(b or "").strip()]) - role_aim)
    projects = resume.get("projects") or {}
    for project in (projects.get("items") if isinstance(projects, dict) else []) or []:
        if isinstance(project, dict):
            excess += max(0, len([b for b in (project.get("bullets") or []) if str(b or "").strip()]) - project_aim)
    return excess

def _cut_budget_parts(draft: dict[str, Any], shape: dict[str, Any] | None) -> tuple[int | None, int]:
    """(bullets the PAGE can lose before it under-fills, bullets above the AIM).

    The first is `None` when the draft overflows or cannot be measured. See
    `_cut_budget` for the sum.
    """

    from app.services.resumes.tailoring.rendering.layout_fit import trim_budget

    shape = shape or resume_shape.default_shape()
    pages = resume_shape.max_pages(shape)
    try:
        sections, hidden = _section_plan(draft, shape)
        page_bullets = trim_budget(
            draft,
            max_pages=pages,
            floor=FIRST_DRAFT_TARGET_FILL,
            section_order=sections or None,
            hidden_sections=hidden or None,
            hold=_shipping_pins(shape),
        )["bullets"]
    except Exception:  # a malformed draft is the schema's problem, not length's
        logger.warning("lint.cut_budget_failed", exc_info=True)
        return None, 0
    try:
        excess = _aim_excess(draft, shape)
    except Exception:
        logger.warning("lint.aim_excess_failed", exc_info=True)
        excess = 0
    return page_bullets, excess

def _cut_budget(draft: dict[str, Any], shape: dict[str, Any] | None) -> int | None:
    """How many bullets the lint may tell a pass to DELETE.

    `None` is unbounded — the draft overflows its page budget, or the page
    could not be measured — and 0 means the page is already short AND every
    role is at or under its aim. Every finding that asks for a deletion is
    capped by this, so the lint can no longer request a repair whose own size
    makes the page sparse.

    THE PAGE IS A CEILING, SO THE AIM IS PART OF THE BUDGET. Measured against
    the page alone, a two-page account whose 8/9/7 bullets reached 1.7 pages
    had a budget of zero: the allocation finding said "cut the 3 that add
    least" and the clause appended to it said "this is a REALLOCATION and not
    a cut — every line freed here has to be spent", and the polish pass, told
    both, added two. Bullets above the aim are always affordable to lose.
    """

    page_bullets, excess = _cut_budget_parts(draft, shape)
    if page_bullets is None:
        return None
    return page_bullets + excess

def _section_plan(resume: dict[str, Any], shape: dict[str, Any]) -> tuple[list[str], list[str]]:

    chosen_order = resume_shape.enabled_section_keys(shape)
    hidden = resume_shape.hidden_section_keys(shape)
    model_sections = available_sections(resume)
    sections = (
        [key for key in chosen_order if key in model_sections]
        + [key for key in model_sections if key not in chosen_order and key not in hidden]
    ) if chosen_order else model_sections
    return sections, hidden
