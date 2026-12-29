"""What a made-up house is fitted with, and how well it works."""

from __future__ import annotations

from dataclasses import dataclass, field
import random
from typing import TYPE_CHECKING, Any

from ..house.channels import AIR_CHANNELS, CHANNELS, HOLD_CHANNELS
from .family import HYBRID, PUPIL, REMOTE, STUDENT
from .rooms import ELSEWHERE, House, Room

if TYPE_CHECKING:
    from .family import Family

#: How likely a kind of room is to have each kind of sensor, in a house with
#: a middling number of them.
_LIKELY: dict[str, dict[str, float]] = {
    "hall": {"motion": 0.75, "door": 0.7, "lock": 0.2, "temperature": 0.2},
    "landing": {"motion": 0.65, "illuminance": 0.1},
    "living": {
        "motion": 0.65, "mmwave": 0.3, "media": 0.7, "temperature": 0.55,
        "humidity": 0.25, "co2": 0.2, "illuminance": 0.25, "cover": 0.15,
        "window": 0.2, "sofa": 0.08, "button": 0.15, "wifi_clients": 0.1,
    },
    "kitchen": {
        "motion": 0.65, "mmwave": 0.12, "temperature": 0.35, "humidity": 0.25,
        "door": 0.25, "window": 0.15, "illuminance": 0.1, "co2": 0.08,
    },
    "dining": {"motion": 0.45, "temperature": 0.2, "chair": 0.06, "window": 0.1},
    "wc": {"motion": 0.45, "door": 0.3, "toilet_seat": 0.04},
    "bathroom": {
        "motion": 0.55, "mmwave": 0.12, "humidity": 0.55, "door": 0.3,
        "temperature": 0.25, "window": 0.15,
    },
    "utility": {"motion": 0.35, "door": 0.2, "temperature": 0.1},
    "study": {
        "motion": 0.45, "mmwave": 0.35, "desk": 0.3, "power": 0.55, "co2": 0.2,
        "temperature": 0.35, "door": 0.2,
    },
    "garage": {"motion": 0.35, "door": 0.4, "temperature": 0.1},
    "conservatory": {"motion": 0.3, "door": 0.3, "temperature": 0.4},
    "pantry": {"door": 0.15},
    "cellar": {"motion": 0.35, "door": 0.2, "humidity": 0.3, "temperature": 0.2},
    "den": {"motion": 0.45, "mmwave": 0.15, "media": 0.4, "temperature": 0.25},
    "bedroom": {
        "motion": 0.5, "mmwave": 0.2, "temperature": 0.5, "humidity": 0.25,
        "co2": 0.15, "door": 0.2, "window": 0.25, "media": 0.25, "bed_pad": 0.12,
        "cover": 0.12, "illuminance": 0.1,
    },
    "guest": {"motion": 0.35, "temperature": 0.3, "door": 0.15, "window": 0.1},
}  # fmt: skip
_LIKELY["ensuite"] = _LIKELY["bathroom"]
_LIKELY["open"] = _LIKELY["kitchen"] | _LIKELY["living"]

#: Who has a computer of their own to be at.
_AT_A_DESK = frozenset({REMOTE, HYBRID, STUDENT, PUPIL})

_PRESENCE = frozenset({"motion", "mmwave", "mmwave_steady", "mmwave_slow"})

#: The noise a sensor may have, and the drift one that drifts may (the most
#: common value and the far end), in its unit.
_NOISE = {"temperature": (0.05, 0.4), "humidity": (0.6, 3.0), "co2": (12.0, 60.0)}
_DRIFT = {"temperature": (0.4, 2.0), "humidity": (2.0, 9.0), "co2": (40.0, 220.0)}

#: What can go wrong with each kind of sensor.
_ANY_FAULT = ("silent", "offline", "dropouts")
_FAULTS: dict[str, tuple[str, ...]] = {
    "motion": (*_ANY_FAULT, "dropouts", "stuck", "flapping"),
    "mmwave": (*_ANY_FAULT, "dropouts", "stuck", "flapping", "loses_presence"),
    "door": (*_ANY_FAULT, "dropouts", "stuck", "flapping"),
    "media": ("unavailable_when_off", "unavailable_when_off", "timer", "dropouts"),
    "appliance": ("unavailable_when_off", "dropouts"),
    "desk": ("unavailable_when_off", "dropouts"),
    **dict.fromkeys(AIR_CHANNELS, ("offline", "dropouts", "dropouts")),
}


@dataclass(slots=True)
class Fitted:
    """What the file says of rooms and outages."""

    rooms: dict[str, Any] = field(default_factory=dict[str, Any])
    unsensored: list[str] = field(default_factory=list[str])
    downtime: list[Any] = field(default_factory=list[Any])


def _spread(rng: random.Random, usual: float, most: float) -> float:
    """A value near the usual one, now and then much more, never past the most."""
    return round(min(most, usual * rng.lognormvariate(0.2, 0.6)), 2)


def _appliances(
    room: Room,
    family: Family,
    house: House,
    eats: str,
    share: float,
    rng: random.Random,
) -> list[str]:
    """What is plugged into sensors here."""
    chances: dict[str, float] = {}
    if room.kind in ("kitchen", "open"):
        chances = {"kettle": 0.3, "hob": 0.12}
        if eats == room.slug:
            # These two run by dinner, so where it is eaten.
            chances |= {"oven": 0.2, "dishwasher": 0.3}
    if room.kind in ("living", "open", "bedroom"):
        chances["lamp"] = 0.25
    if room.kind == "study" or (room.kind == "bedroom" and family.desk):
        chances["screen"] = 0.25
    if room.slug == house.machine:
        chances |= {"washer": 0.35, "dryer": 0.2}
    return [kind for kind, chance in chances.items() if rng.random() < chance * share]


def _plug(room: Room, family: Family, house: House, media: bool) -> float:
    """How likely a smart plug that says what it draws is, beyond the study's.

    It is behind something that is on while someone is there: the computer in the
    bedroom of someone who works or studies in it, or a TV that isn't smart.
    """
    if room.kind == "bedroom" and any(
        who.does in _AT_A_DESK and who.age > 10 and house.beds[who.slug] == room.slug
        for who in family.people
    ):
        return 0.3
    if room.kind in ("living", "open", "den") and not media:
        return 0.35
    return 0.0


def _sensors(
    room: Room, family: Family, house: House, share: float, rng: random.Random
) -> dict[str, int]:
    """How many of each kind a room has."""
    found: dict[str, int] = {}
    for kind, chance in _LIKELY[room.kind].items():
        if rng.random() >= min(0.95, chance * share):
            continue
        name, count = kind, 1
        if kind == "mmwave":
            name = rng.choices(("mmwave", "mmwave_steady", "mmwave_slow"), (6, 3, 1))[0]
        elif kind == "motion" and room.volume > 40 and rng.random() < 0.3:
            count = 2
        elif kind == "bed_pad":
            count = 2 if room.slug == "bedroom" and len(family.bedrooms[0]) == 2 else 1
        elif kind == "window" and rng.random() < 0.2:
            count = 2
        found[name] = count
    if rng.random() < _plug(room, family, house, "media" in found) * share:
        found["power"] = 1
    return found


def _settings(room: dict[str, Any], tidy: bool, rng: random.Random) -> None:
    """How each sensor is set up, how good it is, and what is wrong with it."""
    sensors: dict[str, int] = room["sensors"]
    each = [(kind, n) for kind, count in sensors.items() for n in range(1, count + 1)]
    hold: dict[str, float] = {}
    noise: dict[str, float] = {}
    drift: dict[str, float] = {}
    faults: list[Any] = []
    metadata: dict[str, Any] = {}
    for kind, n in each:
        name = f"{kind}_{n}"
        if kind in HOLD_CHANNELS and kind != "mmwave_slow":
            usual = 45 if kind == "motion" else 30
            hold[name] = round(min(600, max(3, usual * rng.lognormvariate(0, 0.9))))
        if kind in AIR_CHANNELS:
            noise[name] = _spread(rng, *_NOISE[kind])
            if rng.random() < 0.4:
                drift[name] = _spread(rng, *_DRIFT[kind])
        wrong = _FAULTS.get("mmwave" if kind.startswith("mmwave") else kind)
        if wrong and rng.random() < 0.04:
            faults.append({"sensor": kind, "index": n, "kind": rng.choice(wrong)})
        if not tidy and rng.random() < 0.3:
            odd: dict[str, str] = {}
            if rng.random() < 0.7:
                odd["name"] = f"Sensor {rng.randint(1, 9999)}"
            if CHANNELS[kind].device_class and rng.random() < 0.5:
                odd["device_class"] = "none"
            if odd and CHANNELS[kind].domain in ("binary_sensor", "sensor"):
                metadata[name] = odd
    presence = next((k for k in sensors if k.startswith("mmwave")), None)
    group = [
        f"{k}:1"
        for k in ("motion", presence, "temperature", "illuminance")
        if k in sensors
    ]
    if len(group) > 1 and rng.random() < 0.35:
        room["devices"] = [group]
    settings = {
        "hold": hold, "noise": noise, "drift": drift,
        "faults": faults, "metadata": metadata,
    }  # fmt: skip
    room |= {key: value for key, value in settings.items() if value}


def fit(family: Family, house: House, rng: random.Random) -> Fitted:
    """Fit the house out, some houses with far more than others."""
    share = rng.choice((0.5, 0.75, 1.0, 1.0, 1.3, 1.7))
    tidy = rng.random() < 0.6
    eats = house.find("dining") or house.get("kitchen", "open")
    chosen: dict[str, dict[str, int]] = {}
    plugged: dict[str, list[str]] = {}
    for room in house.rooms:
        chosen[room.slug] = _sensors(room, family, house, share, rng)
        if found := _appliances(room, family, house, eats, share, rng):
            plugged[room.slug] = found
            chosen[room.slug]["appliance"] = len(found)
    # Someone who fits sensors has one that sees people, somewhere they go.
    if not any(_PRESENCE & chosen[slug].keys() for slug in chosen):
        chosen[house.get("living", "open")]["motion"] = 1

    fitted = Fitted()
    fitted.unsensored = [slug for slug, sensors in chosen.items() if not sensors]
    for room in house.rooms:
        sensors = chosen[room.slug]
        if not sensors:
            continue
        beside = [
            b if a == room.slug else a for a, b in house.doors if room.slug in (a, b)
        ]
        spec: dict[str, Any] = {
            "purpose": room.purpose,
            "floor": room.floor,
            "volume": room.volume,
            "adjacent": [
                r for r in dict.fromkeys(beside) if r != ELSEWHERE and chosen[r]
            ],
            "sensors": sensors,
        }
        if room.slug == house.entrance:
            spec["entrance"] = True
        if room.purpose == "bathroom" and rng.random() < 0.25:
            spec["damp"] = rng.randint(4, 18)
        if room.slug in plugged:
            spec["appliances"] = plugged[room.slug]
        if "wifi_clients" in sensors:
            spec["wifi_covers"] = [s for s in chosen if chosen[s]]
        _settings(spec, tidy, rng)
        fitted.rooms[room.slug] = spec
    if rng.random() < 0.15:
        start, length = rng.randrange(0, 24 * 60, 5), rng.randint(5, 180)
        off, on = (
            f"{m // 60:02d}:{m % 60:02d}" for m in (start, (start + length) % 1440)
        )
        chance = round(rng.uniform(0.03, 0.3), 2)
        fitted.downtime = [{"from": off, "to": on, "chance": chance}]
    return fitted
