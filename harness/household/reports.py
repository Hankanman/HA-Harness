"""What the household's own devices report, and its comings and goings."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
import random

from ..spans import complement, merge
from ..timeline import (  # noqa: F401
    ELSEWHERE,
    IN_BED,
    LOADING,
    OUT,
    SLEEP_BINARY,
    SLEEP_CONFIDENCE,
    TO_DRYER,
    UNLOADING,
    Lives,
    Segment,
    anyone_home,
)
from .people import Household, Person
from .timelines import _whole_days, timelines

# --- What the household's own devices report --------------------------------

#: A sleep tracker sleeps through a wake shorter than this (a trip to the loo).
_SLEEP_BRIDGE = timedelta(minutes=12)
#: How often a sleep-confidence app reports.
_CONFIDENCE_EVERY = timedelta(minutes=10)


def _clip_states(
    events: Sequence[tuple[datetime, bool]],
    initial: bool,
    start: datetime,
    end: datetime,
) -> list[tuple[datetime, bool]]:
    """A state's value at ``start``, then its changes before ``end``."""
    state = initial
    for moment, value in events:
        if moment > start:
            break
        state = value
    result = [(start, state)]
    for moment, value in events:
        if start < moment < end and value != result[-1][1]:
            result.append((moment, value))
    return result


def sleep_reports(
    household: Household,
    *,
    start: datetime,
    end: datetime,
    time_zone: str,
    seed: int | str,
) -> dict[str, list[tuple[datetime, bool]]]:
    """What each person's sleep tracker says: asleep or not, and when it changes.

    A tracker is not the truth. It takes a while to decide someone has
    fallen asleep, notices waking a few minutes late, and sleeps straight
    through a short wake in the night: someone on their way to the loo is
    still "asleep" in bed. Only people with a sleep sensor are included.

    Returns:
        Per person, the state at ``start`` followed by each change.
    """
    whole = _whole_days(household, start=start, end=end, time_zone=time_zone, seed=seed)
    reports: dict[str, list[tuple[datetime, bool]]] = {}
    for person in household.people:
        if person.sleep_sensor is None:
            continue
        timeline = whole[person.slug]
        spans: list[tuple[datetime, datetime]] = []
        for segment in timeline:
            if not segment.asleep:
                continue
            if spans and segment.start - spans[-1][1] <= _SLEEP_BRIDGE:
                spans[-1] = (spans[-1][0], segment.end)
            else:
                spans.append((segment.start, segment.end))
        events: list[tuple[datetime, bool]] = []
        for a, b in spans:
            # Each lag is seeded by its own moment: a window starting in the
            # night sees a different start to the span, but the same wake.
            onset_rng = random.Random(f"{seed}:{person.slug}:onset:{a.isoformat()}")
            wake_rng = random.Random(f"{seed}:{person.slug}:wake:{b.isoformat()}")
            # Asleep since before the days generated: already detected.
            onset = (
                a
                if a == timeline[0].start
                else a + timedelta(minutes=onset_rng.uniform(5, 20))
            )
            woke = (
                b
                if b == timeline[-1].end
                else b + timedelta(minutes=wake_rng.uniform(0, 4))
            )
            if onset < woke:
                events += [(onset, True), (woke, False)]
        initial = bool(timeline) and timeline[0].asleep
        reports[person.slug] = _clip_states(events, initial, start, end)
    return reports


def sleep_confidence(
    reports: Sequence[tuple[datetime, bool]],
    *,
    end: datetime,
    seed: int | str,
    slug: str,
) -> list[tuple[datetime, int]]:
    """A sleep app's 0-100 readings from what the tracker decided.

    High while it says asleep, low otherwise, with noise; one reading every
    ten minutes on a fixed clock grid, and one at each change. Each reading
    is seeded by its own moment, so windows agree.
    """
    readings: list[tuple[datetime, int]] = []

    def reading(moment: datetime, asleep: bool) -> int:
        rng = random.Random(f"{seed}:{slug}:confidence:{moment.isoformat()}")
        value = rng.gauss(88, 6) if asleep else rng.gauss(18, 12)
        return int(min(100, max(0, round(value))))

    step = int(_CONFIDENCE_EVERY.total_seconds())
    for index, (moment, asleep) in enumerate(reports):
        until = reports[index + 1][0] if index + 1 < len(reports) else end
        readings.append((moment, reading(moment, asleep)))
        tick = datetime.fromtimestamp(
            (int(moment.timestamp()) // step + 1) * step, tz=UTC
        )
        while tick < until:
            readings.append((tick, reading(tick, asleep)))
            tick += _CONFIDENCE_EVERY
    return readings


def phone_reports(
    household: Household,
    *,
    start: datetime,
    end: datetime,
    time_zone: str,
    seed: int | str,
) -> dict[str, list[tuple[datetime, bool]]]:
    """What each person's phone says: home or not, and when it changes.

    A phone notices a departure a few minutes late (the geofence is wider
    than the house) and an arrival a minute or two late (it joins the
    Wi-Fi). A trip shorter than that is never noticed at all. Only people
    with a phone are included.

    Returns:
        Per person, ``True`` for home: the state at ``start``, then changes.
    """
    whole = _whole_days(household, start=start, end=end, time_zone=time_zone, seed=seed)
    reports: dict[str, list[tuple[datetime, bool]]] = {}
    for person in household.people:
        if not person.phone:
            continue
        timeline = whole[person.slug]
        events: list[tuple[datetime, bool]] = []
        for before, after in pairwise(timeline):
            if before.home == after.home:
                continue
            rng = random.Random(f"{seed}:{person.slug}:phone:{after.start.isoformat()}")
            lag = rng.uniform(2, 6) if before.home else rng.uniform(0, 2)
            moment = after.start + timedelta(minutes=lag)
            if events and moment <= events[-1][0]:
                # Back before the phone noticed they'd gone.
                events.pop()
                continue
            events.append((moment, after.home))
        initial = bool(timeline) and timeline[0].home
        reports[person.slug] = _clip_states(events, initial, start, end)
    return reports


# --- From people to areas ---------------------------------------------------


@dataclass(frozen=True, slots=True)
class Departure:
    """Someone leaving or coming home, for the simulation."""

    at: datetime
    person: Person
    home: bool
    label: str


def comings_and_goings(
    household: Household, people: dict[str, list[Segment]]
) -> list[Departure]:
    """Everyone's departures and arrivals, oldest first."""
    result: list[Departure] = []
    for person in household.people:
        for before, after in pairwise(people[person.slug]):
            if before.home and not after.home:
                result.append(Departure(after.start, person, False, after.label))
            elif not before.home and after.home:
                result.append(Departure(after.start, person, True, before.label))
    result.sort(key=lambda d: d.at)
    return result


#: How long nobody lives in the house before the household calls it a holiday.
VACATION_AFTER = timedelta(hours=24)
#: Timelines are read this far either side of the window, so a trip that
#: began before it (or ends after it) is seen whole.
_VACATION_MARGIN = timedelta(days=5)


def vacation_spans(
    household: Household,
    *,
    start: datetime,
    end: datetime,
    time_zone: str,
    seed: int | str,
) -> list[tuple[datetime, datetime]]:
    """When the household would set vacation mode: nobody who lives there is home.

    Read off the generated lives rather than drawn separately, so it holds for
    any house: a stretch of at least a day with no resident home, from the
    moment the last one leaves to the moment the first returns. Visitors and
    the pet don't count as someone home.
    """
    lo, hi = start - _VACATION_MARGIN, end + _VACATION_MARGIN
    people = timelines(household, start=lo, end=hi, time_zone=time_zone, seed=seed)
    residents = {p.slug for p in household.people}
    home = merge(
        anyone_home({slug: line for slug, line in people.items() if slug in residents})
    )
    away = complement(home, lo, hi)
    return [
        (max(a, start), min(b, end))
        for a, b in away
        if b - a >= VACATION_AFTER
        # A stretch running into the margin may be a trip we only see part
        # of: it is only a holiday once it is known to last a day.
        and a > lo
        and b < hi
        and b > start
        and a < end
    ]
