"""What the terminal UI does to an instance, by running the CLI.

Every action is the command line's own command in a child process
(``python -m harness ...``), its output streamed line by line. The UI then
behaves exactly as the CLI does, shares none of its code paths to keep in step,
and a slow start or backfill can't freeze it or interleave with another's
output.

The functions here are blocking: the UI calls them from a thread.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import subprocess
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

#: Where a line of output goes.
Log = Callable[[str], None]

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


@dataclass
class NewInstance:
    """What the new-instance form asks for.

    Attributes:
        name: The instance's directory name under ``instances/``.
        profile: Which profile to build.
        days: Days of history to seed.
        time_zone: The instance's time zone.
        integrations: ``--with`` specs; empty for the project's default,
            ``["none"]`` for a bare house.
        start: Start it once built.
        simulate: Run the live simulation beside it.
    """

    name: str = "dev"
    profile: str = "family"
    days: int = 14
    time_zone: str = "Europe/London"
    integrations: list[str] = field(default_factory=list)
    start: bool = True
    simulate: bool = True

    def problems(self) -> list[str]:
        """What is wrong with the form, if anything.

        Returns:
            One message per fault; empty when it can be built.
        """
        found: list[str] = []
        if not NAME.fullmatch(self.name):
            found.append("the name must be letters, digits, '.', '_' or '-'")
        if self.days < 0:
            found.append("days can't be negative")
        if not self.time_zone.strip():
            found.append("a time zone is needed")
        else:
            try:
                _ = ZoneInfo(self.time_zone.strip())
            except ZoneInfoNotFoundError, ValueError, OSError:
                found.append(f"{self.time_zone.strip()!r} is not a time zone")
        return found


def new_argv(spec: NewInstance, *, force: bool = False) -> list[str]:
    """The ``new`` command for a form.

    Args:
        spec: The form.
        force: Replace an instance of that name.

    Returns:
        The arguments after ``harness``.
    """
    argv = [
        "new",
        "--name",
        spec.name,
        "--profile",
        spec.profile,
        "--days",
        str(spec.days),
        "--time-zone",
        spec.time_zone,
    ]
    for integration in spec.integrations:
        argv += ["--with", integration]
    if not spec.start:
        argv.append("--no-start")
    else:
        argv.append("--detach")
        if not spec.simulate:
            argv.append("--no-simulate")
    if force:
        argv.append("--force")
    return argv


def start_argv(path: Path, *, simulate: bool = True) -> list[str]:
    """The ``start`` command: detached, so it returns once it is running."""
    argv = ["start", "--dir", str(path), "--detach"]
    if not simulate:
        argv.append("--no-simulate")
    return argv


def stop_argv(path: Path) -> list[str]:
    """The ``stop`` command."""
    return ["stop", "--dir", str(path)]


def destroy_argv(path: Path) -> list[str]:
    """The ``destroy`` command."""
    return ["destroy", "--dir", str(path)]


def snapshot_argv(path: Path, label: str) -> list[str]:
    """The ``snapshot`` command."""
    return ["snapshot", "--dir", str(path), "--label", label]


def restore_argv(label: str, name: str, *, simulate: bool = True) -> list[str]:
    """The ``restore`` command: into a new instance, started."""
    argv = ["restore", label, "--name", name, "--detach"]
    if not simulate:
        argv.append("--no-simulate")
    return argv


def score_argv(
    path: Path, *, hours: float | None = None, entity: str | None = None
) -> list[str]:
    """The ``score`` command."""
    argv = ["score", "--dir", str(path)]
    if hours:
        argv += ["--hours", str(hours)]
    if entity:
        argv += ["--entity", entity]
    return argv


def never_ends(argv: Sequence[str]) -> str | None:
    """Why a command, typed into the UI, runs until something stops it.

    Returns:
        A short reason, or ``None`` if it finishes by itself.
    """
    command, flags = (argv[0] if argv else ""), set(argv[1:])
    if command in {"start", "new", "restore"} and "--detach" not in flags:
        return f"harness {command} without --detach stays in the foreground"
    if command == "simulate" and "--endless" in flags:
        return "harness simulate --endless runs until stopped"
    return None


def subject_of(argv: Sequence[str], rows: Mapping[str, object]) -> str:
    """The instance a typed command is about, so it locks that instance.

    Returns:
        The instance's name when the command names one (``--dir`` or
        ``--name``), else the command itself.
    """
    values = list(argv)
    for flag in ("--dir", "--name"):
        if flag in values and values.index(flag) + 1 < len(values):
            given = values[values.index(flag) + 1]
            name = Path(given).name if flag == "--dir" else given
            if name in rows:
                return name
    return f"command:{argv[0]}"


def run_cli(
    argv: Sequence[str],
    log: Log,
    *,
    cwd: Path | None = None,
    started: Callable[[subprocess.Popen[str]], None] | None = None,
) -> int:
    """Run a harness command, streaming what it prints.

    Args:
        argv: The arguments after ``harness``.
        log: Called with each line of output (standard error included).
        cwd: Where to run it; instances and snapshots are relative to this.
        started: Called with the child as soon as it exists, so something
            else can cancel it.

    Returns:
        The command's exit code.
    """
    process = subprocess.Popen(
        [sys.executable, "-m", "harness", *argv],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    if started is not None:
        started(process)
    assert process.stdout is not None
    with process.stdout:
        for line in process.stdout:
            log(line.rstrip("\n"))
    return process.wait()


def run_steps(
    label: str,
    steps: Sequence[Sequence[str]],
    log: Log,
    *,
    cwd: Path | None = None,
    started: Callable[[subprocess.Popen[str]], None] | None = None,
) -> bool:
    """Run commands one after another, stopping at the first that fails.

    Args:
        label: What the whole thing is ("restarting dev").
        steps: Each command's arguments after ``harness``.
        log: Called with each line of output.
        cwd: Where to run them.
        started: Called with each child as it starts.

    Returns:
        Whether every step succeeded.
    """
    many = len(steps) > 1
    return all(
        run_operation(
            f"{label} ({argv[0]})" if many else label,
            argv,
            log,
            cwd=cwd,
            started=started,
        )
        for argv in steps
    )


def run_operation(
    label: str,
    argv: Sequence[str],
    log: Log,
    *,
    cwd: Path | None = None,
    started: Callable[[subprocess.Popen[str]], None] | None = None,
) -> bool:
    """Run a command as a named operation, logging how it went.

    Args:
        label: What it is, for the log ("starting dev").
        argv: The arguments after ``harness``.
        log: Called with each line of output.
        cwd: Where to run it.
        started: Called with the child as it starts.

    Returns:
        Whether it succeeded.
    """
    log(f"$ harness {' '.join(argv)}")
    try:
        code = run_cli(argv, log, cwd=cwd, started=started)
    except OSError as err:
        log(f"{label}: could not run the harness: {err}")
        return False
    log(f"{label}: done" if code == 0 else f"{label}: failed (exit {code})")
    return code == 0
