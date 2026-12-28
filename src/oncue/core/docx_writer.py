"""A minimal .docx writer on the standard library: headings, paragraphs and bullet items."""

import io
import re
import zipfile
from xml.sax.saxutils import escape

# A block is (kind, text) with kind "h1", "h2", "p" or "li".
Block = tuple[str, str]

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
# XML 1.0 forbids control characters other than tab, newline and carriage return, the surrogate
# range and U+FFFE/U+FFFF.
_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
_BULLET = "• "

_CONTENT_TYPES = (
    _DECL + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    "</Types>"
)
_ROOT_RELS = (
    _DECL + f'<Relationships xmlns="{_REL_NS}">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/></Relationships>'
)
_DOCUMENT_RELS = (
    _DECL + f'<Relationships xmlns="{_REL_NS}">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
    'Target="styles.xml"/></Relationships>'
)


def _style(style_id: str, name: str, size: int, *, bold: bool, before: int) -> str:
    return (f'<w:style w:type="paragraph" w:styleId="{style_id}"><w:name w:val="{name}"/>'
            '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>'
            f'<w:pPr><w:keepNext/><w:spacing w:before="{before}" w:after="120"/></w:pPr>'
            f'<w:rPr>{"<w:b/>" if bold else ""}<w:sz w:val="{size}"/></w:rPr></w:style>')


_STYLES = (
    _DECL + f'<w:styles xmlns:w="{_NS}">'
    '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>'
    '<w:sz w:val="22"/></w:rPr></w:rPrDefault>'
    '<w:pPrDefault><w:pPr><w:spacing w:after="120"/></w:pPr></w:pPrDefault></w:docDefaults>'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
    + _style("Heading1", "heading 1", 36, bold=True, before=240)
    + _style("Heading2", "heading 2", 28, bold=True, before=200)
    + "</w:styles>"
)


def clean_text(text: str) -> str:
    """The text without characters XML 1.0 cannot carry."""
    return _FORBIDDEN.sub("", text)


def _paragraph(kind: str, text: str) -> str:
    text = clean_text(text)
    if kind == "li":
        properties, text = '<w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr>', _BULLET + text
    elif kind in {"h1", "h2"}:
        properties = f'<w:pPr><w:pStyle w:val="Heading{kind[1]}"/></w:pPr>'
    elif kind == "p":
        properties = ""
    else:
        raise ValueError(f"unknown block kind: {kind!r}")
    quotes = {'"': "&quot;", "'": "&apos;"}
    # A line break inside a paragraph becomes a real break; Word folds a raw newline into a space.
    # The break must be a child of the run: directly under w:p, Word and textutil ignore it.
    pieces = "<w:br/>".join(f'<w:t xml:space="preserve">{escape(line, quotes)}</w:t>'
                            for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    return f"<w:p>{properties}<w:r>{pieces}</w:r></w:p>"


def paragraph_texts(blocks: list[Block]) -> list[str]:
    """The text each block shows in the document, in order (bullet items carry their bullet)."""
    return [(_BULLET if kind == "li" else "") + clean_text(text).replace("\r\n", "\n").replace("\r", "\n")
            for kind, text in blocks]


def build_docx(blocks: list[Block]) -> bytes:
    """A .docx package for the blocks; the same blocks always give the same bytes."""
    body = "".join(_paragraph(kind, text) for kind, text in blocks)
    document = (_DECL + f'<w:document xmlns:w="{_NS}"><w:body>{body}'
                '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
                '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="708" '
                'w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>')
    parts = (("[Content_Types].xml", _CONTENT_TYPES), ("_rels/.rels", _ROOT_RELS),
             ("word/document.xml", document), ("word/styles.xml", _STYLES),
             ("word/_rels/document.xml.rels", _DOCUMENT_RELS))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as package:
        for name, content in parts:
            info = zipfile.ZipInfo(name, _ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            package.writestr(info, content.encode("utf-8"))
    return buffer.getvalue()
