"""Writing one home of a dataset.

What an integration could know goes in ``home.json`` and ``events.csv.gz``.
Everything else, what was true and what is wrong with the house, is under
``answers/``, so that it can't be learned from by accident.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import csv
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
import gzip
import hashlib
import io
import json
from pathlib import Path
from typing import Any

from ..house.channels import HOLD_CHANNELS
from ..house.loader import load_text
from ..profiles import CHANNELS, MODEL_PIR, Profile, entity_id
from ..score import PET, RESIDENT, VISITOR
from .recorded import Recording, record

#: The layout's version. New files, columns and keys don't change it: a
#: reader ignores those it doesn't know.
FORMAT = 1

#: The generator's version: raise it when the same profile, seed and days no
#: longer give the same home. ``tests/test_export.py`` notices when they don't.
GENERATOR = 1

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)


@dataclass(frozen=True, slots=True)
class Home:
    """A home to export.

    Attributes:
        name: Its id in the dataset, and its folder.
        text: Its profile file's text.
        seed: The seed its days are lived under.
        start: When they begin, aware UTC.
        days: How many.
        time_zone: Its time zone.
    """

    name: str
    text: str
    seed: int
    start: datetime
    days: int
    time_zone: str


def micros(moment: datetime) -> int:
    """Microseconds since 1970, exactly."""
    return (moment - _EPOCH) // _MICROSECOND


def _write_csv(
    path: Path, header: Sequence[str], rows: Iterable[Sequence[Any]]
) -> None:
    """Write a CSV, compressed if its name says so; the same rows, the same bytes."""
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    data = text.getvalue().encode()
    if path.suffix == ".gz":
        data = gzip.compress(data, compresslevel=6, mtime=0)
    _ = path.write_bytes(data)


def _write_json(path: Path, content: Any) -> None:
    _ = path.write_text(
        json.dumps(content, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _known(profile: Profile, recording: Recording) -> dict[str, Any]:
    """``home.json``: what an integration could find out or be told."""
    household = profile.household
    return {
        "rooms": [
            {
                "id": area.slug,
                "name": area.name,
                "purpose": area.purpose,
                "floor": area.floor,
                "adjacent": list(area.adjacent),
                "entrance": area.entrance,
            }
            for area in profile.areas
        ],
        "people": [
            {"id": person.slug, "name": person.name, "bedroom": person.bedroom}
            for person in (household.people if household is not None else ())
        ],
        "sensors": [asdict(sensor) for sensor in recording.sensors],
    }


def _hold(profile: Profile, room: str, channel: str, index: int) -> float | None:
    if channel not in HOLD_CHANNELS:
        return None
    spec = profile.area(room).behaviour(channel, index)
    return spec.hold_seconds if spec.model == MODEL_PIR else spec.release_seconds


def _answers(profile: Profile) -> dict[str, Any]:
    """``answers.json``: what a real home couldn't tell anyone."""
    household = profile.household
    return {
        "people": [
            {"id": person.slug, "name": person.name, "kind": kind}
            for kind, people in (
                (RESIDENT, household.people if household is not None else ()),
                (VISITOR, household.visitors if household is not None else ()),
                (PET, household.pets if household is not None else ()),
            )
            for person in people
        ],
        "rooms": [
            {"id": area.slug, "volume_m3": area.volume_m3, "damp": area.damp}
            for area in profile.areas
        ],
        "sensors": [
            {
                "entity_id": entity_id(area, channel, index),
                "channel": channel,
                "model": CHANNELS[channel].model,
                "fault": area.fault(channel, index),
                "hold_seconds": _hold(profile, area.slug, channel, index),
                "retriggers": f"{channel}:{index}" in area.retriggers,
                # As the profile sets them; null where it does not.
                "noise": area.noise.get(f"{channel}:{index}"),
                "drift": area.drift.get(f"{channel}:{index}"),
                "sees_still": area.sees_still.get(f"{channel}:{index}"),
                "flickers": (
                    asdict(flicker)
                    if (flicker := area.flickers.get(f"{channel}:{index}"))
                    else None
                ),
                "covers": list(area.covers.get(f"{channel}:{index}", ())) or None,
                "sees_into": list(area.sees_into.get(f"{channel}:{index}", ())) or None,
                "used_by": area.used_by.get(f"{channel}:{index}"),
                "left_on": (
                    asdict(habit)
                    if (habit := area.left_on.get(f"{channel}:{index}"))
                    else None
                ),
                "mid_stay": area.mid_stay.get(f"{channel}:{index}"),
                "leads_to": area.leads_to.get(f"{channel}:{index}"),
            }
            for area in profile.areas
            for channel, count in area.channels.items()
            for index in range(1, count + 1)
        ],
    }


def likeness(profile: Profile) -> str:
    """A short key that two homes share when they are much the same house.

    From what each room is for, its floor and its sensors, and how many people
    live there: not from names, sizes or how well anything works. Keep homes
    that share one on the same side of a split.
    """
    rooms = sorted(
        (area.purpose, area.floor or "", sorted(area.channels.items()))
        for area in profile.areas
    )
    people = len(profile.household.people) if profile.household else 0
    return hashlib.sha256(json.dumps([rooms, people]).encode()).hexdigest()[:12]


def write_home(folder: Path, home: Home) -> dict[str, Any]:
    """Live a home on paper and write it to ``folder``.

    Args:
        folder: Where; made here.
        home: The home.

    Returns:
        What the dataset's manifest says of it.

    Raises:
        ProfileError: If its profile can't be used.
    """
    profile = load_text(home.text, home.name, thorough=False)
    recording = record(
        profile,
        start=home.start,
        days=home.days,
        time_zone=home.time_zone,
        seed=home.seed,
    )
    answers = folder / "answers"
    answers.mkdir(parents=True)
    _write_json(folder / "home.json", _known(profile, recording))
    _write_csv(
        folder / "events.csv.gz",
        ("t", "sensor", "state"),
        ((micros(event.at), event.sensor, event.state) for event in recording.events),
    )
    _ = (answers / "profile.yaml").write_text(home.text, encoding="utf-8")
    _write_json(answers / "answers.json", _answers(profile))
    _write_csv(
        answers / "people.csv.gz",
        ("start", "end", "person", "kind", "place", "asleep", "activity"),
        (
            (
                micros(stay.start),
                micros(stay.end),
                who,
                stay.kind,
                stay.place,
                int(stay.asleep),
                stay.activity,
            )
            for who, stays in recording.people.items()
            for stay in stays
        ),
    )
    _write_csv(
        answers / "rooms.csv.gz",
        ("start", "end", "room", "awake", "asleep"),
        (
            (micros(there.start), micros(there.end), room, there.awake, there.asleep)
            for room, spans in recording.rooms.items()
            for there in spans
        ),
    )
    _write_csv(
        answers / "outages.csv",
        ("start", "end"),
        ((micros(a), micros(b)) for a, b in recording.outages),
    )
    return {
        "id": home.name,
        "profile": profile.name,
        "like": likeness(profile),
        "seed": home.seed,
        "days": home.days,
        "start": micros(home.start),
        "end": micros(home.start + timedelta(days=home.days)),
        "time_zone": home.time_zone,
        "sensors": len(recording.sensors),
        "events": len(recording.events),
        "outages": len(recording.outages),
    }
