"""What the house's devices need to know about whoever lives in it.

The contract between the household and the devices. A household says who it
is (``Residents``) and what everyone did (``Lives``: a ``Segment`` for every
stretch of everyone's time); the devices work out from that what each sensor
would have reported. This module holds those types and the calculations
made from them, and imports neither side.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from typing import Protocol
from zoneinfo import ZoneInfo

from astral import LocationInfo
from astral.sun import sun

#: Places that are not a room in the house.
OUT = "out"
ELSEWHERE = "elsewhere"

#: Activity labels a segment can carry that sensors react to.
IN_BED = "in bed"
LOADING = "loading the washer"
TO_DRYER = "moving the wash to the dryer"
UNLOADING = "unloading the dryer"

#: How a resident's sleep is reported, if at all.
SLEEP_BINARY = "binary"
SLEEP_CONFIDENCE = "confidence"

#: Entities describing the household as a whole.
VACATION_SENSOR = "binary_sensor.vacation_mode"
ANYONE_HOME_SENSOR = "binary_sensor.anyone_home"

#: Where the harness's house is (central London), for sunrise and sunset.
LATITUDE = 51.5
LONGITUDE = -0.12


@dataclass(frozen=True, slots=True)
class Segment:
    """A stretch of one person's time in one place.

    Attributes:
        start: Start, aware UTC.
        end: End, aware UTC.
        place: Where they were: ``OUT``, ``ELSEWHERE`` or a place name.
        asleep: Whether they were asleep (only ever at home).
        label: Why: ``"school"``, ``"work"``, ``"dinner"`` and so on, for
            the simulation's log.
    """

    start: datetime
    end: datetime
    place: str
    asleep: bool = False
    label: str = ""

    @property
    def home(self) -> bool:
        """Whether they were at home."""
        return self.place != OUT


@dataclass(frozen=True, slots=True)
class Presence:
    """How many people were in an area, and how many of them asleep.

    Attributes:
        start: Start, aware UTC.
        end: End, aware UTC.
        awake: People there and awake.
        asleep: People there and asleep.
    """

    start: datetime
    end: datetime
    awake: int
    asleep: int


@dataclass(frozen=True, slots=True)
class Lives:
    """What everyone in the house did over a window.

    Attributes:
        people: Each person's segments by slug, covering the window.
        pet: The pet's segments, empty without a pet. Never occupancy.
    """

    people: dict[str, list[Segment]] = field(default_factory=dict)
    pet: list[Segment] = field(default_factory=list)


class Resident(Protocol):
    """One person, as far as their devices are concerned."""

    @property
    def slug(self) -> str:
        """Identifier, used in entity ids."""

    @property
    def name(self) -> str:
        """Display name."""

    @property
    def bedroom(self) -> str:
        """The place they sleep."""

    @property
    def phone(self) -> bool:
        """Whether they carry a phone that reports home and away."""

    @property
    def phone_unavailable_when_away(self) -> bool:
        """Whether that phone's entities are unavailable while it is away."""
        raise NotImplementedError

    @property
    def sleep_sensor(self) -> str | None:
        """``SLEEP_BINARY``, ``SLEEP_CONFIDENCE`` or ``None``."""

    @property
    def takes_bed_side(self) -> bool:
        """Whether they have a side of a shared bed, and so a pad under them."""


class Residents(Protocol):
    """Everyone who lives in a house."""

    @property
    def people(self) -> Sequence[Resident]:
        """The residents, in the order beds are shared out."""

    def lives(
        self, *, start: datetime, end: datetime, time_zone: str, seed: int | str
    ) -> Lives:
        """What everyone did over ``[start, end)``."""


def area_presence(people: dict[str, list[Segment]], place: str) -> list[Presence]:
    """Stretches when anyone was in a place, with head counts."""
    events: list[tuple[datetime, int, int]] = []
    for timeline in people.values():
        for segment in timeline:
            if segment.place != place:
                continue
            awake, asleep = (0, 1) if segment.asleep else (1, 0)
            events.append((segment.start, awake, asleep))
            events.append((segment.end, -awake, -asleep))
    events.sort(key=lambda e: e[0])
    result: list[Presence] = []
    awake = asleep = 0
    index = 0
    while index < len(events):
        moment = events[index][0]
        while index < len(events) and events[index][0] == moment:
            awake += events[index][1]
            asleep += events[index][2]
            index += 1
        if index < len(events):
            following = events[index][0]
            if awake + asleep > 0 and following > moment:
                if (
                    result
                    and result[-1].end == moment
                    and (result[-1].awake, result[-1].asleep) == (awake, asleep)
                ):
                    result[-1] = replace(result[-1], end=following)
                else:
                    result.append(Presence(moment, following, awake, asleep))
    return result


def entries(people: dict[str, list[Segment]], place: str) -> list[datetime]:
    """Every moment someone walked into a place."""
    moments: list[datetime] = []
    for timeline in people.values():
        # Not the window's first segment: being there at the start isn't
        # walking in.
        for before, segment in pairwise(timeline):
            if segment.place == place and before.place != place:
                moments.append(segment.start)
    return sorted(moments)


def exits(people: dict[str, list[Segment]], place: str) -> list[datetime]:
    """Every moment someone walked out of a place."""
    moments: list[datetime] = []
    for timeline in people.values():
        for segment, after in pairwise(timeline):
            if segment.place == place and after.place != place:
                moments.append(segment.end)
    return sorted(moments)


def crossings(
    people: dict[str, list[Segment]], place: str, other: str
) -> list[datetime]:
    """Every moment someone went straight from one of two places to the other."""
    return sorted(
        after.start
        for timeline in people.values()
        for before, after in pairwise(timeline)
        if {before.place, after.place} == {place, other}
    )


def front_door(people: dict[str, list[Segment]]) -> list[datetime]:
    """Every moment someone left or came home."""
    moments: list[datetime] = []
    for timeline in people.values():
        for before, after in pairwise(timeline):
            if before.home != after.home:
                moments.append(after.start)
    return sorted(set(moments))


def bed_side(residents: Residents, slug: str, place: str) -> int | None:
    """Which side of a shared bed a person sleeps on: 1 (left), 2 (right).

    Sides go in the order the household lists the people who sleep in
    ``place``, so they never change; a person who sleeps alone (a partner on
    nights, away) keeps their own side. Children don't take a side, since a
    child climbing in is in the middle, not on a pad. ``None`` for someone
    who doesn't sleep there.
    """
    sleepers = [p for p in residents.people if p.bedroom == place and p.takes_bed_side]
    for side, person in enumerate(sleepers[:2], start=1):
        if person.slug == slug:
            return side
    return None


def anyone_home(people: dict[str, list[Segment]]) -> list[tuple[datetime, datetime]]:
    """Stretches when at least one person was home."""
    return _union(people, lambda segment: segment.home)


def awake_at_home(
    people: dict[str, list[Segment]],
) -> list[tuple[datetime, datetime]]:
    """Stretches when at least one person was home and awake."""
    return _union(people, lambda segment: segment.home and not segment.asleep)


def phone_counts(
    residents: Residents, people: dict[str, list[Segment]], places: Iterable[str]
) -> list[tuple[datetime, int]]:
    """How many phones were within reach of an access point, as it changed.

    Phones go where their owners go (the five-year-old has none). An access
    point covers a set of places, as one downstairs and one upstairs do in
    a real house.

    Returns:
        ``(moment, count)`` at the window start and at every change.
    """
    covered = set(places)
    events: list[tuple[datetime, int]] = []
    start: datetime | None = None
    for person in residents.people:
        if not person.phone:
            continue
        for segment in people[person.slug]:
            start = segment.start if start is None else min(start, segment.start)
            if segment.place in covered:
                events += [(segment.start, 1), (segment.end, -1)]
    if start is None:
        return []
    events.sort()
    counts = [(start, 0)]
    count = 0
    for moment, delta in events:
        count += delta
        if moment == counts[-1][0]:
            counts[-1] = (moment, count)
        elif count != counts[-1][1]:
            counts.append((moment, count))
    return counts


def wall_time(day: date, hours: float, tz: ZoneInfo) -> datetime:
    """A local wall-clock hour of ``day`` (past 24 is the next day) as aware UTC.

    Wall times map to instants monotonically, so a day's segments never run
    backwards. The night the clocks go forward has no 01:00-02:00 (in
    London): those times land on the moment the clocks change, which leaves a
    segment that lies inside the gap with no length. On the night they go
    back, the repeated hour is taken as its first pass.
    """
    whole, rest = divmod(hours, 24.0)
    wall = datetime.combine(day + timedelta(days=int(whole)), time()) + timedelta(
        seconds=round(rest * 3600)
    )
    after = wall.replace(tzinfo=tz, fold=0).astimezone(UTC)
    if after.astimezone(tz).replace(tzinfo=None) == wall:
        return after
    # Nonexistent: it falls in the gap. The first instant on the later
    # offset is where the clocks changed.
    before = wall.replace(tzinfo=tz, fold=1).astimezone(UTC)
    later = after.astimezone(tz).utcoffset()
    low, high = before, after
    while high - low > timedelta(seconds=1):
        mid = low + (high - low) / 2
        if mid.astimezone(tz).utcoffset() == later:
            high = mid
        else:
            low = mid
    return high.replace(microsecond=0)


def sun_times(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """Sunrise and sunset at the house on a local date, aware UTC."""
    observer = LocationInfo(latitude=LATITUDE, longitude=LONGITUDE).observer
    times = sun(observer, date=day, tzinfo=tz)
    return times["sunrise"].astimezone(UTC), times["sunset"].astimezone(UTC)


def is_dark(moment: datetime, tz: ZoneInfo) -> bool:
    """Whether it is dark outside at a moment (before sunrise or after sunset)."""
    rise, set_ = sun_times(moment.astimezone(tz).date(), tz)
    return moment < rise or moment >= set_


def blind_moves(
    people: dict[str, list[Segment]],
    place: str,
    *,
    bedroom: bool,
    start: datetime,
    end: datetime,
    tz: ZoneInfo,
) -> tuple[bool, list[tuple[datetime, bool]]]:
    """When a room's blinds are opened and closed.

    Someone opens them, so it happens the first time someone awake is in
    the room after the day's opening time, and they are closed the first
    time someone is in after its closing time. A bedroom's open once its
    sleepers are up (from 06:00) and close when someone goes up for the
    night (from 19:30, or sunset if later); anywhere else they follow the
    daylight. Nobody in all day, nobody moves them.

    Returns:
        Whether they are open at ``start``, then ``(moment, opened)`` for
        each move.
    """
    # Awake in the room, or waking in it: someone getting up opens the
    # blinds on their way out to the bathroom.
    awake = sorted(
        (segment.start, segment.end)
        if not segment.asleep
        else (segment.end, segment.end + timedelta(minutes=1))
        for timeline in people.values()
        for segment in timeline
        if segment.place == place
    )

    def first_in(after: datetime, before: datetime) -> datetime | None:
        for a, b in awake:
            if b > after and a < before:
                return max(a, after)
        return None

    moves: list[tuple[datetime, bool]] = []
    # Begin the day before, so what's open at ``start`` is whatever the last
    # move before it left, by the room's own rule, not a guess at the hour.
    day = start.astimezone(tz).date() - timedelta(days=1)
    last = end.astimezone(tz).date()
    while day <= last:
        rise, set_ = sun_times(day, tz)
        six = wall_time(day, 6, tz)
        open_after = six if bedroom else max(six, rise)
        close_after = max(wall_time(day, 19.5, tz), set_) if bedroom else set_
        midnight = wall_time(day, 24, tz)
        # Nobody opens the blinds with under an hour of the day left.
        if (
            opened := first_in(open_after, close_after - timedelta(hours=1))
        ) is not None:
            moves.append((opened, True))
        if (closed := first_in(close_after, midnight)) is not None:
            moves.append((closed, False))
        day += timedelta(days=1)

    before = [opened for moment, opened in moves if moment < start]
    if before:
        initially_open = before[-1]
    else:
        # Nobody moved them the day before: open between the room's opening
        # and closing times, as a room nobody is in all day would be left.
        local = start.astimezone(tz).date()
        rise, set_ = sun_times(local, tz)
        opens = (
            wall_time(local, 6, tz) if bedroom else max(wall_time(local, 6, tz), rise)
        )
        closes = max(wall_time(local, 19.5, tz), set_) if bedroom else set_
        initially_open = opens <= start < closes
    return initially_open, [(m, o) for m, o in moves if start <= m < end]


def _union(
    people: dict[str, list[Segment]], keep: Callable[[Segment], bool]
) -> list[tuple[datetime, datetime]]:
    """Stretches when anyone's segment passes ``keep``."""
    events: list[tuple[datetime, int]] = []
    for timeline in people.values():
        for segment in timeline:
            if keep(segment):
                events.append((segment.start, 1))
                events.append((segment.end, -1))
    events.sort(key=lambda e: (e[0], e[1]))
    spans: list[tuple[datetime, datetime]] = []
    count = 0
    opened: datetime | None = None
    for moment, delta in events:
        count += delta
        if count > 0 and opened is None:
            opened = moment
        elif count == 0 and opened is not None:
            if moment > opened:
                if spans and spans[-1][1] == opened:
                    spans[-1] = (spans[-1][0], moment)
                else:
                    spans.append((opened, moment))
            opened = None
    return spans
