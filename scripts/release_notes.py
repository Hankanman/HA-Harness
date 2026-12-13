"""Write a release's notes from the commits since the last one.

Commits follow the conventional-commit style (``fix(sources): ...``,
``feat!: ...``), so they sort into sections: breaking changes first, then
features, fixes, documentation and maintenance. A breaking change is a ``!``
before the colon, or a ``BREAKING CHANGE:`` line in the body, whose text is
shown. GitHub's own generated notes are a flat list of pull-request titles,
which for a large release is unreadable and says nothing about what breaks.

Usage: ``release_notes.py PREVIOUS CURRENT [--home-assistant X.Y.Z]``. Prints
Markdown. Standard library only, so CI can run it before anything is installed.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
import os
import re
import subprocess

#: Sections, in the order they are shown, and the commit types that go in each.
SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Features", ("feat",)),
    ("Fixes", ("fix", "perf")),
    ("Documentation", ("docs",)),
    ("Maintenance", ("ci", "chore", "test", "refactor", "build", "style")),
)
_SUBJECT = re.compile(
    r"^(?P<type>\w+)(?:\((?P<scope>[^)]*)\))?(?P<bang>!)?: (?P<text>.+)$"
)
_SEP_FIELD, _SEP_RECORD = "\x1f", "\x1e"


def commits(previous: str, current: str) -> list[tuple[str, str, str]]:
    """``(sha, subject, body)`` for each commit in ``previous..current``, oldest first."""
    out = subprocess.run(
        [
            "git",
            "log",
            "--reverse",
            "--no-merges",
            f"--format=%H{_SEP_FIELD}%s{_SEP_FIELD}%b{_SEP_RECORD}",
            f"{previous}..{current}",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    rows = []
    for record in out.split(_SEP_RECORD):
        if record.strip():
            sha, subject, body = record.strip("\n").split(_SEP_FIELD, 2)
            rows.append((sha, subject, body))
    return rows


def _breaking(subject: str, body: str) -> list[str]:
    """What a commit says it breaks, if it does."""
    notes = [
        match.group(1).strip()
        for match in re.finditer(r"^BREAKING[ -]CHANGE:\s*(.+)$", body, re.MULTILINE)
    ]
    parsed = _SUBJECT.match(subject)
    if parsed and parsed["bang"] and not notes:
        notes = [parsed["text"]]
    return notes


def render(
    rows: Iterable[tuple[str, str, str]],
    *,
    repo: str = "",
    home_assistant: str = "",
    previous: str = "",
    current: str = "",
) -> str:
    """The notes, as Markdown.

    Args:
        rows: ``(sha, subject, body)`` for each commit.
        repo: ``owner/name``, to link each commit.
        home_assistant: The Home Assistant release this one is for.
        previous: The last release's tag, for the changelog link.
        current: This release's tag.

    Returns:
        The notes.
    """
    by_section: dict[str, list[str]] = {title: [] for title, _ in SECTIONS}
    by_section["Other"] = []
    breaking: list[str] = []
    for sha, subject, body in rows:
        parsed = _SUBJECT.match(subject)
        if subject.startswith("chore(release)"):
            continue
        link = (
            f"[`{sha[:7]}`](https://github.com/{repo}/commit/{sha})"
            if repo
            else f"`{sha[:7]}`"
        )
        if parsed is None:
            by_section["Other"].append(f"- {subject} ({link})")
            continue
        scope = f"**{parsed['scope']}**: " if parsed["scope"] else ""
        line = f"- {scope}{parsed['text']} ({link})"
        breaking.extend(
            f"- {scope}{note} ({link})" for note in _breaking(subject, body)
        )
        title = next((t for t, types in SECTIONS if parsed["type"] in types), "Other")
        by_section[title].append(line)

    parts: list[str] = []
    if home_assistant:
        parts.append(f"For Home Assistant {home_assistant}.")
    if breaking:
        parts.append("## ⚠️ Breaking changes\n\n" + "\n".join(breaking))
    parts.extend(
        f"## {title}\n\n" + "\n".join(by_section[title])
        for title in [*(t for t, _ in SECTIONS), "Other"]
        if by_section[title]
    )
    if repo and previous and current:
        parts.append(
            f"**Full Changelog**: https://github.com/{repo}/compare/{previous}...{current}"
        )
    return "\n\n".join(parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Print the notes for ``previous..current``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous")
    parser.add_argument("current")
    parser.add_argument("--home-assistant", default="")
    args = parser.parse_args(argv)
    print(
        render(
            commits(args.previous, args.current),
            repo=os.environ.get("GITHUB_REPOSITORY", ""),
            home_assistant=args.home_assistant,
            previous=args.previous,
            current=args.current,
        ),
        end="",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
