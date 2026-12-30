"""What a history is: runs of readings, by sensor and by area."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..profiles import AreaSpec
from ..timeline import Presence, Residents, Segment

#: Resolution the Markov chains are stepped at.
STEP = timedelta(minutes=1)

#: How often numeric channels are sampled.
SAMPLE_INTERVAL = timedelta(minutes=10)

#: Priors are bucketed into hourly slots, matching ``prior.DEFAULT_SLOT_MINUTES``.
SLOTS_PER_DAY = 24


@dataclass(frozen=True, slots=True)
class Run:
    """One uninterrupted stretch of a two-state chain.

    Attributes:
        active: Whether the chain was in its active state.
        start: Start of the stretch, aware UTC.
        end: End of the stretch, aware UTC.
    """

    active: bool
    start: datetime
    end: datetime

    @property
    def seconds(self) -> float:
        """Length of the stretch in seconds."""
        return (self.end - self.start).total_seconds()


@dataclass(slots=True)
class SensorHistory:
    """Generated history for one mock sensor.

    Attributes:
        entity_id: The sensor's entity id.
        channel: Channel name it was generated from.
        runs: Its state runs, for binary and media channels.
        samples: ``(timestamp, value)`` readings, for numeric channels.
        active_occupied_seconds: Seconds active while the area was occupied.
        occupied_seconds: Seconds the area was occupied over the window.
        active_empty_seconds: Seconds active while the area was empty.
        empty_seconds: Seconds the area was empty over the window.
        fault: The fault the profile gives it (``profiles.FAULT_*``), if any.
        states: The state of each run, when a channel has more than one
            idle or active state (a blind is ``open`` or ``closed``
            between moves); empty means each run's channel default.
        offline: When it dropped off the network (``FAULT_DROPOUTS``).
        used: The stays a seat sensor was used in (``MODEL_SEAT``): the whole
            stay, not just the bursts it was on for.
    """

    entity_id: str
    channel: str
    fault: str | None = None
    runs: list[Run] = field(default_factory=list)
    samples: list[tuple[datetime, float]] = field(default_factory=list)
    states: list[str] = field(default_factory=list)
    offline: list[tuple[datetime, datetime]] = field(default_factory=list)
    used: list[tuple[datetime, datetime]] = field(default_factory=list)
    active_occupied_seconds: float = 0.0
    occupied_seconds: float = 0.0
    active_empty_seconds: float = 0.0
    empty_seconds: float = 0.0

    @property
    def observed_prob_given_true(self) -> float:
        """Measured P(active | occupied) in the generated history."""
        if self.occupied_seconds <= 0:
            return 0.0
        return self.active_occupied_seconds / self.occupied_seconds

    @property
    def observed_prob_given_false(self) -> float:
        """Measured P(active | empty) in the generated history."""
        if self.empty_seconds <= 0:
            return 0.0
        return self.active_empty_seconds / self.empty_seconds


@dataclass(slots=True)
class AreaHistory:
    """Generated history for one area.

    Attributes:
        area: The area spec it came from.
        area_name: The area's display name, which is how the database keys it.
        start: Start of the generated window, aware UTC.
        end: End of the generated window, aware UTC.
        occupied: Occupied stretches.
        presence: Who was there over the occupied stretches: head counts,
            awake and asleep. One person awake throughout without a
            household.
        entries: When someone walked in (household only).
        exits: When someone walked out (household only).
        departures: When someone left or came home, for the front door
            of an entrance area (household only).
        time_zone: The instance's time zone.
        people: Everyone's timeline over the window (household only), for
            sensors that care who is where: a lock, blinds, phones.
        residents: The household, if the profile has one.
        pet: The pet's stays in this area. Never occupancy, but it trips
            motion sensors.
        beside: The other rooms any of its sensors see into, by slug: who was
            in them, and no sensors.
        activities: When someone was doing an activity here (a segment
            label such as ``"work"``), for each activity a partial-coverage
            sensor in the area is tied to. Written to the truth.
        sensors: Per-sensor history.
        slot_occupied_seconds: Occupied seconds per ``(weekday, hour)`` slot.
        slot_total_seconds: Total seconds per ``(weekday, hour)`` slot.
    """

    area: AreaSpec
    area_name: str
    start: datetime
    end: datetime
    occupied: list[Run] = field(default_factory=list)
    presence: list[Presence] = field(default_factory=list)
    entries: list[datetime] = field(default_factory=list)
    exits: list[datetime] = field(default_factory=list)
    departures: list[datetime] = field(default_factory=list)
    time_zone: str = "UTC"
    people: dict[str, list[Segment]] = field(default_factory=dict)
    residents: Residents | None = None
    pet: list[Segment] = field(default_factory=list)
    beside: dict[str, AreaHistory] = field(default_factory=dict)
    activities: dict[str, list[tuple[datetime, datetime]]] = field(default_factory=dict)
    sensors: list[SensorHistory] = field(default_factory=list)
    slot_occupied_seconds: dict[tuple[int, int], float] = field(default_factory=dict)
    slot_total_seconds: dict[tuple[int, int], float] = field(default_factory=dict)

    @property
    def occupied_seconds(self) -> float:
        """Total occupied seconds over the window."""
        return sum(run.seconds for run in self.occupied)

    @property
    def total_seconds(self) -> float:
        """Length of the generated window in seconds."""
        return (self.end - self.start).total_seconds()

    @property
    def global_prior(self) -> float:
        """Fraction of the window the area was occupied."""
        if self.total_seconds <= 0:
            return 0.0
        return self.occupied_seconds / self.total_seconds
