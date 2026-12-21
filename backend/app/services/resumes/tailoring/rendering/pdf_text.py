"""Fold resume text into what the native PDF's fonts can print.

The native PDF uses the standard Times faces with WinAnsiEncoding, which covers
ASCII, the Latin-1 upper half and a short list of typographic punctuation
(`pdf_writer._WINANSI_HIGH`). Anything else used to be silently dropped from
the printed page AND flagged by the measurement, so a single model-written
arrow ("200ms → 120ms") cost the run its page measurement and printed as
"200ms  120ms".

The fold is applied once, in `pdf_render._render_resume_document`, which both
the download (`render_resume_pdf`) and the measurement (`render_resume_metrics`)
go through, so the PDF a user downloads and the geometry the run measures are
always built from the same text. The stored resume, the LaTeX and the DOCX
(whose fonts print Unicode) are unchanged.

Only characters with an honest plain equivalent are folded. A character with
none (a check mark, an emoji, a CJK name) is left alone so the measurement still
flags it and the run can name it to the user, rather than this module guessing.
"""

from __future__ import annotations

import unicodedata
from typing import Any

from app.services.resumes.tailoring.rendering.pdf_writer import _WINANSI_HIGH

_FOLDS: dict[str, str] = {
    # Arrows and comparison signs: the usual model-written offenders.
    "\u2192": "->", "\u2190": "<-", "\u2194": "<->",
    "\u21d2": "=>", "\u21d0": "<=", "\u21d4": "<=>",
    "\u27f6": "->", "\u279c": "->", "\u2794": "->",
    "\u2265": ">=", "\u2264": "<=", "\u2260": "!=", "\u2248": "~",
    "\u2212": "-",  # minus sign
    # Hyphen and dash variants WinAnsi lacks (en/em dash it has).
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2015": "-", "\u2043": "-",
    # Quotes WinAnsi lacks in this writer's map.
    "\u201a": ",", "\u201e": '"', "\u2032": "'", "\u2033": '"',
    "\u2044": "/",  # fraction slash
    # Typographic ligatures.
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
    # Spaces of every width print as a plain space.
    **{chr(code): " " for code in range(0x2000, 0x200B)},
    "\u202f": " ", "\u205f": " ", "\u3000": " ",
    # Invisible characters have nothing to print.
    "\u200b": "", "\u200c": "", "\u200d": "", "\u2060": "", "\ufeff": "",
}


def printable(ch: str) -> bool:
    """Whether the native PDF writer can print this character."""

    code = ord(ch)
    return 32 <= code < 127 or 160 <= code <= 255 or ch in _WINANSI_HIGH


def fold_text(text: str) -> str:

    if all(printable(ch) for ch in text):
        return text
    out: list[str] = []
    for ch in text:
        if printable(ch):
            out.append(ch)
        elif ch in _FOLDS:
            out.append(_FOLDS[ch])
        else:
            # An accented letter outside Latin-1 ("ř", "ł" has no decomposition
            # and stays) prints as its base letter rather than vanishing from a
            # name. Only taken when every remaining piece is printable.
            base = "".join(
                part for part in unicodedata.normalize("NFKD", ch)
                if not unicodedata.combining(part)
            )
            out.append(base if base and all(printable(part) for part in base) else ch)
    return "".join(out)


def fold_resume(value: Any) -> Any:
    """Fold every string inside a resume structure, leaving its shape intact."""

    if isinstance(value, str):
        return fold_text(value)
    if isinstance(value, dict):
        return {key: fold_resume(item) for key, item in value.items()}
    if isinstance(value, list):
        return [fold_resume(item) for item in value]
    if isinstance(value, tuple):
        return tuple(fold_resume(item) for item in value)
    return value
