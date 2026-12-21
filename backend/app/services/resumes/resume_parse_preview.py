

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.services.resumes.resume_extract import (
    MIN_EXTRACTED_CHARS,
    _docx_raw,
    _pdf_pages,
    bound_extracted_text,
    collapse_blank_lines,
    file_kind,
    guard_size,
)

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

#: Deliberately loose. A phone number is written a dozen ways and the question
#: here is only "is there something a parser could take as one", not "is this
#: number valid" — a false negative sends somebody hunting for a problem they
#: do not have.
_PHONE_RE = re.compile(r"(?:\+?\d[\d\s().-]{7,}\d)")

#: pypdf writes `(cid:NN)` when a font's encoding tables do not map its glyphs
#: back to characters. The text looks fine on screen and is unreadable to
#: everything else — the single nastiest failure in this list, because nothing
#: about the PDF looks wrong to the person who made it.
_CID_RE = re.compile(r"\(cid:\d+\)")

#: Ligatures and the replacement character. A PDF that hands back "oﬃce" has
#: text nobody can search for, and one full of "�" has lost characters
#: outright.
_LIGATURE_RE = re.compile(r"[ﬀ-ﬆ�]")

#: Three or more spaces inside a line: what a two-column layout looks like once
#: the columns are flattened into one stream.
_GUTTER_RE = re.compile(r"\S {3,}\S")

#: The headings a resume is expected to carry. Matched as a whole short line,
#: which is how a heading is written; the same words inside a sentence are not
#: a heading and must not count as one.
_HEADINGS = (
    "experience", "employment", "work history", "education", "skills",
    "projects", "certifications", "summary", "profile", "objective",
)

#: Above this share of lines carrying a wide gutter, the extraction is probably
#: reading across columns. Measured against ordinary single-column resumes,
#: which sit near zero — a tabbed date on an entry line is one or two lines out
#: of forty, not one in eight.
_GUTTER_SHARE = 0.12


@dataclass
class ParsePreview:


    text: str = ""
    kind: str = ""
    pages: int = 0
    checks: list[dict[str, str]] = field(default_factory=list)

    @property
    def readable(self) -> bool:

        return len(self.text.strip()) >= MIN_EXTRACTED_CHARS


def _lines(text: str) -> list[str]:
    return [line for line in (raw.strip() for raw in text.splitlines()) if line]


def _checks_for(text: str, kind: str, pages: int, empty_pages: int) -> list[dict[str, str]]:

    checks: list[dict[str, str]] = []

    def add(kind_: str, label: str, detail: str) -> None:
        checks.append({"kind": kind_, "label": label, "detail": detail})

    body = text.strip()
    lines = _lines(text)

    # 1. THE ONLY ONE THAT COSTS THE WHOLE DOCUMENT. No text layer means nothing
    #    downstream can read a word of it: not a parser, not a search, not a
    #    person copying the email address out.
    if len(body) < MIN_EXTRACTED_CHARS:
        add(
            "no_text",
            "Almost no text came out of this file",
            "A scan or a photo has no text layer — it is a picture of a resume. Export a "
            "PDF from the program you wrote it in rather than printing and scanning it."
            if kind == "pdf"
            else "The file holds very little readable text.",
        )
        # Everything below measures the text, and there is none. Saying six more
        # things about an empty extraction would bury the one that matters.
        return checks

    if kind == "pdf" and pages and empty_pages:
        add(
            "empty_page",
            f"{empty_pages} of {pages} pages have no text on them",
            "Those pages are images. Anything on them is invisible to every reader "
            "except a human looking at the file.",
        )

    if _CID_RE.search(text):
        add(
            "encoding",
            "Some characters cannot be decoded",
            "The PDF's font does not say which characters its glyphs are. It looks right "
            "on screen and comes out as (cid:…) everywhere else. Re-export it with the "
            "fonts embedded, or use a standard face.",
        )
    elif _LIGATURE_RE.search(text):
        add(
            "encoding",
            "Ligatures or lost characters in the text",
            "Words like “office” come out as a single glyph, so nobody searching for them "
            "finds this document.",
        )

    if not _EMAIL_RE.search(text):
        add(
            "no_email",
            "No email address survived the extraction",
            "It may be in a header, a text box or an image — all three are dropped. Put it "
            "on an ordinary line at the top.",
        )
    if not _PHONE_RE.search(text):
        add(
            "no_phone",
            "No phone number came out",
            "Same causes as a missing email, and the same fix.",
        )

    gutters = sum(1 for line in lines if _GUTTER_RE.search(line))
    if lines and gutters / len(lines) > _GUTTER_SHARE:
        add(
            "columns",
            "This reads like a multi-column layout",
            f"{gutters} of {len(lines)} lines have a wide gap in the middle, which is what "
            "two columns look like once they are flattened into one stream. Check the text "
            "beside this: if a job title runs into a skill from the other column, that is "
            "the order a parser sees.",
        )

    lowered = {line.lower().rstrip(":") for line in lines if len(line) < 40}
    if not any(any(head in line for head in _HEADINGS) for line in lowered):
        add(
            "no_headings",
            "No section headings were recognised",
            "Nothing on its own line says Experience, Education or Skills. A parser uses "
            "those to decide where each section starts.",
        )

    return checks


def preview(filename: str, content: bytes) -> ParsePreview:

    guard_size(content)
    kind = file_kind(filename, content)

    pages = 0
    empty_pages = 0
    if kind == "pdf":
        page_texts = _pdf_pages(content)
        pages = len(page_texts)
        empty_pages = sum(1 for page in page_texts if not page.strip())
        text = "\n".join(page_texts)
    elif kind == "docx":
        text = _docx_raw(content)
    else:
        text = content.decode("utf-8", errors="replace")

    text = collapse_blank_lines(bound_extracted_text(text))
    return ParsePreview(
        text=text,
        kind=kind,
        pages=pages,
        checks=_checks_for(text, kind, pages, empty_pages),
    )


def as_dict(result: ParsePreview) -> dict[str, Any]:
    return {
        "text": result.text,
        "kind": result.kind,
        "pages": result.pages,
        "readable": result.readable,
        "checks": result.checks,
    }
