"""The release notes are sorted from conventional commits, and flag breakage."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "release_notes", ROOT / "scripts" / "release_notes.py"
)
assert _spec and _spec.loader
notes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(notes)

SHA = "a1b2c3d4e5f6"


def _render(*rows: tuple[str, str], **kw: str) -> str:
    return notes.render([(SHA, s, b) for s, b in rows], repo="o/r", **kw)


def test_commits_are_sorted_into_sections_in_order() -> None:
    text = _render(
        ("ci: pin actions", ""),
        ("fix(score): stop zeros", ""),
        ("feat(scaffold): a new command", ""),
        ("docs: a guide", ""),
    )
    order = [
        text.index(h)
        for h in ("## Features", "## Fixes", "## Documentation", "## Maintenance")
    ]
    assert order == sorted(order)
    assert (
        "- **scaffold**: a new command ([`a1b2c3d`](https://github.com/o/r/commit/"
        in text
    )


def test_a_bang_or_a_breaking_change_line_is_called_out_first() -> None:
    text = _render(
        ("fix(score)!: rename the keys", ""),
        ("feat: other", "Why.\n\nBREAKING CHANGE: faults now take the seed\n"),
        ("fix: plain", ""),
    )
    head = text.split("## Features")[0]
    assert head.startswith("## ⚠️ Breaking changes")
    assert "rename the keys" in head and "faults now take the seed" in head
    assert "plain" not in head


def test_the_release_commit_is_left_out_and_unstructured_ones_are_kept() -> None:
    text = _render(("chore(release): 2026.12.1", ""), ("Update the readme", ""))
    assert "chore(release)" not in text
    assert "## Other" in text and "Update the readme" in text


def test_the_header_and_changelog_link() -> None:
    text = _render(
        ("fix: x", ""), home_assistant="2026.12.2", previous="1", current="2"
    )
    assert text.startswith("For Home Assistant 2026.12.2.")
    assert text.rstrip().endswith("https://github.com/o/r/compare/1...2")


def test_it_reads_a_real_repository(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                "-C",
                str(tmp_path),
                *args,
            ],
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    (tmp_path / "f").write_text("1")
    git("add", ".")
    git("commit", "-q", "-m", "chore: start")
    git("tag", "v1")
    for n, message in enumerate(
        ["feat(a): one", "fix(b)!: two\n\nBREAKING CHANGE: it changed"]
    ):
        (tmp_path / "f").write_text(str(n + 2))
        git("commit", "-qam", message)
    git("tag", "v2")

    import os  # noqa: PLC0415

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        rows = notes.commits("v1", "v2")
    finally:
        os.chdir(cwd)

    assert [subject for _, subject, _ in rows] == ["feat(a): one", "fix(b)!: two"]
    assert "BREAKING CHANGE: it changed" in rows[1][2]
