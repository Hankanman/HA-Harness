"""Reading a Home Assistant recorder, and only reading it."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from itertools import pairwise
import json
from pathlib import Path
import sqlite3
from typing import Any, cast

from .measure import DAY, DOMAINS, Home, Kind, Sensor, kind_of


class RecorderError(RuntimeError):
    """A recorder that can't be compared. Says nothing of what is in it."""


def _outages(
    connection: sqlite3.Connection, start: float, end: float
) -> list[tuple[float, float]]:
    """When Home Assistant was off between ``start`` and ``end``."""

    def seconds(text: str) -> float:
        return datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp()

    runs = [
        (seconds(begun), seconds(ended) if ended else end)
        for begun, ended in connection.execute(
            'SELECT start, "end" FROM recorder_runs ORDER BY start'
        )
    ]
    found: list[tuple[float, float]] = []
    for (_, off), (on, _) in pairwise(runs):
        if on > off and on > start and off < end:
            found.append((max(off, start), min(on, end)))
    return found


def _kind(connection: sqlite3.Connection, entity: str, metadata_id: int) -> Kind | None:
    """The kind of an entity, by the attributes it had last."""
    row = connection.execute(
        "SELECT a.shared_attrs FROM states s"
        " JOIN state_attributes a ON s.attributes_id = a.attributes_id"
        " WHERE s.metadata_id = ? AND s.state NOT IN ('unavailable', 'unknown')"
        " ORDER BY s.last_updated_ts DESC LIMIT 1",
        (metadata_id,),
    ).fetchone()
    if row is None:
        return None
    try:
        attributes: Any = json.loads(row[0] or "{}")
    except ValueError:
        return None
    if not isinstance(attributes, dict):
        return None
    device_class = cast("dict[str, Any]", attributes).get("device_class")
    return kind_of(entity, device_class if isinstance(device_class, str) else None)


def _states(
    connection: sqlite3.Connection, metadata_id: int, start: float
) -> list[tuple[float, str]]:
    """An entity's states from ``start``, with the one it was in then."""
    before = connection.execute(
        "SELECT last_updated_ts, state FROM states WHERE metadata_id = ?"
        " AND last_updated_ts <= ? ORDER BY last_updated_ts DESC LIMIT 1",
        (metadata_id, start),
    ).fetchall()
    return [
        (at, state)
        for at, state in [
            *before,
            *connection.execute(
                "SELECT last_updated_ts, state FROM states WHERE metadata_id = ?"
                " AND last_updated_ts > ? ORDER BY last_updated_ts",
                (metadata_id, start),
            ),
        ]
        # Home Assistant writes no state for an entity that was removed.
        if state is not None
    ]


def read(path: Path, *, days: int, exclude: Sequence[str] = ()) -> tuple[Home, int]:
    """Read the last days of a recorder.

    Args:
        path: The database: ``home-assistant_v2.db``. It is opened read-only.
        days: How many days at most, back from the last state in it.
        exclude: Entity ids to leave out, ``*`` standing for anything.

    Returns:
        The home, and how many of its entities are of no kind compared.

    Raises:
        RecorderError: If it can't be read, or holds less than two days.
    """
    if not path.is_file():
        raise RecorderError(f"{path}: no such file")
    try:
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            return _read(connection, days, exclude)
        finally:
            connection.close()
    except sqlite3.Error as err:
        raise RecorderError(
            f"{path}: can't be read as a Home Assistant recorder ({err}). It has to "
            "be the SQLite file of version 2023.4 or later"
        ) from None


def _read(
    connection: sqlite3.Connection, days: int, exclude: Sequence[str]
) -> tuple[Home, int]:
    first, end = connection.execute(
        "SELECT (SELECT MIN(start) FROM recorder_runs), MAX(last_updated_ts) FROM states"
    ).fetchone()
    if first is None or end is None:
        raise RecorderError("the recorder is empty")
    begun = datetime.fromisoformat(first).replace(tzinfo=UTC).timestamp()
    start = max(begun, end - days * DAY)
    if end - start < 2 * DAY:
        raise RecorderError("the recorder holds less than two days, too few to compare")
    sensors: list[Sensor] = []
    others = 0
    for metadata_id, entity in connection.execute(
        "SELECT metadata_id, entity_id FROM states_meta"
    ).fetchall():
        if entity.partition(".")[0] not in DOMAINS or any(
            fnmatchcase(entity, pattern) for pattern in exclude
        ):
            continue
        kind = _kind(connection, entity, metadata_id)
        if kind is None:
            others += 1
            continue
        sensors.append(Sensor(kind, _states(connection, metadata_id, start)))
    return Home(sensors, start, end, _outages(connection, start, end)), others
