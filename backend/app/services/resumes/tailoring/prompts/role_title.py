"""The role a posting is for, without where or how it is worked.

Job boards carry the location and the work arrangement inside the title itself:
"Operations Analyst - Toronto Based - Remote", "Operations Analyst
(Toronto-based) - Remote", "Data Engineer | Hybrid", "Analyst (Remote)". None
of that is the role, and a resume header that repeats it prints the board's
bookkeeping where the candidate's own positioning belongs.

ONLY THE PARTS THAT SAY WHERE OR HOW ARE REMOVED, and they are removed whichever
way the board wrote them: as a trailing segment after a dash, pipe or bullet, or
inside a trailing bracket. A qualifier that is part of the role — "Senior Data
Engineer - Machine Learning", "Junior Fullstack Developer (Python)", "Analyst -
Supply Chain" — is not a place and is kept, because a cleaner that ate those
would be a worse bug than the one it fixes.

THE ASYMMETRY IS THE WHOLE DESIGN. A place that survives costs a slightly
cluttered header line; a role that is dropped costs the document its meaning.
Every rule below is therefore written to fire only on a POSITIVE identification
of a place or an arrangement, never on "this part looks like it might be one":

* a work arrangement must be the whole part, or be followed by a comma or dash
  ("Remote, Latin America" yes; "Remote Sensing" no, and neither is "Virtual
  Assistant" or "Hybrid Cloud Architect");
* a place must say "based"/"located", or end in a two-letter postal code, or
  end in a region name from the closed list below — "Capital Markets (Digital
  Infrastructure), Associate" and "Supervisor, Culinary" are not places, and a
  rule that read any comma tail as one shipped "Real Estate" for a Real Estate
  Capital Markets Associate.

The role itself is never dropped, and a title is never returned empty.
"""

from __future__ import annotations

import re

__all__ = ["clean_role_title"]

#: A dash, pipe or bullet with whitespace on at least one side, kept in the
#: split so the parts that survive can be rejoined exactly as they were.
#:
#: THE WHITESPACE IS WHAT PROTECTS A HYPHENATED WORD. "On-site", "Co-op" and
#: "Full-stack" have no space around their hyphen, so no separator matches
#: inside them and they never split. The en and em dashes are here because the
#: boards use them: the reported title was joined by an en dash.
_SEPARATOR = re.compile(r"(\s*[|•]\s*|\s+[-\u2013\u2014]\s*|\s*[-\u2013\u2014]\s+)")

#: Trailing punctuation left dangling once a bracket behind it is removed:
#: "Analyst - (Toronto-based)" -> "Analyst -" -> "Analyst".
#:
#: A RUN, not a single match. One board sent `"Bizagi Consultant "--`, and a
#: strip that removed one dash per call only converged on the second pass —
#: which matters because the cleaner runs twice over one document.
_TRAILING_SEPARATOR = re.compile(r"[\s|•\-\u2013\u2014]+$")

#: A bracket that runs to the end of the title. Its CONTENT decides whether it
#: is advert bookkeeping or part of the role, so the pattern only finds it.
_TRAILING_BRACKET = re.compile(r"\s*[\(\[]([^\(\)\[\]]*)[\)\]]\s*$")

_WORD = r"(?:remote|hybrid|on-?site|onsite|in[- ]office|in[- ]person|telecommute|telework|work\s+from\s+home|wfh|virtual|flexible)"
_LEAD = r"(?:(?:fully|100\s*%|partially|mostly|primarily)\s+)?"

#: The part is NOTHING BUT an arrangement: "Remote", "Fully Remote", "On-site".
_ARRANGEMENT_EXACT = re.compile(r"^" + _LEAD + _WORD + r"$", re.I)

#: The part is an arrangement in front of something else, joined by a comma or a
#: dash: "Remote, Latin America", "Hybrid - Maitland, FL", "Remote Position".
#: The join is required, which is what keeps "Remote Sensing", "Virtual
#: Assistant" and "Hybrid Cloud Architect" — all roles — out of this.
_ARRANGEMENT_LEAD = re.compile(
    r"^" + _LEAD + _WORD
    + r"(?:\s+(?:position|role|job|work|working|opportunity|employment))?"
    + r"(?:\s*[,/\u2013\u2014-]\s*.+)?$",
    re.I,
)

#: A place that says so: "Toronto Based", "Toronto-based", "Based in Toronto".
_BASED = re.compile(r"^(?:based\s+(?:in|out\s+of)\s+.+|.+[\s-]based|.+\s+located)$", re.I)

#: The two-letter code a board puts after a city, and THE CODE MUST BE ONE. A
#: bare "two uppercase letters after a comma" rule read "(Python, AI)",
#: "(Nov.-April, FT)" and "(Closing, PT)" as places and dropped them from real
#: titles — a role's tech stack and a shift, both lost to a regex. Case
#: sensitive on purpose: with `re.I` the words "on" and "in" would match.
_POSTAL_CODES = frozenset("""
    AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS
    MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY
    AB BC MB NB NL NS NT NU ON PE QC SK YT
    US UK USA UAE
""".split())
_POSTAL_CODE = re.compile(r",\s*([A-Z]{2})(?:\s+area)?$")

#: A CLOSED, FACTUAL LIST, and it is load-bearing: "Richmond, Virginia" is a
#: place and "Supervisor, Culinary" is not, and the only thing that separates
#: them is whether the tail names a region. This is administrative geography
#: (US states, Canadian provinces and territories, Australian states, and the
#: countries this corpus actually posts from), not a guess at city names.
_REGIONS: tuple[str, ...] = (
    # US states and DC
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado",
    "connecticut", "delaware", "district of columbia", "florida", "georgia",
    "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky",
    "louisiana", "maine", "maryland", "massachusetts", "michigan", "minnesota",
    "mississippi", "missouri", "montana", "nebraska", "nevada", "new hampshire",
    "new jersey", "new mexico", "new york", "north carolina", "north dakota",
    "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island",
    "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont",
    "virginia", "washington", "west virginia", "wisconsin", "wyoming",
    # Canadian provinces and territories
    "alberta", "british columbia", "manitoba", "new brunswick",
    "newfoundland and labrador", "nova scotia", "ontario",
    "prince edward island", "quebec", "saskatchewan", "northwest territories",
    "nunavut", "yukon",
    # Australian states
    "new south wales", "queensland", "south australia", "tasmania", "victoria",
    "western australia",
    # Countries this corpus posts from
    "argentina", "australia", "austria", "bangladesh", "belgium", "brazil",
    "bulgaria", "canada", "chile", "china", "colombia", "costa rica", "croatia",
    "czech republic", "denmark", "dominican republic", "egypt", "el salvador",
    "estonia", "finland", "france", "germany", "greece", "guatemala",
    "honduras", "hong kong", "hungary", "india", "indonesia", "ireland",
    "israel", "italy", "jamaica", "japan", "kenya", "latvia", "lithuania",
    "malaysia", "mexico", "netherlands", "new zealand", "nicaragua", "nigeria",
    "norway", "pakistan", "panama", "peru", "philippines", "poland", "portugal",
    "puerto rico", "romania", "saudi arabia", "singapore", "slovakia",
    "slovenia", "south africa", "south korea", "spain", "sri lanka", "sweden",
    "switzerland", "taiwan", "thailand", "turkey", "ukraine",
    "united arab emirates", "united kingdom", "united states", "uruguay",
    "vietnam",
)

_REGION_NAME = re.compile(r",\s*(?:" + "|".join(_REGIONS) + r")(?:\s+area)?$", re.I)


def _is_arrangement(part: str) -> bool:
    return bool(_ARRANGEMENT_EXACT.match(part) or _ARRANGEMENT_LEAD.match(part))


def _is_location(part: str) -> bool:
    code = _POSTAL_CODE.search(part)
    return bool(
        _BASED.match(part)
        or (code and code.group(1) in _POSTAL_CODES)
        or _REGION_NAME.search(part)
    )


def _is_noise(part: str) -> bool:
    """True for a part that says where or how the job is worked, not what it is."""

    return _is_arrangement(part) or _is_location(part)


def _is_advert_bracket(content: str) -> bool:
    """True when a trailing bracket holds only advert bookkeeping.

    "San Francisco, Hybrid" is a place and an arrangement in one bracket, and
    neither half is noise on its own, so a bracket is also advert when ANY of
    its comma- or slash-separated pieces is a bare arrangement word. A bracket
    is where a role states its specialism too, so the pieces are checked against
    the closed sets above rather than against "looks like a name".
    """

    if _is_noise(content):
        return True
    return any(
        _ARRANGEMENT_EXACT.match(piece.strip())
        for piece in re.split(r"[,/|]", content)
    )


def _strip_advert_brackets(text: str) -> str:
    """Drop trailing bracket groups that are only a place or an arrangement.

    "(Toronto-based)", "(Remote)", "(Based in Toronto)" and "(Toronto, ON)" go;
    "(Python)", "(ENT/Strategic)", "(New Grad)" and "(02855)" stay. Each strip
    can expose another and can leave a separator behind, so this runs to a fixed
    point and cleans up after itself.
    """

    while True:
        match = _TRAILING_BRACKET.search(text)
        if match is None or not _is_advert_bracket(match.group(1).strip()):
            return text
        text = _TRAILING_SEPARATOR.sub("", text[: match.start()]).strip()


def clean_role_title(title: str) -> str:
    """`title` with its trailing location and work-arrangement parts removed.

    Returns the title unchanged when nothing trailing is a place or an
    arrangement, and never returns empty for a non-empty title.
    """

    original = re.sub(r"\s+", " ", str(title or "")).strip()
    if not original:
        return ""
    cleaned = _strip_advert_brackets(original)

    tokens = _SEPARATOR.split(cleaned)
    segments = tokens[0::2]
    # FROM THE RIGHT, AND NEVER PAST THE FIRST SEGMENT. Dropping a trailing
    # place is the point; dropping the role itself is the failure this guards.
    keep = len(segments)
    while keep > 1 and (not segments[keep - 1].strip() or _is_noise(segments[keep - 1].strip())):
        keep -= 1
    kept = "".join(tokens[: 2 * keep - 1]).strip()
    # A bracket that sat in front of a dropped segment is at the end now —
    # "Operations Analyst (Toronto-based) - Remote" reaches this line as
    # "Operations Analyst (Toronto-based)".
    kept = _TRAILING_SEPARATOR.sub("", _strip_advert_brackets(kept)).strip()
    # A title that was nothing but advert bookkeeping ("(Remote)") keeps its own
    # words rather than collapsing to an empty header line.
    return kept or cleaned or original
