

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

#: `parents[2]` IS `app/`, and it is counted from THIS file: this module lives in
#: `app/services/matching/`, so it is one level deeper than the sibling loaders
#: still at the service root. Moving it again means changing this number.
_GAZETTEER_PATH = Path(__file__).resolve().parents[2] / "data" / "skill_gazetteer.json"

MAX_PHRASE_WORDS = 4

#: How many canonical skills a posting stores. The card lists at most the
#: first five missing ones, so ten is generous without bloating the column.
MAX_SKILLS = 10

_WORD_RE = re.compile(r"[a-z0-9+#.]+")

#: A sentence, for cutting purposes. Job text is punctuation-poor and often
#: arrives as HTML stripped to a single line, so a newline ends one too.
_SENTENCE_RE = re.compile(r"[^.!?\n]*[.!?\n]|[^.!?\n]+$")

#: The apply instruction, which names the board's software and nothing about
#: the work. "Please log in to Workday to use the internal application
#: process", "CLICK HERE to apply through your Workday account", and the shift
#: label "Work Shift Workday Night" that Workday's own template emits.
_APPLY_CHROME_RE = re.compile(
    r"(?:apply|log ?in|login|sign ?in|click|access|submit)[^.!?\n]{0,120}?\b"
    r"(?:workday|icims|taleo|greenhouse|smartrecruiters|lever|ashby|workable)\b"
    r"|\b(?:workday|icims|taleo)\b[^.!?\n]{0,120}?"
    r"(?:account|profile|internal|candidate home|application process)"
    r"|work ?shift\s+workday",
    re.I,
)

#: The social footer. "Join our community on Facebook, LinkedIn and X",
#: "Follow us on Instagram" — a sentence about the employer's marketing, not
#: about anything the job asks anyone to do.
_SOCIAL_CHROME_RE = re.compile(
    r"(?:follow|connect with|find us|like us|join our|visit us|check us out|"
    r"stay connected|learn more about us)\b[^.!?\n]{0,120}?"
    r"\b(?:instagram|facebook|linkedin|youtube|tiktok|twitter|social media)\b"
    r"|\b(?:instagram|facebook|linkedin|youtube|tiktok)\.com\b",
    re.I,
)


#: The literals every chrome pattern below requires. A description containing
#: none of them cannot lose a sentence, so it never needs splitting.
#:
#: TESTED WITH `in`, NOT WITH A REGEX, and the difference is the whole point.
#: Splitting a 5,000-character posting into sentences and running two patterns
#: over each made `extract_skills` 2.48x slower (1,997/s -> 806/s over 1,500
#: real postings). 76% of postings contain none of these words — but gating on
#: a 15-way case-insensitive alternation cost 0.77s of the 1.14s it was meant
#: to save, because `re` with IGNORECASE is slower than one `str.lower()` and a
#: run of substring tests: 1,956/s against 4,671/s, measured.
#:
#: Must stay a SUPERSET of the literals in the two patterns below; a word added
#: there and forgotten here would silently stop being stripped, which is what
#: `test_the_hint_covers_every_pattern_literal` exists to catch.
_CHROME_HINTS: tuple[str, ...] = (
    "workday", "icims", "taleo", "greenhouse", "smartrecruiters", "lever",
    "ashby", "workable", "instagram", "facebook", "linkedin", "youtube",
    "tiktok", "twitter", "social media",
)


def _strip_boilerplate(description: str) -> str:

    if not description:
        return ""
    # The common case — 76% of postings — where nothing can match, so the
    # sentence split never happens. See `_CHROME_HINTS`.
    lowered = description.lower()
    if not any(hint in lowered for hint in _CHROME_HINTS):
        return description
    return "".join(
        sentence
        for sentence in _SENTENCE_RE.findall(description)
        if not (_APPLY_CHROME_RE.search(sentence) or _SOCIAL_CHROME_RE.search(sentence))
    )


@lru_cache(maxsize=1)
def _alias_index() -> dict[str, str]:

    with open(_GAZETTEER_PATH) as fh:
        gazetteer = json.load(fh).get("aliases", {})
    index: dict[str, str] = {}
    for alias, entry in gazetteer.items():
        canonical = str((entry or {}).get("canonical") or alias).strip()
        if not canonical:
            continue
        index[str(alias).strip().lower()] = canonical
    return index


def _tokens(text: str) -> list[str]:
    return [token for token in _WORD_RE.findall((text or "").lower()) if len(token) >= 2]


def extract_skills(title: str, description: str, *, limit: int = MAX_SKILLS) -> list[str]:

    index = _alias_index()
    skill_text = f"{title}\n{_strip_boilerplate(description)}"
    words = _tokens(skill_text)
    counts: dict[str, int] = {}
    phrase_len: dict[str, int] = {}
    for width in range(1, MAX_PHRASE_WORDS + 1):
        for start in range(len(words) - width + 1):
            phrase = " ".join(words[start : start + width])
            canonical = index.get(phrase)
            # A SKILL AT THE END OF A SENTENCE KEEPS THE FULL STOP. `_WORD_RE`
            # holds `.` so that `node.js`, `asp.net` and `.net` survive
            # tokenising — which also means "…experience in Python." tokenises
            # as `python.` and misses. Measured over 2,000 random live postings:
            # 5.9% of them gain at least one skill from this line, 134 in total,
            # and every gained name is real — Azure 23, Excel 11, Python 6, AWS
            # 5, Kubernetes, TypeScript, Terraform, MATLAB, C++. No false
            # positive appeared, because a canonical alias is still required.
            #
            # THE EXACT PHRASE IS TRIED FIRST, which is not fussiness: four
            # aliases genuinely end in a period ("cdi electronics m.e.d.s."),
            # and stripping unconditionally would delete them from the
            # vocabulary to fix a different problem.
            if canonical is None and phrase.endswith("."):
                canonical = index.get(phrase.rstrip("."))
            if canonical is None:
                continue
            counts[canonical] = counts.get(canonical, 0) + 1
            if width > phrase_len.get(canonical, 0):
                phrase_len[canonical] = width
    # THE SECOND PASS NEEDS THE FIRST TO HAVE HAPPENED. An ambiguous name is
    # admitted on the strength of the company it keeps, so the anchor it looks
    # for is a term the scan above would already have found.
    for canonical in _context_admitted(skill_text, index):
        counts.setdefault(canonical, 1)
        phrase_len.setdefault(canonical, 1)

    ranked = sorted(
        counts,
        key=lambda canonical: (-counts[canonical], -phrase_len[canonical], canonical.lower()),
    )
    return ranked[:limit]


#: Names that ARE ordinary English words and ARE also real tools. The build gate
#: refuses them from prose and must keep refusing them — "go to market", "a
#: culture where everyone can excel", "customer segment", "in temporal order"
#: are what those words almost always mean in a job description.
#:
#: They are admitted from two places where the writer has removed the ambiguity
#: themselves:
#:
#:   1. A LIST OF TOOLS. "e.g., Spark, BigQuery, DuckDB, Parquet" and "Go,
#:      Python, Rust" are runs of named things, and a run containing at least
#:      one term the gazetteer already knows is a run about tools. Measured over
#:      973 live postings, this is what separates "Excel/Sheets" beside SQL from
#:      "everyone can excel" in an equal-opportunity paragraph.
#:   2. A SKILLS SECTION on a resume, where an item on its own line is a
#:      declaration and needs no neighbours. See `match_declared`.
#:
#: THE ANCHOR IS THE WHOLE MECHANISM. Without a known term in the same run this
#: tier admits nothing, so a posting that names no tools at all cannot acquire
#: one here.
_CONTEXT_ONLY_ALIASES: dict[str, str] = {
    # languages and runtimes
    "go": "Go",
    "rust": "Rust",
    "ruby": "Ruby",
    "swift": "Swift",
    "scratch": "Scratch",
    "processing": "Processing",
    # frameworks and libraries
    "react": "React",
    "flask": "Flask",
    "storybook": "Storybook",
    "playwright": "Playwright",
    "selenium": "Selenium",
    # data and infrastructure
    "spark": "Apache Spark",
    "flink": "Apache Flink",
    "beam": "Apache Beam",
    "hive": "Apache Hive",
    "helm": "Helm",
    "git": "Git",
    "bash": "Bash",
    "oracle": "Oracle Database",
    "sentry": "Sentry",
    "amplitude": "Amplitude",
    "airflow": "Apache Airflow",
    # workplace and business tools
    "slack": "Slack",
    "notion": "Notion",
    "asana": "Asana",
    "excel": "Microsoft Excel",
    "word": "Microsoft Word",
    "access": "Microsoft Access",
    "workday": "Workday",
    "gong": "Gong",
    "sketch": "Sketch",
    "linear": "Linear",
    # AI tooling
    "claude": "Claude",
    "copilot": "GitHub Copilot",
    "cursor": "Cursor",
    "anthropic": "Anthropic",
}

#: A run of named things: two or more comma-, slash- or conjunction-separated
#: items. Deliberately not a general phrase matcher — the delimiters ARE the
#: evidence that the writer was listing rather than describing.
_TOOL_RUN_RE = re.compile(
    r"(?:[A-Za-z][A-Za-z0-9+#./_-]{1,24}(?:\s*(?:,|/|\band\b|\bor\b)\s*)){1,}"
    r"[A-Za-z][A-Za-z0-9+#./_-]{1,24}"
)
_RUN_SPLIT_RE = re.compile(r",|/|\band\b|\bor\b")


def _context_admitted(description: str, index: dict[str, str]) -> set[str]:

    lowered = (description or "").lower()
    # The same shape of guard as `_CHROME_HINTS`: most postings name none of
    # these, and a substring test is far cheaper than scanning for runs.
    wanted = {alias for alias in _CONTEXT_ONLY_ALIASES if alias in lowered}
    if not wanted:
        return set()

    admitted: set[str] = set()
    for match in _TOOL_RUN_RE.finditer(description or ""):
        parts = [
            part.strip(" .,;:()[]").lower()
            for part in _RUN_SPLIT_RE.split(match.group(0))
        ]
        parts = [part for part in parts if part]
        # THE ANCHOR. One member of the run has to be a name we already know.
        if not any(part in index for part in parts):
            continue
        for part in parts:
            if part in wanted and part not in index:
                admitted.add(_CONTEXT_ONLY_ALIASES[part])
    return admitted


def match_declared(items: list[str]) -> list[str]:

    index = _alias_index()
    found: list[str] = []
    for item in items:
        # A LIST ENTRY, NOT A SENTENCE. "React Native" and "CI/CD" are single
        # declarations; "Python (5 years)" is one with a note attached, so the
        # parenthetical is dropped before matching and nothing else is.
        alias = re.sub(r"\s*\(.*?\)\s*", " ", str(item or "")).strip().lower()
        alias = re.sub(r"\s+", " ", alias).strip(" .,;:")
        if not alias:
            continue
        canonical = index.get(alias) or _CONTEXT_ONLY_ALIASES.get(alias)
        if canonical:
            found.append(canonical)
    return found
