"""Minimal test runner.

Delegates to pytest when it is installed. When it is not, it discovers and runs the
same `test_*` functions directly, so the suite is executable in any environment that
can import the application. The tests are ordinary pytest tests — this runner exists
so "can I verify this works?" never depends on having a test framework available.

    python3 -m scripts.run_tests            # all suites
    python3 -m scripts.run_tests tenancy    # only files matching a substring
"""

from __future__ import annotations

import importlib
import inspect
import sys
import traceback
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

TESTS_DIR = BACKEND / "tests"

GREEN, RED, YELLOW, DIM, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[0m"


def _discover(pattern: str) -> list[Path]:
    return sorted(
        p
        for p in TESTS_DIR.glob("test_*.py")
        if not pattern or pattern.lower() in p.stem.lower()
    )


def _run_module(path: Path) -> tuple[int, int, list[str]]:
    module_name = f"tests.{path.stem}"
    module = importlib.import_module(module_name)

    functions = [
        (name, fn)
        for name, fn in inspect.getmembers(module, inspect.isfunction)
        if name.startswith("test_") and fn.__module__ == module_name
    ]

    passed = failed = 0
    failures: list[str] = []
    print(f"\n{path.stem}")

    for name, fn in functions:
        # Skip anything that needs pytest fixtures we are not providing.
        required = [
            p
            for p in inspect.signature(fn).parameters.values()
            if p.default is inspect.Parameter.empty
        ]
        if required:
            print(f"  {YELLOW}skip{RESET} {name} {DIM}(needs pytest fixtures){RESET}")
            continue

        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failed += 1
            detail = traceback.format_exc(limit=6)
            failures.append(f"{module_name}::{name}\n{detail}")
            print(f"  {RED}FAIL{RESET} {name} {DIM}{exc.__class__.__name__}: {exc}{RESET}")
        else:
            passed += 1
            print(f"  {GREEN}pass{RESET} {name}")

    return passed, failed, failures


def main() -> int:
    pattern = sys.argv[1] if len(sys.argv) > 1 else ""

    try:
        import pytest  # noqa: F401
    except ImportError:
        pass
    else:
        import subprocess

        print(f"{DIM}pytest detected — delegating.{RESET}")
        args = [sys.executable, "-m", "pytest", "-q", str(TESTS_DIR)]
        if pattern:
            args += ["-k", pattern]
        return subprocess.call(args, cwd=str(BACKEND))

    print(f"{DIM}pytest not installed — running tests directly.{RESET}")

    total_passed = total_failed = 0
    all_failures: list[str] = []

    for path in _discover(pattern):
        passed, failed, failures = _run_module(path)
        total_passed += passed
        total_failed += failed
        all_failures.extend(failures)

    print(f"\n{'─' * 60}")
    if all_failures:
        print(f"\n{RED}FAILURES{RESET}\n")
        for failure in all_failures:
            print(failure)

    colour = RED if total_failed else GREEN
    print(f"{colour}{total_passed} passed, {total_failed} failed{RESET}\n")
    return 1 if total_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
