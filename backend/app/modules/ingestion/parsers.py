"""Format-specific parsers.

Plain text, Markdown, and HTML parse with the standard library alone, which keeps the
core pipeline runnable in any environment. PDF, DOCX, and URL ingestion need optional
third-party packages; each raises a precise, actionable `UnsupportedFormatError`
naming the missing package rather than failing with an opaque `ImportError`.
"""

from __future__ import annotations

import html
import io
import re
from html.parser import HTMLParser
from typing import Optional

from app.core.errors import IngestionError, UnsupportedFormatError
from app.domain.enums import SourceFormat
from app.modules.ingestion.base import BlockBuilder, ParseResult, RawInput


def _as_text(raw: RawInput, *, label: str) -> str:
    if isinstance(raw, bytes):
        for encoding in ("utf-8", "utf-16", "latin-1"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        raise IngestionError(f"Could not decode {label} input as text.")
    return raw


# ---------------------------------------------------------------------------
# Plain text
# ---------------------------------------------------------------------------


class TextParser:
    """Blank-line-delimited paragraphs; ALL-CAPS or short trailing-colon lines
    are promoted to headings, which is how plain-text briefs are usually written."""

    format = SourceFormat.TEXT

    def can_parse(self, source_format: SourceFormat) -> bool:
        return source_format is SourceFormat.TEXT

    def parse(self, raw: RawInput) -> ParseResult:
        text = _as_text(raw, label="text")
        builder = BlockBuilder()
        title: Optional[str] = None

        for chunk in re.split(r"\n\s*\n", text):
            chunk = chunk.strip()
            if not chunk:
                continue
            if self._looks_like_heading(chunk):
                if title is None:
                    title = chunk.rstrip(":")
                builder.heading(chunk.rstrip(":"), level=1 if title == chunk.rstrip(":") else 2)
            elif re.match(r"^\s*[-*•]\s+", chunk):
                for line in chunk.splitlines():
                    builder.list_item(re.sub(r"^\s*[-*•]\s+", "", line))
            else:
                builder.paragraph(" ".join(chunk.split("\n")))

        return ParseResult(builder.blocks, title=title)

    @staticmethod
    def _looks_like_heading(chunk: str) -> bool:
        if "\n" in chunk or len(chunk) > 90:
            return False
        stripped = chunk.rstrip(":")
        if chunk.endswith(":") and len(stripped.split()) <= 10:
            return True
        letters = [c for c in stripped if c.isalpha()]
        return bool(letters) and all(c.isupper() for c in letters) and len(letters) > 3


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------


class MarkdownParser:
    """ATX headings, bullet/ordered lists, blockquotes, fenced code, and pipe tables."""

    format = SourceFormat.MARKDOWN

    _HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
    _BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
    _ORDERED = re.compile(r"^(\s*)\d+[.)]\s+(.*)$")
    _QUOTE = re.compile(r"^>\s?(.*)$")
    _FENCE = re.compile(r"^\s*(```|~~~)")
    _TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")

    def can_parse(self, source_format: SourceFormat) -> bool:
        return source_format is SourceFormat.MARKDOWN

    def parse(self, raw: RawInput) -> ParseResult:
        text = _as_text(raw, label="markdown")
        builder = BlockBuilder()
        title: Optional[str] = None

        lines = text.splitlines()
        paragraph: list[str] = []
        in_fence = False
        fence_buffer: list[str] = []
        table_id = 0
        table_headers: list[str] = []
        table_row = 0
        i = 0

        def flush_paragraph() -> None:
            if paragraph:
                builder.paragraph(" ".join(paragraph))
                paragraph.clear()

        while i < len(lines):
            line = lines[i]

            if self._FENCE.match(line):
                if in_fence:
                    builder.code("\n".join(fence_buffer))
                    fence_buffer.clear()
                in_fence = not in_fence
                i += 1
                continue
            if in_fence:
                fence_buffer.append(line)
                i += 1
                continue

            if not line.strip():
                flush_paragraph()
                table_headers, table_row = [], 0
                i += 1
                continue

            heading = self._HEADING.match(line)
            if heading:
                flush_paragraph()
                level, content = len(heading.group(1)), heading.group(2).strip()
                if title is None and level == 1:
                    title = content
                builder.heading(content, level)
                i += 1
                continue

            # Pipe table: header row followed by a separator row.
            if "|" in line and i + 1 < len(lines) and self._TABLE_SEP.match(lines[i + 1]):
                flush_paragraph()
                table_id += 1
                table_headers = self._split_row(line)
                table_row = 0
                i += 2
                while i < len(lines) and "|" in lines[i] and lines[i].strip():
                    table_row += 1
                    builder.table_row(
                        self._split_row(lines[i]),
                        table_id=f"T{table_id}",
                        row=table_row,
                        headers=table_headers,
                    )
                    i += 1
                continue

            bullet = self._BULLET.match(line) or self._ORDERED.match(line)
            if bullet:
                flush_paragraph()
                depth = 1 + len(bullet.group(1)) // 2
                builder.list_item(bullet.group(2), depth=depth)
                i += 1
                continue

            quote = self._QUOTE.match(line)
            if quote:
                flush_paragraph()
                builder.quote(quote.group(1))
                i += 1
                continue

            paragraph.append(line.strip())
            i += 1

        flush_paragraph()
        if in_fence and fence_buffer:
            builder.code("\n".join(fence_buffer))

        return ParseResult(builder.blocks, title=title)

    @staticmethod
    def _split_row(line: str) -> list[str]:
        return [c.strip() for c in line.strip().strip("|").split("|")]


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------


class _HTMLCollector(HTMLParser):
    """Stdlib HTML walker.

    Deliberately not BeautifulSoup: HTML is the most common paste-in format and the
    core pipeline should not require a third-party parser to handle it. `<script>`,
    `<style>`, `<nav>`, and `<footer>` content is dropped so boilerplate navigation
    never becomes a "claim".
    """

    _SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "head"}
    _BLOCK = {"p", "div", "section", "article", "br", "hr"}

    def __init__(self, builder: BlockBuilder) -> None:
        super().__init__(convert_charrefs=True)
        self.builder = builder
        self.title: Optional[str] = None
        self._buffer: list[str] = []
        self._skip_depth = 0
        self._mode: Optional[str] = None
        self._heading_level = 1
        self._list_depth = 0
        self._table_id = 0
        self._table_row = 0
        self._table_headers: list[str] = []
        self._cells: list[str] = []
        self._in_header_row = False

    # -- helpers --

    def _flush(self) -> None:
        text = " ".join(" ".join(self._buffer).split())
        self._buffer.clear()
        if not text:
            self._mode = None
            return
        if self._mode == "heading":
            if self.title is None and self._heading_level == 1:
                self.title = text
            self.builder.heading(text, self._heading_level)
        elif self._mode == "li":
            self.builder.list_item(text, depth=max(1, self._list_depth))
        elif self._mode == "quote":
            self.builder.quote(text)
        elif self._mode == "cell":
            self._cells.append(text)
        else:
            self.builder.paragraph(text)
        if self._mode != "cell":
            self._mode = None

    # -- HTMLParser hooks --

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag in self._SKIP:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return

        if re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self._mode = "heading"
            self._heading_level = int(tag[1])
        elif tag in ("ul", "ol"):
            self._flush()
            self._list_depth += 1
        elif tag == "li":
            self._flush()
            self._mode = "li"
        elif tag == "blockquote":
            self._flush()
            self._mode = "quote"
        elif tag == "table":
            self._flush()
            self._table_id += 1
            self._table_row = 0
            self._table_headers = []
        elif tag == "tr":
            self._flush()
            self._cells = []
            self._in_header_row = False
        elif tag in ("td", "th"):
            self._flush()
            self._mode = "cell"
            if tag == "th":
                self._in_header_row = True
        elif tag in self._BLOCK:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return

        if tag in ("td", "th"):
            self._flush()
            self._mode = None
        elif tag == "tr":
            self._flush()
            if self._in_header_row and not self._table_headers:
                self._table_headers = list(self._cells)
            elif self._cells:
                self._table_row += 1
                self.builder.table_row(
                    self._cells,
                    table_id=f"T{self._table_id}",
                    row=self._table_row,
                    headers=self._table_headers,
                )
            self._cells = []
        elif tag in ("ul", "ol"):
            self._flush()
            self._list_depth = max(0, self._list_depth - 1)
        elif tag in ("li", "blockquote", "table") or re.fullmatch(r"h[1-6]", tag):
            self._flush()
        elif tag in self._BLOCK:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if data.strip():
            self._buffer.append(html.unescape(data))

    def close(self) -> None:  # type: ignore[override]
        super().close()
        self._flush()


class HTMLParserAdapter:
    format = SourceFormat.HTML

    def can_parse(self, source_format: SourceFormat) -> bool:
        return source_format is SourceFormat.HTML

    def parse(self, raw: RawInput) -> ParseResult:
        text = _as_text(raw, label="html")
        builder = BlockBuilder()
        collector = _HTMLCollector(builder)
        try:
            collector.feed(text)
            collector.close()
        except Exception as exc:  # pragma: no cover - defensive
            raise IngestionError(f"Failed to parse HTML: {exc}") from exc

        title = collector.title
        if title is None:
            match = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
            if match:
                title = html.unescape(match.group(1)).strip()
        return ParseResult(builder.blocks, title=title)


# ---------------------------------------------------------------------------
# PDF (optional dependency: PyMuPDF)
# ---------------------------------------------------------------------------


class PDFParser:
    """PDF ingestion via PyMuPDF.

    Uses per-span font size to infer headings: automotive PDFs (brochures, spec
    sheets) rarely carry semantic structure, so visual weight is the only heading
    signal available.
    """

    format = SourceFormat.PDF

    def can_parse(self, source_format: SourceFormat) -> bool:
        return source_format is SourceFormat.PDF

    def parse(self, raw: RawInput) -> ParseResult:
        try:
            import fitz  # type: ignore  # PyMuPDF
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise UnsupportedFormatError(
                "PDF ingestion requires PyMuPDF. Install it with: pip install pymupdf",
                details={"missing_package": "pymupdf"},
            ) from exc

        if isinstance(raw, str):
            raw = raw.encode("latin-1", errors="ignore")

        builder = BlockBuilder()
        title: Optional[str] = None

        with fitz.open(stream=io.BytesIO(raw), filetype="pdf") as document:  # type: ignore[attr-defined]
            meta_title = (document.metadata or {}).get("title")
            if meta_title and meta_title.strip():
                title = meta_title.strip()

            body_size = self._modal_font_size(document)
            for page in document:
                blocks = page.get_text("dict").get("blocks", [])
                for block in blocks:
                    for line in block.get("lines", []):
                        spans = line.get("spans", [])
                        text = " ".join(s.get("text", "") for s in spans).strip()
                        if not text:
                            continue
                        size = max((s.get("size", body_size) for s in spans), default=body_size)
                        if size >= body_size * 1.45:
                            builder.heading(text, level=1)
                            if title is None:
                                title = text
                        elif size >= body_size * 1.15:
                            builder.heading(text, level=2)
                        elif re.match(r"^\s*[-*•]\s+", text):
                            builder.list_item(re.sub(r"^\s*[-*•]\s+", "", text))
                        else:
                            builder.paragraph(text)

        return ParseResult(builder.blocks, title=title, metadata={"parser": "pymupdf"})

    @staticmethod
    def _modal_font_size(document) -> float:  # noqa: ANN001
        sizes: dict[float, int] = {}
        for page in document:
            for block in page.get_text("dict").get("blocks", []):
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        size = round(float(span.get("size", 10)), 1)
                        sizes[size] = sizes.get(size, 0) + len(span.get("text", ""))
        return max(sizes, key=lambda k: sizes[k]) if sizes else 10.0


# ---------------------------------------------------------------------------
# DOCX (optional dependency: python-docx)
# ---------------------------------------------------------------------------


class DocxParser:
    """DOCX ingestion via python-docx, preserving heading styles and tables."""

    format = SourceFormat.DOCX

    def can_parse(self, source_format: SourceFormat) -> bool:
        return source_format is SourceFormat.DOCX

    def parse(self, raw: RawInput) -> ParseResult:
        try:
            import docx  # type: ignore  # python-docx
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise UnsupportedFormatError(
                "DOCX ingestion requires python-docx. Install it with: pip install python-docx",
                details={"missing_package": "python-docx"},
            ) from exc

        if isinstance(raw, str):
            raise IngestionError("DOCX input must be supplied as bytes.")

        document = docx.Document(io.BytesIO(raw))  # type: ignore[attr-defined]
        builder = BlockBuilder()
        title: Optional[str] = None

        core_title = getattr(document.core_properties, "title", None)
        if core_title and core_title.strip():
            title = core_title.strip()

        for paragraph in document.paragraphs:
            text = paragraph.text.strip()
            if not text:
                continue
            style = (paragraph.style.name or "").lower()
            heading = re.match(r"heading (\d)", style)
            if heading:
                level = int(heading.group(1))
                builder.heading(text, level)
                if title is None and level == 1:
                    title = text
            elif style.startswith("title"):
                builder.heading(text, 1)
                if title is None:
                    title = text
            elif "list" in style:
                builder.list_item(text)
            elif "quote" in style:
                builder.quote(text)
            else:
                builder.paragraph(text)

        for ti, table in enumerate(document.tables, start=1):
            headers: list[str] = []
            for ri, row in enumerate(table.rows):
                cells = [c.text.strip() for c in row.cells]
                if ri == 0:
                    headers = cells
                    continue
                builder.table_row(cells, table_id=f"T{ti}", row=ri, headers=headers)

        return ParseResult(builder.blocks, title=title, metadata={"parser": "python-docx"})


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def default_parsers() -> list:
    """Parsers registered by default, in resolution order."""
    return [
        TextParser(),
        MarkdownParser(),
        HTMLParserAdapter(),
        PDFParser(),
        DocxParser(),
    ]
