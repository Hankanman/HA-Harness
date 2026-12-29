"""Filling a person's plan in: the rooms they pass the time in between its fixed points."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import random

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
from .calendar import DayContext, _g
from .people import (
    BATHROOM,
    CLEANER,
    DAY_END,
    DAY_START,
    DOG,
    GUEST,
    HALLWAY,
    HOME_WORKER,
    INFANT,
    INFANT_FRIEND,
    KITCHEN,
    LIVING_ROOM,
    OFFICE_PARENT,
    OWN_ROOM,
    PARENTS_BEDROOM,
    PET,
    SCHOOL_RUN_PARENT,
    SECONDARY,
    SECONDARY_FRIEND,
    SHIFT_WORKER,
    STUDENT,
    STUDY,
    UTILITY,
    WC,
    Person,
)
from .plans import _PLANS, _SEEDED_PLANS, DAY_SLEEP, Anchor, Out

# --- Filling in time at home ------------------------------------------------

#: Where someone goes next while at home: role -> period -> place -> weight.
_WEIGHTS: dict[str, dict[str, dict[str, float]]] = {
    "parent": {
        "morning": {KITCHEN: 4, LIVING_ROOM: 2, OWN_ROOM: 1, BATHROOM: 1, ELSEWHERE: 1},
        "day": {
            LIVING_ROOM: 3,
            KITCHEN: 3,
            ELSEWHERE: 2,
            STUDY: 1,
            OWN_ROOM: 0.5,
            BATHROOM: 0.7,
        },
        "evening": {
            LIVING_ROOM: 5,
            KITCHEN: 3,
            ELSEWHERE: 1,
            OWN_ROOM: 0.5,
            BATHROOM: 0.7,
        },
        "late": {LIVING_ROOM: 5, KITCHEN: 1, OWN_ROOM: 1.5, BATHROOM: 0.7},
    },
    INFANT: {
        "morning": {LIVING_ROOM: 4, KITCHEN: 3, OWN_ROOM: 2},
        "day": {LIVING_ROOM: 4, OWN_ROOM: 3, KITCHEN: 2, ELSEWHERE: 1, BATHROOM: 0.4},
        "evening": {LIVING_ROOM: 4, KITCHEN: 2, OWN_ROOM: 2, BATHROOM: 0.5},
        "late": {OWN_ROOM: 1},
    },
    SECONDARY: {
        "morning": {KITCHEN: 3, OWN_ROOM: 3, LIVING_ROOM: 1, BATHROOM: 1},
        "day": {OWN_ROOM: 5, LIVING_ROOM: 3, KITCHEN: 2, BATHROOM: 0.6, ELSEWHERE: 0.5},
        "evening": {OWN_ROOM: 5, LIVING_ROOM: 3, KITCHEN: 2, BATHROOM: 0.6},
        "late": {OWN_ROOM: 6, BATHROOM: 0.5, KITCHEN: 0.5},
    },
    # The couple: the kitchen and living room are one open-plan room, so
    # their weights add up there; the downstairs WC in the day.
    "couple": {
        "morning": {KITCHEN: 3, LIVING_ROOM: 2, OWN_ROOM: 1, BATHROOM: 1, WC: 0.5},
        "day": {LIVING_ROOM: 3, KITCHEN: 2, ELSEWHERE: 1.5, WC: 0.8, OWN_ROOM: 0.5},
        "evening": {LIVING_ROOM: 5, KITCHEN: 2, WC: 0.5, BATHROOM: 0.5, OWN_ROOM: 0.5},
        "late": {LIVING_ROOM: 4, OWN_ROOM: 2, BATHROOM: 0.7, KITCHEN: 0.5},
    },
    STUDENT: {
        "morning": {OWN_ROOM: 5, KITCHEN: 2, BATHROOM: 0.7, LIVING_ROOM: 1},
        "day": {OWN_ROOM: 6, KITCHEN: 2, LIVING_ROOM: 1.5, BATHROOM: 0.7},
        "evening": {OWN_ROOM: 6, KITCHEN: 2, LIVING_ROOM: 2, BATHROOM: 0.7},
        "late": {OWN_ROOM: 8, KITCHEN: 1.5, BATHROOM: 0.6},
    },
}

#: Mean minutes per stay, by place; ``OWN_ROOM`` varies most by person.
_DWELL: dict[str, float] = {
    LIVING_ROOM: 40.0,
    KITCHEN: 14.0,
    BATHROOM: 7.0,
    STUDY: 50.0,
    ELSEWHERE: 15.0,
    OWN_ROOM: 20.0,
    HALLWAY: 2.0,
    WC: 4.0,
}
_OWN_ROOM_DWELL: dict[str, float] = {
    OFFICE_PARENT: 15.0,
    SCHOOL_RUN_PARENT: 15.0,
    INFANT: 30.0,
    SECONDARY: 60.0,
    STUDENT: 110.0,
    SECONDARY_FRIEND: 50.0,
    INFANT_FRIEND: 25.0,
    SHIFT_WORKER: 20.0,
    HOME_WORKER: 15.0,
}


def all_day(weights: dict[str, float]) -> dict[str, dict[str, float]]:
    """The same place weights at every time of day (``Person.weights``)."""
    return dict.fromkeys(("morning", "day", "evening", "late"), weights)


# Visitors go where their visit takes them: a cleaner everywhere in turn,
# grandparents to the living room and kitchen, a friend to their friend's
# room ("own room" is the host's).
_WEIGHTS.update(
    {
        CLEANER: all_day(
            {
                LIVING_ROOM: 2,
                KITCHEN: 2,
                BATHROOM: 1.5,
                PARENTS_BEDROOM: 1,
                "small_bedroom": 1,
                "back_bedroom": 1,
                "loft_room": 1,
                STUDY: 1,
            }
        ),
        GUEST: all_day({LIVING_ROOM: 6, KITCHEN: 3, BATHROOM: 0.5, ELSEWHERE: 0.5}),
        SECONDARY_FRIEND: all_day(
            {OWN_ROOM: 5, LIVING_ROOM: 3, KITCHEN: 1.5, BATHROOM: 0.3}
        ),
        INFANT_FRIEND: all_day({OWN_ROOM: 4, LIVING_ROOM: 4, KITCHEN: 1}),
        # The cat: asleep on a bed or the sofa, the kitchen for food, out
        # in the garden.
        PET: {
            "morning": {KITCHEN: 2, LIVING_ROOM: 2, OWN_ROOM: 2, ELSEWHERE: 2},
            "day": {
                OWN_ROOM: 4,
                LIVING_ROOM: 3,
                "loft_room": 2,
                "small_bedroom": 1,
                ELSEWHERE: 2,
            },
            "evening": {LIVING_ROOM: 5, KITCHEN: 1, OWN_ROOM: 1, ELSEWHERE: 1},
            "late": {LIVING_ROOM: 3, OWN_ROOM: 3, "loft_room": 1, ELSEWHERE: 2},
        },
        # The dog: its bed in the kitchen, the sofa, by the front door, and
        # lying at Tom's feet in the office.
        DOG: {
            "morning": {OWN_ROOM: 3, HALLWAY: 1, ELSEWHERE: 1, PARENTS_BEDROOM: 0.5},
            "day": {OWN_ROOM: 3, STUDY: 2.5, HALLWAY: 1, ELSEWHERE: 1.5},
            "evening": {OWN_ROOM: 2, LIVING_ROOM: 3, HALLWAY: 0.5, ELSEWHERE: 0.5},
            "late": {OWN_ROOM: 5, LIVING_ROOM: 1, PARENTS_BEDROOM: 0.5},
        },
    }
)


def _period(hour: float) -> str:
    hour %= 24
    if DAY_START <= hour < 9:
        return "morning"
    if 9 <= hour < 17:
        return "day"
    if 17 <= hour < 21:
        return "evening"
    return "late"


#: How likely a room is that a role doesn't know (``Person.also_used``), by its
#: purpose, beside the few points a role gives a kitchen, and the mean minutes
#: per stay there. A room of another purpose goes by ``ANY_ROOM``.
ALSO_USED: dict[str, tuple[float, float]] = {
    "social": (1.5, 40.0),
    "eating": (1.0, 25.0),
    "food_prep": (1.0, 14.0),
    "working": (0.5, 50.0),
    "bathroom": (0.5, 7.0),
    "utility": (0.3, 8.0),
    "garage": (0.2, 15.0),
    "sleeping": (0.15, 10.0),
}
ANY_ROOM = (0.3, 10.0)

#: How much less they are used late in the evening.
_LATE = 0.3


def _weights_for(person: Person) -> dict[str, dict[str, float]]:
    """How likely each place is for someone, by the time of day."""
    weights = _role_weights(person)
    if not person.also_used:
        return weights
    return {
        when: {
            **{
                room: weight * (_LATE if when == "late" else 1)
                for room, weight in person.also_used.items()
            },
            **table,
        }
        for when, table in weights.items()
    }


def _role_weights(person: Person) -> dict[str, dict[str, float]]:
    if person.weights is not None:
        return person.weights
    if person.role in (OFFICE_PARENT, SCHOOL_RUN_PARENT):
        return _WEIGHTS["parent"]
    if person.role in (SHIFT_WORKER, HOME_WORKER):
        return _WEIGHTS["couple"]
    # A role of the household's own spends its time as a couple does.
    return _WEIGHTS.get(person.role, _WEIGHTS["couple"])


def _resolve(person: Person, place: str) -> str:
    return person.bedroom if place == OWN_ROOM else place


def _dwell(person: Person, place: str) -> float:
    if place in person.dwell_minutes:
        return person.dwell_minutes[place]
    if person.role == CLEANER:
        return 20.0
    if person.role == PET:
        return 70.0
    if person.role == DOG:
        return 45.0
    if place in (OWN_ROOM, person.bedroom):
        return _OWN_ROOM_DWELL.get(person.role, 30.0)
    return _DWELL.get(place, 15.0)


def _hops(
    person: Person,
    start: float,
    end: float,
    previous: str | None,
    rng: random.Random,
) -> list[tuple[float, float, str, str]]:
    """Fill ``[start, end)`` at home with stays in weighted places."""
    stays: list[tuple[float, float, str, str]] = []
    weights = _weights_for(person)
    moment = start
    current = previous
    while end - moment > 1e-9:
        table = {
            _resolve(person, place): weight
            for place, weight in weights[_period(moment)].items()
        }
        table.pop(current or "", None)
        if not table:
            table = {person.bedroom: 1.0}
        places = list(table)
        place = rng.choices(places, weights=[table[p] for p in places])[0]
        stay = max(rng.expovariate(60.0 / _dwell(person, place)), 3.0 / 60.0)
        finish = min(moment + stay, end)
        if end - finish < 3.0 / 60.0:
            finish = end
        stays.append((moment, finish, place, ""))
        moment = finish
        current = place
    return stays


def _subtract(
    start: float, end: float, outs: Sequence[Out]
) -> list[tuple[float, float]]:
    """The parts of ``[start, end)`` not covered by any out."""
    pieces: list[tuple[float, float]] = []
    moment = start
    for out in outs:
        if out.end <= moment or out.start >= end:
            continue
        if out.start > moment:
            pieces.append((moment, out.start))
        moment = max(moment, out.end)
    if moment < end:
        pieces.append((moment, end))
    return [(a, b) for a, b in pieces if b - a > 1e-9]


def _merge_outs(outs: Iterable[Out]) -> list[Out]:
    """Sort outs, clip them to the day and merge any that overlap."""
    merged: list[Out] = []
    for out in sorted(outs, key=lambda o: o.start):
        start, end = max(out.start, DAY_START), min(out.end, DAY_END)
        if end - start <= 1e-9:
            continue
        if merged and start <= merged[-1].end + 0.05:
            last = merged[-1]
            if end > last.end:
                # The longer reason names the merged stretch.
                label = (
                    last.label if last.end - last.start >= end - start else out.label
                )
                merged[-1] = Out(last.start, end, label)
            continue
        merged.append(Out(start, end, out.label))
    return merged


def _person_day(
    person: Person, ctx: DayContext, rng: random.Random, seed: int | str = 0
) -> list[tuple[float, float, str, bool, str]]:
    """One person's day as ``(start, end, place, asleep, label)`` in hours."""
    if person.plan is not None:
        plan = person.plan(ctx, rng, seed)
    elif person.role in _SEEDED_PLANS:
        plan = _PLANS[person.role](ctx, rng, seed)
    else:
        plan = _PLANS[person.role](ctx, rng)
    shared = [] if person.plan is not None else _shared_anchors(person, ctx)
    outs = _merge_outs(plan.outs)
    starts_out = bool(outs) and outs[0].start <= DAY_START + 1e-9
    ends_out = bool(outs) and outs[-1].end >= DAY_END - 1e-9

    wake = plan.wake
    bed = min(plan.bed, DAY_END - 0.25)
    # Up in time to get ready before an early start.
    for out in outs:
        if out.start > DAY_START + 1e-9 and out.start - 0.4 < wake:
            wake = max(DAY_START + 0.25, out.start - 0.4 - abs(_g(rng, 5)))
        break
    for out in outs:
        if out.end < DAY_END - 1e-9 and out.end + 0.25 > bed:
            bed = min(out.end + 0.25, DAY_END - 0.1)
    if starts_out:
        wake = outs[0].end
    wake = max(wake, DAY_START)

    timeline: list[tuple[float, float, str, bool, str]] = []
    if not starts_out:
        timeline += _sleep_block(person, DAY_START, wake, rng, early=True)
    timeline += [(out.start, out.end, OUT, False, out.label) for out in outs]

    awake_until = DAY_END if ends_out else bed
    for index, (start, end) in enumerate(_subtract(wake, awake_until, outs)):
        timeline += _home_stretch(
            person,
            start,
            end,
            rng,
            woke=person.plan is None
            and index == 0
            and not starts_out
            and abs(start - wake) < 1e-9,
            arrived=any(abs(out.end - start) < 1e-9 for out in outs),
            leaving=any(abs(out.start - end) < 1e-9 for out in outs),
            to_bed=person.plan is None and not ends_out and abs(end - bed) < 1e-9,
            anchors=[*plan.anchors, *shared],
        )
    if not ends_out:
        timeline += _sleep_block(person, bed, DAY_END, rng, early=False)
    timeline.sort(key=lambda item: item[0])
    return timeline


def _shared_anchors(person: Person, ctx: DayContext) -> list[Anchor]:
    """Anchors everyone at home keeps: dinner, and the cook before it.

    The school-run parent cooks on weekdays, the other at weekends; if
    the cook is out, the anchor falls away with them and the oven's
    forty minutes are spent with nobody watching it, as happens.
    """
    if person.role in (SHIFT_WORKER, HOME_WORKER):
        # No children's bedtime to fit around: later, and Tom cooks.
        dinner = ctx.dinner + 1.25
        anchors = [Anchor(dinner, dinner + 0.6, KITCHEN, "dinner")]
        if person.role == HOME_WORKER:
            anchors.append(Anchor(dinner - 0.67, dinner, KITCHEN, "cooking"))
        return anchors
    anchors = [Anchor(ctx.dinner, ctx.dinner + 0.6, KITCHEN, "dinner")]
    cook = SCHOOL_RUN_PARENT if not ctx.weekend else OFFICE_PARENT
    if person.role == cook:
        anchors += _cooking_anchors(person, ctx)
    if person.does_laundry:
        anchors += _laundry_anchors(person, ctx)
    return anchors


def _laundry_anchors(person: Person, ctx: DayContext) -> list[Anchor]:
    """The three visits to the utility room on a washing day, or none.

    The school-run parent washes on Monday, Wednesday and Friday and the
    office parent on Saturday. They load the washer mid-morning, move the wash
    to the dryer an hour and a half later and take it out an hour and
    three-quarters after that, six minutes each (an anchor under five would
    be dropped). The machines run in between with nobody there. Drawn from its
    own stream, so nobody else's day changes; a visit that falls while the
    person is out drops away, and the machine it would have started doesn't
    run.
    """
    washes = (
        ctx.weekday in (0, 2, 4)
        if person.role == SCHOOL_RUN_PARENT
        else ctx.weekday == 5
        if person.role == OFFICE_PARENT
        else False
    )
    if not washes or ctx.bank_holiday or ctx.trip is not None:
        return []
    rng = random.Random(f"laundry:{ctx.day.isoformat()}:{person.slug}")
    load = (9.5 if not ctx.weekend else 10.0) + rng.uniform(-0.25, 0.5)
    visit = 0.1
    move = load + visit + 1.6
    unload = move + visit + 1.75
    return [
        Anchor(load, load + visit, UTILITY, LOADING),
        Anchor(move, move + visit, UTILITY, TO_DRYER),
        Anchor(unload, unload + visit, UTILITY, UNLOADING),
    ]


#: The label of a stay stepped out of the kitchen with the hob still on.
STEPPED_AWAY = "stepped away from the hob"


def _cooking_anchors(person: Person, ctx: DayContext) -> list[Anchor]:
    """The forty minutes of cooking before dinner, with any steps out.

    A cook who ``steps_out_cooking`` goes to the living room once or twice
    for five to nine minutes, between chunks of cooking of about seven
    minutes or more (an anchor under five minutes would be dropped). It
    draws from its own stream, so nobody else's day changes.
    """
    start, end = ctx.dinner - 0.67, ctx.dinner
    if not person.steps_out_cooking:
        return [Anchor(start, end, KITCHEN, "cooking")]
    rng = random.Random(f"cooking:{ctx.day.isoformat()}:{person.slug}")
    steps = [rng.uniform(5.0, 9.0) / 60.0 for _ in range(rng.choice((1, 2)))]
    weights = [rng.uniform(0.9, 1.1) for _ in range(len(steps) + 1)]
    chunks = [(end - start - sum(steps)) * w / sum(weights) for w in weights]
    anchors: list[Anchor] = []
    moment = start
    for index, chunk in enumerate(chunks):
        anchors.append(Anchor(moment, moment + chunk, KITCHEN, "cooking"))
        moment += chunk
        if index < len(steps):
            anchors.append(
                Anchor(moment, moment + steps[index], LIVING_ROOM, STEPPED_AWAY)
            )
            moment += steps[index]
    return anchors


def _sleep_block(
    person: Person, start: float, end: float, rng: random.Random, *, early: bool
) -> list[tuple[float, float, str, bool, str]]:
    """Asleep from ``start`` to ``end``, with the odd night-time wander."""
    if end - start <= 1e-9:
        return []
    bed = person.bedroom
    if early and person.role == INFANT and end - start > 1.5 and rng.random() < 0.12:
        # Climbs into the parents' bed before dawn.
        move = max(start + 0.5, min(end - 0.5, 5.25 + _g(rng, 20)))
        return [
            (start, move, bed, True, "asleep"),
            (move, move + 0.02, PARENTS_BEDROOM, False, "into the parents' bed"),
            (move + 0.02, end, PARENTS_BEDROOM, True, "asleep"),
        ]
    adult = person.role in (OFFICE_PARENT, SCHOOL_RUN_PARENT, SHIFT_WORKER, HOME_WORKER)
    if not early and adult and end - start > 3.0 and rng.random() < 0.35:
        trip = start + rng.uniform(1.0, end - start - 1.0)
        length = rng.uniform(3, 6) / 60.0
        return [
            (start, trip, bed, True, "asleep"),
            (trip, trip + length, BATHROOM, False, "night-time loo"),
            (trip + length, end, bed, True, "asleep"),
        ]
    return [(start, end, bed, True, "asleep")]


def _home_stretch(
    person: Person,
    start: float,
    end: float,
    rng: random.Random,
    *,
    woke: bool,
    arrived: bool,
    leaving: bool,
    to_bed: bool,
    anchors: Sequence[Anchor],
) -> list[tuple[float, float, str, bool, str]]:
    """Fill one stretch at home, awake, between two fixed points."""
    fixed: list[tuple[float, float, str, str]] = []
    head, tail = start, end
    if arrived:
        length = rng.uniform(1, 3) / 60.0
        fixed.append((head, head + length, HALLWAY, "home"))
        head += length
    if woke:
        shower = {STUDENT: 18.0, INFANT: 6.0, SECONDARY: 7.0}.get(person.role, 12.0)
        length = max(3.0, rng.gauss(shower, shower / 3)) / 60.0
        fixed.append((head, head + length, BATHROOM, "getting ready"))
        head += length
        breakfast = max(5.0, rng.gauss(14.0 if person.role == STUDENT else 18.0, 5))
        fixed.append((head, head + breakfast / 60.0, KITCHEN, "breakfast"))
        head += breakfast / 60.0
    if leaving:
        length = rng.uniform(1, 4) / 60.0
        fixed.append((tail - length, tail, HALLWAY, "heading out"))
        tail -= length
    if to_bed:
        # One draw either way, so a household that doesn't set
        # ``bed_screen_minutes`` draws exactly what it always has.
        screen = person.bed_screen_minutes
        if screen > 0:
            settle = max(10.0, rng.gauss(screen, screen / 3.0)) / 60.0
        else:
            settle = max(3.0, rng.gauss(15.0, 8.0)) / 60.0
        if person.role != INFANT:
            label = IN_BED if screen > 0 else "winding down"
            fixed.append((tail - settle, tail, person.bedroom, label))
            tail -= settle
            wash = max(2.0, rng.gauss(6.0, 2.0)) / 60.0
            fixed.append((tail - wash, tail, BATHROOM, "bedtime"))
            tail -= wash
    if tail - head <= 1e-9:
        # Too short for the routine: one stay, wherever they were heading.
        return [(start, end, HALLWAY if arrived or leaving else KITCHEN, False, "")]

    for anchor in sorted(anchors, key=lambda a: a.start):
        a, b = max(anchor.start, head), min(anchor.end, tail)
        if b - a < 5.0 / 60.0:
            continue
        if any(a < f_end and b > f_start for f_start, f_end, _, _ in fixed):
            continue
        fixed.append((a, b, _resolve(person, anchor.place), anchor.label))

    fixed.sort(key=lambda item: item[0])
    stays: list[tuple[float, float, str, str]] = []
    moment = start
    previous: str | None = None
    for f_start, f_end, place, label in fixed:
        if f_start - moment > 1e-9:
            stays += _hops(person, moment, f_start, previous, rng)
        stays.append((f_start, f_end, place, label))
        moment = f_end
        previous = place
    if end - moment > 1e-9:
        stays += _hops(person, moment, end, previous, rng)
    return [
        (a, b, place, label == DAY_SLEEP, label)
        for a, b, place, label in stays
        if b - a > 1e-9
    ]
