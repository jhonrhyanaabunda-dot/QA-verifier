"""Knowledge-base loading and content ingestion."""

from __future__ import annotations

from pathlib import Path

from app.core.errors import KnowledgeValidationError
from app.domain.enums import BlockType, SourceFormat
from app.modules.ingestion.service import IngestionService
from app.modules.knowledge.loader import KnowledgeLoader
from tests.conftest import BACKEND, FIXTURE_KNOWLEDGE, build_container

PRODUCTION_KNOWLEDGE = BACKEND.parent / "knowledge"


# --- knowledge base ---------------------------------------------------------


def test_fixture_knowledge_loads_without_fatal_issues() -> None:
    kb = KnowledgeLoader(FIXTURE_KNOWLEDGE).load(strict=False)
    assert not kb.fatal_issues, [str(i) for i in kb.fatal_issues]
    assert kb.records, "The fixture knowledge base produced no searchable records."


def test_shipped_knowledge_base_is_schema_valid() -> None:
    """Every YAML file shipped in knowledge/ must satisfy its schema."""
    kb = KnowledgeLoader(PRODUCTION_KNOWLEDGE).load(strict=False)
    assert not kb.fatal_issues, [str(i) for i in kb.fatal_issues]
    assert len(kb.clients) == 11, f"Expected 11 dealerships, found {len(kb.clients)}."


def test_every_seeded_dealer_declares_its_intake_gaps() -> None:
    """Unknown values must be recorded as gaps, never silently absent."""
    kb = KnowledgeLoader(PRODUCTION_KNOWLEDGE).load(strict=False)
    for slug, profile in kb.clients.items():
        if profile.status == "pending_intake":
            assert profile.intake_gaps, (
                f"{slug} is pending intake but lists no gaps, so UNSUPPORTED verdicts "
                "would not be able to say what is missing."
            )


def test_malformed_knowledge_file_fails_loudly(tmp_path: Path = None) -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        (root / "clients").mkdir()
        (root / "clients" / "broken.yaml").write_text(
            "schema_version: 1\nslug: broken\n", encoding="utf-8"
        )
        try:
            KnowledgeLoader(root).load(strict=True)
        except KnowledgeValidationError as exc:
            assert exc.details.get("issues")
            return
    raise AssertionError("A knowledge file missing required fields loaded silently.")


def test_records_carry_provenance_and_locators() -> None:
    container = build_container()
    for record in container.knowledge_base.records:
        assert record.locator and "#" in record.locator, (
            f"Record {record.id} has no auditable locator."
        )
        assert record.text.strip(), f"Record {record.id} has no quotable text."


def test_vocabulary_is_derived_from_the_knowledge_tree() -> None:
    """Adding an OEM must be a data change, not a code change."""
    container = build_container()
    scope = container.repository.scope_for("example-motors")
    vocabulary = container.repository.vocabulary(scope)
    assert "vertex" in vocabulary.models
    assert set(vocabulary.trims_for("Vertex")) == {"Base", "Sport"}


# --- ingestion --------------------------------------------------------------


def test_markdown_preserves_headings_lists_and_tables() -> None:
    markdown = """# Title

Intro paragraph with 225 horsepower.

## Specs

| Attribute | Value |
| --- | --- |
| Horsepower | 225 hp |
| Torque | 163 lb-ft |

- First bullet
- Second bullet
"""
    document = IngestionService().ingest(markdown, source_format=SourceFormat.MARKDOWN)
    kinds = {b.type for b in document.blocks}
    assert BlockType.HEADING in kinds
    assert BlockType.TABLE_ROW in kinds
    assert BlockType.LIST_ITEM in kinds
    assert document.title == "Title"

    rows = [b for b in document.blocks if b.type is BlockType.TABLE_ROW]
    assert "Horsepower: 225 hp" in rows[0].text, "Table rows must stay readable as facts."


def test_html_drops_navigation_and_script_noise() -> None:
    html = """<html><head><title>Page</title><script>var x = 'best SUV ever';</script></head>
    <body><nav>Home About</nav><h1>2026 Vertex</h1>
    <p>It makes 201 horsepower.</p><footer>Copyright 2026</footer></body></html>"""
    document = IngestionService().ingest(html, source_format=SourceFormat.HTML)
    text = document.raw_text
    assert "201 horsepower" in text
    assert "best SUV ever" not in text, "Script content leaked into the document."
    assert "Home About" not in text, "Navigation leaked into the document."


def test_format_detection() -> None:
    service = IngestionService()
    assert service.detect_format(raw="# Heading\n\ntext") is SourceFormat.MARKDOWN
    assert service.detect_format(raw="<html><p>hi</p></html>") is SourceFormat.HTML
    assert service.detect_format(raw=b"%PDF-1.7 ...") is SourceFormat.PDF
    assert service.detect_format(filename="a.docx", raw=b"PK\x03\x04") is SourceFormat.DOCX
    assert service.detect_format(raw="just some words") is SourceFormat.TEXT


def test_heading_context_flows_into_claim_locators() -> None:
    container = build_container()
    scope = container.repository.scope_for("example-motors")
    document = IngestionService().ingest(
        "# 2026 Aurora Vertex\n\n## Performance\n\nIt produces 201 horsepower.\n",
        source_format=SourceFormat.MARKDOWN,
    )
    claims = container.extraction.extract(document, scope).claims
    assert claims, "No claim extracted from a section with a clear specification."
    assert "Performance" in claims[0].locator
    assert claims[0].vehicle is not None, "Section heading context did not resolve the vehicle."
    assert claims[0].vehicle.model == "Vertex"
