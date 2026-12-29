"""The states a home's recorder would hold, worked out from its plan.

The plan (:func:`harness.simulate.plan`) moves input helpers; the entities an
integration sees follow them, each in its own way (``harness/integration`` and
the household's templates in ``mock_config``). This follows the same helpers
the same way. ``scripts/check_export.py`` holds it to what a home lived
through Home Assistant recorded.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import os
from pathlib import Path
from typing import Any, override

from homeassistant.util import slugify

from .. import mock_config
from ..downtime import outages, steps
from ..profiles import CHANNELS, Profile, shared_entities
from ..score import Stay, TruthLog
from ..simulate import Change, plan
from ..spans import Span, merge
from ..timeline import (
    ANYONE_HOME_SENSOR,
    SLEEP_CONFIDENCE,
    VACATION_SENSOR,
    Presence,
    Resident,
)

UNAVAILABLE = "unavailable"
UNKNOWN = "unknown"

#: Every helper's state, by entity id.
type Helpers = Mapping[str, str]


@dataclass(frozen=True, slots=True)
class Sensor:
    """An entity of the home, as an integration could know it.

    Attributes:
        entity_id: Its entity id.
        name: What it is called.
        kind: What it is: a room's sensor by its channel (``motion``), or for
            the household ``home``, ``anyone_home``, ``vacation``, ``phone``,
            ``room_tracker``, ``person`` or ``sleep``.
        room: The room it is in, by id; ``None`` for the household's.
        also_in: Other rooms it is listed in too.
        person: The resident it is about, by id, if any.
        device: The device it belongs to: one id for sensors sharing one.
        device_class: Its device class, if it says one.
        unit: Its unit, for a number.
    """

    entity_id: str
    name: str
    kind: str
    room: str | None = None
    also_in: tuple[str, ...] = ()
    person: str | None = None
    device: str | None = None
    device_class: str | None = None
    unit: str | None = None


@dataclass(frozen=True, slots=True)
class Event:
    """A state written to the recorder.

    Attributes:
        at: When, aware UTC.
        sensor: Which sensor, as its place in ``Recording.sensors``.
        state: The state, as Home Assistant shows it.
    """

    at: datetime
    sensor: int
    state: str


@dataclass(frozen=True, slots=True)
class Recording:
    """What a home's sensors reported over a window, and what was true.

    Attributes:
        sensors: Every entity.
        events: What was recorded, in the order it happened. Each sensor's
            state at the start comes first, and again after every outage.
        outages: When Home Assistant was off. Nothing was recorded then, but
            the truth covers it.
        people: Where everyone was, pets included, by id.
        rooms: Who was in each room, by its id: only the time someone was.
    """

    sensors: tuple[Sensor, ...]
    events: tuple[Event, ...]
    outages: tuple[Span, ...]
    people: Mapping[str, list[Stay]]
    rooms: Mapping[str, list[Presence]]


@dataclass(slots=True)
class _Entity:
    """A sensor, and how it follows the helpers."""

    sensor: Sensor
    watches: tuple[str, ...]
    state: Callable[[Helpers], str]


class _Kept(TruthLog):
    """The truth, kept rather than written to a file."""

    def __init__(self) -> None:
        """Start with none."""
        super().__init__(Path(os.devnull))
        self.people: dict[str, list[Stay]] = {}
        self.occupied: dict[str, list[Span]] = {}

    @override
    def window(self, start: datetime, end: datetime) -> None:
        """All of it is covered."""

    @override
    def __call__(self, area: str, start: datetime, end: datetime) -> None:
        """Keep that an area was occupied."""
        self.occupied.setdefault(area, []).append((start, end))

    @override
    def activity(self, area: str, kind: str, start: datetime, end: datetime) -> None:
        """People's own activities say it already."""

    @override
    def person(self, who: str, stay: Stay) -> None:
        """Keep where someone was."""
        self.people.setdefault(who, []).append(stay)


def _device_state(spec: Mapping[str, Any]) -> Callable[[Helpers], str]:
    """How a mock device's entity follows its helper (``MirrorEntity``)."""
    knob, online, gone_at = spec["knob"], spec.get("online"), spec.get("unavailable_at")
    numeric = spec["platform"] == "sensor"

    def state(helpers: Helpers) -> str:
        value = helpers[knob]
        if value == gone_at or (online is not None and helpers[online] != "on"):
            return UNAVAILABLE
        return str(float(value)) if numeric else value

    return state


def _room_entities(profile: Profile) -> list[_Entity]:
    """The mock devices' entities."""
    also_in: dict[str, list[str]] = {}
    for area in profile.areas:
        for entities in shared_entities(profile, area).values():
            for entity in entities:
                also_in.setdefault(entity, []).append(area.slug)
    found: list[_Entity] = []
    specs = iter(mock_config.device_spec(profile)["entities"])
    # In the order device_spec lists them.
    for area in profile.areas:
        for channel, count in area.channels.items():
            for _ in range(count):
                spec = next(specs)
                found.append(
                    _Entity(
                        Sensor(
                            spec["entity_id"],
                            spec["name"],
                            # How well one sees is not something it says.
                            channel.split("_")[0]
                            if channel.startswith("mmwave")
                            else channel,
                            room=area.slug,
                            also_in=tuple(also_in.get(spec["entity_id"], ())),
                            device=spec["device"],
                            device_class=spec.get("device_class"),
                            unit=CHANNELS[channel].unit,
                        ),
                        tuple(
                            knob
                            for knob in (spec["knob"], spec.get("online"))
                            if knob is not None
                        ),
                        _device_state(spec),
                    )
                )
    return found


def _person_entities(person: Resident) -> list[_Entity]:
    """One resident's: presence, sleep, phone, room tracker and person."""
    called = slugify(person.name)
    home = mock_config.person_knob(person)

    def entity(
        entity_id: str,
        name: str,
        kind: str,
        watches: tuple[str, ...],
        state: Callable[[Helpers], str],
        **more: Any,
    ) -> _Entity:
        return _Entity(
            Sensor(entity_id, name, kind, person=person.slug, **more), watches, state
        )

    found = [
        entity(
            f"binary_sensor.{called}_home",
            f"{person.name} Home",
            "home",
            (home,),
            lambda helpers: helpers[home],
            device_class="presence",
        )
    ]
    if person.sleep_sensor is not None:
        asleep = mock_config.sleep_knob(person)
        found.append(
            entity(
                f"sensor.{called}_sleep_confidence",
                f"{person.name} Sleep Confidence",
                "sleep",
                (asleep,),
                lambda helpers: str(float(helpers[asleep])),
                unit="%",
            )
            if person.sleep_sensor == SLEEP_CONFIDENCE
            else entity(
                f"binary_sensor.{called}_asleep",
                f"{person.name} Asleep",
                "sleep",
                (asleep,),
                lambda helpers: helpers[asleep],
            )
        )
    if not person.phone:
        # A person nothing tracks.
        found.append(
            entity(f"person.{called}", person.name, "person", (), lambda _: UNKNOWN)
        )
        return found

    phone, room = mock_config.phone_knob(person), mock_config.room_knob(person)
    drops_off = person.phone_unavailable_when_away

    def in_room(helpers: Helpers) -> str:
        if drops_off and (
            helpers[phone] != "on" or helpers[room] == mock_config.ROOM_AWAY
        ):
            return UNAVAILABLE
        return helpers[room]

    def tracked(helpers: Helpers) -> str:
        if helpers[phone] == "on":
            return "home"
        return UNAVAILABLE if drops_off else "not_home"

    def who(helpers: Helpers) -> str:
        state = tracked(helpers)
        # Home Assistant looks the tracker up by the person's id.
        found_it = f"device_tracker.{called}_phone" == mock_config.tracker_entity(
            person
        )
        return state if found_it and state != UNAVAILABLE else UNKNOWN

    return [
        *found,
        entity(
            f"sensor.{called}_area",
            f"{person.name} Area",
            "room_tracker",
            (phone, room) if drops_off else (room,),
            in_room,
        ),
        entity(
            f"device_tracker.{called}_phone",
            f"{person.name} Phone",
            "phone",
            (phone,),
            tracked,
        ),
        entity(f"person.{called}", person.name, "person", (phone,), who),
    ]


def _household_entities(profile: Profile) -> list[_Entity]:
    """Everyone's, and the ones about the household as a whole."""
    if profile.household is None:
        return []
    people = profile.household.people
    knobs = tuple(mock_config.person_knob(person) for person in people)
    return [
        *(entity for person in people for entity in _person_entities(person)),
        _Entity(
            Sensor(
                ANYONE_HOME_SENSOR,
                "Anyone Home",
                "anyone_home",
                device_class="presence",
            ),
            knobs,
            lambda helpers: (
                "on" if any(helpers[knob] == "on" for knob in knobs) else "off"
            ),
        ),
        _Entity(
            Sensor(VACATION_SENSOR, "Vacation Mode", "vacation"),
            (mock_config.VACATION_KNOB,),
            lambda helpers: helpers[mock_config.VACATION_KNOB],
        ),
    ]


def _initial(profile: Profile) -> dict[str, str]:
    """What every helper says before anything moves it."""
    return {
        f"{domain}.{name}": str(helper.get("initial", helper.get("min", "off")))
        for domain, helpers in mock_config.profile_sections(profile).items()
        if domain in ("input_boolean", "input_select", "input_number")
        for name, helper in helpers.items()
    }


@dataclass(slots=True)
class _Recorder:
    """Follows the helpers and keeps what a recorder would."""

    entities: list[_Entity]
    helpers: dict[str, str]
    events: list[Event] = field(default_factory=list)
    shown: list[str] = field(default_factory=list)
    watching: dict[str, list[int]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for index, entity in enumerate(self.entities):
            for knob in entity.watches:
                self.watching.setdefault(knob, []).append(index)
        self.shown = [self._state(index) for index in range(len(self.entities))]

    def _state(self, index: int) -> str:
        entity = self.entities[index]
        if entity.sensor.entity_id.startswith("event."):
            # Its last press, which its helper doesn't hold.
            return self.shown[index] if self.shown else UNKNOWN
        return entity.state(self.helpers)

    def all(self, at: datetime) -> None:
        """Every state written afresh: Home Assistant has just started."""
        self.shown = [self._state(index) for index in range(len(self.entities))]
        self.events += [
            Event(at, index, state) for index, state in enumerate(self.shown)
        ]

    def change(self, change: Change) -> None:
        """A helper moves, and what watches it follows."""
        pressed = change.knob.startswith("input_button.")
        if change.knob.startswith("input_number.") and float(change.state) == float(
            self.helpers[change.knob]
        ):
            return  # -0.0 after 0.0 is the same number, so it doesn't move
        if not pressed:
            self.helpers[change.knob] = change.state
        for index in self.watching.get(change.knob, ()):
            state = (
                change.at.isoformat(timespec="milliseconds")
                if pressed
                else self._state(index)
            )
            # The same again is not a new state.
            if state != self.shown[index]:
                self.shown[index] = state
                self.events.append(Event(change.at, index, state))


def _occupied(profile: Profile, kept: _Kept) -> dict[str, list[Presence]]:
    """Who was in each room, from everyone's stays."""
    if profile.household is None:
        # Occupied by no one in particular: one person, awake.
        return {
            area.slug: [
                Presence(a, b, awake=1, asleep=0)
                for a, b in merge(kept.occupied.get(area.name, []))
            ]
            for area in profile.areas
        }
    found: dict[str, list[Presence]] = {}
    for area in profile.areas:
        moves: dict[datetime, list[int]] = {}
        for stays in kept.people.values():
            for stay in stays:
                if stay.place == area.slug and stay.kind != "pet":
                    for moment, step in ((stay.start, 1), (stay.end, -1)):
                        moves.setdefault(moment, [0, 0])[stay.asleep] += step
        awake = asleep = 0
        spans: list[Presence] = []
        since: datetime | None = None
        for moment in sorted(moves):
            up, down = moves[moment]
            if not up and not down:
                continue
            if since is not None and awake + asleep:
                spans.append(Presence(since, moment, awake=awake, asleep=asleep))
            awake, asleep, since = awake + up, asleep + down, moment
        found[area.slug] = spans
    return found


def _cut(off: Iterable[Span], end: datetime) -> tuple[Span, ...]:
    return tuple((a, min(b, end)) for a, b in off)


def record(
    profile: Profile, *, start: datetime, days: int, time_zone: str, seed: int
) -> Recording:
    """What ``new --profile --seed --days`` would record from ``start``.

    Args:
        profile: The house.
        start: When its days begin, aware UTC.
        days: How many it lives.
        time_zone: Its time zone.
        seed: The seed.

    Returns:
        Its sensors, what they reported, and what was true. Times are when
        things happened; a running Home Assistant records each a moment later.
    """
    end = start + timedelta(days=days)
    kept = _Kept()
    changes = plan(
        profile,
        start=start,
        hours=days * 24,
        time_zone=time_zone,
        seed=str(seed),
        truth=kept,
    )
    entities = [*_room_entities(profile), *_household_entities(profile)]
    recorder = _Recorder(entities, _initial(profile))
    moved = [change for change in changes if change.knob]
    begun = 0
    while begun < len(moved) and moved[begun].at <= start:
        recorder.helpers[moved[begun].knob] = moved[begun].state
        begun += 1
    recorder.all(start)

    off = outages(profile.downtime, start, end, time_zone=time_zone, seed=str(seed))
    for step in steps(moved[begun:], off, end):
        if step.kind == "up":
            if step.at < end:
                recorder.all(step.at)
        elif step.change is not None:
            if step.kind == "live":
                recorder.change(step.change)
            elif not step.change.knob.startswith("input_button."):
                recorder.helpers[step.change.knob] = step.change.state
    return Recording(
        sensors=tuple(entity.sensor for entity in entities),
        events=tuple(event for event in recorder.events if event.at < end),
        outages=_cut(off, end),
        people=kept.people,
        rooms=_occupied(profile, kept),
    )
