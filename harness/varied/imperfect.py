"""Presence sensors as good, and as bad, as real ones, in a made-up house.

``imperfect`` takes a finished house and changes only what is fitted in rooms that
have sensors already: how well each mmWave sees someone who sits still, which part of
the room it covers, and what else beside it says someone is there. Nobody's life and
no room changes, so a seed's houses have the same truth at every level.

``lifelike`` also has some mmWaves flicker, some PIRs hold on again and some of either
see into the room next door; people use doors, windows, buttons and appliances while
they stay in a room; and computers and consoles are left on.

``mild`` and ``rough`` are finished: results have been measured on them, so what is
new goes in ``lifelike``.

How common each thing is, and how good each sensor, are assumptions.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import random
from typing import Any, cast

from ..house.channels import BED, DESK, HOLD_CHANNELS, SEATS, STILL_CHANNELS
from .rooms import ELSEWHERE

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
    "lifelike": _Level(7.0, 1.4, 0.1, 0.25, 0.3, 0.4),
}
LIFELIKE = "lifelike"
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
    if level == LIFELIKE:
        _open_plan(house, rng)
        _switched(house, sleeps, rng)
        for slug, room in house["rooms"].items():
            _lived_in(slug, room, house["layout"]["doors"], rng)
            _flickers(room, rng)
            _retriggers(room, rng)


#: How often someone uses each kind and stays, in times an hour: the middle room's.
_MID_STAY = {
    "button": 0.4,
    "door": 0.15,
    "lamp": 0.25,
    "screen": 0.2,
    "kettle": 0.2,
    "window": 0.2,
}


def _lived_in(
    slug: str, room: dict[str, Any], doors: list[list[str]], rng: random.Random
) -> None:
    """What people do in a room while they stay, and where its doors lead."""
    sensors: dict[str, int] = room["sensors"]
    names = {f"appliance_{n}": k for n, k in enumerate(room.get("appliances", []), 1)}
    names |= {k + "_1": k for k in ("button", "door") if k in sensors}
    names |= {f"window_{n}": "window" for n in range(1, sensors.get("window", 0) + 1)}
    front = room.get("entrance", False)
    room["mid_stay"] = {
        name: round(min(10.0, _MID_STAY[kind] * rng.lognormvariate(0, 0.8)), 2)
        for name, kind in names.items()
        # Nobody settled in the hall plays with the front door.
        if kind in _MID_STAY and not (kind == "door" and front)
    }
    if not room["mid_stay"]:
        del room["mid_stay"]
    if "door" in sensors and not front:
        beside = [b if a == slug else a for a, b in doors if slug in (a, b)]
        # People put a sensor on the way out before they put one on the way in.
        weights = [6 if other == ELSEWHERE else 1 for other in beside]
        room["leads_to"] = {"door_1": rng.choices(beside, weights)[0]}


#: How many mmWaves flicker, and how many of those go blind as well.
_FLICKER, _BLIND = 0.2, 0.4


def _flickers(room: dict[str, Any], rng: random.Random) -> None:
    """Some of a room's mmWaves come and go while someone sits still."""
    for name in list(room.get("sees_still", {})):
        if name.startswith("mmwave_slow") or rng.random() >= _FLICKER:
            continue
        how = {
            "sees": round(min(600, max(5, 40 * rng.lognormvariate(0, 0.6)))),
            "loses": round(min(600, max(5, 25 * rng.lognormvariate(0, 0.6)))),
        }
        if rng.random() < _BLIND:
            how |= {"blind": rng.randint(15, 60), "every": rng.randint(5, 40)}
        room.setdefault("flickers", {})[name] = how
        # Instead of losing them for one quiet spell at a time, and quick to clear, or
        # it wouldn't show.
        del room["sees_still"][name]
        room.setdefault("hold", {})[name] = rng.randint(1, 10)
    if not room.get("sees_still", True):
        del room["sees_still"]


#: How many PIRs hold on again each time they see someone move.
_RETRIGGER = 0.5


def _retriggers(room: dict[str, Any], rng: random.Random) -> None:
    """Some of a room's PIRs stay on while someone is busy."""
    each = [f"motion_{n}" for n in range(1, room["sensors"].get("motion", 0) + 1)]
    if found := [name for name in each if rng.random() < _RETRIGGER]:
        room["retriggers"] = found


#: How many pairs of rooms people sit, cook and eat in have a wide opening between
#: them, and how many of the sensors either side see through it.
_OPEN, _THROUGH = 0.3, 0.7


def _open_plan(house: dict[str, Any], rng: random.Random) -> None:
    """Some presence sensors see into the room next to theirs."""
    rooms = house["rooms"]
    for pair in house["layout"]["doors"]:
        if any(
            slug not in rooms
            or rooms[slug]["purpose"] not in ("social", "food_prep", "eating")
            for slug in pair
        ):
            continue
        if rng.random() >= _OPEN:
            continue
        for slug, other in (pair, pair[::-1]):
            for kind, count in rooms[slug]["sensors"].items():
                for n in range(1, count + 1) if kind in HOLD_CHANNELS else ():
                    if rng.random() < _THROUGH:
                        seen = rooms[slug].setdefault("sees_into", {})
                        seen.setdefault(f"{kind}_{n}", []).append(other)


#: How many homes have a console, one person's; how many computers, TVs and consoles
#: are ever left on; and how many sensors of people stick on once in a while.
_CONSOLE, _LEFT_ON, _STICKS = 0.3, 0.6, 0.1


def _switched(
    house: dict[str, Any], sleeps: dict[str, int], rng: random.Random
) -> None:
    """Things left on, and whose they are, and the odd sensor that sticks."""
    people = [person["id"] for person in house["people"]]
    beds = {person["bedroom"]: person["id"] for person in house["people"]}
    social = [s for s, room in house["rooms"].items() if room["purpose"] == "social"]
    if social and rng.random() < _CONSOLE:
        room = house["rooms"][rng.choice(social)]
        # Only as the last of the room's sensors, which leaves the others as they were.
        if "appliance" not in room["sensors"]:
            room["sensors"]["appliance"] = 1
            room["appliances"] = ["screen"]
            room.setdefault("used_by", {})["appliance_1"] = rng.choice(people)
    for slug, room in house["rooms"].items():
        sensors: dict[str, int] = room["sensors"]
        if "media" in sensors and sleeps.get(slug) == 1 and rng.random() < 0.5:
            room.setdefault("used_by", {})["media_1"] = beds[slug]
        screens = [
            f"appliance_{n}"
            for n, kind in enumerate(room.get("appliances", []), start=1)
            if kind == "screen"
        ]
        desks = [f"desk_{n}" for n in range(1, sensors.get("desk", 0) + 1)]
        for name in [*(["media_1"] if "media" in sensors else []), *desks, *screens]:
            if rng.random() < _LEFT_ON:
                room.setdefault("left_on", {})[name] = {
                    "chance": round(min(0.8, 0.12 * rng.lognormvariate(0, 0.8)), 2),
                    "hours": round(min(12, 2.0 * rng.lognormvariate(0, 0.6)), 1),
                }
        broken = {fault["sensor"] for fault in room.get("faults", [])}
        for kind, count in sensors.items():
            for n in range(1, count + 1) if kind in HOLD_CHANNELS - broken else ():
                if rng.random() < _STICKS:
                    room.setdefault("faults", []).append(
                        {"sensor": kind, "index": n, "kind": "sticks_rarely"}
                    )


__all__ = ["LEVELS", "PLAIN", "imperfect"]
