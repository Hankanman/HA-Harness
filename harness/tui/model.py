"""What the terminal UI shows, as plain data.

Nothing here imports Textual, so it is tested without a terminal: finding the
instances on disk, describing one, following a log file and shaping entity
states into rows.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import sources
from ..instance import MARKER, Instance, InstanceError

#: How many lines of a log are shown when it is first opened.
LOG_HISTORY = 200

#: The most bytes read from a log in one go, so a huge file can't stall the UI.
LOG_READ_LIMIT = 256 * 1024


@dataclass(frozen=True)
class InstanceRow:
    """One instance, as the instance list shows it.

    Attributes:
        name: The directory's name.
        path: The instance directory.
        state: ``running``, ``stopped``, ``building`` or ``broken``.
        simulating: Whether the live simulation is running beside it.
        profile: The profile it was built from.
        url: Where it listens.
        integrations: The integrations installed, comma separated.
        problem: Why it is ``broken``, if it is.
    """

    name: str
    path: Path
    state: str
    simulating: bool = False
    profile: str = ""
    url: str = ""
    integrations: str = ""
    problem: str = ""


def describe(path: Path) -> InstanceRow:
    """Describe an instance directory without raising.

    Args:
        path: A directory holding a harness marker file.

    Returns:
        Its row; ``broken`` if the marker can't be read.
    """
    try:
        instance = Instance.load(path, building=True)
        meta = instance.meta
        if meta.get("building"):
            state = "building"
        else:
            state = "running" if instance.is_running() else "stopped"
        return InstanceRow(
            name=path.name,
            path=path,
            state=state,
            simulating=instance.simulator_running(),
            profile=str(meta.get("profile") or ""),
            url=instance.base_url if meta.get("port") else "",
            integrations=", ".join(instance.integrations) or "none",
        )
    except (
        InstanceError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as err:
        return InstanceRow(name=path.name, path=path, state="broken", problem=str(err))


def discover(root: Path) -> list[InstanceRow]:
    """Every instance under a directory.

    Args:
        root: The directory instances live in.

    Returns:
        A row per instance, by name; empty if the directory doesn't exist.
    """
    if not root.is_dir():
        return []
    return [
        describe(child)
        for child in sorted(root.iterdir())
        if (child / MARKER).is_file()
    ]


def overview(instance: Instance) -> list[tuple[str, str]]:
    """What the overview tab says about an instance.

    Args:
        instance: The instance.

    Returns:
        ``(label, value)`` pairs, in the order they are shown.
    """
    meta = instance.meta
    running = instance.is_running()
    pairs = [
        ("path", str(instance.path)),
        ("state", "running" if running else "stopped"),
        ("url", instance.base_url if meta.get("port") else "-"),
        ("login", "dev / devpassword"),
        ("simulating", "yes" if instance.simulator_running() else "no"),
    ]
    pairs.extend(
        (key, str(meta[key]))
        for key in ("profile", "days", "seed", "time_zone")
        if key in meta
    )
    for name, notes in instance.integrations.items():
        source = sources.Source.from_meta(notes["source"]).describe()
        pairs.append((name, f"{notes.get('version')} ({source})"))
    if not instance.integrations:
        pairs.append(("integrations", "none (a bare house)"))
    pairs.extend(
        (f"{table} rows", str(count))
        for table, count in (meta.get("rows") or {}).items()
        if count
    )
    return pairs


class LogFollower:
    """Follows a growing log file, handing back only what is new.

    The first poll returns the last ``history`` lines; each later poll
    returns the lines written since. A file that shrinks (replaced or
    truncated) is read again from its end, and ``restarted`` says so, so the
    view can clear itself.

    Attributes:
        path: The file followed.
        restarted: Whether the last poll started over.
    """

    def __init__(self, path: Path, history: int = LOG_HISTORY) -> None:
        """Follow a file.

        Args:
            path: The log. It needn't exist yet.
            history: How many lines the first poll returns.
        """
        self.path = path
        self.history = history
        self.restarted = False
        self._offset: int | None = None
        self._partial = ""

    def poll(self) -> list[str]:
        """Read what the file gained since the last poll.

        Returns:
            The new complete lines; empty if the file is missing or quiet.
        """
        self.restarted = False
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if self._offset is None or size < self._offset:
            self.restarted = self._offset is not None
            return self._first_read(size)
        if size == self._offset:
            return []
        with self.path.open("rb") as handle:
            handle.seek(self._offset)
            data = handle.read(min(size - self._offset, LOG_READ_LIMIT))
        self._offset += len(data)
        return self._lines(data.decode("utf-8", errors="replace"))

    def _first_read(self, size: int) -> list[str]:
        """Read the end of the file, as the history to open with."""
        start = max(0, size - LOG_READ_LIMIT)
        with self.path.open("rb") as handle:
            handle.seek(start)
            data = handle.read(size - start)
        self._offset = start + len(data)
        self._partial = ""
        text = data.decode("utf-8", errors="replace")
        if start:
            text = text.partition("\n")[2]  # the first line is cut mid-way
        return list(deque(self._lines(text), maxlen=self.history))

    def _lines(self, text: str) -> list[str]:
        """Split text into complete lines, holding back a trailing part."""
        text = self._partial + text
        *lines, self._partial = text.split("\n")
        return [line.rstrip("\r") for line in lines]


def entity_rows(
    states: list[dict[str, Any]], needle: str = ""
) -> list[tuple[str, str, str, str]]:
    """Entity states shaped for the entities table.

    Args:
        states: Home Assistant's ``/api/states``.
        needle: Keep only entities whose id, name or state contains this
            (case ignored).

    Returns:
        ``(entity_id, state, name, changed)`` rows, by entity id.
    """
    needle = needle.strip().lower()
    rows = []
    for item in states:
        entity_id = str(item.get("entity_id", ""))
        state = str(item.get("state", ""))
        name = str((item.get("attributes") or {}).get("friendly_name") or "")
        if needle and not any(
            needle in text.lower() for text in (entity_id, state, name)
        ):
            continue
        rows.append((entity_id, state, name, _clock(item.get("last_changed"))))
    return sorted(rows)


def _clock(value: object) -> str:
    """An ISO time as local ``HH:MM:SS``, or empty if it isn't one."""
    try:
        return datetime.fromisoformat(str(value)).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return ""
