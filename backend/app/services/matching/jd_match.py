

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.services.jobs.jd_extract import extract_jd_facts
from app.services.jobs.salary_parse import parse_salary
from app.services.matching.local_fit import _EDUCATION_LEVELS, _education_level_of, _years_from_dates
from app.services.matching.skill_matching import extract_skills, match_declared

#: Below this many recognised skills in the posting, the skills block is not
#: returned at all. Three terms out of a posting naming forty is not a summary
#: of what it asks for; it is a biased sliver presented as one.
MIN_SKILLS_STATED = 4

#: How many skills either side contributes. The posting's list is what the rows
#: are built from, so it is the one that matters; the resume's is only ever
#: tested for membership.
MAX_POSTING_SKILLS = 20
MAX_RESUME_SKILLS = 200

_EDUCATION_LABELS = {
    "high_school": "High school",
    "associate": "An associate degree",
    "bachelor": "A bachelor's degree",
    "master": "A master's degree",
    "phd": "A doctorate",
}

_ARRANGEMENT_LABELS = {
    "remote": "Remote",
    "hybrid": "Hybrid",
    "onsite": "On site",
}


@dataclass
class Requirement:
    kind: str
    label: str
    #: What the posting asks. Empty when it does not ask.
    posting: str
    #: What the resume says about it. Empty when the resume does not say.
    resume: str
    status: str  # "met" | "unmet" | "unknown"


@dataclass
class ResumeFacts:


    skills: set[str] = field(default_factory=set)
    education_level: str = ""
    years: float | None = None
    #: Lower-cased, for membership tests only — the posting's spelling is what
    #: gets rendered, because it is the posting's requirement.
    certifications: set[str] = field(default_factory=set)
    languages: set[str] = field(default_factory=set)
    text: str = ""


def _resume_text(resume: dict[str, Any]) -> str:

    parts: list[str] = [str(resume.get("summary") or "")]
    for group in resume.get("skills") or []:
        if isinstance(group, dict):
            parts.append(str(group.get("label") or ""))
            items = group.get("items")
            if isinstance(items, list):
                parts.extend(str(item) for item in items)
    for key in ("experience", "education"):
        for entry in resume.get(key) or []:
            if not isinstance(entry, dict):
                continue
            for value in entry.values():
                if isinstance(value, str):
                    parts.append(value)
                elif isinstance(value, list):
                    parts.extend(str(item) for item in value)
    for section in resume.get("additional_sections") or []:
        for item in (section or {}).get("items") or []:
            if isinstance(item, dict):
                for value in item.values():
                    if isinstance(value, str):
                        parts.append(value)
                    elif isinstance(value, list):
                        parts.extend(str(entry) for entry in value)
    parts.extend(str(item) for item in resume.get("certifications") or [])
    return "\n".join(part for part in parts if part)


def resume_facts(resume: dict[str, Any]) -> ResumeFacts:

    text = _resume_text(resume)
    facts = ResumeFacts(text=text)
    facts.skills = {
        name.lower() for name in extract_skills("", text, limit=MAX_RESUME_SKILLS)
    }
    # THE SKILLS SECTION IS A DECLARATION, and it is read differently from the
    # prose around it: an item written on its own line needs no disambiguating
    # context, so "Go" and "SQL" count there where the free-text scan cannot
    # admit them. See `match_declared`.
    for group in resume.get("skills") or []:
        items = (group or {}).get("items") if isinstance(group, dict) else None
        if isinstance(items, list):
            facts.skills.update(name.lower() for name in match_declared(items))

    # THE WHOLE DOCUMENT, not the certifications field alone. People put a CPA
    # in their summary, after their name, or as a line under education far more
    # often than they fill in a dedicated section.
    facts.certifications = {
        name.lower() for name, pattern in _CERTIFICATION_RES if pattern.search(text)
    }
    facts.languages = {
        language.lower()
        for language in _LANGUAGES
        if re.search(rf"(?<![a-z]){re.escape(language)}(?![a-z])", text, re.I)
    }

    now_year = datetime.now(timezone.utc).year
    for entry in resume.get("education") or []:
        if not isinstance(entry, dict):
            continue
        level = _education_level_of(str(entry.get("degree") or ""))
        if level and _EDUCATION_LEVELS.index(level) > (
            _EDUCATION_LEVELS.index(facts.education_level) if facts.education_level else -1
        ):
            facts.education_level = level

    # THE SPAN, NOT THE SUM. Overlapping roles are ordinary and adding their
    # lengths would credit somebody with fourteen years of a seven-year career.
    # `local_fit` takes the widest single entry for the same reason.
    for entry in resume.get("experience") or []:
        if not isinstance(entry, dict):
            continue
        years = _years_from_dates(str(entry.get("dates") or ""), now_year)
        if years is not None:
            facts.years = years if facts.years is None else max(facts.years, years)
    return facts


@dataclass
class PostingFacts:


    title: str = ""
    company: str = ""
    required_years: int | None = None
    education: str = ""
    work_arrangement: str = ""
    clearance_required: bool = False
    visa_sponsorship: str = ""
    salary_min: int | None = None
    salary_max: int | None = None
    salary_currency: str = ""
    #: "hour", "year", … — what the posting actually quoted, so an hourly wage
    #: is not republished as the annual figure it was converted into.
    salary_period: str = ""
    #: The posting names a degree but opens an explicit door around it — "or
    #: equivalent practical experience", "preferred, but not required". The
    #: level is still worth showing; it is not a bar anyone failed.
    education_optional: bool = False
    certifications: list[str] = field(default_factory=list)
    certifications_optional: bool = False
    languages: list[str] = field(default_factory=list)
    languages_optional: bool = False
    travel: str = ""
    #: "part_time"/"full_time" and "contract"/"internship"/… — shown only when
    #: they are not the ordinary full-time permanent job the reader assumed.
    employment_time: str = ""
    engagement_nature: str = ""
    skills: list[str] = field(default_factory=list)


#: A line that is ABOUT PAY, rather than a line that happens to contain a number.
#:
#: WHY THIS EXISTS, MEASURED. `parse_salary` is built for a posting's own
#: `salary_text` field — a string an ATS already identified as pay. Handed a
#: whole job description instead, it reports a figure for 16.1% of postings that
#: state no pay at all, assembled from whatever numbers are lying around: a
#: sampled sushi chef role came out at "$2,080 – $6,240 a year". Publishing that
#: would be precisely the invented number this feature exists to not publish.
#:
#: THE FIRST VERSION OF THIS GUARD WAS NOT ENOUGH, and the two ways it failed
#: are what the rules below are shaped by. Measured over 276 live postings:
#:
#:   1. It took the FIRST qualifying line, and a benefits sentence usually comes
#:      first. A DoorDash warehouse role published "4,160 – 20,800 USD a year"
#:      out of "Market competitive pay (10pm–6am will receive a $2 increase in
#:      pay)", while the real "Base Pay: $15.25—$15.25 USD" sat further down and
#:      was never reached. A Samsara role published "380,000 a year" out of
#:      "…prevent accidents that would have harmed an estimated 380,000 people
#:      per year", a sentence with no currency in it at all.
#:   2. It required the pay word and the amount in ONE chunk, and every ATS that
#:      renders pay as a labelled field puts them on two lines. "Annual Salary:"
#:      carries the word with no amount; "$320,000—$405,000 USD" carries the
#:      amount with no word. Neither passed, and 124 of the 205 postings that
#:      state pay showed no pay row at all.
#:
#: So: a LABEL word is required (a period word alone is not enough — "up to
#: $75/month" is a gym stipend, not a wage), an amount of at least two digits is
#: required (which is what excludes the "$2" differential), a currency marker is
#: required (which is what excludes the accident statistic), a label line is
#: joined to the line that follows it, and among the candidates the one with the
#: most amounts wins — a stated range beats a passing mention of one figure.

#: The words that make a line a statement ABOUT pay. Deliberately narrower than
#: "any word near money": a period word like "per month" describes the number
#: but does not claim it is what the job pays.
#: A label that can only be about what the job pays. These carry a chunk on
#: their own.
_PAY_LABEL_STRONG_RE = re.compile(
    r"\b(salary|salaries|compensation|remuneration|wages?|"
    r"base pay|base salary|pay range|pay rate|hourly rate|rate of pay|earnings)\b",
    re.I,
)

#: A weaker label. "Paid", "pay" and "rate" appear all over a benefits list, so
#: a chunk carrying only one of these is admitted only if it is not obviously
#: about a perk — see `_PAY_BENEFIT_RE`.
_PAY_LABEL_WEAK_RE = re.compile(r"\b(pay|paid|rate|earn|base)\b", re.I)

#: MONEY THE JOB GIVES YOU THAT IS NOT WHAT IT PAYS. A warehouse posting stating
#: "Competitive Hourly Rate - $18" also offered an "Annual Misfits grocery box
#: credit of $1200 paid in weekly installments" — which has an amount, a period
#: and the word "paid", and was published as "1,200.00 USD a week".
_PAY_BENEFIT_RE = re.compile(
    r"\b(credit|stipend|reimburse\w*|allowance|discount|subsid\w+|voucher|"
    r"gift|budget|insurance|match(?:es|ing)?|contribution|referral bonus|"
    r"sign[- ]?on|relocation|equity|grant|per ?diem allowance)\b",
    re.I,
)

#: An amount somebody would be paid. AT LEAST TWO DIGITS after the currency
#: symbol: "$2" is a shift differential, "$15.25" is a wage. Grouped figures and
#: "k" figures carry their own scale and need no symbol.
_PAY_AMOUNT_RE = re.compile(
    r"(?:[$£€₹¥]\s*\d{2,}[\d,.]*\s*[kKmM]?)|(?:\b\d{2,3},\d{3}\b)|(?:\b\d{2,3}\s*[kK]\b)"
)

#: A number is only pay if the line says which money it is in. Without this a
#: headcount, a customer count or a safety statistic with "per year" beside it
#: reads as a salary.
_PAY_CURRENCY_RE = re.compile(
    r"[$£€₹¥]|\bzł\b"
    r"|\b(USD|CAD|EUR|GBP|AUD|NZD|INR|SGD|HKD|JPY|CHF|SEK|NOK|DKK|PLN|BRL|MXN|ZAR|AED|PHP|ILS)\b"
)

#: THE RETIREMENT PLANS, WHICH ARE NOT PAY. "Competitive salary and 401k with
#: employer match" satisfies every condition above and parses as $401,000 — the
#: one real false positive in the original audited sample, and an obvious one
#: once seen.
_PLAN_NAME_RE = re.compile(r"\b(401\s*\(?k\)?|403\s*\(?b\)?|457\s*\(?b\)?)", re.I)

_SENTENCE_SPLIT_RE = re.compile(r"[\n\r]+|(?<=[.!?])\s+")

#: Longer than this and a "sentence" is an unpunctuated wall of a paragraph,
#: where a pay word and an unrelated number can co-occur by accident.
_PAY_LINE_MAX_CHARS = 400

#: A full stop or comma sitting directly after a figure, which `parse_salary`'s
#: amount pattern refuses to look past — so "…is $150,000 to $200,000." parsed
#: as a single figure of 150,000 and quietly published the floor of the band as
#: the whole of it. Stripped here rather than in `parse_salary`, whose other
#: caller is an ATS field that never carries prose punctuation.
_TRAILING_PUNCT_RE = re.compile(r"(?<=\d)[.,](?=\s|$)")


def pay_statement(description: str) -> str:

    chunks = [chunk.strip() for chunk in _SENTENCE_SPLIT_RE.split(description or "")]

    best = ""
    best_rank = (0, 0)
    for index, chunk in enumerate(chunks):
        if not chunk or len(chunk) > _PAY_LINE_MAX_CHARS:
            continue
        strong = bool(_PAY_LABEL_STRONG_RE.search(chunk))
        if not strong:
            # A weak label only counts when the line is not about a perk.
            if not _PAY_LABEL_WEAK_RE.search(chunk) or _PAY_BENEFIT_RE.search(chunk):
                continue
        candidate = chunk
        if not _PAY_AMOUNT_RE.search(_PLAN_NAME_RE.sub(" ", candidate)):
            # A LABEL WITH ITS FIGURE ON THE NEXT LINE. "Annual Salary:" then
            # "$320,000—$405,000 USD" is how Greenhouse renders a pay field, and
            # neither half qualifies alone.
            following = chunks[index + 1] if index + 1 < len(chunks) else ""
            if not following or len(following) > _PAY_LINE_MAX_CHARS:
                continue
            candidate = f"{chunk} {following}"

        cleaned = _TRAILING_PUNCT_RE.sub("", _PLAN_NAME_RE.sub(" ", candidate))
        amounts = _PAY_AMOUNT_RE.findall(cleaned)
        if not amounts or not _PAY_CURRENCY_RE.search(cleaned):
            continue
        # A NAMED PAY LINE BEATS AN INCIDENTAL ONE, a stated range beats a
        # single figure, and ties go to the earlier line. Taking the first match
        # outright is what published a $2 shift differential as an annual
        # salary; ranking on the count alone is what published a grocery-box
        # credit as a weekly wage.
        rank = (1 if strong else 0, len(amounts))
        if rank > best_rank:
            best, best_rank = cleaned, rank
    return best


#: A degree named only inside a hedge. `jd_extract` already drops whole
#: "Preferred qualifications" SECTIONS and reports `education_or_equivalent` for
#: "or equivalent experience"; neither catches the hedge written inline on the
#: same line as the degree, which is where 25% of the education rows in a
#: 276-posting sample came from — Instacart's "MBA preferred, but not required"
#: was published as "A master's degree" and a bachelor's resume was marked
#: "Your resume does not". Telling somebody they fail a bar the employer
#: deliberately left open is the worst read this report can make.
_DEGREE_MENTION_RE = re.compile(
    r"\b(bachelor|master|mba|ph\.?d|doctorate|associate'?s? degree|"
    r"undergraduate degree|graduate degree|high school|ged|diploma)\b",
    re.I,
)
_OPTIONAL_HEDGE_RE = re.compile(
    r"\b(preferred|preferable|a plus|nice[- ]to[- ]have|bonus|ideally|desirable|"
    r"desired|not required|or equivalent|equivalent experience|in lieu of|"
    r"advantageous|would be great|helpful)\b",
    re.I,
)
_CLAUSE_SPLIT_RE = re.compile(r"[\n\r]+|(?<=[.!?;])\s+")


def education_is_optional(description: str) -> bool:

    clauses = [c for c in _CLAUSE_SPLIT_RE.split(description or "") if _DEGREE_MENTION_RE.search(c)]
    # NO MENTION IS NOT AN OPTIONAL MENTION. With nothing to hedge there is
    # nothing to soften, and returning True here would suppress a row that the
    # structured extractor found by some other route.
    return bool(clauses) and all(_OPTIONAL_HEDGE_RE.search(c) for c in clauses)


# ── What the postings a technology vocabulary cannot read still state ────────
#
# THE SKILLS BLOCK IS A TECHNOLOGY VOCABULARY, and measured over 973 live
# postings that is a fact about which JOBS it can serve, not about how many
# terms it holds: engineering postings clear the threshold 59% of the time,
# legal 0%, people 11%, ops and design about 11%. A lawyer's posting names no
# software. It does name a bar admission, and 6% of all postings name a
# certification, 7% a language and 5% a travel expectation — every one of them
# a thing the employer wrote down and a resume can answer.
#
# `employment_type`, `employment_time`, `engagement_nature` and the positive
# half of `visa_sponsorship` were ALREADY BEING EXTRACTED AND DISCARDED, in the
# same way `education_or_equivalent` was.

#: Credentials a posting names as a bar to clear. Deliberately a closed list of
#: real, checkable credentials — not "certification" in general, which appears
#: in prose far more often than it names one.
_CERTIFICATIONS: tuple[tuple[str, str], ...] = (
    ("CPA", r"\bCPA\b|\bcertified public accountant\b"),
    ("CFA", r"\bCFA\b|\bchartered financial analyst\b"),
    ("ACCA", r"\bACCA\b"),
    ("CMA", r"\bcertified management accountant\b"),
    ("PMP", r"\bPMP\b|\bproject management professional\b"),
    ("CISSP", r"\bCISSP\b"),
    ("CISA", r"\bCISA\b"),
    ("CISM", r"\bCISM\b"),
    ("CIPP", r"\bCIPP\b"),
    ("SHRM certification", r"\bSHRM-?(?:CP|SCP)?\b"),
    ("PHR", r"\bPHR\b|\bSPHR\b"),
    ("Six Sigma", r"\bsix sigma\b|\blean six sigma\b"),
    # NOT BARE "CSM". All eight detections in a 973-posting audit were the job
    # title Customer Success Manager, which is what those three letters mean in
    # nearly every technology posting that uses them.
    ("Certified ScrumMaster", r"\bcertified scrum ?master\b"),
    ("Bar admission", r"\bbar admission\b|\badmitted to the .{0,20}bar\b|\bmember (?:of|in good standing of) the .{0,20}bar\b|\blicensed to practice law\b"),
    # ── Clinical licences ────────────────────────────────────────────
    # A nurse practitioner posting states its licence as plainly as a lawyer
    # states the bar, and a list holding only "RN" read a primary-care role
    # requiring an "Active NY Nurse Practitioner license" as naming nothing.
    ("Registered Nurse licence", r"\bRN licen[cs]e\b|\bregistered nurse licen[cs]e\b|\bactive RN\b"),
    ("Nurse Practitioner licence", r"\bnurse practitioner licen[cs]e\b|\bNP licen[cs]e\b"),
    ("Physician Assistant licence", r"\bphysician assistant licen[cs]e\b|\bPA licen[cs]e\b"),
    ("Medical licence", r"\bmedical licen[cs]e\b|\bboard[- ]certified physician\b|\bstate medical licen[cs]e\b"),
    ("DEA registration", r"\bDEA (?:licen[cs]e|registration|number)\b"),
    ("LPN or LVN licence", r"\bLPN\b|\bLVN\b|\blicensed practical nurse\b|\blicensed vocational nurse\b"),
    ("Certified Nursing Assistant", r"\bcertified nursing assistant\b|\bCNA certification\b"),
    ("Pharmacist licence", r"\bpharmacist licen[cs]e\b|\blicensed pharmacist\b|\bRPh\b"),
    ("LCSW", r"\bLCSW\b|\blicensed clinical social worker\b"),
    ("LMFT", r"\bLMFT\b|\blicensed marriage and family therapist\b"),
    ("Licensed Professional Counselor", r"\bLPCC?\b|\blicensed professional counselor\b"),
    ("Registered Dietitian", r"\bregistered dietitian\b|\bRDN?\b(?= creden|,? licen| certif)"),
    ("Physical Therapy licence", r"\bDPT\b|\blicensed physical therapist\b"),
    ("EMT or Paramedic certification", r"\bEMT[- ]?(?:B|P|basic|paramedic)?\b|\bparamedic certification\b"),
    ("Teaching credential", r"\bteaching (?:credential|licen[cs]e|certification)\b|\bstate teaching certificat\w+\b"),
    ("Real estate licence", r"\breal estate licen[cs]e\b|\blicensed real estate\b"),
    ("Commercial driver's licence", r"\bCDL\b|\bcommercial driver'?s? licen[cs]e\b"),
    ("Series 7", r"\bseries 7\b"),
    ("Series 63", r"\bseries 63\b"),
    ("Professional Engineer licence", r"\bPE licen[cs]e\b|\bprofessional engineer licen[cs]e\b"),
    ("AWS certification", r"\bAWS certified\b"),
    ("Azure certification", r"\bazure certified\b|\bmicrosoft certified: azure\b"),
    ("CCNA", r"\bCCNA\b"),
    ("CCNP", r"\bCCNP\b"),
)
_CERTIFICATION_RES = tuple((name, re.compile(pattern, re.I)) for name, pattern in _CERTIFICATIONS)

_LANGUAGES = (
    "Spanish", "French", "German", "Mandarin", "Cantonese", "Japanese", "Korean",
    "Portuguese", "Italian", "Dutch", "Hebrew", "Arabic", "Hindi", "Russian",
    "Polish", "Swedish", "Danish", "Norwegian", "Finnish", "Turkish", "Thai",
    "Vietnamese", "Indonesian", "Ukrainian", "Czech", "Greek", "Romanian",
)

#: A language named as a REQUIREMENT, not as a market the team sells into.
#: "Fluency in German" asks for the language; "our German customers" does not,
#: and the fluency word is what separates them.
_LANGUAGE_RE = re.compile(
    r"\b(?:fluen\w+|proficien\w+|nativ\w+|bilingual|conversational|speak(?:s|ing)?|"
    r"written and spoken|business[- ]level|command of)\b[^.\n]{0,70}?"
    r"\b(" + "|".join(_LANGUAGES) + r")\b",
    re.I,
)

#: English is on the list above for the resume side but never asked for here:
#: almost every posting in the corpus is written in English and says so about
#: its customers, its documents or its interviews, so a row would fire on
#: nearly all of them and mean nothing.

#: TWO PATTERNS, TRIED IN ORDER, and the order is the point. A single
#: alternation matches at the leftmost position that succeeds, so
#: "Willingness to travel up to 25%" matched the bare phrase at character 0 and
#: reported "Required" while the number it states sat four words to the right.
_TRAVEL_PERCENT_RE = re.compile(
    r"\btravel\b[^.\n]{0,70}?(\d{1,3}\s*%)|(\d{1,3}\s*%)[^.\n]{0,40}?\btravel\b", re.I
)
_TRAVEL_RE = re.compile(
    r"\bwilling(?:ness)? to travel\b|\btravel (?:is )?required\b|\bability to travel\b"
    r"|\btravel\b[^.\n]{0,30}?\b(?:required|expected)\b",
    re.I,
)

_ENGAGEMENT_LABELS = {
    "contract": "A contract",
    "contractor": "A contract",
    "temporary": "Temporary",
    "internship": "An internship",
    "intern": "An internship",
    "apprenticeship": "An apprenticeship",
    "seasonal": "Seasonal",
    "volunteer": "Voluntary",
    "fellowship": "A fellowship",
}
_TIME_LABELS = {"part_time": "Part time", "full_time": "Full time"}


def posting_certifications(description: str) -> list[str]:

    return [name for name, pattern in _CERTIFICATION_RES if pattern.search(description or "")]


def certifications_are_optional(description: str) -> bool:

    clauses = [
        clause
        for clause in _CLAUSE_SPLIT_RE.split(description or "")
        if any(pattern.search(clause) for _, pattern in _CERTIFICATION_RES)
    ]
    return bool(clauses) and all(_OPTIONAL_HEDGE_RE.search(clause) for clause in clauses)


def posting_languages(description: str) -> list[str]:

    found = {match.group(1).title() for match in _LANGUAGE_RE.finditer(description or "")}
    return sorted(found)


def languages_are_optional(description: str) -> bool:

    # THE THIRD PLACE THIS TEST BELONGS. "Bilingual preferred (English/Spanish)"
    # under a "Nice for you to have" heading is a wish, and a warehouse resume
    # without Spanish was being marked "Your resume does not" against it —
    # exactly the failure the degree and certification hedges exist to prevent.
    clauses = [
        clause
        for clause in _CLAUSE_SPLIT_RE.split(description or "")
        if _LANGUAGE_RE.search(clause) or re.search(r"\bbilingual\b", clause, re.I)
    ]
    return bool(clauses) and all(_OPTIONAL_HEDGE_RE.search(clause) for clause in clauses)


def travel_statement(description: str) -> str:

    percent_match = _TRAVEL_PERCENT_RE.search(description or "")
    if percent_match:
        percent = percent_match.group(1) or percent_match.group(2)
        return f"Up to {percent.replace(' ', '')}"
    return "Required" if _TRAVEL_RE.search(description or "") else ""


def posting_facts_from_text(title: str, description: str, location: str = "") -> PostingFacts:

    facts = extract_jd_facts(title, description, location)
    pay = parse_salary(pay_statement(description))
    return PostingFacts(
        title=title.strip(),
        required_years=facts.get("required_years"),
        education=str(facts.get("education") or ""),
        work_arrangement=str(facts.get("work_arrangement") or ""),
        clearance_required=bool(facts.get("clearance_required")),
        visa_sponsorship=str(facts.get("visa_sponsorship") or ""),
        salary_min=pay.min_annual,
        salary_max=pay.max_annual,
        salary_currency=pay.currency,
        salary_period=pay.period,
        education_optional=bool(facts.get("education_or_equivalent"))
        or education_is_optional(description),
        certifications=posting_certifications(description),
        certifications_optional=certifications_are_optional(description),
        languages=posting_languages(description),
        languages_optional=languages_are_optional(description),
        travel=travel_statement(description),
        employment_time=str(facts.get("employment_time") or ""),
        engagement_nature=str(facts.get("engagement_nature") or ""),
        skills=extract_skills(title, description, limit=MAX_POSTING_SKILLS),
    )


def _years_row(posting: PostingFacts, resume: ResumeFacts) -> Requirement:
    asked = posting.required_years
    if asked is None:
        return Requirement(
            "years", "Years of experience", "", _years_text(resume.years), "unknown"
        )
    if resume.years is None:
        return Requirement(
            "years",
            "Years of experience",
            f"{asked}+ years",
            "",
            "unknown",
        )
    return Requirement(
        "years",
        "Years of experience",
        f"{asked}+ years",
        _years_text(resume.years),
        "met" if resume.years >= asked else "unmet",
    )


def _years_text(years: float | None) -> str:
    if years is None:
        return ""
    whole = int(round(years))
    return f"about {whole} year{'s' if whole != 1 else ''} on the page"


def _education_row(posting: PostingFacts, resume: ResumeFacts) -> Requirement:
    asked = posting.education
    label = _EDUCATION_LABELS.get(asked, "")
    if not label:
        return Requirement(
            "education",
            "Education",
            "",
            _EDUCATION_LABELS.get(resume.education_level, ""),
            "unknown",
        )
    # THE POSTING'S OWN ESCAPE HATCH IS PART OF WHAT IT ASKED. Saying only "A
    # bachelor's degree" for a line that reads "or equivalent practical
    # experience" reports a harder requirement than the employer wrote.
    if posting.education_optional:
        label = f"{label}, or equivalent experience"
    if not resume.education_level:
        return Requirement("education", "Education", label, "", "unknown")
    met = _EDUCATION_LEVELS.index(resume.education_level) >= _EDUCATION_LEVELS.index(asked)
    if met:
        return Requirement(
            "education", "Education", label,
            _EDUCATION_LABELS.get(resume.education_level, ""), "met",
        )
    # NOT MET, BUT NOT FAILED. The posting left the door open, so neither
    # document settles this one and "unknown" is the honest status.
    return Requirement(
        "education",
        "Education",
        label,
        _EDUCATION_LABELS.get(resume.education_level, ""),
        "unknown" if posting.education_optional else "unmet",
    )


#: The rows that are about the POSTING alone. A resume does not state whether
#: its owner holds a clearance or needs sponsorship, and inventing an answer
#: from a name or an address would be the worst guess in this file — so these
#: are reported as facts of the job for the reader to judge, never as gaps.
def _certification_row(posting: PostingFacts, resume: ResumeFacts) -> Requirement | None:
    if not posting.certifications:
        return None
    held = [name for name in posting.certifications if name.lower() in resume.certifications]
    # THE SAME HEDGE A DEGREE GETS. "PMP, CSM, or equivalent certification is a
    # plus" is a wish, and marking a resume without one as failing invents a bar
    # the employer said was optional.
    if not held and posting.certifications_optional:
        return Requirement(
            "certification",
            "Licence or certification",
            f"{', '.join(posting.certifications)} — named as preferred",
            "",
            "unknown",
        )
    # ANY ONE OF THEM IS USUALLY ENOUGH. Postings list credentials as
    # alternatives far more often than as a set to hold all of ("CPA, CIA, CISA,
    # or equivalent"), so holding one is not a partial pass.
    return Requirement(
        "certification",
        "Licence or certification",
        ", ".join(posting.certifications),
        ", ".join(held),
        "met" if held else "unmet",
    )


def _language_row(posting: PostingFacts, resume: ResumeFacts) -> Requirement | None:
    if not posting.languages:
        return None
    held = [name for name in posting.languages if name.lower() in resume.languages]
    if not held and posting.languages_optional:
        return Requirement(
            "language",
            "Language",
            f"{', '.join(posting.languages)} — named as preferred",
            "",
            "unknown",
        )
    return Requirement(
        "language",
        "Language",
        ", ".join(posting.languages),
        ", ".join(held),
        "met" if held else "unmet",
    )


def _posting_only_rows(posting: PostingFacts) -> list[Requirement]:
    rows: list[Requirement] = []
    # NOT THE ORDINARY JOB THE READER ASSUMED. A "Full time" row on a full-time
    # posting is a line of confirmation; a contract, an internship or a
    # part-time schedule is the thing somebody needs to see before they apply,
    # so only the departures from the default are stated.
    shape = _ENGAGEMENT_LABELS.get(posting.engagement_nature) or (
        _TIME_LABELS.get(posting.employment_time)
        if posting.employment_time == "part_time"
        else ""
    )
    if shape:
        rows.append(Requirement("employment", "The shape of the job", shape, "", "unknown"))
    if posting.work_arrangement:
        rows.append(
            Requirement(
                "work_arrangement",
                "Where the work happens",
                _ARRANGEMENT_LABELS.get(posting.work_arrangement, posting.work_arrangement),
                "",
                "unknown",
            )
        )
    if posting.clearance_required:
        rows.append(
            Requirement(
                "clearance",
                "Security clearance",
                "Required",
                "",
                "unknown",
            )
        )
    if posting.visa_sponsorship == "not_available":
        rows.append(
            Requirement("visa", "Visa sponsorship", "Not offered", "", "unknown")
        )
    elif posting.visa_sponsorship == "available":
        # THE GOOD NEWS IS ALSO NEWS. Only the refusal was reported, so a
        # posting that says it will sponsor looked exactly like one that never
        # raised the subject.
        rows.append(Requirement("visa", "Visa sponsorship", "Offered", "", "unknown"))
    if posting.travel:
        rows.append(Requirement("travel", "Travel", posting.travel, "", "unknown"))
    if posting.salary_min or posting.salary_max:
        rows.append(
            Requirement("salary", "Stated pay", _salary_text(posting), "", "unknown")
        )
    return rows


#: How an annualised figure is quoted back in the period the posting used.
#: `parse_salary` converts everything to a year so postings can be ranked
#: against each other; this row is not a ranking, it is a quotation.
_PERIOD_SUFFIX = {
    "hour": ("an hour", 2080),
    "day": ("a day", 260),
    "week": ("a week", 52),
    "month": ("a month", 12),
}


def _salary_text(posting: PostingFacts) -> str:
    currency = f" {posting.salary_currency}" if posting.salary_currency else ""
    suffix, divisor = _PERIOD_SUFFIX.get(posting.salary_period, ("a year", 1))

    def amount(value: int) -> str:
        # A WAGE KEEPS ITS CENTS; an annual figure never has any.
        quoted = value / divisor
        return f"{quoted:,.2f}" if divisor > 1 else f"{quoted:,.0f}"

    # A RANGE ONLY WHEN THERE IS ONE. A single figure reaches here as both ends,
    # and "160,200 – 160,200" reads as a parser talking to itself.
    if posting.salary_min and posting.salary_max and posting.salary_min != posting.salary_max:
        return f"{amount(posting.salary_min)} – {amount(posting.salary_max)}{currency} {suffix}"
    return f"{amount(posting.salary_min or posting.salary_max or 0)}{currency} {suffix}"


@dataclass
class MatchReport:
    requirements: list[Requirement]
    matched_skills: list[str]
    missing_skills: list[str]
    #: False when the posting named too few recognised skills to say anything
    #: honest about them. The caller renders the rows alone.
    skills_stated: bool
    title: str = ""
    company: str = ""


def compare(posting: PostingFacts, resume: ResumeFacts) -> MatchReport:

    requirements = [_years_row(posting, resume), _education_row(posting, resume)]
    # The two rows that a resume can answer for roles a technology vocabulary
    # cannot read: a lawyer's bar admission, a controller's CPA, the German a
    # support role is hired for.
    requirements.extend(
        row
        for row in (_certification_row(posting, resume), _language_row(posting, resume))
        if row is not None
    )
    requirements.extend(_posting_only_rows(posting))

    stated = len(posting.skills) >= MIN_SKILLS_STATED
    matched: list[str] = []
    missing: list[str] = []
    if stated:
        for skill in posting.skills:
            (matched if skill.lower() in resume.skills else missing).append(skill)

    return MatchReport(
        requirements=requirements,
        matched_skills=matched,
        missing_skills=missing,
        skills_stated=stated,
        title=posting.title,
        company=posting.company,
    )


def as_dict(report: MatchReport) -> dict[str, Any]:
    return {
        "title": report.title,
        "company": report.company,
        "requirements": [
            {
                "kind": row.kind,
                "label": row.label,
                "posting": row.posting,
                "resume": row.resume,
                "status": row.status,
            }
            for row in report.requirements
        ],
        "skills": {
            "stated": report.skills_stated,
            "matched": report.matched_skills,
            "missing": report.missing_skills,
        },
    }
