"""Validate every YAML file in the knowledge tree.

Run this in CI on every change to `knowledge/`. A malformed spec pack does not crash
the platform — it silently removes evidence, which makes correct content report as
unverifiable. Catching that at merge time is far cheaper than debugging it from a
report a week later.

    python3 -m scripts.validate_knowledge
    python3 -m scripts.validate_knowledge --root ../knowledge --strict

Exit code 1 on any fatal issue; warnings alone exit 0.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.modules.knowledge.loader import KnowledgeLoader  # noqa: E402

GREEN, RED, YELLOW, DIM, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[0m"


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate the ATE knowledge base.")
    parser.add_argument(
        "--root",
        default=str(BACKEND.parent / "knowledge"),
        help="Knowledge tree root (default: ../knowledge).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings as failures (recommended in CI once intake is complete).",
    )
    args = parser.parse_args()

    root = Path(args.root).resolve()
    print(f"Validating {root}\n")

    kb = KnowledgeLoader(root).load(strict=False)
    stats = kb.stats()

    print(f"  dealerships    {stats['clients']}")
    print(f"  manufacturers  {stats['brands']}")
    print(f"  spec packs     {stats['spec_packs']}")
    print(f"  QA rule packs  {stats['qa_packs']}")
    print(f"  style guides   {stats['style_packs']}")
    print(f"  records        {stats['records']}")

    fatal = [i for i in kb.issues if i.fatal]
    warnings = [i for i in kb.issues if not i.fatal]

    if fatal:
        print(f"\n{RED}{len(fatal)} error(s){RESET}")
        for issue in fatal:
            print(f"  {RED}✗{RESET} {issue.path}: {issue.message}")

    if warnings:
        print(f"\n{YELLOW}{len(warnings)} warning(s){RESET}")
        for issue in warnings:
            print(f"  {YELLOW}!{RESET} {issue.path}: {issue.message}")

    # Every dealership must be able to explain its own gaps, otherwise UNSUPPORTED
    # verdicts cannot tell a reviewer what to go and fetch.
    silent_gaps = [
        slug
        for slug, profile in kb.clients.items()
        if profile.status == "pending_intake" and not profile.intake_gaps
    ]
    if silent_gaps:
        print(f"\n{YELLOW}Dealerships pending intake with no declared gaps:{RESET}")
        for slug in silent_gaps:
            print(f"  ! {slug}")

    if fatal:
        print(f"\n{RED}FAILED{RESET} — fix the errors above before reindexing.\n")
        return 1
    if warnings and args.strict:
        print(f"\n{RED}FAILED{RESET} (strict mode: warnings are errors)\n")
        return 1

    print(f"\n{GREEN}OK{RESET} — every knowledge file satisfies its schema.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
