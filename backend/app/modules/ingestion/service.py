"""Content Ingestion module — public entry point.

Selects a parser, normalizes the result, and produces a `NormalizedDocument`. URL
ingestion is handled here rather than in a parser because fetching is an I/O concern
with its own failure modes (robots, JS rendering, redirects) that must not be
entangled with parsing.
"""

from __future__ import annotations

import logging
import re
from typing import Optional, Sequence

from app.core.errors import IngestionError, UnsupportedFormatError
from app.domain.enums import ContentType, SourceFormat
from app.domain.models import NormalizedDocument
from app.domain.text import normalize_text
from app.modules.ingestion.base import DocumentParser, RawInput
from app.modules.ingestion.parsers import default_parsers

logger = logging.getLogger(__name__)

#: Filename suffix → format, used when a caller uploads a file without declaring one.
_EXTENSION_MAP = {
    ".txt": SourceFormat.TEXT,
    ".text": SourceFormat.TEXT,
    ".md": SourceFormat.MARKDOWN,
    ".markdown": SourceFormat.MARKDOWN,
    ".html": SourceFormat.HTML,
    ".htm": SourceFormat.HTML,
    ".pdf": SourceFormat.PDF,
    ".docx": SourceFormat.DOCX,
}


class IngestionService:
    """Turns any supported input into a `NormalizedDocument`."""

    def __init__(self, parsers: Optional[Sequence[DocumentParser]] = None) -> None:
        self._parsers = list(parsers) if parsers is not None else default_parsers()

    # -- format resolution -------------------------------------------------

    @staticmethod
    def detect_format(
        *, filename: Optional[str] = None, raw: Optional[RawInput] = None
    ) -> SourceFormat:
        """Best-effort format detection from filename, then content sniffing."""
        if filename:
            lowered = filename.lower()
            for suffix, fmt in _EXTENSION_MAP.items():
                if lowered.endswith(suffix):
                    return fmt

        if isinstance(raw, bytes):
            if raw[:5] == b"%PDF-":
                return SourceFormat.PDF
            if raw[:2] == b"PK":  # DOCX is a zip container
                return SourceFormat.DOCX
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise UnsupportedFormatError(
                    "Binary input is neither PDF nor DOCX and is not valid UTF-8 text."
                )

        if isinstance(raw, str):
            head = raw.lstrip()[:600].lower()
            if head.startswith("<!doctype html") or "<html" in head or re.search(r"<(p|div|h[1-6])\b", head):
                return SourceFormat.HTML
            if re.search(r"^#{1,6}\s", raw, re.M) or re.search(r"^\s*[-*+]\s+\S", raw, re.M):
                return SourceFormat.MARKDOWN

        return SourceFormat.TEXT

    # -- ingestion ---------------------------------------------------------

    def ingest(
        self,
        raw: RawInput,
        *,
        source_format: Optional[SourceFormat] = None,
        filename: Optional[str] = None,
        content_type: ContentType = ContentType.OTHER,
        title: Optional[str] = None,
        source_uri: Optional[str] = None,
    ) -> NormalizedDocument:
        """Parse and normalize one document."""
        resolved = source_format or self.detect_format(filename=filename, raw=raw)
        if resolved is SourceFormat.URL:
            raise IngestionError("Use `ingest_url()` for URL sources.")

        parser = next((p for p in self._parsers if p.can_parse(resolved)), None)
        if parser is None:
            raise UnsupportedFormatError(
                f"No parser registered for format '{resolved}'.",
                details={"supported": [str(p.format) for p in self._parsers]},
            )

        result = parser.parse(raw)
        if not result.blocks:
            raise IngestionError(
                "The document produced no readable content. It may be empty, "
                "image-only, or password protected.",
                details={"format": str(resolved), "filename": filename},
            )

        raw_text = "\n\n".join(block.text for block in result.blocks)
        document = NormalizedDocument(
            title=title or result.title or (filename or "Untitled document"),
            source_format=resolved,
            content_type=content_type,
            source_uri=source_uri,
            blocks=result.blocks,
            raw_text=normalize_text(raw_text),
            metadata={"filename": filename, **result.metadata},
        )
        logger.info(
            "Ingested '%s' (%s): %d blocks, %d words",
            document.title,
            resolved,
            len(document.blocks),
            document.word_count,
        )
        return document

    def ingest_url(
        self,
        url: str,
        *,
        content_type: ContentType = ContentType.OTHER,
        render_javascript: bool = False,
        timeout_seconds: int = 30,
    ) -> NormalizedDocument:
        """Fetch a page and ingest it as HTML.

        `render_javascript=True` uses Playwright for pages whose content is assembled
        client-side — common for dealer inventory and offer widgets, where the facts
        that most need checking never appear in the raw HTML.
        """
        markup = (
            self._fetch_rendered(url, timeout_seconds)
            if render_javascript
            else self._fetch_static(url, timeout_seconds)
        )
        document = self.ingest(
            markup,
            source_format=SourceFormat.HTML,
            content_type=content_type,
            source_uri=url,
        )
        return document.model_copy(update={"source_format": SourceFormat.URL})

    # -- fetching ----------------------------------------------------------

    @staticmethod
    def _fetch_static(url: str, timeout_seconds: int) -> str:
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise UnsupportedFormatError(
                "URL ingestion requires httpx. Install it with: pip install httpx",
                details={"missing_package": "httpx"},
            ) from exc

        try:
            response = httpx.get(
                url,
                timeout=timeout_seconds,
                follow_redirects=True,
                headers={"User-Agent": "AutomotiveTruthEngine/1.0 (+content QA)"},
            )
            response.raise_for_status()
        except Exception as exc:
            raise IngestionError(f"Could not fetch {url}: {exc}") from exc
        return response.text

    @staticmethod
    def _fetch_rendered(url: str, timeout_seconds: int) -> str:
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise UnsupportedFormatError(
                "JavaScript rendering requires Playwright. Install with: "
                "pip install playwright && playwright install chromium",
                details={"missing_package": "playwright"},
            ) from exc

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                try:
                    page = browser.new_page(
                        user_agent="AutomotiveTruthEngine/1.0 (+content QA)"
                    )
                    page.goto(url, timeout=timeout_seconds * 1000, wait_until="networkidle")
                    return page.content()
                finally:
                    browser.close()
        except Exception as exc:
            raise IngestionError(f"Could not render {url}: {exc}") from exc
