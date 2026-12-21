

from __future__ import annotations

import html
import re
from functools import lru_cache
from typing import Any


_MARKDOWN_ESCAPE_RE = re.compile(r"\\([-_*.()\[\]'\"+])")
_UNICODE_SPACE_RE = re.compile(r"[\u00a0\u2007\u2009\u202f\u2028\u2029]")


def normalize_jd_text(text: str) -> str:

    if not text:
        return ""
    text = html.unescape(text)
    text = _UNICODE_SPACE_RE.sub(" ", text)
    text = _MARKDOWN_ESCAPE_RE.sub(r"\1", text)
    return text


_SEGMENT_SPLIT_RE = re.compile(r"(?<=[.!?;:])(?<![A-Z][.!?;:])\s+|[\n\r]+|[•·‣▪]")

_BOILERPLATE_RE = re.compile(
    r"equal (?:employment )?opportunit|without regard to|reasonable accommodation"
    r"|discriminat|protected veteran|e-?verify|affirmative action"
    r"|background (?:check|screen)|drug (?:test|screen)|pay transparency"
    r"|benefit(?:s)? (?:package|include|offering|program|eligib)"
    r"|eligible for (?:benefits|equity|bonus|incentive|medical)"
    r"|401\(?k\)?|health insurance|dental|vision (?:insurance|coverage)|paid time off"
    r"|\bpto\b|stipend|reimbursement|tuition|wellness|commuter"
    r"|interview (?:process|stage|panel|loop)|onboarding|recruiter"
    r"|total (?:rewards|compensation)|salary range|compensation range|pay range"
    r"|export (?:control|laws|regulations|license)|itar\b",
    re.I,
)

_ROLE_SUBJECT_RE = re.compile(
    r"\b(?:this|the)\s+(?:\w+\s+){0,2}?"
    r"(?:role|position|job|opportunity|opening|posting|vacancy|assignment|engagement)\b"
    r"|\bthis\s+is\s+(?:an?|our)\b"
    r"|\bwe(?:'re|’re| are)\s+(?:currently\s+)?(?:hiring|seeking|looking for|recruiting)\b"
    r"|\bwe\s+are\s+(?:now\s+)?(?:accepting|offering)\b"
    r"|\byou(?:'ll|’ll| will)\s+(?:be\s+)?(?:work|based|join|report|operat)"
    r"|\bthe\s+(?:successful\s+|ideal\s+)?candidate\b"
    r"|\b(?:role|position|job)\s+(?:is|will be|requires|offers)\b"
    r"|\bwork(?:place)?\s+(?:location|arrangement|model|setting|type)\b",
    re.I,
)


@lru_cache(maxsize=8)
def _segments(text: str) -> tuple[str, ...]:

    return tuple(
        seg
        for raw in _SEGMENT_SPLIT_RE.split(text)
        if (seg := (raw or "").strip()) and not _BOILERPLATE_RE.search(seg)
    )


def _is_role_predicated(segment: str) -> bool:
    return bool(_ROLE_SUBJECT_RE.search(segment))


_LABELLED_FIELD_RE = re.compile(
    r"(?:^|\n|\||\*\*)\s*\**\s*"
    r"(?P<label>job type|employment type|employment status|job status|position type|role type"
    r"|work type|type of employment|worker type|time type|job schedule|work schedule|schedule"
    r"|work arrangement|work model|workplace type|work location type|location type|work setting"
    r"|remote status|visa sponsorship(?: available)?|sponsorship)"
    r"\s*\**\s*[:：]\s*\**\s*(?P<value>[^\n|*]{1,60})",
    re.I,
)


@lru_cache(maxsize=8)
def _labelled_fields(text: str) -> tuple[tuple[str, str], ...]:
    return tuple(
        (m.group("label").strip().lower(), m.group("value").strip().lower())
        for m in _LABELLED_FIELD_RE.finditer(text)
    )


CERTAINTY_BY_TIER = {1: "stated", 2: "stated", 3: "stated", 4: "inferred", 5: "assumed"}


def _resolve(evidence: list[tuple[int, str]]) -> tuple[str, str]:

    if not evidence:
        return "", ""
    best = min(tier for tier, _ in evidence)
    verdicts = {verdict for tier, verdict in evidence if tier == best}
    if len(verdicts) != 1:
        return "", ""
    return verdicts.pop(), CERTAINTY_BY_TIER.get(best, "assumed")


_WRITTEN_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "twenty-one": 21, "twenty-two": 22, "twenty-three": 23, "twenty-four": 24,
    "twenty-five": 25, "twenty-six": 26, "twenty-seven": 27, "twenty-eight": 28,
    "twenty-nine": 29, "thirty": 30,
}
_NUMBER_WORD_PATTERN = "|".join(sorted(map(re.escape, _WRITTEN_NUMBERS), key=len, reverse=True))
_NUMBER_PATTERN = rf"(?:\d{{1,2}}|{_NUMBER_WORD_PATTERN})"
_YEARS_RE = re.compile(
    rf"\b(?P<low>{_NUMBER_PATTERN})"
    rf"(?:\s*\(\s*{_NUMBER_PATTERN}\s*\))?"
    rf"(?:\s*(?:-|–|—|to)\s*{_NUMBER_PATTERN}(?:\s*\+)?)?"
    r"\s*(?:\+|plus\b|or\s+more\b)?\s*"
    r"(?:years?|yrs?)\b(?:['’])?",
    re.I,
)
_YEARS_EXPERIENCE_CONTEXT_RE = re.compile(
    r"\b(experience|exp\.?|expertise|background|track record|tenure)\b", re.I
)
_YEARS_ACTIVITY_AFTER_RE = re.compile(
    r"^\s*(?:of\s+)?(?:relevant\s+|professional\s+|progressive(?:ly responsible)?\s+|"
    r"hands[- ]on\s+|direct\s+|practical\s+|demonstrated\s+|industry\s+)*"
    r"(?:working|developing|designing|building|managing|leading|using|supporting|delivering|"
    r"implementing|performing|administering|programming|engineering|in\b|with\b|as\b)",
    re.I,
)
_YEARS_REQUIREMENT_CONTEXT_RE = re.compile(
    r"\b(minimum(?: of)?|at least|no less than|required|requires?|must have|need(?:ed)?|"
    r"qualifications?|you (?:have|bring)|candidate (?:has|must have))\b",
    re.I,
)
_YEARS_PREFERRED_RE = re.compile(
    r"\b(preferred|ideally|desired|desirable|nice to have|an asset|would be (?:an )?asset|bonus)\b",
    re.I,
)
_YEARS_HARD_MODIFIER_RE = re.compile(
    r"\b(minimum(?: of)?|at least|no less than|required|requires?|must have|need(?:ed)?)\b", re.I
)
_YEARS_ANTI_TRAILING_RE = re.compile(
    r"\b(age|old|older|ago|warranty|guarantee|anniversary|in business|history|degree|program|contract)\b",
    re.I,
)
_YEARS_ANTI_LEADING_RE = re.compile(
    r"\b(last|past|next|previous|within|founded|established|operating for|in business for)\s*$",
    re.I,
)


def _number_value(token: str) -> int:
    normalized = re.sub(r"\s+", "-", token.strip().lower())
    return int(normalized) if normalized.isdigit() else _WRITTEN_NUMBERS[normalized]


def _local_clause(text: str, start: int, end: int, radius: int = 120) -> tuple[str, str, str]:

    left = max(text.rfind(mark, max(0, start - radius), start) for mark in ("\n", ".", ";", "•"))
    left = max(left + 1, start - radius, 0)
    right_candidates = [pos for mark in ("\n", ".", ";", "•") if (pos := text.find(mark, end, end + radius)) >= 0]
    right = min(right_candidates) if right_candidates else min(len(text), end + radius)
    return text[left:start], text[end:right], text[left:right]


def _modifier_distance(pattern: re.Pattern[str], before: str, after: str) -> int | None:

    before = re.split(r"[,/]", before)[-1][-80:]
    after = re.split(r"[,/]", after)[0][:80]
    joined = f"{before}\0{after}"
    pivot = len(before)
    distances = []
    for match in pattern.finditer(joined):
        if match.end() <= pivot:
            distances.append(pivot - match.end())
        elif match.start() > pivot:
            distances.append(match.start() - pivot - 1)
        else:
            distances.append(0)
    return min(distances) if distances else None


def _required_years(text: str) -> int | None:

    text = re.sub(r"\b(yrs?|exp)\.\s*", r"\1 ", text, flags=re.I)
    required: list[int] = []
    preferred: list[int] = []
    for match in _YEARS_RE.finditer(text):
        before, after, clause = _local_clause(text, match.start(), match.end())
        if _YEARS_ANTI_TRAILING_RE.search(after[:35]) or _YEARS_ANTI_LEADING_RE.search(before[-35:]):
            continue
        if _EQUIVALENT_EXPERIENCE_RE.search(clause):
            continue
        has_context = bool(
            _YEARS_EXPERIENCE_CONTEXT_RE.search(clause)
            or _YEARS_ACTIVITY_AFTER_RE.search(after[:70])
            or _YEARS_REQUIREMENT_CONTEXT_RE.search(clause)
        )
        if not has_context:
            continue
        value = _number_value(match.group("low"))
        if not 0 < value <= 30:
            continue
        preferred_distance = _modifier_distance(_YEARS_PREFERRED_RE, before, after)
        hard_distance = _modifier_distance(_YEARS_HARD_MODIFIER_RE, before, after)
        if preferred_distance is not None and (hard_distance is None or preferred_distance < hard_distance):
            preferred.append(value)
        else:
            required.append(value)
    return max(required) if required else None


_EDUCATION_LEVELS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("high_school", re.compile(
        r"\b(high[- ]school (?:diploma|education|graduate|equivalen\w+)|hs diploma|\bged\b"
        r"|secondary school (?:diploma|certificate|education))\b", re.I)),
    ("associate", re.compile(r"\bassociate'?s?\s+degree\b|\ba\.?a\.?s\.?\s+degree\b", re.I)),
    ("bachelor", re.compile(
        r"\b(bachelor|b\.?sc\b|b\.s\.|b\.a\.|undergraduate degree|baccalaureate"
        r"|(?:4|four)[- ]year degree)", re.I)),
    ("master", re.compile(
        r"\b(master'?s\b|master of (?:science|arts|business|engineering|education|laws?"
        r"|public \w+|social work|fine arts)|mba\b|m\.?sc\b|m\.s\.|m\.b\.a\.)", re.I)),
    ("phd", re.compile(r"\b(ph\.?d|doctoral|doctorate)\b", re.I)),
)
_EQUIVALENT_EXPERIENCE_RE = re.compile(
    r"\bor (?:an? )?equivalent(?: \w+){0,2} (?:experience|combination|training)\b"
    r"|\bin lieu of (?:a |an )?(?:degree|bachelor|diploma|education)"
    r"|\bor work equivalent\b"
    r"|\bor equivalent (?:work )?experience\b"
    r"|\bequivalent combination of\b"
    r"|\b(?:degree|diploma)[^.]{0,40}\bor relevant experience\b",
    re.I,
)

# A section heading, not an inline hedge. Everything from one of these to the
# next heading is a wish list; a degree named only there is not a floor.
_PREFERRED_SECTION_RE = re.compile(
    r"(?:^|\n)[^\S\n]*\**[^\n]{0,40}?\b(?:preferred|desired|nice[- ]to[- ]have|bonus|"
    r"additional|a plus|good[- ]to[- ]have)\b[^\n]{0,30}?"
    r"(?:qualifications?|skills?|requirements?|experience|attributes?)\**[^\S\n]*:?[^\S\n]*(?=\n|$)",
    re.I,
)
_SECTION_HEADING_RE = re.compile(
    r"(?:^|\n)[^\S\n]*\**[^\n]{0,60}?\b(?:qualifications?|requirements?|responsibilities|"
    r"about (?:you|us|the)|what you|who you|benefits?|compensation|skills?|experience)\b"
    r"[^\n]{0,20}?\**[^\S\n]*:?[^\S\n]*(?=\n|$)",
    re.I,
)


def _without_preferred_sections(text: str) -> str:

    spans: list[tuple[int, int]] = []
    for match in _PREFERRED_SECTION_RE.finditer(text):
        end = len(text)
        for nxt in _SECTION_HEADING_RE.finditer(text, match.end()):
            if not _PREFERRED_SECTION_RE.match(text, nxt.start()):
                end = nxt.start()
                break
        spans.append((match.start(), end))
    if not spans:
        return text
    kept, cursor = [], 0
    for start, end in spans:
        kept.append(text[cursor:start])
        cursor = max(cursor, end)
    kept.append(text[cursor:])
    return "".join(kept)


def _education(text: str) -> tuple[str, bool]:

    required_text = _without_preferred_sections(text)
    floor = ""
    for level, pattern in _EDUCATION_LEVELS:
        if pattern.search(required_text):
            floor = level
            break
    return floor, bool(floor and _EQUIVALENT_EXPERIENCE_RE.search(text))


_NOT_REMOTE_RE = re.compile(
    r"\b(not? (?:a |be |eligible for )?remote|on-?site only|100% on-?site|fully on-?site|"
    r"no (?:remote|work[- ]from[- ]home))\b", re.I
)
_NOT_REMOTE_CARVE_OUT_RE = re.compile(
    r"\bnot eligible for remote\b[^.]{0,40}?\b(?:in|for|within|from|outside)\s+"
    r"(?:the\s+)?(?-i:[A-Z])",
    re.I,
)
_LI_TAG_RE = re.compile(r"#LI[-_ ]?(?P<mode>Remote|Hybrid|On-?site)\b", re.I)
_HYBRID_WORK_RE = re.compile(
    r"\bhybrid\s+(?:work(?:ing|place)?|schedule|model|role|position|job|arrangement|setup|"
    r"set-up|environment|policy|approach to work|capacity|basis|office|remote|onsite|on-site|"
    r"opportunity|status|format|structure|team|culture|employee|worker|days?)\b"
    r"|\b(?:work(?:ing|place)?|schedule|role|position|job|arrangement|setup|set-up|employment|"
    r"office|model|policy|environment|format)\s*:?\s*(?:is\s+|will be\s+|type:?\s*)?hybrid\b"
    r"|\bhybrid\s*[-–—/(]\s*(?:\d|remote|onsite|on-site|office)"
    r"|\b(?:\d+\s*days?[^.]{0,30}|partially |fully |primarily )hybrid\b"
    r"|\bhybrid\b[^.]{0,25}\b(?:days? (?:per|a) week|in[- ]office|in the office|onsite|on-site)\b",
    re.I,
)
_REMOTE_RE = re.compile(
    r"\b(fully remote|100% remote|remote[- ]first|work[- ]from[- ]home|wfh|remote)\b", re.I
)
_ONSITE_RE = re.compile(r"\b(on-?site|in[- ]office|in[- ]person|in the office)\b", re.I)

_REMOTE_NOUN_RE = re.compile(
    r"\bremote(?:ly)?\s+(?:monitoring|sensing|access|support tools?|desktop|device|site|sites|"
    r"location|locations|area|areas|island|region|village|camp|terrain|controlled|operated|"
    r"piloted|diagnostics|telemetry|patient monitoring)\b"
    r"|\b(?:austere|rugged|harsh)[^.]{0,20}remote\b|\bremote[^.]{0,12}\b(?:austere|rugged|harsh)\b",
    re.I,
)
_ONSITE_NOUN_RE = re.compile(
    r"\b(?:on-?site|in[- ]person)\s+(?:gym|fitness|parking|cafeteria|café|cafe|meals?|childcare|"
    r"clinic|amenities|perks?|dining|snacks?|laundry|barista|interview|interviews|assessment|"
    r"training day|orientation|events?|meetups?)\b"
    r"|\b(?:interview|onboarding|orientation|assessment)[^.]{0,25}\b(?:on-?site|in[- ]person)\b",
    re.I,
)

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")
_DAYS_COUNT_RE = re.compile(
    r"\b(?P<low>\d)\s*(?:\+|(?:-|–|—|to)\s*(?P<high>\d))?\s*days?\b[^.]{0,40}?"
    r"\b(?:in[- ](?:the )?office|on-?site|in[- ]person|onsite|in office)\b"
    r"|\b(?:in[- ](?:the )?office|on-?site|in[- ]person|onsite|in office)\b[^.]{0,40}?"
    r"\b(?P<low2>\d)\s*(?:\+|(?:-|–|—|to)\s*(?P<high2>\d))?\s*days?\b",
    re.I,
)


def _days_onsite(segment: str) -> int | None:

    match = _DAYS_COUNT_RE.search(segment)
    if match:
        return int(match.group("low") or match.group("low2"))
    if _ONSITE_RE.search(segment):
        named = sum(1 for day in _WEEKDAYS if re.search(rf"\b{day}s?\b", segment, re.I))
        if named >= 2:
            return named
    return None


def _arrangement_of(segment: str) -> str:

    days = _days_onsite(segment)
    if days is not None:
        return "onsite" if days >= 5 else "hybrid"
    if _NOT_REMOTE_RE.search(segment) and not _NOT_REMOTE_CARVE_OUT_RE.search(segment):
        return "onsite"
    if _HYBRID_WORK_RE.search(segment):
        return "hybrid"
    remote = bool(_REMOTE_RE.search(segment)) and bool(
        _REMOTE_RE.search(_REMOTE_NOUN_RE.sub(" ", segment)))
    onsite = bool(_ONSITE_RE.search(segment)) and bool(
        _ONSITE_RE.search(_ONSITE_NOUN_RE.sub(" ", segment)))
    if remote and not onsite:
        return "remote"
    if onsite and not remote:
        return "onsite"
    return ""


_LABELLED_ARRANGEMENT_LABELS = frozenset({
    "work arrangement", "work model", "workplace type", "work location type",
    "location type", "work setting", "remote status", "job type", "work type",
    "position type", "role type", "location", "work location", "job location",
})
_TITLE_ARRANGEMENT_RE = re.compile(
    r"\b(?P<remote>remote|wfh|work from home)\b|\b(?P<hybrid>hybrid)\b"
    r"|\b(?P<onsite>on-?site|in[- ]office)\b",
    re.I,
)
_UNAMBIGUOUS_REMOTE_RE = re.compile(
    r"\b(?:fully remote|100% remote|remote[- ]first|remote[- ]only|work[- ]from[- ]home|"
    r"remote (?:position|role|job|opportunity|work environment))\b",
    re.I,
)
_UNAMBIGUOUS_ONSITE_RE = re.compile(
    r"\b(?:on-?site|in[- ](?:the )?office|in[- ]person)\b[^.]{0,25}?"
    r"\b(?:office|location|facility|campus|site|store|clinic|plant|warehouse|"
    r"headquarters|hq|branch|lab)\b"
    r"|\b(?:fully|100%|entirely|strictly|completely|primarily)\s+"
    r"(?:on-?site|in[- ]office|in[- ]person)\b"
    r"|\bon-?site only\b|\bwork(?:ing|s)? on-?site\b"
    r"|\bon-?site (?:position|role|job|work|employment)\b",
    re.I,
)


def _work_arrangement(text: str, location: str, title: str = "") -> tuple[str, str]:

    evidence: list[tuple[int, str]] = []

    for label, value in _labelled_fields(text):
        if label in _LABELLED_ARRANGEMENT_LABELS and (verdict := _arrangement_of(f"{label}: {value}")):
            evidence.append((1, verdict))

    for match in _LI_TAG_RE.finditer(text):
        mode = match.group("mode").lower().replace("-", "")
        evidence.append((2, "onsite" if mode == "onsite" else mode))

    if match := _TITLE_ARRANGEMENT_RE.search(title or ""):
        evidence.append((2, "remote" if match.group("remote") else
                            "hybrid" if match.group("hybrid") else "onsite"))

    fallbacks: list[tuple[int, str]] = []
    for segment in _segments(text):
        verdict = _arrangement_of(segment)
        if not verdict:
            continue
        if _is_role_predicated(segment):
            evidence.append((3, verdict))
        elif (_days_onsite(segment) is not None
              or _HYBRID_WORK_RE.search(segment)
              or _UNAMBIGUOUS_REMOTE_RE.search(segment)
              or _UNAMBIGUOUS_ONSITE_RE.search(_ONSITE_NOUN_RE.sub(" ", segment))):
            fallbacks.append((4, verdict))
    evidence.extend(fallbacks)

    place = (location or "").lower()
    if "hybrid" in place:
        evidence.append((5, "hybrid"))
    elif "remote" in place or "wfh" in place:
        evidence.append((5, "remote"))
    elif re.search(r"\bon-?site|in[- ]office\b", place):
        evidence.append((5, "onsite"))

    return _resolve(evidence)


_TITLE_INTERNSHIP_RE = re.compile(r"\b(intern|interns|internship|internships|co-?op)\b", re.I)
_DESC_INTERNSHIP_RE = re.compile(
    r"\b(?:this (?:is|role is|position is) (?:an? )?(?:paid |summer |winter |fall |spring )?"
    r"(?:internship|co-?op)"
    r"|(?:paid |summer |winter |fall |spring |\d{4} )?(?:internship|co-?op) (?:program|programme|"
    r"position|role|opportunity|cohort)"
    r"|(?:apply|applying) (?:for|to) (?:our |the )?(?:internship|co-?op)"
    r"|(?:must (?:currently )?be |currently )enrolled (?:in|at|as)"
    r"|rising (?:junior|senior|sophomore)"
    r"|(?:must be|are) (?:a |an )?current(?:ly)? (?:enrolled )?student)\b",
    re.I,
)
_INTERNSHIP_NEGATION_RE = re.compile(
    r"\b(?:not an? (?:internship|co-?op)|non-\s?internship|excluding internships?|"
    r"(?:outside|apart from|other than) internships?|internships? (?:are |is )?not\b|"
    r"(?:internships?|co-?ops?)[^.]{0,40}\b(?:qualif|count|welcome|applicable|apply|accepted|"
    r"acceptable|considered|included)"
    r"|(?:excluding|including|whether) [^.]{0,30}internships?)",
    re.I,
)
_CONTRACT_RE = re.compile(
    r"\b(contract (?:position|role|basis|term|opportunity|assignment|engagement)|"
    r"fixed[- ]term|temporary (?:position|role|assignment)|"
    r"\d+[- ](?:month|week|year) contract|contract[- ]to[- ]hire)\b",
    re.I,
)
_CONTRACTOR_ROLE_RE = re.compile(
    # A bare "a contractor" is not enough either — "hiring and overseeing a
    # marketing contractor" is the reader's job description, not their status.
    r"\b(?:as|is|are|be(?:ing)?)\s+(?:an?\s+)?(?:independent\s+|\w+\s+)?contractor\b"
    r"|\bcontractor\s+(?:position|role|opportunity|engagement|status)\b"
    r"|\bw-?2 contractor\b|\b1099\b",
    re.I,
)
_PART_TIME_RE = re.compile(r"\bpart[- ]?time\b", re.I)
_FULL_TIME_RE = re.compile(r"\bfull[- ]?time\b", re.I)
_EMPLOYEE_CLASS_RE = re.compile(
    r"\b(?:full|part)[- ]?time\s+(?:employees?|associates?|staff|workers?|colleagues?|"
    r"team members?|offers?|hires?|equivalent|positions are|roles are)\b"
    r"|\bbenefits? for (?:full|part)[- ]?time\b"
    r"|\b(?:full|part)[- ]?time\b[^.]{0,20}\bare eligible\b",
    re.I,
)
_TITLE_TYPE_RE = re.compile(
    r"\b(?P<part>part[- ]?time)\b|\b(?P<full>full[- ]?time)\b"
    r"|\b(?P<contract>contract|contractor|temporary|temp|fixed[- ]term)\b",
    re.I,
)


def _is_internship(text: str, title: str) -> bool:

    if _TITLE_INTERNSHIP_RE.search(title or ""):
        return True
    stripped = _INTERNSHIP_NEGATION_RE.sub(" ", text or "")
    return bool(_DESC_INTERNSHIP_RE.search(stripped))


def _employment_type_of(segment: str) -> str:

    part, full = bool(_PART_TIME_RE.search(segment)), bool(_FULL_TIME_RE.search(segment))
    if _CONTRACT_RE.search(segment) or _CONTRACTOR_ROLE_RE.search(segment):
        return "contract"
    if not (part or full):
        return ""
    # Only now is the substitution worth its cost — see _arrangement_of.
    role_text = _EMPLOYEE_CLASS_RE.sub(" ", segment)
    part, full = bool(_PART_TIME_RE.search(role_text)), bool(_FULL_TIME_RE.search(role_text))
    if part and not full:
        return "part_time"
    if full and not part:
        return "full_time"
    return ""


_LABELLED_TYPE_LABELS = frozenset({
    "job type", "employment type", "employment status", "job status", "position type",
    "work type", "type of employment", "worker type", "time type", "job schedule",
    "work schedule", "schedule", "role type",
})


# ---------------------------------------------------------------------------
# job type: TWO axes, because a job has two
#
# `employment_type` conflates a time commitment with an engagement nature, and
# they are independent. "Software Engineer Intern - Berlin" is a FULL-TIME
# INTERNSHIP; "Post-Doctoral Researcher (2 year Fixed-Term)" is a FULL-TIME
# CONTRACT. One enum can hold only one of those, so whichever it holds, the
# other is lost and any comparison against a source that chose differently
# records a disagreement that is not an error.
#
# Measured against 2,444 postings where the employer picked the type from the
# ATS's own list: 76 of the 85 disagreements were exactly this collision —
# our text said `internship`/`contract`, the employer's field said
# `full_time`, and both were right. Score the time axis on its own and the
# same extractor is at 234/242 = 96.7%.
#
# So the axes are extracted separately. `employment_type` is retained,
# unchanged, as the union the existing filters and stored rows already use.
# ---------------------------------------------------------------------------

_NATURE_CONTRACT_RE = re.compile(
    r"\b(?:contract (?:position|role|basis|term|opportunity|assignment|engagement)"
    r"|fixed[- ]term|temporary (?:position|role|assignment)"
    r"|\d+[- ](?:month|week|year) contract|contract[- ]to[- ]hire|\bsecondment\b"
    r"|maternity cover|parental leave cover|interim (?:position|role))\b",
    re.I,
)
_NATURE_PERMANENT_RE = re.compile(r"\b(?:permanent|regular (?:full|part)[- ]?time|indefinite)\b", re.I)
_TITLE_NATURE_RE = re.compile(
    r"\b(?P<internship>intern|interns|internship|co-?op)\b"
    r"|\b(?P<contract>contract|contractor|temporary|temp|fixed[- ]term|secondment)\b"
    r"|\b(?P<permanent>permanent)\b",
    re.I,
)


def _engagement_nature(text: str, title: str) -> tuple[str, str]:

    if _is_internship(text or "", title or ""):
        return "internship", "stated"

    evidence: list[tuple[int, str]] = []
    for label, value in _labelled_fields(text):
        if label not in _LABELLED_TYPE_LABELS:
            continue
        if _NATURE_CONTRACT_RE.search(value) or re.search(r"\bcontract\b|\btemporary\b", value, re.I):
            evidence.append((1, "contract"))
        elif _NATURE_PERMANENT_RE.search(value):
            evidence.append((1, "permanent"))

    if match := _TITLE_NATURE_RE.search(title or ""):
        if match.group("contract"):
            evidence.append((2, "contract"))
        elif match.group("permanent"):
            evidence.append((2, "permanent"))

    fallbacks: list[tuple[int, str]] = []
    for segment in _segments(text):
        verdict = ""
        if _NATURE_CONTRACT_RE.search(segment) or _CONTRACTOR_ROLE_RE.search(segment):
            verdict = "contract"
        elif _NATURE_PERMANENT_RE.search(segment):
            verdict = "permanent"
        if not verdict:
            continue
        (evidence if _is_role_predicated(segment) else fallbacks).append(
            (3 if _is_role_predicated(segment) else 4, verdict)
        )
    evidence.extend(fallbacks)
    return _resolve(evidence)


def _employment_time(text: str, title: str) -> tuple[str, str]:

    evidence: list[tuple[int, str]] = []
    for label, value in _labelled_fields(text):
        if label in _LABELLED_TYPE_LABELS:
            verdict = _time_axis_of(value)
            if verdict:
                evidence.append((1, verdict))

    if match := _TITLE_TYPE_RE.search(title or ""):
        if match.group("part"):
            evidence.append((2, "part_time"))
        elif match.group("full"):
            evidence.append((2, "full_time"))

    fallbacks: list[tuple[int, str]] = []
    for segment in _segments(text):
        verdict = _time_axis_of(segment)
        if not verdict:
            continue
        (evidence if _is_role_predicated(segment) else fallbacks).append(
            (3 if _is_role_predicated(segment) else 4, verdict)
        )
    evidence.extend(fallbacks)

    if not evidence and not fallbacks:
        part, full = bool(_PART_TIME_RE.search(text)), bool(_FULL_TIME_RE.search(text))
        if full and not part:
            fallbacks.append((5, "full_time"))
        elif part and not full:
            fallbacks.append((5, "part_time"))
        evidence.extend(fallbacks)
    return _resolve(evidence)


def _time_axis_of(segment: str) -> str:

    part, full = bool(_PART_TIME_RE.search(segment)), bool(_FULL_TIME_RE.search(segment))
    if not (part or full):
        return ""
    role_text = _EMPLOYEE_CLASS_RE.sub(" ", segment)
    part, full = bool(_PART_TIME_RE.search(role_text)), bool(_FULL_TIME_RE.search(role_text))
    if part and not full:
        return "part_time"
    if full and not part:
        return "full_time"
    return ""


def _employment_type(text: str, title: str) -> tuple[str, str]:

    if _is_internship(text or "", title or ""):
        # Title-declared, so as stated as anything gets.
        return "internship", "stated"

    evidence: list[tuple[int, str]] = []
    for label, value in _labelled_fields(text):
        if label in _LABELLED_TYPE_LABELS and (verdict := _employment_type_of(value)):
            evidence.append((1, verdict))

    # The title is a deliberate claim about the job, not prose around it, and
    # employers append "(Part-Time)" precisely so it cannot be missed.
    if match := _TITLE_TYPE_RE.search(title or ""):
        if match.group("part"):
            evidence.append((2, "part_time"))
        elif match.group("full"):
            evidence.append((2, "full_time"))
        else:
            evidence.append((2, "contract"))

    fallbacks: list[tuple[int, str]] = []
    for segment in _segments(text):
        verdict = _employment_type_of(segment)
        if not verdict:
            continue
        if _is_role_predicated(segment):
            evidence.append((3, verdict))
        else:
            fallbacks.append((4, verdict))

    if not evidence and not fallbacks and not (
        _CONTRACT_RE.search(text) or _CONTRACTOR_ROLE_RE.search(text)
    ):
        part = bool(_PART_TIME_RE.search(text))
        full = bool(_FULL_TIME_RE.search(text))
        if full and not part:
            fallbacks.append((5, "full_time"))
        elif part and not full:
            fallbacks.append((5, "part_time"))
    evidence.extend(fallbacks)

    return _resolve(evidence)


#: PUBLIC TRUST NEEDS A CLEARANCE NOUN BESIDE IT, and the other four terms do
#: not. "Security clearance", "top secret" and "ts/sci" cannot mean anything
#: else; "public trust" is an ordinary English phrase that happens to name a US
#: suitability level. GitLab's Forward Deployed Engineer posting — which uses
#: the word "clearance" zero times — was reported as requiring one out of
#: "…when adoption, retention, executive confidence, or public trust is
#: materially at risk." One of the four clearance rows in a 276-posting sample
#: was invented this way, and no row on the match report turns a qualified
#: candidate away faster than a clearance they do not have.
_CLEARANCE_RE = re.compile(
    r"\b(security clearance|top secret|ts/sci|secret clearance"
    r"|public trust\s+(?:clearance|position|level|determination|investigation|"
    r"eligibility|suitability|background)"
    r"|(?:clearance|cleared)[^.\n]{0,40}?public trust)\b",
    re.I,
)
_CLEARANCE_OBTAINABLE_RE = re.compile(
    r"\b(?:eligible (?:to|for) obtain|eligibility to obtain|abilit(?:y|ies) to obtain|"
    r"able to obtain|willing(?:ness)? to obtain|obtain and maintain|"
    r"(?:must be |be )?eligible for (?:a|an|us|u\.s\.)|qualify for (?:a|an))\b",
    re.I,
)
_CLEARANCE_ACTIVE_RE = re.compile(
    r"\b(?:active|current(?:ly)?|existing|must (?:possess|hold|have)|possess(?:es)?|hold(?:s)?|"
    r"in possession of)\b",
    re.I,
)


def _clearance(text: str) -> str:

    statuses: list[str] = []
    for match in _CLEARANCE_RE.finditer(text):
        clause = text[max(0, match.start() - 160) : match.end() + 160]
        if _CLEARANCE_OBTAINABLE_RE.search(clause):
            statuses.append("obtainable")
        elif _CLEARANCE_ACTIVE_RE.search(clause):
            statuses.append("active")
        else:
            statuses.append("required")
    if not statuses:
        return ""
    for level in ("obtainable", "active", "required"):
        if level in statuses:
            return level
    return ""


_SPONSOR_RE = re.compile(r"\bsponsor(?:ship|ing|ed|s)?\b", re.I)
_SPONSOR_NEGATION_RE = re.compile(
    r"\b(?:no|not|n't|never|without|unable|cannot|prohibited|ineligible|unavailable|"
    r"excluded|preclude[sd]?|restrict(?:ed|ion)?)\b",
    re.I,
)
_SPONSOR_POSITIVE_RE = re.compile(
    r"\b(?:available|offered?|provide[sd]?|considered?|willing|happy|able|open to|will sponsor|"
    r"can sponsor|do sponsor|we sponsor|support(?:s|ed)?)\b",
    re.I,
)
_SPONSOR_OTHER_SENSE_RE = re.compile(
    r"sponsor\w*\s+(?:for\s+)?(?:an?\s+)?(?:export|license|licence|event|conference|team|"
    r"program|programme|charit\w+|donation|scholarship)"
    r"|export\s+(?:control|licen[sc]e|law|regulation)",
    re.I,
)
_VISA_LABELS = frozenset({"visa sponsorship", "visa sponsorship available", "sponsorship"})
_NEGATIVE_VALUE_RE = re.compile(r"^\s*(?:no|none|not available|n/?a|false|unavailable)\b", re.I)
_POSITIVE_VALUE_RE = re.compile(r"^\s*(?:yes|available|true|offered|provided)\b", re.I)


def _sponsorship_of(segment: str) -> str:

    if _SPONSOR_OTHER_SENSE_RE.search(segment):
        return ""
    if _SPONSOR_NEGATION_RE.search(segment):
        return "not_available"
    if _SPONSOR_POSITIVE_RE.search(segment):
        return "available"
    return ""


def _visa_sponsorship(text: str) -> tuple[str, str]:

    evidence: list[tuple[int, str]] = []
    for label, value in _labelled_fields(text):
        if label in _VISA_LABELS:
            if _NEGATIVE_VALUE_RE.match(value):
                evidence.append((1, "not_available"))
            elif _POSITIVE_VALUE_RE.match(value):
                evidence.append((1, "available"))

    for segment in _segments(text):
        if _SPONSOR_RE.search(segment) and (verdict := _sponsorship_of(segment)):
            evidence.append((2, verdict))
    if any(tier == 2 and verdict == "not_available" for tier, verdict in evidence):
        evidence = [item for item in evidence if item != (2, "available")]
    return _resolve(evidence)


_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH_PATTERN = "|".join(_MONTHS)
_DATE_RE = re.compile(
    r"(?<!\d)(?P<iy>\d{4})-(?P<im>\d{1,2})-(?P<idd>\d{1,2})(?!\d)"
    rf"|(?P<mname>{_MONTH_PATTERN})[a-z]*\.?\s+(?P<mday>\d{{1,2}})(?:st|nd|rd|th)?,?\s*(?P<myear>\d{{4}})?"
    rf"|(?P<dday>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<dname>{_MONTH_PATTERN})[a-z]*\.?,?\s*(?P<dyear>\d{{4}})?"
    r"|(?<!\d)(?P<n1>\d{1,2})[/-](?P<n2>\d{1,2})[/-](?P<n3>\d{2,4})(?!\d)",
    re.I,
)
_DEADLINE_CUE_RE = re.compile(
    r"(?:applications?|apply|posting|competition|submissions?)\s*"
    r"(?:will\s+|may\s+|are\s+|is\s+|be\s+)*"
    r"(?:accepted|received|close[sd]?|closing|expire[sd]?|due|deadline)"
    r"|(?:application|submission|posting|closing|competition)\s+(?:deadline|date)"
    r"|deadline\s+(?:to\s+apply|for\s+applications?|for\s+submissions?)"
    r"|closes?\s+on|open\s+until|accepted\s+until|apply\s+(?:by|before)",
    re.I,
)
# "We accept applications on an on-going basis and there is no fixed deadline"
# is three times commoner than a real date and must not be mined for one.
_NO_DEADLINE_RE = re.compile(
    r"no\s+(?:fixed\s+|set\s+|specific\s+|application\s+)?deadline"
    r"|on-?going basis|rolling basis|until (?:the position is )?filled",
    re.I,
)


def _application_deadline(text: str) -> str:

    for cue in _DEADLINE_CUE_RE.finditer(text):
        window = text[cue.end() : cue.end() + 70]
        if _NO_DEADLINE_RE.search(text[max(0, cue.start() - 40) : cue.end() + 70]):
            continue
        match = _DATE_RE.search(window)
        if not match:
            continue
        if iso := _iso_date(match):
            return iso
    return ""


def _iso_date(match: re.Match[str]) -> str:

    if match.group("iy"):
        year_value, month, day = (
            int(match.group("iy")), int(match.group("im")), int(match.group("idd")))
    elif name := (match.group("mname") or match.group("dname")):
        month = _MONTHS[name[:3].lower()]
        day = int(match.group("mday") or match.group("dday"))
        year = match.group("myear") or match.group("dyear")
        if not year:
            return ""
        year_value = int(year)
    else:
        first, second, third = (int(match.group(g)) for g in ("n1", "n2", "n3"))
        if first > 12 and second <= 12:
            day, month = first, second
        elif second > 12 and first <= 12:
            month, day = first, second
        else:
            return ""
        year_value = third + 2000 if third < 100 else third
    if not (1 <= month <= 12 and 1 <= day <= 31 and 2000 <= year_value <= 2100):
        return ""
    return f"{year_value:04d}-{month:02d}-{day:02d}"


def extract_jd_facts(title: str, description: str, location: str = "") -> dict[str, Any]:

    text = normalize_jd_text(description)
    title = normalize_jd_text(title)
    education, or_equivalent = _education(text)
    clearance = _clearance(text)
    arrangement, arrangement_certainty = _work_arrangement(text, location, title)
    employment, employment_certainty = _employment_type(text, title)
    visa, visa_certainty = _visa_sponsorship(text)
    employment_time, time_certainty = _employment_time(text, title)
    nature, nature_certainty = _engagement_nature(text, title)
    return {
        "required_years": _required_years(text),
        "education": education,
        "education_or_equivalent": or_equivalent,
        "work_arrangement": arrangement,
        "employment_type": employment,
        # The two axes `employment_type` collapses. Kept alongside it rather
        # than replacing it, so existing filters and stored rows are untouched.
        "employment_time": employment_time,
        "engagement_nature": nature,
        "clearance_required": bool(clearance),
        "clearance_status": clearance,
        "visa_sponsorship": visa,
        "application_deadline": _application_deadline(text),
        # How much each value is worth believing — see CERTAINTY_BY_TIER.
        # Only the tiered fields carry one; the rest are single-source.
        "certainty": {
            "work_arrangement": arrangement_certainty,
            "employment_type": employment_certainty,
            "visa_sponsorship": visa_certainty,
            "employment_time": time_certainty,
            "engagement_nature": nature_certainty,
        },
    }


#: Spoken languages a posting can demand. AN ALLOWLIST, NEVER A PATTERN.
#:
#: A general rule ("<word> language", "<word>-speaking") cannot survive a job
#: corpus. `Go`, `R`, `Rust`, `Java`, `Swift`, `Kotlin`, `Scala`, `Julia`,
#: `Ruby`, `Perl` and `C` are programming languages that read as proper nouns
#: in exactly the positions a spoken language would, and as bare tokens `Go`
#: and `R` match almost anything. An allowlist cannot see them at all, which is
#: the entire reason it is one. `Javanese` is omitted alongside `Java` on the
#: same grounds: the recall is not worth the collision.
#:
#: `english` is listed so that "bilingual (English/Spanish)" resolves both
#: halves, but it is never returned — see `required_languages`.
_SPOKEN_LANGUAGES: tuple[str, ...] = (
    "american sign language", "asl", "arabic", "bengali", "cantonese",
    "chinese", "czech", "danish", "dutch", "english", "farsi", "finnish",
    "french", "german", "greek", "haitian creole", "hebrew", "hindi",
    "hungarian", "italian", "japanese", "korean", "mandarin", "norwegian",
    "polish", "portuguese", "punjabi", "romanian", "russian", "somali",
    "spanish", "swedish", "tagalog", "thai", "turkish", "ukrainian", "urdu",
    "vietnamese",
)

# Longest first, so "american sign language" wins over nothing and multi-word
# names are never split by a shorter alternative.
_LANGUAGE_RE = re.compile(
    r"\b(?P<language>"
    + "|".join(re.escape(name) for name in sorted(_SPOKEN_LANGUAGES, key=len, reverse=True))
    + r")\b",
    re.I,
)

#: What turns a language NAME into a language REQUIREMENT. Without one of
#: these, "our Berlin office" and "German market" are just prose.
_LANGUAGE_PROFICIENCY_RE = re.compile(
    r"\b(fluen\w+|proficien\w+|nativ\w+|bilingual|trilingual|multilingual|"
    r"conversational|business[- ]level|working knowledge|command of|literacy|"
    r"read and write|speak\w*|spoken|verbal|written)\b",
    re.I,
)

#: WIDER than `_YEARS_PREFERRED_RE`, and separate from it on purpose. The years
#: extractor is calibrated at 88.4% agreement against the graded set and must
#: not be perturbed to serve this. Languages also attract a hedging vocabulary
#: years figures do not: a posting says "Spanish is a plus" and "Spanish
#: speakers are encouraged to apply" far more often than it says "Spanish
#: preferred".
_LANGUAGE_PREFERRED_RE = re.compile(
    r"\b(preferred|preferrable|ideally|desired|desirable|nice to have|a plus|"
    r"an asset|asset|bonus|helpful|advantage|advantageous|beneficial|encouraged|"
    r"welcome\w*|opportunit\w+|willing)\b",
    re.I,
)

#: Clauses that describe the HIRING PROCESS rather than the job, where a
#: language name is an example of a test and not a term of employment.
#:
#: A WHOLESALE DROP, not another hedge, because there is nothing to weigh:
#: `_LANGUAGE_PREFERRED_RE` answers "required or merely preferred", and this
#: clause is neither — the role does not involve the language at all.
#:
#: CIBC's standard application block is the case that found this:
#:
#:     We may ask you to complete an attribute-based assessment and other
#:     skills test (such as simulation, coding, French proficiency).
#:
#: "French" plus "proficiency" inside one clause, with no hedge anywhere near
#: it, is a hard requirement by every test above — so every CIBC posting in
#: the corpus reported "requires French". Measured on the frozen decision
#: fixture, 3 of the gate's 6 fires were this one sentence, and all three were
#: Toronto service roles whose REAL language requirement (Spanish, Portuguese,
#: Mandarin/Cantonese) is stated in the title and was never picked up. The user
#: they were shown to rejected all of them, and the card explained the
#: rejection with the wrong language.
_LANGUAGE_PROCESS_RE = re.compile(
    r"\b(we may ask you|may ask you to complete|attribute[- ]based assessment"
    r"|skills? test|during the (?:recruitment|hiring|application) process"
    r"|as part of the (?:recruitment|hiring|application) process)\b",
    re.I,
)

#: A language named in the TITLE is a requirement, and the body never says so.
#:
#: "Client Service Representative (Spanish)" is the Spanish-language desk. The
#: posting does not restate it in prose, so the clause tests above have nothing
#: to find: measured on the decision fixture, 7 postings name a language in the
#: title and the extractor saw ZERO of them.
#:
#: NOT a bare name match, because a title is not a sentence and "Analyst,
#: Spanish Market" is a territory rather than a language bar. Two shapes count,
#: and between them they cover all 7:
#:   * bracketed  - "(Spanish)", "(Mandarin/Cantonese)", "[Portuguese]"
#:   * spoken     - the title itself says Speaking, Fluent, Bilingual
#:
#: A bracket counts only when it holds NOTHING BUT languages. "(Spanish)" is
#: the Spanish desk; "(Remote, Spanish Market)" is a territory that happens to
#: be bracketed, and the difference is the only thing separating this rule from
#: the bare-name match it is deliberately not.
_TITLE_LANGUAGE_BRACKET_RE = re.compile(r"[(\[]([^)\]]*)[)\]]")

#: Words that may share a language bracket without making it something else.
_TITLE_LANGUAGE_FILLER_RE = re.compile(
    r"\b(speaking|speaker|speakers|spoken|fluent|fluency|bilingual|trilingual"
    r"|required|require|preferred|only|language|languages|and|or|plus)\b",
    re.I,
)


def _title_languages(title: str) -> set[str]:

    text = str(title or "")
    if not text.strip():
        return set()

    def named(window: str) -> set[str]:
        return {
            "asl" if match.group("language").lower() == "american sign language"
            else match.group("language").lower()
            for match in _LANGUAGE_RE.finditer(window)
        }

    found: set[str] = set()
    if _LANGUAGE_PROFICIENCY_RE.search(text):
        found |= named(text)
    for bracket in _TITLE_LANGUAGE_BRACKET_RE.finditer(text):
        inner = bracket.group(1)
        languages = named(inner)
        if not languages:
            continue
        # Whatever is left once the languages and the words that may keep them
        # company are removed. Anything remaining means the bracket is about
        # something else.
        rest = _LANGUAGE_RE.sub(" ", inner)
        rest = _TITLE_LANGUAGE_FILLER_RE.sub(" ", rest)
        if re.search(r"[A-Za-z0-9]", rest):
            continue
        found |= languages
    return {language for language in found if language != "english"}


def _language_modifier_distance(
    pattern: re.Pattern[str], before: str, after: str
) -> int | None:

    joined = f"{before}\0{after}"
    pivot = len(before)
    distances = []
    for match in pattern.finditer(joined):
        if match.end() <= pivot:
            distances.append(pivot - match.end())
        elif match.start() > pivot:
            distances.append(match.start() - pivot - 1)
        else:
            distances.append(0)
    return min(distances) if distances else None


def required_languages(text: str, title: str = "") -> tuple[str, ...]:

    body = _without_preferred_sections(normalize_jd_text(text))
    found: set[str] = _title_languages(title)
    for match in _LANGUAGE_RE.finditer(body):
        language = match.group("language").lower()
        if language == "english":
            continue
        before, after, clause = _local_clause(body, match.start(), match.end())
        if not _LANGUAGE_PROFICIENCY_RE.search(clause):
            continue
        # The clause is about how they hire, not about the job.
        if _LANGUAGE_PROCESS_RE.search(clause):
            continue
        preferred_distance = _language_modifier_distance(_LANGUAGE_PREFERRED_RE, before, after)
        hard_distance = _language_modifier_distance(_YEARS_HARD_MODIFIER_RE, before, after)
        # A bare "Fluent German" with no modifier either way counts: it sits in
        # a requirements list far more often than not, and the cost of being
        # wrong here is one capped verdict carrying a visible reason, not a
        # posting removed from the list.
        if preferred_distance is not None and (
            hard_distance is None or preferred_distance < hard_distance
        ):
            continue
        found.add("asl" if language == "american sign language" else language)
    # The specific name wins over the umbrella one: a posting saying "Chinese
    # (Mandarin)" asks for Mandarin, and reporting both would have the gate
    # fault a Mandarin speaker for not also listing "Chinese".
    if found & {"mandarin", "cantonese"}:
        found.discard("chinese")
    return tuple(sorted(found))
