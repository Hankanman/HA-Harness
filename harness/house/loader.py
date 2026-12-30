# pyright: reportAny=false, reportExplicitAny=false, reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false
# (these modules read untyped YAML and check it as they go)
"""Houses written as YAML files, which anyone can share.

A profile file describes a house and the people living in it::

    name: my-house
    description: Two people and a dog, in a three-bedroom house
    rooms:
      lounge: {purpose: social, floor: ground, volume: 40, sensors: {motion: 1}}
      ...
    layout: {doors: [[hall, lounge], ...]}
    week: {...}
    people: [{id: sam, name: Sam, bedroom: bedroom, routine: [...]}]

The routines are described in ``routine``; the guide lists every key. Load a
file with ``load_profile``, put a folder of them in a project's ``profiles/``
directory, or pass the file to ``harness new --profile``.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from datetime import time
from pathlib import Path
import random
import re
from typing import Any

import yaml

from ..downtime import Downtime
from ..household import (
    ALSO_USED,
    ANY_ROOM,
    CLEANER,
    DOG,
    ELSEWHERE,
    GUEST,
    HOME_WORKER,
    INFANT,
    INFANT_FRIEND,
    OFFICE_PARENT,
    PET,
    SCHOOL_RUN_PARENT,
    SECONDARY,
    SECONDARY_FRIEND,
    SHIFT_WORKER,
    SLEEP_BINARY,
    SLEEP_CONFIDENCE,
    STUDENT,
    Household,
    Person,
    all_day,
)
from .channels import (
    AIR_CHANNELS,
    APPLIANCE_DISHWASHER,
    APPLIANCE_DRYER,
    APPLIANCE_HOB,
    APPLIANCE_KETTLE,
    APPLIANCE_LAMP,
    APPLIANCE_OVEN,
    APPLIANCE_SCREEN,
    APPLIANCE_WASHER,
    CHANNELS,
    FAULT_DROPOUTS,
    FAULT_FLAPPING,
    FAULT_LOSES_PRESENCE,
    FAULT_OFFLINE,
    FAULT_SILENT,
    FAULT_STICKS_RARELY,
    FAULT_STUCK,
    FAULT_TIMER,
    FAULT_UNAVAILABLE_WHEN_OFF,
    HOLD_CHANNELS,
    LEFT_ON_CHANNELS,
    MID_STAY_APPLIANCES,
    MID_STAY_CHANNELS,
    OWNED_CHANNELS,
    RETRIGGER_CHANNELS,
    SPOTS,
    STILL_CHANNELS,
    SWITCHED_OFF_CHANNELS,
    Fault,
    Flicker,
    LeftOn,
)
from .rooms import FLOORS, AreaSpec, OccupancySpec, Profile, day_routine
from .routine import ProfileError, parse_routine, parse_week

_APPLIANCES = frozenset(
    {
        APPLIANCE_DISHWASHER,
        APPLIANCE_DRYER,
        APPLIANCE_HOB,
        APPLIANCE_KETTLE,
        APPLIANCE_LAMP,
        APPLIANCE_OVEN,
        APPLIANCE_SCREEN,
        APPLIANCE_WASHER,
    }
)
_FAULTS = frozenset(
    {
        FAULT_DROPOUTS,
        FAULT_FLAPPING,
        FAULT_LOSES_PRESENCE,
        FAULT_OFFLINE,
        FAULT_SILENT,
        FAULT_STICKS_RARELY,
        FAULT_STUCK,
        FAULT_TIMER,
        FAULT_UNAVAILABLE_WHEN_OFF,
    }
)
#: What can go wrong with a sensor that reads numbers: the other faults
#: change when something switches on and off.
_NUMERIC_FAULTS = frozenset({FAULT_DROPOUTS, FAULT_OFFLINE, FAULT_SILENT})
#: Minutes an mmWave can be said to see someone still for: a day.
_LONGEST_STILL = 24 * 60
#: Seconds a PIR or mmWave can be set to hold on for: a day.
_LONGEST_HOLD = 86400
#: Day plans the harness has built in, for the people who live there.
_RESIDENT_ROLES = frozenset(
    {
        OFFICE_PARENT,
        SCHOOL_RUN_PARENT,
        INFANT,
        SECONDARY,
        STUDENT,
        SHIFT_WORKER,
        HOME_WORKER,
    }
)
#: And for those who come and go.
_VISITOR_ROLES = frozenset({CLEANER, GUEST, SECONDARY_FRIEND, INFANT_FRIEND})
_SLEEP = {"confidence": SLEEP_CONFIDENCE, "binary": SLEEP_BINARY, "none": None}
_TIMES_OF_DAY = ("morning", "day", "evening", "late")
_SLUG = re.compile(r"[a-z][a-z0-9_]*")

#: The place that isn't a room with sensors: the garden, the street.
OUTSIDE = ELSEWHERE


class _Loader(yaml.SafeLoader):
    """YAML where ``7:30`` is text, not the number 450 (YAML 1.1's base 60)."""


def _construct_unique(
    loader: yaml.SafeLoader, node: yaml.MappingNode
) -> dict[Any, Any]:
    """A mapping that refuses a key given twice, which YAML would let win."""
    seen: dict[Any, Any] = {}
    for key_node, _value in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"{key!r} is given twice (line {key_node.start_mark.line + 1}); "
                "the second would silently replace the first",
                key_node.start_mark,
            )
        seen[key] = None
    return loader.construct_mapping(node, deep=True)


_Loader.add_constructor("tag:yaml.org,2002:map", _construct_unique)

_INT = "tag:yaml.org,2002:int"
_Loader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in resolvers if tag != _INT]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(
    _INT,
    re.compile(
        r"^(?:[-+]?0b[0-1_]+|[-+]?0[0-7_]+|[-+]?(?:0|[1-9][0-9_]*)|[-+]?0x[0-9a-fA-F_]+)$"
    ),
    list("-+0123456789"),
)


def _keys(
    spec: Mapping[str, Any],
    where: str,
    allowed: set[str],
    required: Collection[str] = (),
) -> None:
    for key in spec:
        if key not in allowed:
            raise ProfileError(
                f"{where}: unknown key {key!r} (allowed: {', '.join(sorted(allowed))})"
            )
    for key in required:
        if key not in spec:
            raise ProfileError(f"{where}: needs {key}")


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ProfileError(f"{where}: expected a mapping")
    return value


def _number(value: Any, where: str, *, minimum: float = 0.0) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or value <= minimum
    ):
        raise ProfileError(
            f"{where}: expected a number above {minimum:g} (got {value!r})"
        )
    return float(value)


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ProfileError(f"{where}: true or false (got {value!r})")
    return value


def _whole(value: Any, where: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ProfileError(f"{where}: a whole number from {minimum} (got {value!r})")
    return value


def _damp(value: Any, where: str) -> float:
    # Humidity sits at 50 plus this: keep it where a room can really be, with
    # a shower's steam above it.
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not -40.0 <= value <= 40.0
    ):
        raise ProfileError(
            f"{where}: percentage points above a dry room's humidity, "
            f"from -40 to 40 (got {value!r})"
        )
    return float(value)


def _weight(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ProfileError(f"{where}: a weight of 0 or more (got {value!r})")
    return float(value)


def _place(value: Any, where: str, rooms: Mapping[str, Any]) -> str:
    if value == OUTSIDE or value in rooms:
        return str(value)
    known = ", ".join([*rooms, OUTSIDE])
    raise ProfileError(f"{where}: no room {value!r} ({known})")


def _room(slug: str, spec: Any, where: str) -> AreaSpec:
    spec = _mapping(spec, where)
    _keys(
        spec,
        where,
        {
            "name",
            "purpose",
            "floor",
            "volume",
            "sensors",
            "adjacent",
            "entrance",
            "damp",
            "appliances",
            "devices",
            "faults",
            "hold",
            "retriggers",
            "noise",
            "drift",
            "sees_still",
            "flickers",
            "covers",
            "sees_into",
            "used_by",
            "mid_stay",
            "leads_to",
            "left_on",
            "shares",
            "metadata",
            "wifi_covers",
            "occupancy",
        },
        {"purpose", "sensors"},
    )
    sensors = _mapping(spec["sensors"], f"{where}.sensors")
    for channel, count in sensors.items():
        if channel not in CHANNELS:
            raise ProfileError(
                f"{where}.sensors: no kind of sensor {channel!r} "
                f"({', '.join(sorted(CHANNELS))})"
            )
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ProfileError(f"{where}.sensors.{channel}: how many, from 1")
    floor = spec.get("floor")
    if floor is not None:
        floor = str(floor) if str(floor) in FLOORS else f"{floor}_floor"
        if floor not in FLOORS:
            raise ProfileError(
                f"{where}.floor: one of {', '.join(k.removesuffix('_floor') for k in FLOORS)}"
            )
    appliances = spec.get("appliances", [])
    if not isinstance(appliances, list) or any(
        a not in _APPLIANCES for a in appliances
    ):
        raise ProfileError(f"{where}.appliances: from {', '.join(sorted(_APPLIANCES))}")
    raw_devices = spec.get("devices", [])
    if not isinstance(raw_devices, list) or not all(
        isinstance(group, list) for group in raw_devices
    ):
        raise ProfileError(
            f"{where}.devices: a list of groups, each a list like [motion:1, door:1]"
        )
    devices = tuple(tuple(str(member) for member in group) for group in raw_devices)
    for group in devices:
        for member in group:
            channel, _, index = member.partition(":")
            if not index.isdigit() or not 1 <= int(index) <= sensors.get(channel, 0):
                raise ProfileError(
                    f"{where}.devices: {member!r} is not one of the room's sensors "
                    "(write channel:number, like motion:1)"
                )
    faults: list[Fault] = []
    for n, fault in enumerate(spec.get("faults", ())):
        here = f"{where}.faults[{n}]"
        fault = _mapping(fault, here)
        _keys(fault, here, {"sensor", "index", "kind"}, {"sensor", "kind"})
        if (
            not isinstance(fault["sensor"], str)
            or fault["sensor"] not in sensors
            or fault["kind"] not in _FAULTS
        ):
            raise ProfileError(
                f"{here}: sensor is one of the room's, kind one of "
                f"{', '.join(sorted(_FAULTS))}"
            )
        channel = CHANNELS[fault["sensor"]]
        if channel.is_numeric and fault["kind"] not in _NUMERIC_FAULTS:
            raise ProfileError(
                f"{here}.kind: a {fault['sensor']} sensor reads numbers, so only "
                f"{', '.join(sorted(_NUMERIC_FAULTS))} apply to it (got "
                f"{fault['kind']!r})"
            )
        if (
            fault["kind"] == FAULT_UNAVAILABLE_WHEN_OFF
            and fault["sensor"] not in SWITCHED_OFF_CHANNELS
        ):
            raise ProfileError(
                f"{here}.kind: {fault['kind']} is for things with a power switch: "
                f"{', '.join(sorted(SWITCHED_OFF_CHANNELS))} (got {fault['sensor']!r})"
            )
        index = _whole(fault.get("index", 1), f"{here}.index", minimum=1)
        if index > sensors[fault["sensor"]]:
            raise ProfileError(
                f"{here}.index: the room has {sensors[fault['sensor']]} "
                f"{fault['sensor']} sensor(s), so the index is from 1 to that"
            )
        faults.append(Fault(fault["sensor"], index, fault["kind"]))
    occupancy = None
    if "occupancy" in spec:
        busy = _mapping(spec["occupancy"], f"{where}.occupancy")
        _keys(
            busy,
            f"{where}.occupancy",
            {"night", "morning", "day", "evening", "visit", "weekend"},
            {"night", "morning", "day", "evening"},
        )
        occupancy = OccupancySpec(
            hourly=day_routine(
                night=_weight(busy["night"], f"{where}.occupancy.night"),
                morning=_weight(busy["morning"], f"{where}.occupancy.morning"),
                day=_weight(busy["day"], f"{where}.occupancy.day"),
                evening=_weight(busy["evening"], f"{where}.occupancy.evening"),
            ),
            mean_visit_minutes=_number(
                busy.get("visit", 35.0), f"{where}.occupancy.visit"
            ),
            weekend_scale=_weight(
                busy.get("weekend", 1.0), f"{where}.occupancy.weekend"
            ),
        )
    return AreaSpec(
        slug=slug,
        name=str(spec.get("name", slug.replace("_", " ").title())),
        purpose=str(spec["purpose"]),
        channels={str(k): int(v) for k, v in sensors.items()},
        adjacent=_names(spec.get("adjacent", []), f"{where}.adjacent"),
        entrance=_bool(spec.get("entrance", False), f"{where}.entrance"),
        floor=floor,
        volume_m3=_number(spec.get("volume", 40.0), f"{where}.volume"),
        appliances=tuple(appliances),
        damp=_damp(spec.get("damp", 0.0), f"{where}.damp"),
        devices=devices,
        faults=tuple(faults),
        holds=_by_sensor(
            spec.get("hold", {}),
            f"{where}.hold",
            slug,
            sensors,
            setting="hold time",
            channels=HOLD_CHANNELS,
            read=_hold,
            decimals=1,
        ),
        retriggers=_retriggers(
            spec.get("retriggers", []), f"{where}.retriggers", sensors
        ),
        noise=_by_sensor(
            spec.get("noise", {}),
            f"{where}.noise",
            slug,
            sensors,
            setting="noise",
            channels=AIR_CHANNELS,
            read=_error,
            decimals=2,
        ),
        drift=_by_sensor(
            spec.get("drift", {}),
            f"{where}.drift",
            slug,
            sensors,
            setting="drift",
            channels=AIR_CHANNELS,
            read=_error,
            decimals=2,
        ),
        sees_still=_by_sensor(
            spec.get("sees_still", {}),
            f"{where}.sees_still",
            slug,
            sensors,
            setting="sees_still time",
            channels=STILL_CHANNELS,
            read=_still,
            decimals=2,
        ),
        flickers=_flickers(spec.get("flickers", {}), f"{where}.flickers", sensors),
        covers=_covers(spec.get("covers", {}), f"{where}.covers", sensors),
        sees_into=_sees_into(spec.get("sees_into", {}), f"{where}.sees_into", sensors),
        used_by=_used_by(
            spec.get("used_by", {}), f"{where}.used_by", sensors, appliances
        ),
        left_on=_left_on(
            spec.get("left_on", {}), f"{where}.left_on", sensors, appliances
        ),
        mid_stay=_mid_stay(
            spec.get("mid_stay", {}), f"{where}.mid_stay", slug, sensors, appliances
        ),
        leads_to=_leads_to(
            spec.get("leads_to", {}),
            f"{where}.leads_to",
            sensors,
            entrance=bool(spec.get("entrance", False)),
        ),
        shares=_names(
            spec.get("shares", []), f"{where}.shares", "sensors, like kitchen.motion_1"
        ),
        metadata=_metadata(spec.get("metadata", {}), f"{where}.metadata", sensors),
        wifi_covers=_names(spec.get("wifi_covers", []), f"{where}.wifi_covers"),
        occupancy=occupancy,
    )


#: The most noise or drift a sensor can have, in its unit.
MAX_ERROR = 1000


def _hold(value: Any, where: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 1 <= value <= _LONGEST_HOLD
    ):
        raise ProfileError(
            f"{where}: seconds, from 1 to {_LONGEST_HOLD} (got {value!r})"
        )
    return float(value)


def _still(value: Any, where: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value <= _LONGEST_STILL
    ):
        raise ProfileError(
            f"{where}: minutes, from 0 to {_LONGEST_STILL} (got {value!r})"
        )
    return float(value)


#: The most times an hour someone uses something and stays.
_MOST_USES = 60


def _uses_an_hour(value: Any, where: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value <= _MOST_USES
    ):
        raise ProfileError(
            f"{where}: times an hour, from 0 to {_MOST_USES} (got {value!r})"
        )
    return float(value)


def _mid_stay(
    value: Any,
    where: str,
    slug: str,
    sensors: Mapping[str, Any],
    appliances: list[str],
) -> dict[str, float]:
    """How often people use things and stay, by ``channel:index``."""
    found = _by_sensor(
        value,
        where,
        slug,
        sensors,
        setting="mid_stay rate",
        channels=MID_STAY_CHANNELS,
        read=_uses_an_hour,
        decimals=2,
    )
    for key in found:
        channel, _, index = key.partition(":")
        if channel != "appliance":
            continue
        kind = dict(enumerate(appliances, start=1)).get(int(index))
        if kind not in MID_STAY_APPLIANCES:
            raise ProfileError(
                f"{where}: appliance_{index} is {kind or 'not named in appliances'}; "
                f"only a {', '.join(sorted(MID_STAY_APPLIANCES))} can have one"
            )
    return found


def _leads_to(
    value: Any, where: str, sensors: Mapping[str, Any], *, entrance: bool
) -> dict[str, str]:
    """Where some of its doors lead, by ``channel:index``."""
    found: dict[str, str] = {}
    for key, raw in _mapping(value, where).items():
        here = f"{where}.{key}"
        channel, index = _numbered(str(key), here, sensors)
        if channel != "door":
            raise ProfileError(f"{here}: only a door leads anywhere")
        if entrance and index == 1:
            raise ProfileError(f"{here}: the entrance's first door is the front door")
        found[f"{channel}:{index}"] = str(raw)
    return found


#: What ``flickers`` takes: the least and the most of each, and its unit.
_FLICKER = {
    "sees": (1, 3600, "seconds"),
    "loses": (1, 3600, "seconds"),
    "blind": (1, _LONGEST_STILL, "minutes"),
    "every": (1, _LONGEST_STILL, "minutes"),
}


def _flickers(value: Any, where: str, sensors: Mapping[str, Any]) -> dict[str, Flicker]:
    """How some of its mmWaves come and go, by ``channel:index``."""
    found: dict[str, Flicker] = {}
    for key, raw in _mapping(value, where).items():
        here = f"{where}.{key}"
        channel, index = _numbered(str(key), here, sensors)
        if channel not in STILL_CHANNELS:
            raise ProfileError(f"{here}: only an mmWave flickers")
        raw = _mapping(raw, here)
        _keys(raw, here, set(_FLICKER), {"sees", "loses"})
        if ("blind" in raw) != ("every" in raw):
            raise ProfileError(f"{here}: blind and every go together")
        given: dict[str, float] = {}
        for name, amount in raw.items():
            low, high, unit = _FLICKER[name]
            if (
                isinstance(amount, bool)
                or not isinstance(amount, (int, float))
                or not low <= amount <= high
            ):
                raise ProfileError(
                    f"{here}.{name}: {unit}, from {low} to {high} (got {amount!r})"
                )
            given[name] = float(amount)
        found[f"{channel}:{index}"] = Flicker(**given)
    return found


def _retriggers(value: Any, where: str, sensors: Mapping[str, Any]) -> frozenset[str]:
    """Which of its PIRs hold on again: each by kind, or by kind and number."""
    found: set[str] = set()
    for name in _names(value, where, "sensors, like motion or motion_2"):
        if name in sensors:
            channel, indexes = name, range(1, sensors[name] + 1)
        else:
            channel, index = _numbered(name, f"{where}: {name}", sensors)
            indexes = range(index, index + 1)
        if channel not in RETRIGGER_CHANNELS:
            raise ProfileError(f"{where}: {name}: only a PIR does")
        found |= {f"{channel}:{index}" for index in indexes}
    return frozenset(found)


def _numbered(name: str, where: str, sensors: Mapping[str, Any]) -> tuple[str, int]:
    """One of the room's sensors by kind and number, ``motion_2``."""
    channel, _, number = name.rpartition("_")
    if number not in map(str, range(1, sensors.get(channel, 0) + 1)):
        raise ProfileError(
            f"{where}: not one of the room's sensors (write the kind and number, "
            "like motion_2)"
        )
    return channel, int(number)


def _device_class(value: Any, channel: str, where: str) -> str | None:
    """A binary sensor's class, or ``none``, which any plain sensor can have."""
    domain = CHANNELS[channel].domain
    if domain not in ("binary_sensor", "sensor"):
        raise ProfileError(f"{where}: a {channel} has none to change")
    if value == "none":
        return None
    if domain == "sensor":
        raise ProfileError(f"{where}: a {channel} can only have none (got {value!r})")
    from homeassistant.components.binary_sensor import BinarySensorDeviceClass  # noqa: PLC0415 -- slow

    if value not in (known := [str(each) for each in BinarySensorDeviceClass]):
        raise ProfileError(f"{where}: none, or one of {', '.join(known)}")
    return str(value)


def _metadata(
    value: Any, where: str, sensors: Mapping[str, Any]
) -> dict[str, dict[str, str | None]]:
    """What a room's sensors are called and said to be, by ``channel:index``."""
    found: dict[str, dict[str, str | None]] = {}
    for key, raw in _mapping(value, where).items():
        here = f"{where}.{key}"
        channel, index = _numbered(str(key), here, sensors)
        raw = _mapping(raw, here)
        _keys(raw, here, {"name", "device_class"})
        given: dict[str, str | None] = {}
        if "name" in raw:
            if not isinstance(raw["name"], str) or not raw["name"].strip():
                raise ProfileError(f"{here}.name: expected some text")
            given["name"] = raw["name"]
        if "device_class" in raw:
            given["device_class"] = _device_class(
                raw["device_class"], channel, f"{here}.device_class"
            )
        found[f"{channel}:{index}"] = given
    return found


def _covers(
    value: Any, where: str, sensors: Mapping[str, Any]
) -> dict[str, tuple[str, ...]]:
    """The parts of the room some of its mmWaves see, by ``channel:index``."""
    found: dict[str, tuple[str, ...]] = {}
    for key, raw in _mapping(value, where).items():
        here = f"{where}.{key}"
        channel, index = _numbered(str(key), here, sensors)
        if channel not in STILL_CHANNELS:
            raise ProfileError(f"{here}: only an mmWave covers part of a room")
        spots = _names(raw, here, "parts of the room")
        if not spots or set(spots) - set(SPOTS):
            raise ProfileError(f"{here}: a list of any of {', '.join(SPOTS)}")
        found[f"{channel}:{index}"] = spots
    return found


def _sees_into(
    value: Any, where: str, sensors: Mapping[str, Any]
) -> dict[str, tuple[str, ...]]:
    """The other rooms some of its PIRs and mmWaves see, by ``channel:index``."""
    found: dict[str, tuple[str, ...]] = {}
    for key, raw in _mapping(value, where).items():
        here = f"{where}.{key}"
        channel, index = _numbered(str(key), here, sensors)
        if channel not in HOLD_CHANNELS:
            raise ProfileError(f"{here}: only a PIR or an mmWave sees another room")
        rooms = _names(raw, here)
        if not rooms or len(set(rooms)) < len(rooms):
            raise ProfileError(f"{here}: a list of other rooms, each once")
        found[f"{channel}:{index}"] = rooms
    return found


def _is_screen(channel: str, index: int, appliances: list[str]) -> bool:
    """Whether a sensor is a screen, or not an appliance at all."""
    kind = dict(enumerate(appliances, start=1)).get(index)
    return channel != "appliance" or kind == APPLIANCE_SCREEN


def _left_on(
    value: Any, where: str, sensors: Mapping[str, Any], appliances: list[str]
) -> dict[str, LeftOn]:
    """How often some of its computers, TVs and consoles are left on."""
    found: dict[str, LeftOn] = {}
    for key, raw in _mapping(value, where).items():
        here = f"{where}.{key}"
        channel, index = _numbered(str(key), here, sensors)
        if channel not in LEFT_ON_CHANNELS or not _is_screen(
            channel, index, appliances
        ):
            raise ProfileError(f"{here}: only a desk, a media or a screen is left on")
        raw = _mapping(raw, here)
        _keys(raw, here, {"chance", "hours"}, {"chance", "hours"})
        for name, most in (("chance", 1), ("hours", 24)):
            amount = raw[name]
            if (
                isinstance(amount, bool)
                or not isinstance(amount, (int, float))
                or not 0 <= amount <= most
            ):
                raise ProfileError(
                    f"{here}.{name}: a number from 0 to {most} (got {amount!r})"
                )
        found[f"{channel}:{index}"] = LeftOn(float(raw["chance"]), float(raw["hours"]))
    return found


def _used_by(
    value: Any, where: str, sensors: Mapping[str, Any], appliances: list[str]
) -> dict[str, str]:
    """Whose some of its seats and computers are, by ``channel:index``."""
    found: dict[str, str] = {}
    for key, raw in _mapping(value, where).items():
        here = f"{where}.{key}"
        channel, index = _numbered(str(key), here, sensors)
        if channel not in OWNED_CHANNELS or not _is_screen(channel, index, appliances):
            kinds = sorted((OWNED_CHANNELS - {"appliance"}) | {"screen"})
            raise ProfileError(f"{here}: only {', '.join(kinds)} can be someone's")
        found[f"{channel}:{index}"] = str(raw)
    return found


def _by_sensor(
    value: Any,
    where: str,
    slug: str,
    sensors: Mapping[str, Any],
    *,
    setting: str,
    channels: Collection[str],
    read: Callable[[Any, str], float],
    decimals: int,
) -> dict[str, float]:
    """A number for each of a room's sensors that has one, by ``channel:index``.

    A kind (``motion``) sets all of the room's, a numbered one (``motion_2``)
    itself. A range gives each sensor its own number from it, drawn from the
    sensor's name so that it is the same in every run.
    """
    value = _mapping(value, where)
    found: dict[str, float] = {}
    # Kinds first, whatever the order in the file, so a number overrides one.
    for key in sorted(value, key=lambda key: str(key) not in sensors):
        name, here = str(key), f"{where}.{key}"
        if name in sensors:
            channel, indexes = name, range(1, sensors[name] + 1)
        else:
            channel, index = _numbered(name, here, sensors)
            indexes = range(index, index + 1)
        if channel not in channels:
            raise ProfileError(
                f"{here}: only {', '.join(sorted(channels))} have a {setting}"
            )
        low = high = 0.0
        if isinstance(value[key], Mapping):
            _keys(value[key], here, {"from", "to"}, {"from", "to"})
            low = read(value[key]["from"], f"{here}.from")
            high = read(value[key]["to"], f"{here}.to")
            if low > high:
                raise ProfileError(f"{here}: from is more than to")
        else:
            low = high = read(value[key], here)
        for index in indexes:
            draw = random.Random(
                f"{setting.split(maxsplit=1)[0]}:{slug}:{channel}:{index}"
            )
            found[f"{channel}:{index}"] = round(draw.uniform(low, high), decimals)
    return found


def _error(value: Any, where: str) -> float:
    """How far out a sensor reads, in its unit: 0 or more, and finite."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value <= MAX_ERROR
    ):
        raise ProfileError(
            f"{where}: a number in the sensor's unit, from 0 to {MAX_ERROR} "
            f"(got {value!r})"
        )
    return float(value)


def _names(value: Any, where: str, what: str = "room names") -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ProfileError(f"{where}: a list of {what}")
    return tuple(value)


def _weights(
    spec: Any, where: str, rooms: Mapping[str, Any]
) -> dict[str, dict[str, float]]:
    """Where someone is when at home: one set of weights, or one a time of day."""
    spec = _mapping(spec, where)
    if set(spec) & set(_TIMES_OF_DAY):
        _keys(spec, where, set(_TIMES_OF_DAY), set(_TIMES_OF_DAY))
        parts: dict[str, Mapping[str, Any]] = {
            when: _mapping(spec[when], f"{where}.{when}") for when in _TIMES_OF_DAY
        }
    else:
        parts = dict.fromkeys(_TIMES_OF_DAY, spec)
    result: dict[str, dict[str, float]] = {}
    for when, weights in parts.items():
        here = where if weights is spec else f"{where}.{when}"
        result[when] = {
            _place(room, f"{here}.{room}", rooms): _weight(w, f"{here}.{room}")
            for room, w in weights.items()
        }
        if not any(result[when].values()):
            raise ProfileError(
                f"{here}: the weights can't all be zero, or there is nowhere to be"
            )
    return result if set(spec) & set(_TIMES_OF_DAY) else all_day(result["morning"])


def _person(
    spec: Any,
    where: str,
    rooms: Mapping[str, Any],
    weeks: Mapping[str, Any],
    *,
    kind: str,
    thorough: bool = True,
) -> Person:
    spec = _mapping(spec, where)
    allowed = {"id", "name", "age", "weights", "phone"}
    required = {"id", "name"}
    if kind == "pet":
        allowed |= {"bedroom", "follows", "kind"}
    else:
        # Either a day of their own (``routine``), or one of the built-in roles.
        allowed |= {"routine", "role", "bedroom"}
    if kind == "resident":
        allowed |= {"sleep", "does_laundry", "phone_unavailable_when_away"}
        required |= {"bedroom"}
    _keys(spec, where, allowed, required)
    if kind != "pet" and ("routine" in spec) == ("role" in spec):
        raise ProfileError(f"{where}: give either a routine or a role, not both")
    slug = str(spec["id"])
    if not _SLUG.fullmatch(slug):
        raise ProfileError(
            f"{where}.id: lower-case letters, digits and _ (got {slug!r})"
        )
    weights = (
        _weights(spec["weights"], f"{where}.weights", rooms)
        if "weights" in spec
        else None
    )
    age = _whole(spec.get("age", 5 if kind == "pet" else 40), f"{where}.age")
    if kind == "pet":
        pet_kind = spec.get("kind", "dog")
        if pet_kind not in ("dog", "cat"):
            raise ProfileError(f"{where}.kind: dog or cat")
        bedroom = _place(spec.get("bedroom", "bedroom"), f"{where}.bedroom", rooms)
        return Person(
            slug,
            str(spec["name"]),
            age,
            DOG if pet_kind == "dog" else PET,
            bedroom,
            phone=False,
            follows=_names(spec.get("follows", []), f"{where}.follows"),
            weights=weights,
        )
    routine = None
    if "routine" in spec:
        routine = parse_routine(
            spec["routine"],
            f"{where}.routine",
            rooms=frozenset([*rooms, OUTSIDE]),
            weeks=weeks,
            resident=kind == "resident",
        )
        routine.check(f"{where}.routine", _CHECK_SEEDS if thorough else 0)
        role = "adult" if kind == "resident" else GUEST
    else:
        role = spec["role"]
        roles = _RESIDENT_ROLES if kind == "resident" else _VISITOR_ROLES
        if role not in roles:
            raise ProfileError(f"{where}.role: one of {', '.join(sorted(roles))}")
    bedroom = spec.get("bedroom", "")
    if bedroom:
        bedroom = _place(bedroom, f"{where}.bedroom", rooms)
    sleep = spec.get("sleep", "none")
    if sleep not in _SLEEP:
        raise ProfileError(f"{where}.sleep: one of {', '.join(_SLEEP)}")
    phone = _bool(spec.get("phone", kind == "resident"), f"{where}.phone")
    drops_off = _bool(
        spec.get("phone_unavailable_when_away", False),
        f"{where}.phone_unavailable_when_away",
    )
    if drops_off and not phone:
        raise ProfileError(
            f"{where}.phone_unavailable_when_away: they carry no phone (phone: true)"
        )
    return Person(
        slug,
        str(spec["name"]),
        age,
        role,
        bedroom,
        phone=phone,
        phone_unavailable_when_away=drops_off,
        sleep_sensor=_SLEEP[sleep],
        does_laundry=_bool(spec.get("does_laundry", False), f"{where}.does_laundry"),
        plan=routine,
        weights=weights,
    )


#: The seeds a person's routine is tried under when a file is loaded: a rare
#: branch can pass one and fail another. The bundled houses are only tried
#: under the first (they are tested on their own), which keeps start-up quick.
_CHECK_SEEDS = (0, 1, 2)


def load_text(text: str, source: str = "profile", *, thorough: bool = True) -> Profile:
    """Read a profile from YAML.

    Args:
        text: The file's contents.
        source: Its name, for messages.
        thorough: Try each routine under several seeds, not one.

    Returns:
        The profile.

    Raises:
        ProfileError: If it can't be used, saying where in the file.
    """
    try:
        # ``_Loader`` is a SafeLoader (no Python tags) with one number rule changed.
        data = yaml.load(text, Loader=_Loader)
    except yaml.YAMLError as err:
        raise ProfileError(f"{source}: not valid YAML: {err}") from None
    try:
        return _profile(_mapping(data, "the file"), thorough=thorough)
    except ProfileError as err:
        raise ProfileError(f"{source}: {err}") from None
    except (ValueError, TypeError, KeyError, AttributeError) as err:
        # A shape of input the checks above didn't expect: still the file's
        # fault, so say which file rather than leave a traceback.
        raise ProfileError(
            f"{source}: can't be used ({type(err).__name__}: {err}); check the "
            "values are the kind the guide describes"
        ) from None


def _uses(
    person: Person, rooms: Mapping[str, AreaSpec | None], places: Mapping[str, str]
) -> Person:
    """Someone on a built-in role, using rooms the role doesn't know as well."""
    if person.plan is not None or person.weights is not None:
        return person
    # The role's own rooms keep the role's weights.
    known = {person.bedroom, *places.values()}
    found = {
        room: ALSO_USED.get(area.purpose, ANY_ROOM) if area else ANY_ROOM
        for room, area in rooms.items()
        if room not in known
    }
    return replace(
        person,
        also_used={room: weight for room, (weight, _) in found.items()},
        dwell_minutes={room: minutes for room, (_, minutes) in found.items()}
        | person.dwell_minutes,
    )


def _check_neighbours(areas: Mapping[str, AreaSpec]) -> None:
    """Rooms named as adjacent or covered by wifi are other rooms of the house."""
    for area in areas.values():
        for other in area.adjacent:
            if other not in areas:
                raise ProfileError(
                    f"rooms.{area.slug}.adjacent: no room {other!r} ({', '.join(areas)})"
                )
            if other == area.slug:
                raise ProfileError(
                    f"rooms.{area.slug}.adjacent: a room isn't next to itself"
                )
        for covered in area.wifi_covers:
            if covered not in areas:
                raise ProfileError(
                    f"rooms.{area.slug}.wifi_covers: no room {covered!r} "
                    f"({', '.join(areas)})"
                )


def _check_used_by(areas: Mapping[str, AreaSpec], people: Collection[str]) -> None:
    """Whoever a seat or a computer belongs to is someone in the house."""
    for area in areas.values():
        for key, person in area.used_by.items():
            if person not in people:
                raise ProfileError(
                    f"rooms.{area.slug}.used_by.{key.replace(':', '_')}: nobody has "
                    f"the id {person!r} ({', '.join(people) or 'nobody lives there'})"
                )


def _check_leads_to(
    areas: Mapping[str, AreaSpec], spaces: Collection[str], *, lived_in: bool
) -> None:
    """A door leads to another room of a house people live in, or out of it."""
    for area in areas.values():
        for key, other in area.leads_to.items():
            where = f"rooms.{area.slug}.leads_to.{key.replace(':', '_')}"
            if not lived_in:
                raise ProfileError(f"{where}: it takes people to use a door")
            if other == area.slug:
                raise ProfileError(f"{where}: a door leads to another room")
            if other != OUTSIDE and other not in spaces:
                known = ", ".join([*spaces, OUTSIDE])
                raise ProfileError(f"{where}: no room {other!r} ({known})")


def _check_sees_into(
    areas: Mapping[str, AreaSpec], spaces: Collection[str], *, lived_in: bool
) -> None:
    """A sensor sees into other rooms of a house people live in."""
    for area in areas.values():
        for key, others in area.sees_into.items():
            where = f"rooms.{area.slug}.sees_into.{key.replace(':', '_')}"
            if not lived_in:
                raise ProfileError(f"{where}: it takes people to see")
            for other in others:
                if other == area.slug:
                    raise ProfileError(f"{where}: it sees its own room already")
                if other not in spaces:
                    raise ProfileError(
                        f"{where}: no room {other!r} ({', '.join(spaces)})"
                    )


def _check_shares(areas: Mapping[str, AreaSpec]) -> None:
    """Shared sensors are other rooms' sensors, each shared once."""
    for area in areas.values():
        where = f"rooms.{area.slug}.shares"
        for shared in area.shares:
            slug, _, sensor = shared.partition(".")
            channel, _, index = sensor.rpartition("_")
            owner = areas.get(slug)
            count = owner.channels.get(channel, 0) if owner else 0
            # Not ``int(index)``: motion_01 would be a second way to write motion_1.
            if index not in map(str, range(1, count + 1)):
                raise ProfileError(
                    f"{where}: the house has no sensor {shared!r} (write "
                    "room.kind_number, like kitchen.motion_1)"
                )
            if owner is area:
                raise ProfileError(f"{where}: {shared!r} is the room's own already")
            if area.shares.count(shared) > 1:
                raise ProfileError(f"{where}: {shared!r} is given twice")


def _check_follows(
    residents: tuple[Person, ...],
    visitors: tuple[Person, ...],
    pets: tuple[Person, ...],
    ids: list[str],
) -> None:
    """A pet goes where the people it follows go.

    That is worked out in the order the pets are listed, so a pet may follow
    people, or a pet listed before it, and never itself or round in a circle.
    """
    allowed = {p.slug for p in (*residents, *visitors)}
    for n, pet in enumerate(pets):
        for followed in pet.follows:
            if followed == pet.slug:
                raise ProfileError(f"pets[{n}].follows: {pet.slug} can't follow itself")
            if followed not in ids:
                raise ProfileError(
                    f"pets[{n}].follows: {pet.slug} follows {followed!r}, who "
                    "isn't anyone's id"
                )
            if followed not in allowed:
                raise ProfileError(
                    f"pets[{n}].follows: {pet.slug} follows {followed!r}, a pet "
                    "listed after it; list the followed pet first"
                )
        allowed.add(pet.slug)


def _downtime(value: Any, where: str) -> tuple[Downtime, ...]:
    """When Home Assistant is off, as ``{from, to}`` local times."""
    if not isinstance(value, list):
        raise ProfileError(f"{where}: a list, like [{{from: 01:00, to: 06:30}}]")
    found: list[Downtime] = []
    for n, raw in enumerate(value):
        here = f"{where}[{n}]"
        raw = _mapping(raw, here)
        _keys(raw, here, {"from", "to", "chance"}, {"from", "to"})
        off, on = (_clock(raw[key], f"{here}.{key}") for key in ("from", "to"))
        if off == on:
            raise ProfileError(f"{here}: from and to are the same time")
        chance = raw.get("chance", 1)
        if isinstance(chance, bool) or not isinstance(chance, (int, float)):
            raise ProfileError(f"{here}.chance: a number from 0 to 1")
        if not 0 <= chance <= 1:
            raise ProfileError(f"{here}.chance: a number from 0 to 1 (got {chance})")
        found.append(Downtime(off, on, float(chance)))
    return tuple(found)


def _clock(value: Any, where: str) -> time:
    """A time of day, ``01:00`` or ``7:30``."""
    match = (
        re.fullmatch(r"(\d{1,2}):(\d{2})", value) if isinstance(value, str) else None
    )
    if match is None or int(match[1]) > 23 or int(match[2]) > 59:
        raise ProfileError(f"{where}: a time of day, like 01:00 (got {value!r})")
    return time(int(match[1]), int(match[2]))


def _profile(data: Mapping[str, Any], *, thorough: bool = True) -> Profile:
    where = "the file"
    _keys(
        data,
        where,
        {
            "name",
            "description",
            "rooms",
            "layout",
            "week",
            "people",
            "visitors",
            "pets",
            "integrations",
            "downtime",
        },
        {"name", "description", "rooms"},
    )
    name = str(data["name"])
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise ProfileError(f"name: lower-case letters, digits and - (got {name!r})")
    raw_rooms = _mapping(data["rooms"], "rooms")
    if not raw_rooms:
        raise ProfileError("rooms: a house needs rooms")
    for slug in raw_rooms:
        if type(slug) is not str or not _SLUG.fullmatch(slug):
            raise ProfileError(
                f"rooms.{slug}: a room's key becomes part of entity ids, so it is "
                f"lower-case letters, digits and _ (got {slug!r})"
            )
    areas = {
        str(slug): _room(str(slug), spec, f"rooms.{slug}")
        for slug, spec in raw_rooms.items()
    }
    _check_neighbours(areas)
    _check_shares(areas)
    entrances = [a.slug for a in areas.values() if a.entrance]
    if len(entrances) > 1:
        raise ProfileError(f"rooms: only one entrance (got {', '.join(entrances)})")

    layout = _mapping(data.get("layout", {}), "layout")
    _keys(
        layout, "layout", {"places", "doors", "shut_to_pets", "unsensored", "also_used"}
    )
    # Rooms people use that have no sensors (a pantry, a utility room).
    spaces: dict[str, Any] = dict(areas)
    for n, extra in enumerate(layout.get("unsensored", ())):
        if extra in spaces:
            raise ProfileError(f"layout.unsensored[{n}]: {extra!r} is already a room")
        spaces[str(extra)] = None
    places = {
        str(generic): _place(room, f"layout.places.{generic}", spaces)
        for generic, room in _mapping(layout.get("places", {}), "layout.places").items()
    }
    doors: list[tuple[str, str]] = []
    for n, pair in enumerate(layout.get("doors", ())):
        if not isinstance(pair, list) or len(pair) != 2:
            raise ProfileError(
                f"layout.doors[{n}]: a pair of rooms, like [hall, lounge]"
            )
        doors.append(
            (
                _place(pair[0], f"layout.doors[{n}]", spaces),
                _place(pair[1], f"layout.doors[{n}]", spaces),
            )
        )
    shut = tuple(
        _place(room, f"layout.shut_to_pets[{n}]", spaces)
        for n, room in enumerate(layout.get("shut_to_pets", ()))
    )

    also_used = {
        _place(room, f"layout.also_used[{n}]", spaces): areas.get(str(room))
        for n, room in enumerate(
            _names(layout.get("also_used", []), "layout.also_used")
        )
    }

    integrations = {
        str(plugin): _mapping(asked, f"integrations.{plugin}")
        for plugin, asked in _mapping(
            data.get("integrations", {}), "integrations"
        ).items()
    }
    weeks = parse_week(data.get("week"), "week")

    def people(key: str, kind: str) -> tuple[Person, ...]:
        found = data.get(key, [])
        if not isinstance(found, list):
            raise ProfileError(f"{key}: a list")
        return tuple(
            _person(item, f"{key}[{n}]", spaces, weeks, kind=kind, thorough=thorough)
            for n, item in enumerate(found)
        )

    downtime = _downtime(data.get("downtime", []), "downtime")
    residents = tuple(
        _uses(person, also_used, places) for person in people("people", "resident")
    )
    if also_used and not any(person.also_used for person in residents):
        raise ProfileError(
            "layout.also_used: only for people with a role and no weights of their "
            "own; put the rooms in their weights instead"
        )
    if not residents:
        # No one lives there: each room follows its own ``occupancy`` instead.
        if "people" in data or "visitors" in data or "pets" in data:
            raise ProfileError("people: someone has to live there")
        _check_used_by(areas, ())
        _check_leads_to(areas, spaces, lived_in=False)
        _check_sees_into(areas, spaces, lived_in=False)
        for area in areas.values():
            if area.occupancy is None:
                raise ProfileError(
                    f"rooms.{area.slug}: needs occupancy, or the house needs people"
                )
        return Profile(
            name=name,
            description=str(data["description"]),
            areas=tuple(areas.values()),
            integrations=integrations,
            downtime=downtime,
        )
    visitors = people("visitors", "visitor")
    pets = people("pets", "pet")
    ids = [p.slug for p in (*residents, *visitors, *pets)]
    for slug in sorted({i for i in ids if ids.count(i) > 1}):
        raise ProfileError(f"the id {slug!r} is used more than once")
    _check_follows(residents, visitors, pets, ids)
    _check_used_by(areas, [p.slug for p in (*residents, *visitors)])
    _check_leads_to(areas, spaces, lived_in=True)
    _check_sees_into(areas, spaces, lived_in=True)
    description = str(data["description"])
    return Profile(
        name=name,
        description=description,
        areas=tuple(areas.values()),
        household=Household(
            description,
            residents,
            visitors=visitors,
            pets=pets,
            places=places,
            doors=tuple(doors),
            shut_to_pets=shut,
        ),
        integrations=integrations,
        downtime=downtime,
    )


def load_profile(path: Path, *, thorough: bool = True) -> Profile:
    """Read a profile file.

    Raises:
        ProfileError: If it can't be read or used.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as err:
        raise ProfileError(f"{path}: {err.strerror or err}") from None
    return load_text(text, str(path), thorough=thorough)


def load_directory(
    directory: Path,
    *,
    problems: list[str] | None = None,
    thorough: bool = True,
) -> dict[str, Profile]:
    """Every ``.yaml`` or ``.yml`` profile in a folder, by name.

    Args:
        directory: The folder.
        problems: When given, a file that can't be used is skipped and its
            error added here, rather than stopping at it.
        thorough: Try each routine under several seeds.

    Raises:
        ProfileError: If one can't be used, or two share a name, and
            ``problems`` is not given.
    """
    found: dict[str, Profile] = {}
    if not directory.is_dir():
        return found
    for path in sorted(
        p for p in directory.iterdir() if p.suffix.lower() in (".yaml", ".yml")
    ):
        try:
            profile = load_profile(path, thorough=thorough)
        except ProfileError as err:
            if problems is None:
                raise
            problems.append(str(err))
            continue
        if profile.name in found:
            message = f"{path}: there is already a profile {profile.name!r}"
            if problems is None:
                raise ProfileError(message)
            problems.append(message)
            continue
        found[profile.name] = profile
    return found
