"""A whole household's day: residents, visitors and pets together."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import date, datetime
from itertools import pairwise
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
    wall_time,
)
from .at_home import _home_stretch, _hops, _person_day
from .calendar import DayContext, _g, day_context
from .people import (
    CLEANER,
    DAY_END,
    DAY_START,
    DOG,
    GUEST,
    INFANT,
    INFANT_FRIEND,
    KITCHEN,
    OFFICE_PARENT,
    SCHOOL_RUN_PARENT,
    SECONDARY_FRIEND,
    STUDENT,
    Household,
    Person,
)
from .plans import _walks

# --- Putting days together --------------------------------------------------


def _at(day: date, hours: float, tz: ZoneInfo) -> datetime:
    """A local hour of ``day`` (past 24 is the next day) as aware UTC."""
    return wall_time(day, hours, tz)


def _escort(
    days: dict[str, list[Segment]], household: Household, ctx: DayContext
) -> None:
    """Put a grown-up with the infant for bath and story time."""
    try:
        infant = household.person(INFANT)
    except KeyError:
        return
    order = [
        p
        for role in (SCHOOL_RUN_PARENT, OFFICE_PARENT, STUDENT)
        for p in household.people
        if p.role == role
    ]
    for segment in days[infant.slug]:
        if segment.label not in ("bath", "story"):
            continue
        for carer in order:
            timeline = days[carer.slug]
            if all(
                s.home and not s.asleep
                for s in timeline
                if s.start < segment.end and s.end > segment.start
            ):
                days[carer.slug] = _overlay(
                    timeline,
                    Segment(
                        segment.start,
                        segment.end,
                        segment.place,
                        False,
                        f"{segment.label} time",
                    ),
                )
                break


def _overlay(timeline: list[Segment], patch: Segment) -> list[Segment]:
    """Replace whatever a timeline holds over ``patch``'s span with it."""
    result: list[Segment] = []
    for segment in timeline:
        if segment.end <= patch.start or segment.start >= patch.end:
            result.append(segment)
            continue
        if segment.start < patch.start:
            result.append(replace(segment, end=patch.start))
        if segment.end > patch.end:
            result.append(replace(segment, start=patch.end))
    result.append(patch)
    result.sort(key=lambda s: s.start)
    return result


#: The label of an ``Out`` that pets go on too (``Person.follows``).
WITH_PETS = "away with the pets"


def _following(
    alone: list[Segment],
    leaders: Sequence[list[Segment]],
    shut: tuple[str, ...],
) -> list[Segment]:
    """A pet's day beside people: with the first one at home, else ``alone``.

    With nobody at home and any of them out ``WITH_PETS``, the pet is too.
    """
    moments = sorted(
        {
            m
            for timeline in (alone, *leaders)
            for s in timeline
            for m in (s.start, s.end)
        }
    )
    result: list[Segment] = []
    for start, end in pairwise(moments):
        own = next((s for s in alone if s.start <= start < s.end), None)
        if own is None:
            continue
        leader = next(
            (
                s
                for timeline in leaders
                for s in timeline
                if s.start <= start < s.end and s.home
            ),
            None,
        )
        place, asleep = own.place, own.asleep
        if leader is not None:
            asleep = leader.asleep
            if leader.place not in shut:
                place = leader.place
            elif result:
                place = result[-1].place
        elif any(
            s.label == WITH_PETS and s.start <= start < s.end
            for timeline in leaders
            for s in timeline
        ):
            place, asleep = OUT, False
        result.append(Segment(start, end, place, asleep))
    return _merged(result)


def _visitor_day(
    person: Person, ctx: DayContext, rng: random.Random
) -> list[tuple[float, float, str, bool, str]]:
    """A visitor's day: away, except for their visit."""
    visit: tuple[float, float] | None = None
    if person.role == CLEANER:
        visit = ctx.cleaner
    elif person.role == GUEST:
        visit = ctx.grandparents
    elif person.role == SECONDARY_FRIEND and ctx.secondary_social == "host":
        visit = (14.0, 17.5)
    elif person.role == INFANT_FRIEND and ctx.infant_friend is not None:
        visit = (ctx.infant_home, ctx.infant_friend)
    if visit is None:
        return [(DAY_START, DAY_END, OUT, False, "")]
    arrive, leave = visit
    label = "cleaning" if person.role == CLEANER else "visiting"
    stays = _home_stretch(
        person,
        arrive,
        leave,
        rng,
        woke=False,
        arrived=True,
        leaving=True,
        to_bed=False,
        anchors=[],
    )
    return [
        (DAY_START, arrive, OUT, False, label),
        *stays,
        (leave, DAY_END, OUT, False, label),
    ]


def _pet_day(
    pet: Person, ctx: DayContext, rng: random.Random, seed: int | str = 0
) -> list[tuple[float, float, str, bool, str]]:
    """The cat's day: long naps, meals in the kitchen, the odd night out.

    Asleep for any stay of over twenty minutes, bar the first few minutes
    of it (settling, or stretching on the way in). A dog is in all night
    and out only on its walks (``_walks``, shared with whoever walks it).
    """
    meals = [
        (7.0 + _g(rng, 10), KITCHEN),
        (17.5 + _g(rng, 15), KITCHEN),
    ]
    walks: list[tuple[float, float]] = []
    if pet.role == DOG:
        out_late = out_early = False
        walks = _walks(seed, ctx.day, ctx.weekend)
        if ctx.trip is not None:
            # Goes on the weekend away with them.
            away = {
                "leave": (17.5, DAY_END),
                "away": (DAY_START, DAY_END),
                "return": (DAY_START, 17.0),
            }
            walks = [away[ctx.trip]]
        meals = [
            (at, place) for at, place in meals if not any(a <= at < b for a, b in walks)
        ]
    else:
        out_late = rng.random() < 0.5
        out_early = rng.random() < 0.5
    timeline: list[tuple[float, float, str, bool, str]] = []
    moment = DAY_START
    if out_early:
        back = 6.0 + _g(rng, 30)
        timeline.append((moment, back, OUT, False, "out"))
        moment = back
    until = 23.0 + _g(rng, 30) if out_late else DAY_END
    previous: str | None = None
    stops = sorted(
        [
            *((at, place) for at, place in meals),
            *((a, ("walk", b)) for a, b in walks),
            (until, None),
        ],
        key=lambda item: item[0],
    )
    for at, place in stops:
        if at <= moment:
            continue
        for a, b, where, _ in _hops(pet, moment, at, previous, rng):
            settle = min(b, a + 3.0 / 60.0)
            timeline.append((a, settle, where, False, ""))
            if b - a > 20.0 / 60.0:
                timeline.append((settle, b, where, True, "napping"))
            elif b > settle:
                timeline.append((settle, b, where, False, ""))
            previous = where
        if isinstance(place, tuple):  # out on a walk until place[1]
            back = min(place[1], until)
            timeline.append((at, back, OUT, False, "walk"))
            moment, previous = back, None
        elif place is not None:
            finish = min(at + 0.15, until)
            timeline.append((at, finish, place, False, "fed"))
            moment, previous = finish, place
        else:
            moment = at
    if out_late:
        timeline.append((moment, DAY_END, OUT, False, "out"))
    return [item for item in timeline if item[1] > item[0]]


def family_day(
    household: Household, seed: int | str, day: date, tz: ZoneInfo
) -> dict[str, list[Segment]]:
    """Everyone's timeline for one household day (04:00 to 04:00 local).

    The residents, any visitors, and the pet, keyed by slug.
    """
    ctx = day_context(seed, day)
    days: dict[str, list[Segment]] = {}

    def segments(
        plan: list[tuple[float, float, str, bool, str]],
    ) -> list[Segment]:
        return [
            Segment(_at(day, a, tz), _at(day, b, tz), place, asleep, label)
            for a, b, place, asleep, label in plan
            if _at(day, b, tz) > _at(day, a, tz)
        ]

    for person in household.people:
        rng = random.Random(f"{seed}:{person.slug}:{day.isoformat()}")
        days[person.slug] = segments(_person_day(person, ctx, rng, seed))
    _escort(days, household, ctx)
    for visitor in household.visitors:
        rng = random.Random(f"{seed}:{visitor.slug}:{day.isoformat()}")
        days[visitor.slug] = segments(
            _person_day(visitor, ctx, rng, seed)
            if visitor.plan is not None
            else _visitor_day(visitor, ctx, rng)
        )
    for pet in household.pets:
        rng = random.Random(f"{seed}:{pet.slug}:{day.isoformat()}")
        if pet.follows:
            alone = segments(
                [
                    (a, b, place, b - a > 20.0 / 60.0, "")
                    for a, b, place, _ in _hops(pet, DAY_START, DAY_END, None, rng)
                ]
            )
            days[pet.slug] = _following(
                alone, [days[slug] for slug in pet.follows], household.shut_to_pets
            )
        else:
            days[pet.slug] = segments(_pet_day(pet, ctx, rng, seed))
    if household.places:
        days = {
            slug: [
                replace(s, place=household.places.get(s.place, s.place))
                for s in timeline
            ]
            for slug, timeline in days.items()
        }
    return days


def _merged(timeline: Iterable[Segment]) -> list[Segment]:
    """Join neighbouring segments that are the same place, state and label.

    Labels must match even at home: cooking running straight into dinner
    stays two segments, so what keys on a label (an oven, a meal's
    smells) still finds each one.
    """
    result: list[Segment] = []
    for segment in timeline:
        if segment.end <= segment.start:
            continue
        if result and (
            result[-1].place == segment.place
            and result[-1].asleep == segment.asleep
            and result[-1].end == segment.start
            and result[-1].label == segment.label
        ):
            result[-1] = replace(result[-1], end=segment.end)
            continue
        result.append(segment)
    return result
