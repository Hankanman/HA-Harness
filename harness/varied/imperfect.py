"""Presence sensors as good, and as bad, as real ones, in a made-up house.

``imperfect`` takes a finished house and changes only what is fitted in rooms that
have sensors already: how well each mmWave sees someone who sits still, which part of
the room it covers, and what else beside it says someone is there. Nobody's life and
no room changes, so a seed's plain and imperfect houses have the same truth.

How common each thing is, and how good each sensor, are assumptions.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import random
from typing import Any, cast

from ..house.channels import BED, DESK, SEATS, STILL_CHANNELS

PLAIN = "plain"


@dataclass(frozen=True, slots=True)
class _Level:
    """How far from perfect a house's sensors are.

    Attributes:
        sees_still: The middle mmWave's ``sees_still``, in minutes.
        spread: How much they differ, as the spread of a log-normal.
        bursts: How many only see someone stir.
        partial: How many cover part of their room.
        second: How many have another mmWave in the room, of another make.
        beside: How many have a pad, a seat or a computer beside them, for each that
            the room has a use for.
    """

    sees_still: float
    spread: float
    bursts: float
    partial: float
    second: float
    beside: float


_LEVELS = {
    "mild": _Level(45.0, 0.9, 0.0, 0.1, 0.15, 0.25),
    "rough": _Level(7.0, 1.4, 0.1, 0.25, 0.3, 0.4),
}
#: What ``--sensors`` takes.
LEVELS = (PLAIN, *_LEVELS)


def _stays(value: Any) -> Iterator[dict[str, Any]]:
    """Every stay written anywhere in a routine."""
    if isinstance(value, dict):
        held = cast("dict[str, Any]", value)
        if "room" in held and "label" in held:
            yield held
        for inner in held.values():
            yield from _stays(inner)
    elif isinstance(value, list):
        for inner in cast("list[Any]", value):
            yield from _stays(inner)


def _sees(level: _Level, rng: random.Random) -> float:
    if rng.random() < level.bursts:
        return round(rng.uniform(0, 0.3), 2)
    return round(min(600.0, level.sees_still * rng.lognormvariate(0, level.spread)), 2)


def imperfect(house: dict[str, Any], level: str, rng: random.Random) -> None:
    """Make a house's presence sensors imperfect, in place.

    Args:
        house: The house, as a profile file has it.
        level: One of ``LEVELS``; ``PLAIN`` changes nothing.
        rng: A stream of its own.
    """
    if level == PLAIN:
        return
    how = _LEVELS[level]
    works: dict[str, list[str]] = {}
    sleeps: dict[str, int] = {}
    for person in house["people"]:
        sleeps[person["bedroom"]] = sleeps.get(person["bedroom"], 0) + 1
        for stay in _stays(person["routine"]):
            at = works.setdefault(stay["room"], [])
            if stay["label"] == "work" and person["id"] not in at:
                at.append(person["id"])
    for slug, room in house["rooms"].items():
        sensors: dict[str, int] = room["sensors"]
        radar = next((kind for kind in sensors if kind in STILL_CHANNELS), None)
        if radar is None:
            continue
        working = works.get(slug, [])
        parts = [
            *([BED] if slug in sleeps else []),
            *([DESK] if working else []),
            *([SEATS] if room["purpose"] in ("social", "sleeping", "eating") else []),
        ]
        radars = [radar]
        if rng.random() < how.second:
            other = "mmwave" if radar != "mmwave" else "mmwave_steady"
            # Last, so the room's other sensors draw what they did without it.
            sensors[other] = 1
            radars.append(other)
        room["sees_still"] = {f"{kind}_1": _sees(how, rng) for kind in radars}
        covers = {
            f"{kind}_1": [rng.choice(parts)]
            for kind in radars
            if len(parts) > 1 and rng.random() < how.partial
        }
        if covers:
            room["covers"] = covers
        used_by: dict[str, str] = {}
        if slug in sleeps and "bed_pad" not in sensors and rng.random() < how.beside:
            sensors["bed_pad"] = min(2, sleeps[slug])
        if working and "desk" not in sensors and rng.random() < how.beside:
            sensors["desk"] = len(working)
        if room["purpose"] == "social" and "sofa" not in sensors:
            if rng.random() < how.beside / 2:
                sensors["sofa"] = 1
        if working and "chair" not in sensors and rng.random() < how.beside / 3:
            sensors["chair"] = 1
            used_by["chair_1"] = working[0]
        for n, person in enumerate(working[: sensors.get("desk", 0)], start=1):
            used_by[f"desk_{n}"] = person
        if used_by:
            room["used_by"] = used_by


__all__ = ["LEVELS", "PLAIN", "imperfect"]
