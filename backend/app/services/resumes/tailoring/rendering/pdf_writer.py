

from __future__ import annotations

from dataclasses import dataclass, field

#: The three faces the document uses, and their PDF base-14 names.
#:
#: Oblique carries the SAME advance widths as regular — it is a sheared
#: Helvetica, not a separately drawn italic — which is why `layout_fit` measures
#: the italic subtitle with the regular table and is right to.
FONT_REGULAR = "F1"
FONT_BOLD = "F2"
FONT_ITALIC = "F3"
_BASE_FONTS = {
    FONT_REGULAR: "Times-Roman",
    FONT_BOLD: "Times-Bold",
    FONT_ITALIC: "Times-Italic",
}


#: WinAnsi is Latin-1 EXCEPT for 0x80-0x9F, where it puts typographic
#: punctuation that Latin-1 leaves as control codes. Without this map the
#: bullet a list draws is `ord(U+2022) == 8226`, which is past the Latin-1
#: range and would be silently dropped — an itemize with no bullets.
#:
#: Only the characters this document can actually produce are listed. The dash
#: variants are here as a backstop: `document.escape_latex` already folds every
#: one of them to a hyphen, and if that ever stops being true this should bend
#: rather than lose the character.
_WINANSI_HIGH = {
    "\u2022": 0x95,  # bullet — the itemize label
    "\u2013": 0x96,  # en dash
    "\u2014": 0x97,  # em dash
    "\u2018": 0x91, "\u2019": 0x92,  # single curly quotes
    "\u201c": 0x93, "\u201d": 0x94,  # double curly quotes
    "\u2026": 0x85,  # ellipsis
    "\u2039": 0x8B, "\u203a": 0x9B,  # single angle quotes
    "\u20ac": 0x80,  # euro
    "\u2122": 0x99,  # trademark
    "\u2030": 0x89,  # per mille
    "\u0152": 0x8C, "\u0153": 0x9C,  # OE ligatures
    "\u2020": 0x86, "\u2021": 0x87,  # daggers
}


def _escape(text: str) -> bytes:

    out = bytearray()
    for ch in text:
        code = ord(ch)
        if ch in "\\()":
            out += b"\\" + ch.encode("latin-1")
        elif 32 <= code < 127:
            out += ch.encode("latin-1")
        elif ch in _WINANSI_HIGH:
            out += f"\\{_WINANSI_HIGH[ch]:03o}".encode("ascii")
        elif 160 <= code < 256:
            # Latin-1 upper half is WinAnsi's upper half unchanged.
            out += f"\\{code:03o}".encode("ascii")
        # else: unrepresentable in WinAnsi — see the docstring.
    return bytes(out)


@dataclass
class _Link:


    x0: float
    y0: float
    x1: float
    y1: float
    uri: str


@dataclass
class Page:


    width: float
    height: float
    _ops: list[bytes] = field(default_factory=list)
    _links: list[_Link] = field(default_factory=list)

    def _y(self, top: float) -> float:

        return self.height - top

    def text(
        self,
        x: float,
        top: float,
        content: str,
        size: float,
        *,
        bold: bool = False,
        italic: bool = False,
    ) -> None:

        if not content:
            return
        font = FONT_BOLD if bold else (FONT_ITALIC if italic else FONT_REGULAR)
        self._ops.append(
            b"BT /%s %s Tf %s %s Td (%s) Tj ET"
            % (
                font.encode("ascii"),
                _num(size),
                _num(x),
                _num(self._y(top)),
                _escape(content),
            )
        )

    def rule(self, x: float, top: float, width: float, thickness: float) -> None:

        y = self._y(top)
        self._ops.append(
            b"%s w %s %s m %s %s l S"
            % (_num(thickness), _num(x), _num(y), _num(x + width), _num(y))
        )

    def link(self, x: float, top: float, width: float, height: float, uri: str) -> None:

        if not uri:
            return
        bottom = self._y(top)
        self._links.append(_Link(x, bottom - height, x + width, bottom, uri))

    def _stream(self) -> bytes:
        return b"\n".join(self._ops)


def _num(value: float) -> bytes:

    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return (text or "0").encode("ascii")


class PdfDocument:


    def __init__(self, width: float, height: float, *, title: str = "") -> None:
        self.width = width
        self.height = height
        self.title = title
        self.pages: list[Page] = []

    def add_page(self) -> Page:
        page = Page(self.width, self.height)
        self.pages.append(page)
        return page

    def render(self) -> bytes:

        if not self.pages:
            self.add_page()

        objects: list[bytes] = []

        def add(body: bytes) -> int:
            objects.append(body)
            return len(objects)  # 1-indexed, matching PDF object numbers

        # Reserve 1 and 2 so the catalog can point at the page tree and the
        # page tree can list pages that do not exist yet.
        catalog_id = add(b"")
        pages_id = add(b"")
        regular_id = add(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /%s /Encoding /WinAnsiEncoding >>"
            % _BASE_FONTS[FONT_REGULAR].encode("ascii")
        )
        bold_id = add(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /%s /Encoding /WinAnsiEncoding >>"
            % _BASE_FONTS[FONT_BOLD].encode("ascii")
        )
        italic_id = add(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /%s /Encoding /WinAnsiEncoding >>"
            % _BASE_FONTS[FONT_ITALIC].encode("ascii")
        )

        page_ids: list[int] = []
        for page in self.pages:
            stream = page._stream()
            content_id = add(
                b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream)
            )
            annot_ids = [
                add(
                    b"<< /Type /Annot /Subtype /Link /Rect [%s %s %s %s] /Border [0 0 0] "
                    b"/A << /Type /Action /S /URI /URI (%s) >> >>"
                    % (
                        _num(link.x0), _num(link.y0), _num(link.x1), _num(link.y1),
                        _escape(link.uri),
                    )
                )
                for link in page._links
            ]
            annots = (
                b" /Annots [%s]" % b" ".join(b"%d 0 R" % i for i in annot_ids)
                if annot_ids
                else b""
            )
            page_id = add(
                b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %s %s] "
                b"/Resources << /Font << /%s %d 0 R /%s %d 0 R /%s %d 0 R >> >> "
                b"/Contents %d 0 R%s >>"
                % (
                    pages_id, _num(self.width), _num(self.height),
                    FONT_REGULAR.encode("ascii"), regular_id,
                    FONT_BOLD.encode("ascii"), bold_id,
                    FONT_ITALIC.encode("ascii"), italic_id,
                    content_id, annots,
                )
            )
            page_ids.append(page_id)

        objects[pages_id - 1] = (
            b"<< /Type /Pages /Count %d /Kids [%s] >>"
            % (len(page_ids), b" ".join(b"%d 0 R" % i for i in page_ids))
        )
        objects[catalog_id - 1] = b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id

        info_id = 0
        if self.title:
            info_id = add(b"<< /Title (%s) >>" % _escape(self.title))

        out = bytearray(b"%PDF-1.4\n")
        # A binary comment, so tools that sniff text-vs-binary get it right.
        out += b"%\xe2\xe3\xcf\xd3\n"
        offsets: list[int] = []
        for number, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += b"%d 0 obj\n" % number + body + b"\nendobj\n"

        xref_at = len(out)
        out += b"xref\n0 %d\n" % (len(objects) + 1)
        out += b"0000000000 65535 f \n"
        for offset in offsets:
            out += b"%010d 00000 n \n" % offset
        trailer = b"<< /Size %d /Root %d 0 R" % (len(objects) + 1, catalog_id)
        if info_id:
            trailer += b" /Info %d 0 R" % info_id
        trailer += b" >>"
        out += b"trailer\n" + trailer + b"\nstartxref\n%d\n%%%%EOF\n" % xref_at
        return bytes(out)
