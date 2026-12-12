"""The terminal UI (``harness tui``): a dashboard for instances.

``model`` and ``operations`` are plain Python and tested without a terminal;
``app`` and ``screens`` are the Textual front end over them.
"""

from __future__ import annotations

import os
from pathlib import Path


def run(root: Path | None = None) -> int:
    """Run the terminal UI until it is quit.

    The directory above the instances is the project: the UI works from it,
    so the plugins, the houses, the snapshots and every command it runs all
    look in the one place, however ``--root`` was spelled.

    Args:
        root: The directory instances live in; ``instances`` here by default.

    Returns:
        Process exit code.
    """
    from .. import plugins  # noqa: PLC0415
    from ..profiles import register_directory  # noqa: PLC0415
    from .app import HarnessApp  # noqa: PLC0415 - Textual is slow to import

    resolved = (root or Path("instances")).resolve()
    if resolved.parent != Path.cwd().resolve():
        os.chdir(resolved.parent)
        # The houses the form offers are those of the project it works in.
        problems: list[str] = []
        plugins.register_profiles(plugins.available(resolved.parent, problems=problems))
        register_directory(resolved.parent / "profiles", problems=problems)
    HarnessApp(resolved).run()
    return 0
