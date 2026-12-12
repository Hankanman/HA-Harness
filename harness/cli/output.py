"""What the command line prints with."""

from __future__ import annotations

import os
import sys
from typing import Any

#: What the harness is run as, for the commands it suggests.
PROG = os.environ.get("HARNESS_PROG", "harness")

GREEN = "\033[0;32m"
RED = "\033[0;31m"
YELLOW = "\033[0;33m"
DIM = "\033[2m"
BOLD = "\033[1m"
RESET = "\033[0m"


def colour(text: str, code: str) -> str:
    """Colour text when stdout is a terminal.

    Args:
        text: The text to colour.
        code: The ANSI escape to wrap it in.

    Returns:
        The text, wrapped only if colour will be rendered.
    """
    if not sys.stdout.isatty():
        return text
    return f"{code}{text}{RESET}"


def run_checks(results: list[Any], *, verbose: bool) -> list[Any]:
    """Print check results (``.passed``, ``.name``, ``.detail``, ``.notes``).

    Returns:
        The failures.
    """
    failures = [result for result in results if not result.passed]
    for result in results:
        mark = colour("PASS", GREEN) if result.passed else colour("FAIL", RED)
        print(f"{mark}  {result.name}: {result.detail}")
        if result.notes and (not result.passed or verbose):
            for note in result.notes:
                if note:
                    print(f"      {colour(note, DIM)}")
    return failures
