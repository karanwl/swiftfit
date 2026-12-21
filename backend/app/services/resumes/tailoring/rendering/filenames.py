"""What a downloaded resume is called.

`Resume_{FirstName}_{Company}_{Role}.{ext}`, with the company shortened when the
whole name would make the filename unwieldy, and the role cut down to what the
job is. Without the role, 41% of real tailored resumes shared a filename with
another of the same person's (one account had fifteen called the same thing);
`app/services/resumes/download_names.py` adds a qualifier or `_v2` when two of a
person's applications would still collide, which measured zero. A person applying to twenty employers
ends up with twenty files in one downloads folder, and "resume.pdf",
"resume (3).pdf" tells them nothing about which is which - that is the problem
this solves, so the company has to stay RECOGNISABLE, which is why a long name
becomes its initials rather than a truncation ("Computer Methods International"
-> CMI, not "ComputerMethodsInte").

The same rule exists in the frontend's `lib/download.ts`, deliberately. The
browser's `link.download` overrides whatever Content-Disposition says, and two
of the four download paths never see a response header at all - a locked run
compiles its PDF in the browser, and the free editor holds its document there.
A server-only rule would be silently ignored on the paths that matter most.
The two are pinned to the same cases by tests on both sides.
"""
from __future__ import annotations

import re
import unicodedata

#: Legal-form suffixes that add nothing a reader uses to tell two files apart.
#: Matched only at the END of the name: "Corporate Express" keeps its first word.
_LEGAL_SUFFIXES = {
    "inc", "inc.", "llc", "l.l.c.", "ltd", "ltd.", "limited", "corp", "corp.",
    "corporation", "co", "co.", "company", "plc", "gmbh", "ag", "nv", "bv",
    "sa", "sas", "srl", "spa", "pty", "llp", "lp", "group", "holdings",
}

#: Words that carry no identity and must not become an initial: "Bank of
#: Montreal" is BMO to a reader and BOM to a naive initialiser.
_SKIP_WORDS = {"of", "and", "the", "for", "de", "du", "des", "la", "le", "&"}

#: Past this many characters the joined company name stops being a label and
#: starts being a paragraph, and the acronym is the more useful of the two.
_JOINED_MAX = 20


def _ascii_words(value: str) -> list[str]:

    # Accents folded rather than dropped: "Nestlé" is Nestle, not Nestl.
    folded = unicodedata.normalize("NFKD", str(value or ""))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    # PERIODS AND APOSTROPHES CLOSE UP BEFORE THE SPLIT rather than breaking a
    # word in two. A dotted legal form has to arrive as the word it
    # abbreviates - "S.A." must become "SA" to be recognised as a suffix at
    # all - and an apostrophe inside a name is just a letter's neighbour:
    # splitting on it turns O'Brien into "O", which is what this file would
    # then offer as a person's first name.
    folded = re.sub(r"[.\u2019'](?=[A-Za-z])|(?<=[A-Za-z])[.\u2019']", "", folded)
    return [w for w in re.split(r"[^0-9A-Za-z]+", folded) if w]


def short_company(company: str) -> str:

    words = _ascii_words(company)
    while words and words[-1].lower() in _LEGAL_SUFFIXES:
        words.pop()
    if not words:
        return ""
    significant = [w for w in words if w.lower() not in _SKIP_WORDS] or words
    if len(significant) == 1:
        return significant[0][:_JOINED_MAX]
    # THE JOINED FORM KEEPS THE SKIPPED WORDS AND THE ACRONYM DROPS THEM. They
    # are skipped for being uninformative as INITIALS, not for being absent
    # from the name - "Bank of Montreal" written out reads as itself, while
    # "BankMontreal" reads as a company that does not exist.
    joined = "".join(words)
    if len(joined) <= _JOINED_MAX:
        return joined
    # INITIALS OF THE SIGNIFICANT WORDS. A two-letter acronym is still a label
    # a person recognises; anything shorter is not, so fall back to the first
    # word rather than shipping a single letter as the company.
    acronym = "".join(w[0] for w in significant).upper()
    return acronym if len(acronym) >= 2 else significant[0][:_JOINED_MAX]


def first_name(full_name: str) -> str:

    words = _ascii_words(full_name)
    return words[0][:_JOINED_MAX] if words else ""


#: Longest the role part may be. Measured on 786 real titles: median 20, and
#: 30 keeps every head noun ("AnalyticsProcessSpecialist") readable.
ROLE_MAX = 30
#: Longest a disambiguating qualifier ("Bramalea", "Fullstack") may be.
QUALIFIER_MAX = 16

#: Words that say what a job IS. A title is cut after the last one that fits,
#: so "Data Scientist and AI Engineer Autonomous AI Agents" keeps "Engineer"
#: rather than ending on "Agents".
_ROLE_NOUNS = {
    "engineer", "developer", "scientist", "analyst", "specialist", "coordinator", "manager",
    "associate", "consultant", "advisor", "administrator", "architect", "designer", "lead",
    "director", "officer", "representative", "technician", "assistant", "intern", "program",
    "worker", "agent", "writer", "researcher", "strategist", "programmer", "tester",
    "accountant", "nurse", "supervisor", "partner", "owner", "head", "principal",
    "generalist", "recruiter",
}
#: A title that is only one of these says nothing on its own ("Associate,
#: Resource Optimization & Analytics"), so it borrows the next part.
_GENERIC_ALONE = {
    "associate", "intern", "analyst", "specialist", "coordinator", "manager", "engineer",
    "developer", "consultant", "advisor", "officer", "lead",
}
_CONNECTORS = {"and", "of", "the", "for", "to", "in"}
#: Separators between the role and what follows it: a team, a location, a
#: second phrasing. Spaced dashes only, so "Front-End" survives.
_SEGMENT_SPLIT = re.compile(r"\s+[-\u2013\u2014|]\s+|,|;|\s+/\s+|\s+@\s+")


def _without_brackets(title: str) -> str:
    # "(12-month contract)", "(Part-time)", "[REQ-1234]" and an unclosed "(".
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(title or ""))
    return re.sub(r"\(.*$", " ", text)


def _segments(title: str) -> list[str]:
    return [part.strip() for part in _SEGMENT_SPLIT.split(_without_brackets(title)) if part.strip()]


def _pieces(text: str) -> list[str]:
    out = []
    for word in _ascii_words(text):
        if re.fullmatch(r"\d{4,}", word):
            continue  # a requisition number; "1" and "II" are levels and stay
        if word.isupper() and len(word) <= 4:
            out.append(word)  # AI, QA, SRE, II
        elif word.lower() == "and":
            out.append("And")
        else:
            out.append(word[:1].upper() + word[1:])
    return out


def _is_role_noun(piece: str) -> bool:
    low = piece.lower()
    return low in _ROLE_NOUNS or low.rstrip("s") in _ROLE_NOUNS


def short_role(title: str) -> str:
    """The job, from a posting title, in at most ROLE_MAX characters.

    Brackets (contract terms, hours, levels), anything after a spaced dash or
    a comma (teams, locations, second phrasings) and slash alternatives go
    first. A title still too long is cut after its last role noun that fits;
    failing that, a title ending in a role noun keeps it and loses words from
    the middle; failing that, it is cut on a word boundary.
    """
    segments = _segments(title)
    if not segments:
        return ""
    role = segments[0]
    if role.lower() in _GENERIC_ALONE and len(segments) > 1:
        role = f"{role} {segments[1]}"
    pieces = _pieces(role)
    if not pieces:
        return ""
    if sum(map(len, pieces)) > ROLE_MAX and len(pieces) > 1:
        cut, total = None, 0
        for index, piece in enumerate(pieces):
            total += len(piece)
            if total > ROLE_MAX:
                break
            if index >= 1 and _is_role_noun(piece):
                cut = index
        if cut is not None:
            pieces = pieces[: cut + 1]
        elif _is_role_noun(pieces[-1]):
            head, kept = pieces[-1], []
            for piece in pieces[:-1]:
                if sum(map(len, kept)) + len(piece) + len(head) > ROLE_MAX:
                    break
                kept.append(piece)
            while kept and kept[-1].lower() in _CONNECTORS:
                kept.pop()
            pieces = kept + [head]
        else:
            kept = []
            for piece in pieces:
                if sum(map(len, kept)) + len(piece) > ROLE_MAX:
                    break
                kept.append(piece)
            pieces = kept or [pieces[0][:ROLE_MAX]]
    return "".join(pieces)[:ROLE_MAX]


def role_qualifier(title: str) -> str:
    """What tells this posting apart from another with the same role.

    The first part after the role, a team or a location ("Bramalea",
    "Fullstack", "CPBDataCuration"), in at most QUALIFIER_MAX characters.
    Only used when two of a person's applications would otherwise share a name.
    """
    for segment in _segments(title)[1:]:
        out = ""
        for piece in _pieces(segment):
            if piece.lower() in _CONNECTORS:
                continue
            if len(out) + len(piece) > QUALIFIER_MAX:
                break
            out += piece
        if out:
            return out
    return ""


def resume_download_name(
    full_name: str = "", company: str = "", extension: str = "pdf", role: str = "",
) -> str:

    # EVERY PART IS OPTIONAL AND THE STEM NEVER COLLAPSES. The free editor has
    # no account and so no name; a base-resume download has no company or
    # role; a resume whose name is written in a script with no ASCII form has
    # neither after folding. Each of those is a real request that must still
    # produce a sensible file, so the parts that exist are joined and the rest
    # is left out - never a stray underscore, never an empty stem.
    #
    # `role` is the already-resolved role part (`short_role`, plus any
    # qualifier or version from `download_names`), not a raw title.
    role_part = re.sub(r"[^0-9A-Za-z_]+", "", str(role or ""))
    parts = [part for part in ("Resume", first_name(full_name), short_company(company), role_part) if part]
    ext = re.sub(r"[^0-9A-Za-z]+", "", str(extension or "")) or "pdf"
    return f"{'_'.join(parts)}.{ext.lower()}"


def content_disposition(
    disposition: str, full_name: str = "", company: str = "", extension: str = "pdf", role: str = "",
) -> str:

    # `filename` must be ASCII, and everything this module produces already is
    # - the folding in `_ascii_words` is what guarantees it, so there is no
    # second `filename*` form to keep in step with the first.
    return f'{disposition}; filename="{resume_download_name(full_name, company, extension, role)}"'
