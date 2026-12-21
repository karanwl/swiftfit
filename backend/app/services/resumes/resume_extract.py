

from __future__ import annotations

import html
import io
import re
import zipfile

MAX_RESUME_FILE_BYTES = 5 * 1024 * 1024
MIN_EXTRACTED_CHARS = 200

#: How much `word/document.xml` may occupy once decompressed.
#:
#: `MAX_RESUME_FILE_BYTES` bounds the UPLOAD and says nothing about what the
#: upload expands to, which is not the same question: a .docx is a zip, and
#: `ZipFile.read` allocates whatever the archive declares. Measured against this
#: extractor, a 63.8 KB file whose document.xml is one repeated run decompressed
#: to 49 MB — a ratio of 754:1, reached in 0.10s — so the 5 MB ceiling admitted
#: roughly 3.7 GB of resident memory per request, before the two regex passes
#: and `html.unescape` below each took their own copy of it. The web tier is a
#: single `shared-cpu-1x` process; one request was enough to OOM it, and the
#: route that takes these files has no session on it.
#:
#: 20 MB rather than something snug. A real resume's document.xml is tens of
#: kilobytes; documents with embedded revision history or a pasted table can
#: reach a few megabytes, and the point of this number is to stop an attack
#: rather than to be the second thing that rejects an unusual CV.
MAX_DOCX_XML_BYTES = 20 * 1024 * 1024

#: The most text any extractor may return. The same bound the paste path has
#: always had (`MAX_RESUME_TEXT_CHARS` in api/tools.py), applied to the
#: extracted side, which never had one — so a file could return a response far
#: larger than any request the API would have accepted.
MAX_EXTRACTED_CHARS = 60_000


def _pdf_pages(content: bytes) -> list[str]:

    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ValueError("PDF support isn't installed on the server — paste the text instead") from exc
    try:
        reader = PdfReader(io.BytesIO(content))
        return [page.extract_text() or "" for page in reader.pages]
    except Exception as exc:
        raise ValueError("the PDF couldn't be read (corrupted or password-protected?)") from exc


def _pdf_text(content: bytes) -> str:
    text = "\n".join(_pdf_pages(content))
    if len(text.strip()) < MIN_EXTRACTED_CHARS:
        raise ValueError("the PDF has little or no selectable text (a scanned image?) — paste the text instead")
    return text


_DOCX_PARA_RE = re.compile(r"</w:p>")
_DOCX_BREAK_RE = re.compile(r"<w:(?:br|tab)[^>]*/?>")
_DOCX_TAG_RE = re.compile(r"<[^>]+>")


def _docx_raw(content: bytes) -> str:

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if archive.getinfo("word/document.xml").file_size > MAX_DOCX_XML_BYTES:
                raise ValueError(
                    "the document's contents are too large to read — export a "
                    "simpler version, or paste the text"
                )
            with archive.open("word/document.xml") as handle:
                raw = handle.read(MAX_DOCX_XML_BYTES + 1)
            if len(raw) > MAX_DOCX_XML_BYTES:
                raise ValueError(
                    "the document's contents are too large to read — export a "
                    "simpler version, or paste the text"
                )
            xml = raw.decode("utf-8", errors="replace")
    except (zipfile.BadZipFile, KeyError) as exc:
        raise ValueError("the file doesn't look like a valid .docx document") from exc
    xml = _DOCX_PARA_RE.sub("\n", xml)
    xml = _DOCX_BREAK_RE.sub(" ", xml)
    return html.unescape(_DOCX_TAG_RE.sub("", xml))


def _docx_text(content: bytes) -> str:
    text = _docx_raw(content)
    if len(text.strip()) < MIN_EXTRACTED_CHARS:
        raise ValueError("no readable text was found in the document")
    return text


def file_kind(filename: str, content: bytes) -> str:

    name = (filename or "").lower()
    if name.endswith(".pdf") or content[:5] == b"%PDF-":
        return "pdf"
    if name.endswith(".docx") or content[:2] == b"PK":
        return "docx"
    if name.endswith((".txt", ".md", ".text")) or not name:
        return "text"
    raise ValueError("unsupported file type — upload a PDF, DOCX, or TXT file, or paste the text")


def bound_extracted_text(text: str) -> str:

    return text[:MAX_EXTRACTED_CHARS]


def collapse_blank_lines(text: str) -> str:

    lines = [line.strip() for line in text.splitlines()]
    collapsed: list[str] = []
    for line in lines:
        if line:
            collapsed.append(line)
        elif collapsed and collapsed[-1] != "":
            collapsed.append("")
    return "\n".join(collapsed).strip()


def guard_size(content: bytes) -> None:

    if not content:
        raise ValueError("the uploaded file is empty")
    if len(content) > MAX_RESUME_FILE_BYTES:
        raise ValueError("the file is over 5MB — export a smaller version or paste the text")


def extract_resume_text(filename: str, content: bytes) -> str:

    guard_size(content)
    kind = file_kind(filename, content)
    if kind == "pdf":
        text = _pdf_text(content)
    elif kind == "docx":
        text = _docx_text(content)
    else:
        text = content.decode("utf-8", errors="replace")
        if len(text.strip()) < MIN_EXTRACTED_CHARS:
            raise ValueError("the file has too little text to be a resume")
    return collapse_blank_lines(bound_extracted_text(text))
