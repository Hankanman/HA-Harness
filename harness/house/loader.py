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

from collections.abc import Collection, Mapping
from pathlib import Path
import re
from typing import Any

import yaml

from ..household import (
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
    FAULT_STUCK,
    FAULT_TIMER,
    Fault,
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
        FAULT_STUCK,
        FAULT_TIMER,
    }
)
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
    devices = tuple(
        tuple(str(member) for member in group) for group in spec.get("devices", ())
    )
    for group in devices:
        for member in group:
            channel, _, index = member.partition(":")
            if int(index or 0) < 1 or int(index) > sensors.get(channel, 0):
                raise ProfileError(
                    f"{where}.devices: {member!r} is not one of the room's sensors "
                    "(write channel:number, like motion:1)"
                )
    faults: list[Fault] = []
    for n, fault in enumerate(spec.get("faults", ())):
        here = f"{where}.faults[{n}]"
        fault = _mapping(fault, here)
        _keys(fault, here, {"sensor", "index", "kind"}, {"sensor", "kind"})
        if fault["sensor"] not in sensors or fault["kind"] not in _FAULTS:
            raise ProfileError(
                f"{here}: sensor is one of the room's, kind one of "
                f"{', '.join(sorted(_FAULTS))}"
            )
        faults.append(Fault(fault["sensor"], int(fault.get("index", 1)), fault["kind"]))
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
                night=float(busy["night"]),
                morning=float(busy["morning"]),
                day=float(busy["day"]),
                evening=float(busy["evening"]),
            ),
            mean_visit_minutes=float(busy.get("visit", 35.0)),
            weekend_scale=float(busy.get("weekend", 1.0)),
        )
    return AreaSpec(
        slug=slug,
        name=str(spec.get("name", slug.replace("_", " ").title())),
        purpose=str(spec["purpose"]),
        channels={str(k): int(v) for k, v in sensors.items()},
        adjacent=tuple(spec.get("adjacent", ())),
        entrance=bool(spec.get("entrance", False)),
        floor=floor,
        volume_m3=_number(spec.get("volume", 40.0), f"{where}.volume"),
        appliances=tuple(appliances),
        damp=_damp(spec.get("damp", 0.0), f"{where}.damp"),
        devices=devices,
        faults=tuple(faults),
        wifi_covers=tuple(str(c) for c in spec.get("wifi_covers", ())),
        occupancy=occupancy,
    )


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
    return result if set(spec) & set(_TIMES_OF_DAY) else all_day(result["morning"])


def _person(
    spec: Any,
    where: str,
    rooms: Mapping[str, Any],
    weeks: Mapping[str, Any],
    *,
    kind: str,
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
        allowed |= {"sleep", "does_laundry"}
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
    age = int(spec.get("age", 5 if kind == "pet" else 40))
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
            follows=tuple(str(f) for f in spec.get("follows", ())),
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
        routine.check(f"{where}.routine")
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
    return Person(
        slug,
        str(spec["name"]),
        age,
        role,
        bedroom,
        phone=bool(spec.get("phone", kind == "resident")),
        sleep_sensor=_SLEEP[sleep],
        does_laundry=bool(spec.get("does_laundry", False)),
        plan=routine,
        weights=weights,
    )


def load_text(text: str, source: str = "profile") -> Profile:
    """Read a profile from YAML.

    Args:
        text: The file's contents.
        source: Its name, for messages.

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
        return _profile(_mapping(data, "the file"))
    except ProfileError as err:
        raise ProfileError(f"{source}: {err}") from None


def _profile(data: Mapping[str, Any]) -> Profile:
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
        },
        {"name", "description", "rooms"},
    )
    name = str(data["name"])
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise ProfileError(f"name: lower-case letters, digits and - (got {name!r})")
    raw_rooms = _mapping(data["rooms"], "rooms")
    if not raw_rooms:
        raise ProfileError("rooms: a house needs rooms")
    areas = {
        str(slug): _room(str(slug), spec, f"rooms.{slug}")
        for slug, spec in raw_rooms.items()
    }
    for area in areas.values():
        for other in area.adjacent:
            if other not in areas:
                raise ProfileError(
                    f"rooms.{area.slug}.adjacent: no room {other!r} ({', '.join(areas)})"
                )
    entrances = [a.slug for a in areas.values() if a.entrance]
    if len(entrances) > 1:
        raise ProfileError(f"rooms: only one entrance (got {', '.join(entrances)})")

    layout = _mapping(data.get("layout", {}), "layout")
    _keys(layout, "layout", {"places", "doors", "shut_to_pets", "unsensored"})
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

    weeks = parse_week(data.get("week"), "week")

    def people(key: str, kind: str) -> tuple[Person, ...]:
        found = data.get(key, [])
        if not isinstance(found, list):
            raise ProfileError(f"{key}: a list")
        return tuple(
            _person(item, f"{key}[{n}]", spaces, weeks, kind=kind)
            for n, item in enumerate(found)
        )

    residents = people("people", "resident")
    if not residents:
        # No one lives there: each room follows its own ``occupancy`` instead.
        if "people" in data or "visitors" in data or "pets" in data:
            raise ProfileError("people: someone has to live there")
        for area in areas.values():
            if area.occupancy is None:
                raise ProfileError(
                    f"rooms.{area.slug}: needs occupancy, or the house needs people"
                )
        return Profile(
            name=name, description=str(data["description"]), areas=tuple(areas.values())
        )
    visitors = people("visitors", "visitor")
    pets = people("pets", "pet")
    ids = [p.slug for p in (*residents, *visitors, *pets)]
    for slug in {i for i in ids if ids.count(i) > 1}:
        raise ProfileError(f"the id {slug!r} is used more than once")
    for pet in pets:
        for followed in pet.follows:
            if followed not in ids:
                raise ProfileError(
                    f"pets: {pet.slug} follows {followed!r}, who isn't anyone's id"
                )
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
    )


def load_profile(path: Path) -> Profile:
    """Read a profile file.

    Raises:
        ProfileError: If it can't be read or used.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as err:
        raise ProfileError(f"{path}: {err.strerror or err}") from None
    return load_text(text, str(path))


def load_directory(
    directory: Path, *, problems: list[str] | None = None
) -> dict[str, Profile]:
    """Every ``.yaml`` or ``.yml`` profile in a folder, by name.

    Args:
        directory: The folder.
        problems: When given, a file that can't be used is skipped and its
            error added here, rather than stopping at it.

    Raises:
        ProfileError: If one can't be used, or two share a name, and
            ``problems`` is not given.
    """
    found: dict[str, Profile] = {}
    if not directory.is_dir():
        return found
    for path in sorted([*directory.glob("*.yaml"), *directory.glob("*.yml")]):
        try:
            profile = load_profile(path)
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
