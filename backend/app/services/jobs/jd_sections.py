"""Deterministic section structure of a job description.

Splits a posting into units (lines; long paragraphs into sentences) and gives
each one a SECTION, so callers can keep what describes the role and drop what
every posting repeats:

    role     OV overview, RS responsibilities, RQ required, PQ preferred
    context  TM team, CO company (KEPT: industry lives here, and stripping it
             measurably hurt retrieval - see the 2026-08-02 boilerplate study)
    terms    PY pay, WT work terms (location, schedule, arrangement, travel)
    boiler   BN benefits, LG legal/EEO/compliance, PV privacy/scam notices,
             AP application process
    noise    HD headings, OT other

Three layers, in order of authority:

1. A HEADING sets the section for the lines under it.
2. A line's own wording can override - but asymmetrically. Inside a role
   section only PHRASE-level boilerplate ("medical, dental and vision",
   "equal opportunity employer") moves a line out; a lone keyword never does,
   which is what dropped a dental assistant's duties and a recruiter's.
3. Once strong boilerplate appears late in a posting, later unheaded lines
   stay boilerplate unless they read like a duty or a requirement: postings
   end with benefits and EEO text that usually carries no heading of its own.

Measured against 499 LLM-labelled postings. That labelled corpus and its harness
have since been removed from this repository; the thresholds below are the ones
the measurement produced.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

ROLE = frozenset({"OV", "RS", "RQ", "PQ"})
CONTEXT = frozenset({"TM", "CO"})
BOILER = frozenset({"BN", "LG", "PV", "AP"})

# ----------------------------------------------------------------- units
PARAGRAPH_CHARS = 220
_BULLET = re.compile(r"^\s*(?:[-*•·‣▪◦●○■□➢➤►–—]|\d{1,2}[.)]|[a-z][.)])\s+")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[\"'(\[]?[A-Z0-9])")
_ABBREVIATION_END = re.compile(
    r"(?:\b(?:e\.g|i\.e|etc|vs|approx|incl|Inc|Ltd|Co|Corp|No|St|Dr|Mr|Ms|Mrs|Jr|Sr|U\.S|U\.K)\.|\b[A-Z]\.)$"
)
_SPACE = re.compile(r"[^\S\n]+")
_CURLY = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})


def _sentences(paragraph: str) -> list[str]:
    parts: list[str] = []
    for piece in _SENTENCE.split(paragraph):
        piece = piece.strip()
        if not piece:
            continue
        if parts and _ABBREVIATION_END.search(parts[-1]):
            parts[-1] = f"{parts[-1]} {piece}"
        else:
            parts.append(piece)
    return parts


def _raw_units(description: str) -> list[tuple[str, bool]]:
    """(unit, was it a bullet) - a bullet item is content, never a heading."""
    text = _SPACE.sub(" ", (description or "").replace("\r\n", "\n").replace("\r", "\n")).translate(_CURLY)
    out: list[tuple[str, bool]] = []
    for raw in text.split("\n"):
        bulleted = bool(_BULLET.match(raw))
        line = _BULLET.sub("", raw).strip()
        if not line:
            continue
        if len(line) <= PARAGRAPH_CHARS:
            out.append((line, bulleted))
        else:
            out.extend((sentence, bulleted) for sentence in _sentences(line))
    return out


def units(description: str) -> list[str]:
    return [unit for unit, _ in _raw_units(description)]


# ----------------------------------------------------------------- headings
#: Heading wording -> section. Checked in order; the first match wins, so the
#: narrower phrases ("preferred qualifications") come before the broad ones.
_HEADING_SECTIONS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (code, re.compile(pattern, re.I))
    for code, pattern in (
        ("RQ", r"\b(?:you (?:should|might|may) apply if|if you (?:have|are)|qualities|we'd love|we would love|"
               r"what it takes|who (?:you are|we're looking for)|ideal candidate)\b"),
        ("PQ", r"\b(preferred|nice[- ]to[- ]have|bonus points|desired|desirable|plus(?:es)?|ideal(?:ly)?|"
               r"additional (?:skills|qualifications)|what sets you apart|extra credit)\b"),
        ("LG", r"\b(equal (?:employment )?opportunit|eeo|e-?verify|accommodations?|disclaimers?|legal|"
               r"non-?discrimination|affirmative action|background check|drug[- ]free|fair chance|"
               r"export control|closing statement|notice to (?:applicants|candidates))\b"),
        ("PV", r"\b(privacy|personal (?:data|information)|ccpa|gdpr|fraud|scams?|california (?:residents|applicants?)|"
               r"pre-?collection|data protection|cookies?)\b"),
        ("BN", r"\b(benefits?|perks?|what we offer|we offer|our offer|rewards|why (?:join|work|you'll love)|"
               r"total rewards|what'?s in it for you|wellbeing|well-being)\b"),
        ("PY", r"\b(pay|salary|compensation|wage|pay range|pay transparency|hourly rate)\b"),
        ("AP", r"\b(how to apply|application (?:process|instructions|deadline|window)|apply|referral|"
               r"current employees|internal (?:applicants|candidates)|"
               r"next steps|interview(?:ing)? process|hiring process|recruitment process|"
               r"posting (?:date|period)|deadline)\b"),
        ("RQ", r"\b(qualifications?|requirements?|required|must[- ]haves?|what you(?:'ll)? (?:bring|need)|"
               r"what we(?:'re| are) looking for|who you are|about you|skills|experience|education|"
               r"competenc(?:y|ies)|knowledge|abilities|physical (?:demands|requirements)|"
               r"certifications?|licen[cs]es?|minimum|you have|you bring|you might be)\b"),
        ("RS", r"\b(responsibilit(?:y|ies)|duties|what you(?:'ll| will)(?: be)? do(?:ing)?|"
               r"day[- ]to[- ]day|essential (?:job )?functions|key (?:accountabilities|tasks)|"
               r"your (?:role|impact|mission)|in this role|the work|accountabilit(?:y|ies)|"
               r"you will|you'll|tasks)\b"),
        ("TM", r"\b(the team|our team|about the team|team overview|department|who you'?ll work with)\b"),
        ("CO", r"\b(about (?:us|the company|our company)|who we are|our (?:story|mission|values|culture|company)|"
               r"company (?:overview|description)|why us|life at|our vision"
               r"|about (?!the (?:role|position|job|opportunity|team)\b)\w+)\b"),
        ("WT", r"\b(location|schedule|shift|hours|work (?:type|arrangement|environment|setting|location)|"
               r"travel|employment type|job type|remote|hybrid|on-?site|start date|duration)\b"),
        ("OV", r"\b(overview|summary|position|the role|about the (?:role|position|job|opportunity)|"
               r"job description|description|purpose|the opportunity|introduction)\b"),
    )
)
_HEADING_SHAPE = re.compile(r"^[^.!?]{2,70}[:]?$")
_HEADING_WORDS = re.compile(r"[A-Za-z][A-Za-z'’&/-]*")


def _section_named(text: str) -> str | None:
    for code, pattern in _HEADING_SECTIONS:
        if pattern.search(text):
            return code
    return None


def heading_section(unit: str, *, bulleted: bool = False) -> str | None:
    """The section a heading opens, "HD" for an unrecognised heading, or None.

    A heading ends in a colon, is in capitals, or is a title-cased line that
    NAMES a section ("Key Responsibilities"). A title-cased line that names
    nothing ("Microsoft Excel", "Build things") is content, and so is anything
    that was a bullet: treating short bullets as headings both dropped them
    and reset the section context for the lines after them.
    """
    text = unit.strip().translate(_CURLY)
    if bulleted or not _HEADING_SHAPE.match(text) or len(text) > 70:
        return None
    words = _HEADING_WORDS.findall(text)
    if not words or len(words) > 9:
        return None
    named = _section_named(text.rstrip(":").strip())
    if text.endswith(":") or (text.isupper() and len(words) >= 2):
        return named or "HD"
    capitalised = sum(1 for w in words if w[0].isupper())
    if capitalised >= max(1, len(words) - 2) and named:
        return named
    return None


# ----------------------------------------------------------------- line wording
#: FORMULAS: fixed boilerplate sentences that describe no job's work. These may
#: override any section, including a role section.
_FORMULA = {
    "LG": re.compile(
        r"equal (?:employment )?opportunit|regardless of (?:their |your |an? )?(?:race|age|sex|gender|religion|color)"
        r"|without regard to|protected (?:veteran|class|characteristic|status)|affirmative action employer"
        r"|reasonable accommodations? (?:to|for) (?:qualified|individuals|applicants|employees)"
        r"|(?:need|require)s? (?:a |an )?(?:reasonable )?accommodation"
        r"|pay transparency nondiscrimination|know your rights|eeo(?:/aa)? (?:employer|statement)"
        r"|qualified applicants (?:with|will receive)|sexual orientation|national origin|genetic information"
        r"|veteran(?:s)? status|americans with disabilities act|participates? in e-?verify"
        r"|(?:is|are) an? (?:at[- ]will|equal)|fair chance (?:ordinance|act|law)"
        r"|reasonable accommodations? (?:may|will|can) be|pre-?employment (?:drug|background|screen|check)"
        r"|offers? (?:of employment )?(?:is|are) contingent|(?:federal |government )+contractor"
        r"|committed to (?:building |creating |fostering |providing )?(?:an? )?(?:diverse|inclusive|fair)"
        r"|(?:applicants|candidates|people) (?:from|of) all backgrounds",
        re.I),
    "PV": re.compile(
        r"privacy (?:notice|policy|statement)|personal (?:data|information) (?:we|will|is|you|that)"
        r"|\bccpa\b|\bgdpr\b|recruitment (?:fraud|scam)|(?:job|recruiting|offer) scams?"
        r"|never (?:ask|request)(?: you)? for (?:money|payment|personal|bank)"
        r"|cookie (?:policy|settings|preferences)",
        re.I),
}
#: TOPICS: boilerplate subjects that are also somebody's JOB (an HR coordinator
#: runs background checks; a fraud analyst finds fraud; a bakery has a cookie
#: crew). They label a line only OUTSIDE a role section.
_TOPIC = {
    "LG": re.compile(
        r"background (?:check|screen|investigation)s?\b|drug (?:test|screen)|at[- ]will\b"
        r"|export (?:control|administration)|\bitar\b|e-?verify|contractor\b.{0,40}(?:require|comply|obligat)|\bofccp\b"
        r"|section 503|\bvevraa\b|arrest (?:and|or) conviction|contingent upon|discriminat"
        r"|(?:does not|will not|unable to|cannot) (?:sponsor|provide sponsorship)|sponsorship"
        r"|accommodation",
        re.I),
    "PV": re.compile(r"fraudulent|phishing|data protection|personal (?:data|information)", re.I),
    "BN": re.compile(
        r"\b401\s?\(?k\)?|medical,? dental|dental,? (?:and |& )?vision|health,? dental|medical, vision"
        r"|paid time off|\bpto\b|paid (?:holidays|parental|vacation|sick)|parental leave"
        r"|tuition (?:reimbursement|assistance)|employee (?:assistance program|discount|stock purchase)"
        r"|life (?:and |& )?(?:ad&d )?insurance|disability insurance|\bhsa\b|\bfsa\b|wellness program"
        r"|retirement (?:plan|savings)|benefits? (?:package|include|offered|eligib|program|plan)"
        r"|(?:comprehensive|competitive|generous|full|great|robust|excellent) benefits"
        r"|we offer (?:a |an )?(?:comprehensive |competitive |generous |great |robust |excellent )?"
        r"(?:benefits|perks|package|health|medical|401)|perks include"
        r"|eligible (?:for|to participate in) (?:our |the )?(?:benefits|medical|health|401)"
        r"|employee benefits|benefits (?:start|begin)|health (?:insurance|benefits|coverage)",
        re.I),
    "AP": re.compile(
        r"how to apply|to apply,|apply (?:now|today|online|here)|submit (?:your|a) (?:resume|cv|application)"
        r"|interview process|next steps|application deadline|(?:posting|position) (?:will|may) (?:close|remain open)"
        r"|referral (?:bonus|program)|recruiter will|(?:selected|qualified|shortlisted) (?:candidates|applicants) will be"
        r"|only (?:shortlisted|selected) (?:candidates|applicants)|applications? (?:will be|are) (?:reviewed|accepted)"
        r"|thank you for (?:your )?interest|we look forward to (?:hearing|receiving)|click (?:apply|here)",
        re.I),
}
#: Weaker cues that let a heading-less boilerplate TAIL continue through a line.
_TAIL_CUE = {
    "BN": re.compile(r"insurance|holiday|vacation|discount|wellness|retirement|pension|leave\b|perk|benefit"
                     r"|reimburse|stipend|gym|childcare|life assurance|coverage|plan\b|program", re.I),
    "LG": re.compile(r"applicant|employ(?:er|ment)|law|regulat|accommodat|disabilit|status|polic|"
                     r"complian|eligib|verif|statement|equal|discriminat|right", re.I),
    "PV": re.compile(r"privacy|data|information|notice|fraud|scam|email|contact", re.I),
    "AP": re.compile(r"appl(?:y|icat)|interview|candidate|resume|recruit|contact|submit|position", re.I),
}
#: Reads like the work or a requirement of it.
_ROLE_WORDING = re.compile(
    r"\b(?:\d+\+?\s*(?:years?|yrs)|experience (?:with|in)|knowledge of|ability to|able to|proficien"
    r"|familiar(?:ity)? with|degree in|bachelor|master'?s|certif|licen[cs]e|responsible for|you will"
    r"|must (?:be|have)|required to|manage|develop|design|support|coordinate|maintain|perform|lead"
    r"|ensure|prepare|assist|provide|build|analy[sz]e|conduct|process|review|monitor|operate|lift"
    r"|stand|walk|communicat|pass(?:es)? an?|authori[sz]ed to work|requirements?|must|qualif\w*)\b",
    re.I)
_PAY = re.compile(
    r"(?:[$€£]\s?\d|\b\d[\d,.]*\s?(?:k|K)\b|\bsalary\b|pay range|base pay|hourly (?:rate|wage)|wage range"
    r"|per hour|/hr\b|compensation (?:range|package|for this role|will be)|annual(?:ized)? (?:base )?(?:salary|pay)"
    r"|starting pay|bonus|commission|equity|incentive (?:plan|program|pay))", re.I)
_PAY_RANGE = re.compile(
    r"(?:salary|pay|wage|compensation|hourly) (?:range|rate|band|scale)|base (?:salary|pay)", re.I)
_PAY_FIGURE = re.compile(r"[$€£]\s?\d|\b\d{2,3}[,.]?\d{3}\b|\b\d+(?:\.\d{2})?\s?(?:/hr|per hour|an hour)", re.I)
_TERMS = re.compile(
    r"\b(?:remote|hybrid|on-?site|in-office|in office|schedule|shift|full[- ]time|part[- ]time|travel"
    r"|relocation|work (?:location|from home|setting|arrangement)|hours per week|days per week)\b", re.I)


#: Past this, a unit is several topics run together rather than one sentence.
_MIXED_UNIT_CHARS = 350


@dataclass(frozen=True)
class Section:
    text: str
    code: str
    #: The section the line sits under (the last recognised heading's), even
    #: when the line itself is heading-shaped: "Bachelor's Degree" under
    #: "Requirements" looks like a title and is a requirement.
    under: str | None = None


def _match(table: dict[str, re.Pattern[str]], unit: str) -> str | None:
    for code, pattern in table.items():
        if pattern.search(unit):
            return code
    return None


@lru_cache(maxsize=64)
def sections(description: str) -> tuple[Section, ...]:
    """Every unit of the posting with its section code."""
    out: list[Section] = []
    raw = _raw_units(description)
    lines = [unit for unit, _ in raw]
    current: str | None = None  # section opened by the last heading
    tail: str | None = None     # boilerplate run with no heading of its own
    for index, (unit, bulleted) in enumerate(raw):
        opened = heading_section(unit, bulleted=bulleted)
        if opened is not None:
            # An UNRECOGNISED heading ("Grade", "Talent referral scheme")
            # changes nothing: it is usually a sub-heading of whatever section
            # it sits in, and resetting here let the rest of a benefits or
            # legal tail through as unheaded prose.
            out.append(Section(unit, "HD", current if opened == "HD" else opened))
            if opened != "HD":
                current = opened
                tail = opened if opened in BOILER else None
            else:
                current = None
            continue
        late = index >= len(lines) * 0.5
        in_role = current in ROLE
        role_like = bool(_ROLE_WORDING.search(unit))
        formula = _match(_FORMULA, unit)
        # Inside a role section the duty wording is the shield: an HR
        # coordinator's "conduct background checks" stays a duty. Outside one,
        # a boilerplate topic labels the line whatever its verbs.
        topic = _match(_TOPIC, unit) if not (in_role and role_like) else None
        if topic == "LG" and current is None and not late and role_like:
            topic = None  # unheaded, early, and reads like work: keep it
        explicit_pay = bool(_PAY_FIGURE.search(unit)) or bool(_PAY_RANGE.search(unit))
        has_pay = explicit_pay or (bool(_PAY.search(unit)) and len(unit) < 240 and topic != "BN")
        if has_pay and formula != "LG" and not (in_role and role_like):
            code = "PY"
        elif formula:
            code = formula
            tail = formula if late else tail
        elif topic:
            code = topic
            tail = topic if late else tail
        elif tail and _TAIL_CUE[tail].search(unit) and not role_like:
            code = tail
        elif current is not None:
            code = current
            tail = None if current not in BOILER else tail
        elif _TERMS.search(unit) and len(unit) < 160:
            code = "WT"
        else:
            code = "OV"  # unheaded prose: keep it; dropping role text is the costly error
        if code in BOILER and len(unit) > _MIXED_UNIT_CHARS and len(_ROLE_WORDING.findall(unit)) >= 2:
            # A FLATTENED posting (no line breaks, no full stops) arrives as one
            # giant unit holding duties, requirements and the EEO line together.
            # One boilerplate phrase must not take the whole role down with it.
            code = "OV"
        out.append(Section(unit, code, current))
    return tuple(out)


def role_text(description: str, *, drop: frozenset[str] = BOILER, headings: bool = True) -> str:
    """The posting with boilerplate removed, its line structure kept.

    A heading is kept only if something under it survives, so a dropped
    "Benefits" section does not leave its title behind.
    """
    kept: list[str] = []
    pending_heading: str | None = None
    for section in sections(description):
        if section.code == "HD":
            pending_heading = section.text if headings else None
            continue
        if section.code in drop:
            pending_heading = None
            continue
        if pending_heading:
            kept.append(pending_heading)
            pending_heading = None
        kept.append(section.text)
    return "\n".join(kept)


def clean_for_llm(description: str) -> str:
    """The posting for a model to read: boilerplate gone, structure kept.

    Used where a model reads the JD (tailoring, revision, fit, interview prep)
    and not where it is embedded: company and mission text is kept here, and
    retrieval has not been measured on any stripped text.

    Falls back to the posting as written when NO role text survives - the
    sign of a format the extractor misread. Not a share-of-text threshold: a
    posting that is mostly benefits and EEO text should lose most of itself.
    """
    text = (description or "").strip()
    if not text:
        return ""
    if not any(section.code in ROLE for section in sections(text)):
        return "\n".join(line.strip() for line in text.splitlines() if line.strip())
    return role_text(text)
