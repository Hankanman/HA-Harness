"""Everyone's timeline over any window, with the walks between rooms."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
import random
from zoneinfo import ZoneInfo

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
)
from .days import _merged, family_day
from .people import DAY_START, HALLWAY, Household


def _with_transits(
    timeline: list[Segment],
    seed: int | str,
    slug: str,
    household: Household | None = None,
) -> list[Segment]:
    """Walk through the rooms between two rooms.

    The family's house: through the hallway. A house with ``doors``:
    through every room on the shortest route, each its own short walk.
    Each walk's length is seeded by its own moment, so a walk comes out
    the same whichever window it is generated in.
    """
    if household is not None and household.doors:
        return _with_routes(timeline, seed, slug, household)
    result: list[Segment] = []
    for segment in timeline:
        previous = result[-1] if result else None
        if (
            previous is not None
            and previous.home
            and segment.home
            and previous.place != segment.place
            and HALLWAY not in (previous.place, segment.place)
        ):
            rng = random.Random(f"{seed}:{slug}:walk:{segment.start.isoformat()}")
            walk = timedelta(seconds=rng.uniform(15, 50))
            if previous.end - previous.start > 3 * walk:
                result[-1] = replace(previous, end=previous.end - walk)
                result.append(Segment(previous.end - walk, previous.end, HALLWAY))
            elif segment.end - segment.start > 3 * walk:
                result.append(Segment(segment.start, segment.start + walk, HALLWAY))
                segment = replace(segment, start=segment.start + walk)
        result.append(segment)
    return result


def _with_routes(
    timeline: list[Segment], seed: int | str, slug: str, household: Household
) -> list[Segment]:
    """``_with_transits`` for a house with a room plan.

    Coming home or going out also crosses the house: from the entrance
    (where ``HALLWAY`` is mapped) to the room, or back.
    """
    entrance = household.places.get(HALLWAY, HALLWAY)
    result: list[Segment] = []
    for segment in timeline:
        previous = result[-1] if result else None
        if previous is None or previous.place == segment.place:
            result.append(segment)
            continue
        if previous.home and segment.home:
            rooms = household.route(previous.place, segment.place)
        elif segment.home and segment.place != entrance:
            rooms = [entrance, *household.route(entrance, segment.place)]
        elif previous.home and previous.place != entrance:
            rooms = [*household.route(previous.place, entrance), entrance]
        else:
            rooms = []
        if rooms:
            rng = random.Random(f"{seed}:{slug}:walk:{segment.start.isoformat()}")
            steps = [timedelta(seconds=rng.uniform(8, 25)) for _ in rooms]
            total = sum(steps, timedelta())
            moment: datetime | None = None
            if previous.home and previous.end - previous.start > 3 * total:
                moment = previous.end - total
                result[-1] = replace(previous, end=moment)
            elif segment.home and segment.end - segment.start > 3 * total:
                moment = segment.start
                segment = replace(segment, start=segment.start + total)
            # Otherwise both stays are too short to walk out of: no walk.
            if moment is not None:
                for room, step in zip(rooms, steps, strict=True):
                    result.append(Segment(moment, moment + step, room))
                    moment += step
        result.append(segment)
    return result


def timelines(
    household: Household,
    *,
    start: datetime,
    end: datetime,
    time_zone: str,
    seed: int | str,
) -> dict[str, list[Segment]]:
    """Everyone's timeline over ``[start, end)``, covering it without gaps.

    Days are generated whole and clipped, and every day is a function of
    the seed and its date alone, so two windows that overlap agree on the
    overlap.
    """
    pets = {pet.slug for pet in household.pets}
    lives = everyone(household, start=start, end=end, time_zone=time_zone, seed=seed)
    return {slug: stays for slug, stays in lives.items() if slug not in pets}


def everyone(
    household: Household,
    *,
    start: datetime,
    end: datetime,
    time_zone: str,
    seed: int | str,
) -> dict[str, list[Segment]]:
    """:func:`timelines` with each pet's beside the people's."""
    whole = _whole_days(household, start=start, end=end, time_zone=time_zone, seed=seed)
    return {slug: _clip(joined, start, end) for slug, joined in whole.items()}


def pet_timeline(
    household: Household,
    *,
    start: datetime,
    end: datetime,
    time_zone: str,
    seed: int | str,
) -> list[Segment]:
    """Every pet's stays over ``[start, end)``, in order of arrival.

    Kept apart from :func:`timelines`, which is people: a cat is never
    occupancy, only something that trips sensors. Stays of different pets
    may overlap.
    """
    if not household.pets:
        return []
    whole = _whole_days(household, start=start, end=end, time_zone=time_zone, seed=seed)
    return sorted(
        (stay for pet in household.pets for stay in _clip(whole[pet.slug], start, end)),
        key=lambda stay: stay.start,
    )


def _clip(timeline: list[Segment], start: datetime, end: datetime) -> list[Segment]:
    return _merged(
        replace(s, start=max(s.start, start), end=min(s.end, end))
        for s in timeline
        if s.end > start and s.start < end
    )


def _whole_days(
    household: Household,
    *,
    start: datetime,
    end: datetime,
    time_zone: str,
    seed: int | str,
) -> dict[str, list[Segment]]:
    """Everyone's timeline over the whole household days ``[start, end)`` touches.

    Unclipped, so what is worked out from it (a sleep tracker's lag, a
    phone's) doesn't depend on where a window happens to start.
    """
    tz = ZoneInfo(time_zone)
    first = (start.astimezone(tz) - timedelta(hours=DAY_START)).date()
    last = (end.astimezone(tz) - timedelta(hours=DAY_START)).date()
    result: dict[str, list[Segment]] = {}
    day = first
    while day <= last:
        for slug, segments in family_day(household, seed, day, tz).items():
            result.setdefault(slug, []).extend(segments)
        day += timedelta(days=1)
    return {
        slug: _with_transits(_merged(segments), seed, slug, household)
        for slug, segments in result.items()
    }
