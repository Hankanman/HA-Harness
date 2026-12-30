"""Rooms, the sensors fitted in them, and profiles of whole houses."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
import random
from typing import Any

from ..downtime import Downtime
from ..household import Household
from .channels import CHANNELS, ChannelSpec, Drift, Fault, Flicker, LeftOn, with_hold
from .routine import ProfileError

#: Floors an area can be on: id -> (name, level).
FLOORS: dict[str, tuple[str, int]] = {
    "basement": ("Basement", -1),
    "ground_floor": ("Ground Floor", 0),
    "first_floor": ("First Floor", 1),
    "loft": ("Loft", 2),
}


@dataclass(frozen=True, slots=True)
class OccupancySpec:
    """A daily occupancy routine, as the fraction of each hour spent occupied.

    History generation turns this into a two-state Markov chain per hour: the
    rate out of "occupied" comes from ``mean_visit_minutes`` and the rate into
    it is solved so the stationary occupancy matches ``hourly``. Visits
    therefore have realistic dwell times while the day still adds up to the
    routine asked for.

    Attributes:
        hourly: 24 occupancy fractions, index 0 = midnight local time.
        mean_visit_minutes: Average length of a single occupied stretch.
        weekend_scale: Multiplier applied to ``hourly`` on Saturday and Sunday.
    """

    hourly: tuple[float, ...]
    mean_visit_minutes: float = 35.0
    weekend_scale: float = 1.0

    def __post_init__(self) -> None:
        """Reject routines that are not a full day of valid fractions."""
        if len(self.hourly) != 24:
            raise ValueError(f"hourly needs 24 values, got {len(self.hourly)}")
        if any(not 0.0 <= value <= 1.0 for value in self.hourly):
            raise ValueError("hourly values must be fractions in [0, 1]")

    def fraction_at(self, hour: int, weekday: int) -> float:
        """Occupancy fraction for an hour, adjusted for the day of week.

        Args:
            hour: Local hour of day, 0-23.
            weekday: Python weekday, 0 = Monday.

        Returns:
            The occupancy fraction, clamped to [0, 1].
        """
        value = self.hourly[hour]
        if weekday >= 5:
            value *= self.weekend_scale
        return min(1.0, max(0.0, value))


def day_routine(
    *, night: float, morning: float, day: float, evening: float
) -> tuple[float, ...]:
    """Build an hourly routine from four coarse parts of the day.

    Args:
        night: Fraction for 00:00-06:00.
        morning: Fraction for 06:00-09:00.
        day: Fraction for 09:00-17:00.
        evening: Fraction for 17:00-24:00.

    Returns:
        A 24-value tuple suitable for ``OccupancySpec.hourly``.
    """
    return (
        *(night,) * 6,
        *(morning,) * 3,
        *(day,) * 8,
        *(evening,) * 7,
    )


@dataclass(frozen=True, slots=True)
class AreaSpec:
    """One area in a profile.

    Attributes:
        slug: Identifier used for the HA area id and the mock entity prefix.
        name: Human-readable area name.
        purpose: What the room is for (``social``, ``food_prep``,
            ``bathroom``, ``sleeping``, ``passageway``, ``working``): what
            people do there and what its air does. Area Occupancy
            Detection's purposes, which it is configured with too.
        channels: Channel name to how many sensors of it to create.
        occupancy: The routine synthetic history is generated from when
            the profile has no household. Ignored when it has one: the
            area is then occupied by whoever's place matches its slug.
        adjacent: Slugs of adjacent areas, applied symmetrically.
        faults: Sensors that misbehave on purpose, to raise health issues.
        entrance: The way in and out of the house: with a household, its
            first door sensor is the front door, opening whenever someone
            leaves or comes home rather than as people pass through.
        devices: Sensors that share one physical device, as groups of
            ``"channel:index"`` (``("motion:1", "mmwave:1")`` is a combined
            PIR and mmWave sensor). Every other sensor is its own device.
        metadata: What a sensor's integration calls it (``name``) and says it
            is (``device_class``, ``None`` for nothing), by
            ``channel:index``, where that isn't the usual.
        holds: How long its PIRs and mmWaves hold on, in seconds, by
            ``"channel:index"``. One that isn't here has its kind's own.
        retriggers: Which of its PIRs, by ``"channel:index"``, hold on again each
            time they see someone move.
        noise: How noisy its air sensors are, in their unit, by
            ``"channel:index"``. One that isn't here has its kind's own.
        drift: How far their readings wander from the truth, likewise.
        sees_still: How long its mmWaves go on seeing someone who has stopped
            moving, in minutes, likewise.
        flickers: How they come and go while someone sits still, likewise.
        covers: The parts of the room they see, likewise.
        sees_into: The other rooms its PIRs and mmWaves see, likewise.
        used_by: Whose its seats and computers are, likewise.
        mid_stay: How many times an hour someone who stays in the room uses its
            buttons, doors and appliances, likewise.
        leads_to: Where its doors lead, likewise: a room, or ``elsewhere``.
        left_on: How often its computers, TVs and consoles are left on, likewise.
        left_out: Its sensors, by ``"channel:index"``, that integrations aren't
            told of (``leave_out``). They are there and work all the same.
        shares: Other rooms' sensors that are listed in this one too, as
            ``"kitchen.motion_1"``. They stay driven by their own room.
        wifi_covers: The places whose phones its Wi-Fi access point sees,
            defaulting to the area itself.
        volume_m3: The room's volume, which sets how fast people raise its
            CO2 and humidity.
        appliances: What each of its appliance sensors is, by index
            (``APPLIANCE_*``), with a household; one not named is a chain.
        floor: The floor it is on, a key of ``FLOORS``, or ``None``. The
            integration builds floor-wide sensors from floors.
        damp: Percentage points its humidity sits above a dry room's
            all day, empty or not (a bathroom that never quite dries):
            what makes high humidity there say nothing about a shower.
    """

    slug: str
    name: str
    purpose: str
    channels: dict[str, int]
    occupancy: OccupancySpec | None = None
    adjacent: tuple[str, ...] = ()
    faults: tuple[Fault, ...] = ()
    entrance: bool = False
    devices: tuple[tuple[str, ...], ...] = ()
    wifi_covers: tuple[str, ...] = ()
    volume_m3: float = 40.0
    appliances: tuple[str, ...] = ()
    floor: str | None = None
    damp: float = 0.0
    shares: tuple[str, ...] = ()
    holds: Mapping[str, float] = field(default_factory=dict[str, float])
    retriggers: frozenset[str] = frozenset()
    noise: Mapping[str, float] = field(default_factory=dict[str, float])
    drift: Mapping[str, float] = field(default_factory=dict[str, float])
    sees_still: Mapping[str, float] = field(default_factory=dict[str, float])
    flickers: Mapping[str, Flicker] = field(default_factory=dict[str, Flicker])
    covers: Mapping[str, tuple[str, ...]] = field(
        default_factory=dict[str, tuple[str, ...]]
    )
    sees_into: Mapping[str, tuple[str, ...]] = field(
        default_factory=dict[str, tuple[str, ...]]
    )
    used_by: Mapping[str, str] = field(default_factory=dict[str, str])
    mid_stay: Mapping[str, float] = field(default_factory=dict[str, float])
    leads_to: Mapping[str, str] = field(default_factory=dict[str, str])
    left_on: Mapping[str, LeftOn] = field(default_factory=dict[str, LeftOn])
    left_out: frozenset[str] = frozenset()
    metadata: Mapping[str, Mapping[str, str | None]] = field(
        default_factory=dict[str, Mapping[str, str | None]]
    )

    def device_key(self, channel: str, index: int) -> str:
        """The device a sensor belongs to, as a key unique in the profile.

        Args:
            channel: Channel name.
            index: 1-based index within the channel.

        Returns:
            ``<slug>_device_<n>`` for a shared device, else the sensor's
            own ``<slug>_<channel>_<index>``.
        """
        for number, group in enumerate(self.devices, start=1):
            if f"{channel}:{index}" in group:
                return f"{self.slug}_device_{number}"
        return f"{self.slug}_{channel}_{index}"

    def behaviour(self, channel: str, index: int) -> ChannelSpec:
        """How one of its sensors behaves: its kind's way, with its own settings."""
        spec, key = CHANNELS[channel], f"{channel}:{index}"
        if (seconds := self.holds.get(key)) is not None:
            spec = with_hold(spec, seconds)
        if key in self.retriggers:
            spec = replace(spec, retriggers=True)
        if (noise := self.noise.get(key)) is not None:
            spec = replace(spec, noise=noise)
        if amount := self.drift.get(key):
            # From the name and the amount, so that it is the same in every
            # window and run.
            draw = random.Random(f"drift:{self.slug}:{key}:{amount}")
            drift = Drift(amount, days=draw.uniform(10, 60), phase=draw.random())
            spec = replace(spec, drift=drift)
        if (minutes := self.sees_still.get(key)) is not None:
            spec = replace(spec, sees_still=minutes)
        if (flicker := self.flickers.get(key)) is not None:
            spec = replace(spec, flicker=flicker)
        if key in self.sees_into:
            spec = replace(spec, sees_into=self.sees_into[key])
        if key in self.covers or key in self.used_by:
            spec = replace(
                spec, covers=self.covers.get(key, ()), used_by=self.used_by.get(key)
            )
        if key in self.left_on:
            spec = replace(spec, left_on=self.left_on[key])
        if key in self.mid_stay or key in self.leads_to:
            spec = replace(
                spec,
                mid_stay=self.mid_stay.get(key),
                leads_to=self.leads_to.get(key),
            )
        return spec

    def fault(self, channel: str, index: int) -> str | None:
        """The fault a sensor has, if any.

        Args:
            channel: Channel name.
            index: 1-based index within the channel.

        Returns:
            ``FAULT_SILENT``, ``FAULT_OFFLINE`` or ``None``.
        """
        for fault in self.faults:
            if fault.channel == channel and fault.index == index:
                return fault.kind
        return None


@dataclass(frozen=True, slots=True)
class Room:
    """A room, before anything is fitted in it.

    The fields are those of :class:`AreaSpec` that describe the room itself;
    ``fitted`` adds the sensors, so one room can be fitted out many ways.
    """

    slug: str
    name: str
    purpose: str
    adjacent: tuple[str, ...] = ()
    entrance: bool = False
    volume_m3: float = 40.0
    floor: str | None = None
    occupancy: OccupancySpec | None = None
    damp: float = 0.0

    def fitted(
        self,
        channels: dict[str, int],
        *,
        faults: tuple[Fault, ...] = (),
        devices: tuple[tuple[str, ...], ...] = (),
        wifi_covers: tuple[str, ...] = (),
        appliances: tuple[str, ...] = (),
    ) -> AreaSpec:
        """The room with sensors in it."""
        return AreaSpec(
            slug=self.slug,
            name=self.name,
            purpose=self.purpose,
            channels=channels,
            occupancy=self.occupancy,
            adjacent=self.adjacent,
            faults=faults,
            entrance=self.entrance,
            devices=devices,
            wifi_covers=wifi_covers,
            volume_m3=self.volume_m3,
            appliances=appliances,
            floor=self.floor,
            damp=self.damp,
        )


@dataclass(frozen=True, slots=True)
class Profile:
    """A named set of areas to build an instance from.

    Attributes:
        name: Profile name, as passed to ``--profile``.
        description: One-line summary shown by ``harness profiles``.
        areas: The areas to create.
        household: The people who live there, or ``None`` for one routine
            chain per area.
        integrations: What the house asks of an integration installed in it,
            by its plugin's name. Only that plugin knows what it means.
        downtime: When its Home Assistant is off, day by day.
    """

    name: str
    description: str
    areas: tuple[AreaSpec, ...] = field(default_factory=tuple)
    household: Household | None = None
    integrations: Mapping[str, Mapping[str, Any]] = field(
        default_factory=dict[str, Mapping[str, Any]]
    )
    downtime: tuple[Downtime, ...] = ()

    def __post_init__(self) -> None:
        """Reject areas that have nothing to generate occupancy from."""
        if self.household is None:
            for area in self.areas:
                if area.occupancy is None:
                    raise ValueError(
                        f"{self.name}: {area.slug} needs an occupancy routine "
                        "when the profile has no household"
                    )

    def area(self, slug: str) -> AreaSpec:
        """Return the area with this slug.

        Args:
            slug: The area slug to look up.

        Returns:
            The matching area spec.

        Raises:
            KeyError: If no area in the profile has that slug.
        """
        for area in self.areas:
            if area.slug == slug:
                return area
        raise KeyError(f"{self.name} has no area {slug!r}")


def with_area(
    profile: Profile,
    area: AreaSpec,
    name: str,
    description: str,
    *,
    household: Household | None = None,
) -> Profile:
    """``profile`` with the area of ``area``'s slug swapped for ``area``.

    Args:
        profile: The profile to start from.
        area: The area that replaces the one with its slug.
        name: The new profile's name.
        description: The new profile's description.
        household: A household to live in it instead of the profile's.
    """
    return replace(
        profile,
        name=name,
        description=description,
        areas=tuple(area if a.slug == area.slug else a for a in profile.areas),
        household=household if household is not None else profile.household,
    )


def in_bed_awake(household: Household, minutes: float, *slugs: str) -> Household:
    """``household`` with some people lying in bed awake before sleep."""
    return replace(
        household,
        people=tuple(
            replace(p, bed_screen_minutes=minutes) if p.slug in slugs else p
            for p in household.people
        ),
    )


def entity_id(area: AreaSpec, channel: str, index: int) -> str:
    """Entity id of one mock sensor.

    Args:
        area: The area the sensor belongs to.
        channel: Channel name, a key of ``CHANNELS``.
        index: 1-based index within the channel.

    Returns:
        The full entity id, e.g. ``binary_sensor.living_room_motion_1``.
    """
    spec = CHANNELS[channel]
    return f"{spec.domain}.{area.slug}_{channel}_{index}"


def fitted_entities(area: AreaSpec) -> dict[str, list[str]]:
    """Every mock entity of an area, grouped by channel name.

    What integrations are told of may be less: see ``area_entities``.
    """
    return {
        channel: [entity_id(area, channel, i + 1) for i in range(count)]
        for channel, count in area.channels.items()
        if count > 0
    }


def area_entities(area: AreaSpec) -> dict[str, list[str]]:
    """The mock entities of an area an integration is told of.

    Args:
        area: The area to enumerate.

    Returns:
        Channel name to the entity ids created for it, in index order, less any
        that are left out.
    """
    out = {
        entity_id(area, channel, int(index))
        for channel, _, index in (name.partition(":") for name in area.left_out)
    }
    told = {
        channel: [entity for entity in entities if entity not in out]
        for channel, entities in fitted_entities(area).items()
    }
    return {channel: entities for channel, entities in told.items() if entities}


def shared_entities(profile: Profile, area: AreaSpec) -> dict[str, list[str]]:
    """Other rooms' sensors that an area shares, grouped by channel name.

    An integration that takes a list of sensors per room should be given these
    beside the room's own (``area_entities``).
    """
    found: dict[str, list[str]] = {}
    for shared in area.shares:
        slug, _, sensor = shared.partition(".")
        channel, _, index = sensor.rpartition("_")
        owner = profile.area(slug)
        if f"{channel}:{index}" in owner.left_out:
            continue
        entity = entity_id(owner, channel, int(index))
        found.setdefault(channel, []).append(entity)
    return found


def leave_out(profile: Profile, names: Iterable[str]) -> Profile:
    """A house whose integrations aren't told of some of its sensors.

    Only what ``area_entities`` and ``shared_entities`` list changes. The
    sensors are still built, and everything still happens as it did.

    Args:
        profile: The house.
        names: A kind of sensor (``motion``; ``mmwave`` is every sort of
            mmWave), one room's (``kitchen.motion``) or a single sensor
            (``kitchen.motion_1``).

    Raises:
        ProfileError: If the house has nothing by one of the names.
    """
    out: dict[str, set[str]] = {area.slug: set() for area in profile.areas}
    for name in names:
        room, dot, sensor = name.rpartition(".")
        found = False
        for area in profile.areas:
            if dot and area.slug != room:
                continue
            for channel, count in area.channels.items():
                every = sensor == channel or (
                    sensor == "mmwave" and channel.startswith("mmwave_")
                )
                for index in range(1, count + 1):
                    if not every and not (dot and sensor == f"{channel}_{index}"):
                        continue
                    out[area.slug].add(f"{channel}:{index}")
                    found = True
        if not found:
            raise ProfileError(
                f"the house has no {name!r} to leave out (a kind of sensor, like "
                "motion, or a room's, like kitchen.motion or kitchen.motion_1)"
            )
    return replace(
        profile,
        areas=tuple(
            replace(area, left_out=area.left_out | out[area.slug])
            for area in profile.areas
        ),
    )
