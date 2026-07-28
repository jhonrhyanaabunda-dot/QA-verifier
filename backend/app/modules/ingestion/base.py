"""Ingestion contracts.

A parser turns one input format into an ordered list of `ContentBlock`s. The
`BlockBuilder` helper is shared by every parser so that heading trails, list depth,
and table coordinates are assembled identically regardless of source format — a
claim's locator must mean the same thing whether the content arrived as DOCX or as a
scraped URL.

Adding a format means writing a `DocumentParser` and registering it; the ingestion
service and everything downstream are untouched.
"""

from __future__ import annotations

from typing import Optional, Protocol, Union

from app.domain.enums import BlockType, SourceFormat
from app.domain.models import ContentBlock
from app.domain.text import normalize_text

#: Parsers accept text or raw bytes depending on the format.
RawInput = Union[str, bytes]


class DocumentParser(Protocol):
    """Converts one source format into normalized content blocks."""

    format: SourceFormat

    def can_parse(self, source_format: SourceFormat) -> bool: ...

    def parse(self, raw: RawInput) -> "ParseResult": ...


class ParseResult:
    """Blocks plus whatever metadata the parser recovered."""

    __slots__ = ("blocks", "title", "metadata")

    def __init__(
        self,
        blocks: list[ContentBlock],
        title: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> None:
        self.blocks = blocks
        self.title = title
        self.metadata = metadata or {}


class BlockBuilder:
    """Accumulates blocks while tracking the enclosing heading trail.

    The heading trail is what turns "Paragraph #8" into "2026 Camry › Performance ›
    Paragraph #8" in a report, which is the difference between a reviewer finding the
    offending sentence in five seconds and hunting for it.
    """

    def __init__(self) -> None:
        self._blocks: list[ContentBlock] = []
        self._section: list[str] = []

    @property
    def blocks(self) -> list[ContentBlock]:
        return self._blocks

    def heading(self, text: str, level: int) -> None:
        text = normalize_text(text)
        if not text:
            return
        level = max(1, min(6, level))
        # Pop the trail back to this heading's parent, then push.
        self._section = self._section[: level - 1]
        while len(self._section) < level - 1:
            self._section.append("")
        self._section.append(text)
        self._add(BlockType.HEADING, text, level=level)

    def paragraph(self, text: str) -> None:
        text = normalize_text(text)
        if text:
            self._add(BlockType.PARAGRAPH, text)

    def list_item(self, text: str, depth: int = 1) -> None:
        text = normalize_text(text)
        if text:
            self._add(BlockType.LIST_ITEM, text, list_depth=depth)

    def quote(self, text: str) -> None:
        text = normalize_text(text)
        if text:
            self._add(BlockType.QUOTE, text)

    def code(self, text: str) -> None:
        if text.strip():
            self._add(BlockType.CODE, text.rstrip())

    def table_row(
        self,
        cells: list[str],
        *,
        table_id: str,
        row: int,
        headers: Optional[list[str]] = None,
    ) -> None:
        """Render a table row as a readable sentence-like string.

        Tables carry a large share of automotive specification claims, so rows are
        flattened into "Horsepower: 225 hp | Torque: 163 lb-ft" rather than discarded
        — the extractor can then read them exactly like prose.
        """
        cells = [normalize_text(c) for c in cells]
        if not any(cells):
            return

        if len(cells) == 2 and cells[0]:
            # A two-column table is a key/value spec sheet: the first cell names the
            # attribute and the header ("Attribute", "Spec") carries no information.
            # Rendering it as "Horsepower: 225 hp" is what lets the claim extractor
            # read a spec table exactly as it reads prose.
            text = f"{cells[0]}: {cells[1]}"
        elif headers and len(headers) == len(cells):
            text = " | ".join(f"{h}: {c}" for h, c in zip(headers, cells) if c)
        else:
            text = " | ".join(c for c in cells if c)
        if text:
            self._add(
                BlockType.TABLE_ROW,
                text,
                table_id=table_id,
                row=row,
                column_headers=headers or [],
            )

    def _add(self, block_type: BlockType, text: str, **kwargs: object) -> None:
        self._blocks.append(
            ContentBlock(
                index=len(self._blocks),
                type=block_type,
                text=text,
                section_path=[s for s in self._section if s],
                **kwargs,  # type: ignore[arg-type]
            )
        )
