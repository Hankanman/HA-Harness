"""Scenario files: what each sensor does, and who is really there, second by second.

A profile describes a household whose days are drawn at random. A scenario
is one fixed situation in one of those houses ("the mmWave sticks on, and
they leave at 310 s"), written down so it can be played again exactly. The
format is described in ``docs/scenarios.md``.

Everything is checked when the file is read: a room or sensor the house
doesn't have, a state the sensor can't take, and events that overlap are
refused there, because a script that quietly drives the wrong thing gives a
result that looks real.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
import re
from typing import Any, cast

import yaml

from .house.channels import FAULT_OFFLINE, MODEL_BUTTON, ChannelSpec
from .house.loader import (
    _keys,  # pyright: ignore[reportPrivateUsage]
    _Loader,  # pyright: ignore[reportPrivateUsage]
    _mapping,  # pyright: ignore[reportPrivateUsage]
    _whole,  # pyright: ignore[reportPrivateUsage]
    load_profile,
)
from .house.rooms import AreaSpec, Profile, entity_id
from .profiles import CHANNELS, PROFILES, ProfileError
from .timeline import Resident as Person

UNAVAILABLE = "unavailable"
UNKNOWN = "unknown"
#: What a button's event says instead of a state.
PRESS = "press"

_LENGTH = re.compile(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?(?:(\d+(?:\.\d+)?)s)?")


class ScenarioError(ProfileError):
    """A scenario file that can't be used."""


@dataclass(frozen=True, slots=True)
class Event:
    """One sensor taking one state.

    Attributes:
        at: Seconds from the start of the script.
        channel: The kind of sensor.
        index: Which of the room's sensors of that kind, from 1.
        entity: Its entity id.
        state: The state it takes; ``None`` when a ``for`` ends on a numeric
            sensor (the reading it had before the script) or a button (when
            it was last pressed).
    """

    at: float
    channel: str
    index: int
    entity: str
    state: str | None


@dataclass(frozen=True, slots=True)
class RoomScript:
    """What happens in one room.

    Attributes:
        area: The room.
        occupied: When someone is really there, as seconds from the start.
        events: What its sensors do, in order, each ``for`` written out as
            the event that ends it.
        peak: An entity whose highest value is wanted, if any.
    """

    area: AreaSpec
    occupied: tuple[tuple[float, float], ...]
    events: tuple[Event, ...]
    peak: str | None = None


@dataclass(frozen=True, slots=True)
class PersonEvent:
    """One person leaving home or coming back.

    Attributes:
        at: Seconds from the start of the script.
        person: Who.
        home: Whether they are home from then on.
    """

    at: float
    person: Person
    home: bool

    def text(self) -> str:
        """What happens, in words."""
        return f"{self.person.name} {'comes home' if self.home else 'leaves home'}"


@dataclass(frozen=True, slots=True)
class Restart:
    """Home Assistant stopping and starting again.

    Attributes:
        at: When it is told to stop, in seconds from the start of the script.
        until: When it is started again, or as soon as it has stopped if that
            is later.
    """

    at: float
    until: float

    def text(self) -> str:
        """What happens, in words."""
        if self.until == self.at:
            return "Home Assistant restarts"
        return f"Home Assistant is down until {clock_text(self.until)}"


@dataclass(frozen=True, slots=True)
class Scenario:
    """A scenario file, read and checked.

    Attributes:
        name: What it is called.
        profile: The house.
        reference: The house as ``new --profile`` takes it.
        learn: Days lived through the backfill before the script.
        settle: Seconds to wait at most for the rooms to clear first.
        duration: How long the script runs, in seconds.
        rooms: What happens in each room it mentions.
        people: Who leaves home and comes back, in order. Everyone starts
            at home.
        restarts: When Home Assistant stops and starts, in order.
    """

    name: str
    profile: Profile
    reference: str
    learn: int
    settle: float
    duration: float
    rooms: tuple[RoomScript, ...]
    people: tuple[PersonEvent, ...] = ()
    restarts: tuple[Restart, ...] = ()


def _seconds(value: Any, where: str) -> float:
    """A length of time: ``3s``, ``5m``, ``1h30m``."""
    match = _LENGTH.fullmatch(value) if isinstance(value, str) and value else None
    if match is None:
        raise ScenarioError(
            f"{where}: a time with its unit, like 3s, 5m or 1h30m (got {value!r})"
        )
    hours, minutes, seconds = (float(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def _positive(value: Any, where: str) -> float:
    seconds = _seconds(value, where)
    if not seconds:
        raise ScenarioError(f"{where}: must be more than nothing")
    return seconds


def _list(value: Any, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise ScenarioError(f"{where}: expected a list")
    return cast("list[Any]", value)


def _sensor(value: Any, area: AreaSpec, where: str) -> tuple[str, int]:
    """A room's sensor by kind and number, ``motion_1``."""
    channel, _, number = str(value).rpartition("_")
    count = area.channels.get(channel, 0)
    if not number.isdecimal() or not 1 <= int(number) <= count:
        known = ", ".join(
            f"{kind}_{index}"
            for kind, total in area.channels.items()
            for index in range(1, total + 1)
        )
        raise ScenarioError(f"{where}: {area.slug} has no {value!r} (it has {known})")
    if area.fault(channel, int(number)) == FAULT_OFFLINE:
        raise ScenarioError(
            f"{where}: the house has {value} permanently offline, so nothing the "
            "script does to it would be seen"
        )
    return channel, int(number)


def _state(value: Any, spec: ChannelSpec, where: str) -> str:
    """A state the sensor can take, as text."""
    if isinstance(value, bool):  # YAML reads a bare on and off as true and false
        value = "on" if value else "off"
    if value in (UNAVAILABLE, UNKNOWN):
        return str(value)
    if spec.numeric is not None:
        low, high, _step = spec.numeric.bounds()
        if not isinstance(value, (int, float)) or not low <= value <= high:
            raise ScenarioError(
                f"{where}: a number from {low:g} to {high:g} (got {value!r})"
            )
        return f"{value:g}"
    if spec.model == MODEL_BUTTON:
        allowed = [PRESS]
    else:
        allowed = [*spec.active_states, spec.idle_state, *spec.extra_states]
        if spec.domain == "media_player":
            allowed.append("idle")
    if value not in allowed:
        raise ScenarioError(
            f"{where}: one of {', '.join([*allowed, UNAVAILABLE, UNKNOWN])} "
            f"(got {value!r})"
        )
    return str(value)


def _events(value: Any, area: AreaSpec, duration: float, where: str) -> list[Event]:
    """A room's events, with what each ``for`` puts back."""
    events: list[Event] = []
    # Per sensor: its last state, when that began, and until when a ``for``
    # holds it.
    last: dict[str, tuple[str | None, float, float]] = {}
    for number, raw in enumerate(_list(value, where)):
        here = f"{where}[{number}]"
        raw = _mapping(raw, here)
        _keys(raw, here, {"at", "sensor", "state", "for"}, ("at", "sensor", "state"))
        at = _seconds(raw["at"], f"{here}.at")
        channel, index = _sensor(raw["sensor"], area, f"{here}.sensor")
        spec = CHANNELS[channel]
        state = _state(raw["state"], spec, f"{here}.state")
        entity = entity_id(area, channel, index)
        idle = None if spec.is_numeric else spec.idle_state
        before, since, held = last.get(entity, (idle, -1.0, 0.0))
        if at <= since:
            raise ScenarioError(
                f"{here}.at: {raw['sensor']} already changes at {since:g}s; put "
                "each sensor's events in order"
            )
        if at < held:
            raise ScenarioError(
                f"{here}.at: {raw['sensor']} is still held by the event before it "
                f"until {held:g}s"
            )
        if at >= duration:
            raise ScenarioError(f"{here}.at: the script ends at {duration:g}s")
        events.append(Event(at, channel, index, entity, state))
        last[entity] = (state, at, 0.0)
        if "for" in raw:
            if spec.model == MODEL_BUTTON and state == PRESS:
                raise ScenarioError(f"{here}.for: a press has no length")
            until = at + _positive(raw["for"], f"{here}.for")
            if until > duration:
                raise ScenarioError(
                    f"{here}.for: lasts until {until:g}s, but the script ends at "
                    f"{duration:g}s; leave it out to hold to the end"
                )
            if spec.model == MODEL_BUTTON:
                before = None  # back to when it was last pressed, not a press
            events.append(Event(until, channel, index, entity, before))
            last[entity] = (before, at, until)
    # What ends a hold comes before what starts at the same moment.
    order = sorted(enumerate(events), key=lambda item: (item[1].at, item[0]))
    return [event for _, event in order]


def _occupied(
    value: Any, duration: float, where: str
) -> tuple[tuple[float, float], ...]:
    """When someone is there, in order and apart."""
    spans: list[tuple[float, float]] = []
    for number, raw in enumerate(_list(value, where)):
        here = f"{where}[{number}]"
        raw = _mapping(raw, here)
        _keys(raw, here, {"from", "to"}, ("from", "to"))
        start = _seconds(raw["from"], f"{here}.from")
        end = _seconds(raw["to"], f"{here}.to")
        if not start < end <= duration:
            raise ScenarioError(
                f"{here}: from must come before to, and to by the end ({duration:g}s)"
            )
        if spans and start < spans[-1][1]:
            raise ScenarioError(f"{here}: starts before the one above it ends")
        spans.append((start, end))
    return tuple(spans)


def _room(slug: str, value: Any, profile: Profile, duration: float) -> RoomScript:
    where = f"rooms.{slug}"
    area = next((area for area in profile.areas if area.slug == slug), None)
    if area is None:
        known = ", ".join(area.slug for area in profile.areas)
        raise ScenarioError(f"{where}: {profile.name} has no such room ({known})")
    spec = _mapping(value, where)
    _keys(spec, where, {"occupied", "events", "peak"})
    peak = spec.get("peak")
    if peak is not None and not (
        isinstance(peak, str) and re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", peak)
    ):
        raise ScenarioError(f"{where}.peak: an entity id (got {peak!r})")
    return RoomScript(
        area=area,
        occupied=_occupied(spec.get("occupied", []), duration, f"{where}.occupied"),
        events=tuple(
            _events(spec.get("events", []), area, duration, f"{where}.events")
        ),
        peak=peak,
    )


def _people(value: Any, profile: Profile, duration: float) -> tuple[PersonEvent, ...]:
    """Everyone's comings and goings, in one order."""
    living = profile.household.people if profile.household else ()
    known = {person.slug: person for person in living}
    events: list[PersonEvent] = []
    for slug, moves in _mapping(value, "people").items():
        where = f"people.{slug}"
        if slug not in known:
            raise ScenarioError(
                f"{where}: nobody of that name lives in {profile.name} "
                f"({', '.join(known) or 'it has no household'})"
            )
        home, since = True, -1.0
        for number, raw in enumerate(_list(moves, where)):
            here = f"{where}[{number}]"
            raw = _mapping(raw, here)
            _keys(raw, here, {"at", "state"}, ("at", "state"))
            at = _seconds(raw["at"], f"{here}.at")
            if raw["state"] not in ("home", "away"):
                raise ScenarioError(
                    f"{here}.state: home or away (got {raw['state']!r})"
                )
            if at <= since:
                raise ScenarioError(f"{here}.at: put each person's moves in order")
            if at >= duration:
                raise ScenarioError(f"{here}.at: the script ends at {duration:g}s")
            if (raw["state"] == "home") == home:
                raise ScenarioError(
                    f"{here}.state: {slug} is already {raw['state']} (everyone "
                    "starts at home)"
                )
            home, since = not home, at
            events.append(PersonEvent(at, known[slug], home))
    return tuple(sorted(events, key=lambda event: event.at))


def _restarts(value: Any, duration: float) -> tuple[Restart, ...]:
    """When Home Assistant is down, in order and apart."""
    restarts: list[Restart] = []
    for number, raw in enumerate(_list(value, "restarts")):
        here = f"restarts[{number}]"
        raw = _mapping(raw, here)
        _keys(raw, here, {"at", "for"}, ("at",))
        at = _seconds(raw["at"], f"{here}.at")
        until = at + (_positive(raw["for"], f"{here}.for") if "for" in raw else 0)
        if until >= duration:
            raise ScenarioError(
                f"{here}: Home Assistant has to be back before the script ends "
                f"at {duration:g}s"
            )
        if restarts and at <= restarts[-1].until:
            raise ScenarioError(f"{here}: starts before the one above it is over")
        restarts.append(Restart(at, until))
    return tuple(restarts)


def _check_restarts(scenario: Scenario) -> None:
    """Refuse what a stopped Home Assistant can't be made to come back to.

    A sensor is made ``unavailable`` or ``unknown`` by writing over its state,
    which doesn't outlive Home Assistant, and a button pressed while it is
    down is never heard of.
    """
    for number, restart in enumerate(scenario.restarts):
        here = f"restarts[{number}]"
        for room in scenario.rooms:
            shown: dict[str, str | None] = {}
            for event in room.events:
                if event.at > restart.until:
                    break
                if event.state == PRESS and event.at >= restart.at:
                    raise ScenarioError(
                        f"{here}: {event.entity} is pressed at {event.at:g}s, while "
                        "Home Assistant is down"
                    )
                shown[event.entity] = event.state
            for entity, state in shown.items():
                if state in (UNAVAILABLE, UNKNOWN):
                    raise ScenarioError(
                        f"{here}: {entity} is {state} then, and wouldn't be once "
                        "Home Assistant is back; change it before the restart"
                    )


def _house(reference: Any, folder: Path) -> tuple[Profile, str]:
    """The house, by name or by a file beside the scenario."""
    if not isinstance(reference, str):
        raise ScenarioError(f"profile: a name or a file (got {reference!r})")
    if reference.lower().endswith((".yaml", ".yml")):
        path = folder / reference
        return load_profile(path), str(path)
    if reference not in PROFILES:
        raise ScenarioError(
            f"profile: no profile {reference!r} ({', '.join(sorted(PROFILES))})"
        )
    return PROFILES[reference], reference


def _scenario(data: Mapping[str, Any], path: Path) -> Scenario:
    _keys(
        data,
        "the file",
        {
            "name",
            "profile",
            "learn",
            "settle",
            "duration",
            "rooms",
            "people",
            "restarts",
        },
        ("profile", "duration", "rooms"),
    )
    profile, reference = _house(data["profile"], path.parent)
    duration = _positive(data["duration"], "duration")
    rooms = _mapping(data["rooms"], "rooms")
    if not rooms:
        raise ScenarioError("rooms: needs at least one")
    scenario = Scenario(
        name=str(data.get("name", path.stem)),
        profile=profile,
        reference=reference,
        learn=_whole(data.get("learn", 0), "learn"),
        settle=_seconds(data.get("settle", "30m"), "settle"),
        duration=duration,
        rooms=tuple(
            _room(str(slug), room, profile, duration) for slug, room in rooms.items()
        ),
        people=_people(data.get("people", {}), profile, duration),
        restarts=_restarts(data.get("restarts", []), duration),
    )
    _check_restarts(scenario)
    return scenario


def load(path: Path) -> Scenario:
    """Read a scenario file.

    Raises:
        ScenarioError: If it can't be read or used, saying where in the file.
    """
    try:
        # ``_Loader`` is a SafeLoader (no Python tags) that refuses a key
        # given twice.
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)
    except OSError as err:
        raise ScenarioError(f"{path}: {err.strerror or err}") from None
    except (yaml.YAMLError, UnicodeDecodeError) as err:
        raise ScenarioError(f"{path}: not valid YAML: {err}") from None
    try:
        return _scenario(_mapping(data, "the file"), path)
    except ProfileError as err:
        raise ScenarioError(f"{path}: {err}") from None


def clock_text(seconds: float) -> str:
    """Seconds into the script as ``0:05:10`` or ``0:00:02.5``."""
    whole, part = divmod(round(seconds * 10), 10)
    return f"{timedelta(seconds=whole)}{f'.{part}' if part else ''}"


def describe(scenario: Scenario) -> str:
    """The script as it will be played, by room, with the real entity ids."""
    learnt = f"{scenario.learn} days learnt first, then " if scenario.learn else ""
    lines = [
        scenario.name,
        f"  {scenario.profile.name}: {learnt}{clock_text(scenario.duration)} in real time",
    ]
    if scenario.restarts:
        lines += ["", "Home Assistant"]
        lines += [
            f"  {clock_text(restart.at):>10}  {restart.text()}"
            for restart in scenario.restarts
        ]
    if scenario.people:
        lines += ["", "People"]
        lines += [
            f"  {clock_text(event.at):>10}  {event.text()}" for event in scenario.people
        ]
    for room in scenario.rooms:
        lines += ["", f"{room.area.name} ({room.area.slug})"]
        moments = [(start, "* someone is there") for start, _ in room.occupied]
        moments += [(end, "* nobody is there") for _, end in room.occupied]
        moments += [
            (event.at, f"{event.entity} -> {event.state or 'as it was before'}")
            for event in room.events
        ]
        if not room.occupied:
            lines.append("  nobody is ever there")
        lines += [
            f"  {clock_text(at):>10}  {text}"
            for at, text in sorted(moments, key=lambda moment: moment[0])
        ]
    return "\n".join(lines)
