"""Load the knowledge base into the vector store.

Reads `knowledge/`, validates it, embeds every record, and writes it to pgvector (or
the in-memory store when no database is configured). Records the sync in
`knowledge_sync_log` so a verdict can always be traced back to the data that produced
it.

    python3 -m scripts.reindex_knowledge
    python3 -m scripts.reindex_knowledge --dry-run
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.core.config import get_settings  # noqa: E402
from app.core.di import Container  # noqa: E402

GREEN, RED, YELLOW, DIM, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[0m"


def main() -> int:
    parser = argparse.ArgumentParser(description="Reindex the ATE knowledge base.")
    parser.add_argument("--dry-run", action="store_true", help="Validate and report only.")
    args = parser.parse_args()

    settings = get_settings()
    container = Container(settings=settings)

    print(f"Knowledge root: {settings.knowledge_root}")
    kb = container.knowledge_base
    stats = kb.stats()

    fatal = kb.fatal_issues
    if fatal:
        print(f"\n{RED}{len(fatal)} fatal issue(s) — refusing to index.{RESET}")
        for issue in fatal:
            print(f"  ✗ {issue.path}: {issue.message}")
        print(
            "\nIndexing a knowledge base with invalid files would silently drop evidence "
            "and make correct content report as unverifiable.\n"
        )
        return 1

    for issue in kb.issues:
        print(f"  {YELLOW}!{RESET} {issue.path}: {issue.message}")

    print(
        f"\n  dealerships {stats['clients']}  ·  spec packs {stats['spec_packs']}  ·  "
        f"records {stats['records']}"
    )

    if args.dry_run:
        print(f"\n{DIM}Dry run — nothing was written.{RESET}\n")
        return 0

    # Provision the pgvector schema when a database is configured.
    factory = container.session_factory
    if factory is not None:
        try:
            from app.db.session import get_engine
            from app.modules.retrieval.vector_store import PgVectorStore

            store = PgVectorStore(get_engine(settings), dimension=settings.embedding_dim)
            store.ensure_schema()
            print(f"{DIM}pgvector schema ensured.{RESET}")
        except Exception as exc:  # noqa: BLE001
            print(f"{YELLOW}Could not provision pgvector ({exc}); using in-memory index.{RESET}")

    indexed = container.retrieval.index()
    print(f"\n{GREEN}Indexed {indexed} record(s).{RESET}")

    if factory is not None:
        try:
            from app.db.models import KnowledgeSyncLog

            session = factory()
            try:
                session.add(
                    KnowledgeSyncLog(
                        actor_email="cli",
                        clients=stats["clients"],
                        spec_packs=stats["spec_packs"],
                        records=stats["records"],
                        issues=[str(i) for i in kb.issues],
                        succeeded=True,
                    )
                )
                session.commit()
            finally:
                session.close()
        except Exception as exc:  # noqa: BLE001
            print(f"{YELLOW}Could not write the sync log ({exc}).{RESET}")

    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
