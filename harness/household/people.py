"""Who lives in a house: the people, their roles and the places they know."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
import random
from typing import TYPE_CHECKING, Any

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

if TYPE_CHECKING:
    from .calendar import DayContext
    from .plans import DayPlan

HALLWAY = "hallway"
KITCHEN = "kitchen"
LIVING_ROOM = "living_room"
BATHROOM = "bathroom"
STUDY = "study"
#: Where the washing machine and the dryer are, for a household that does its
#: laundry (``Person.does_laundry``). Not in every profile: a profile without
#: this area never gets a laundry stay.
UTILITY = "utility"
#: The parents' room. Named to match the ``house`` profile's single bedroom.
PARENTS_BEDROOM = "bedroom"

#: Stand-in for "this person's own bedroom" in the place weights.
OWN_ROOM = "own_room"

#: Local hour a household day starts (and the previous one ends).
DAY_START = 4.0
#: The same moment, as an hour of the day it ends.
DAY_END = DAY_START + 24.0

#: Shortest stay worth a segment, in hours (anything shorter merges away).
_MIN_STAY = 2.0 / 60.0


@dataclass(frozen=True, slots=True)
class Person:
    """One member of the household.

    Attributes:
        slug: Identifier, used in entity ids.
        name: Display name.
        age: Age in years (descriptive; the role sets the behaviour).
        role: Which day plan they follow, a key of ``_PLANS``.
        bedroom: The place they sleep.
        phone: Whether they carry a phone that reports home and away (a
            device tracker behind their person entity). Without one their
            person entity stays ``unknown``.
        phone_unavailable_when_away: Whether its tracker and its room sensor
            are ``unavailable`` while it is away, rather than saying so.
        sleep_sensor: ``SLEEP_BINARY`` (a bed sensor or watch: on while
            asleep), ``SLEEP_CONFIDENCE`` (a phone sleep app: 0-100) or
            ``None``.
        dwell_minutes: Mean minutes per stay in each place, overriding
            ``_DWELL`` for this person.
        bed_screen_minutes: Mean minutes they lie in bed awake before sleep,
            on a tablet or the TV, labelled ``IN_BED``. Zero keeps the short
            "winding down" the household has always had. Someone in bed
            awake barely moves, so a PIR sees little of it and a bed pad
            sees all of it.
        steps_out_cooking: Whether, when they cook the family's dinner, they
            step out of the kitchen once or twice for five to nine minutes
            (to lay the table, to see to the children), leaving the hob on.
            The kitchen is empty for those minutes, with a hob running.
        does_laundry: Whether they do the family's washing on their days at
            home (the school-run parent on Monday, Wednesday and Friday, the
            other on Saturday): a visit to the ``UTILITY`` room to start the
            washer, one to move the wash to the dryer an hour and a half
            later, and one to take it out, with the room empty and a machine
            running in between.
    """

    slug: str
    name: str
    age: int
    role: str
    bedroom: str
    phone: bool = True
    phone_unavailable_when_away: bool = False
    sleep_sensor: str | None = None
    dwell_minutes: dict[str, float] = field(default_factory=dict)
    bed_screen_minutes: float = 0.0
    steps_out_cooking: bool = False
    does_laundry: bool = False
    #: Their own daily plan, in place of the role's: called with the day,
    #: this person's random stream and the household's seed. Nothing is added
    #: to it (no family dinner, no school run).
    plan: Callable[[DayContext, random.Random, int | str], DayPlan] | None = None
    #: Where they spend time at home, in place of the role's: for each of
    #: ``"morning"``, ``"day"``, ``"evening"`` and ``"late"``, a weight per
    #: place (``all_day`` builds one that doesn't change).
    weights: dict[str, dict[str, float]] | None = None
    #: Rooms they use besides those they have weights for, and how likely each
    #: is, on the same scale. Less so late in the day.
    also_used: dict[str, float] = field(default_factory=dict)
    #: A pet only: whom it keeps company, first come first. It is wherever
    #: the first of them at home is, asleep or not, and goes by ``weights``
    #: when none of them is.
    follows: tuple[str, ...] = ()

    @property
    def takes_bed_side(self) -> bool:
        """Children don't: one climbing in is in the middle, not on a pad."""
        return self.role != INFANT


@dataclass(frozen=True, slots=True)
class Household:
    """The people who live in a profile's house.

    The plans are written for one family's shape (two working parents, a
    primary-school child, a secondary-school child and a student living at
    home), so the roles are fixed; names, bedrooms and dwell times are not.

    Attributes:
        name: Short description, for ``harness profiles``.
        people: Everyone who lives there.
        visitors: People who come and go but don't live there (a cleaner,
            grandparents, the children's friends). They occupy rooms and
            trip sensors like anyone, but have no phone on the household's
            trackers, no person entity and no sleep sensor, and the
            harness's own "who's home" counts only the residents.
        shut_to_pets: Rooms kept shut. A pet following someone in waits
            where it was.
        pets: The animals that live there. It is never occupancy, but it
            trips sensors: a PIR as it wanders in, an mmWave now and then.
        places: The plans' generic places (``KITCHEN``, ``BATHROOM``,
            ``HALLWAY``...) mapped onto this house's rooms, for a house laid
            out differently from the family's: an open-plan kitchen and
            living room are one room, an en suite is the bathroom. Places
            not listed keep their names.
        doors: Pairs of places joined by a door or an opening. When given,
            walking between two rooms passes through the rooms on the
            shortest route between them (an en suite through the bedroom,
            upstairs through the hall and the landing). When empty, every
            walk between two rooms passes through ``HALLWAY``, as in the
            family's house.
    """

    name: str
    people: tuple[Person, ...]
    visitors: tuple[Person, ...] = ()
    pets: tuple[Person, ...] = ()
    places: dict[str, str] = field(default_factory=dict)
    doors: tuple[tuple[str, str], ...] = ()
    shut_to_pets: tuple[str, ...] = ()

    def route(self, start: str, end: str) -> list[str]:
        """The rooms passed through walking from ``start`` to ``end``.

        Shortest path over ``doors``, ends excluded; empty when the rooms
        are joined directly or either isn't in the plan.
        """
        links: dict[str, set[str]] = {}
        for a, b in self.doors:
            links.setdefault(a, set()).add(b)
            links.setdefault(b, set()).add(a)
        if start not in links or end not in links:
            return []
        came: dict[str, str | None] = {start: None}
        queue = [start]
        while queue:
            here = queue.pop(0)
            if here == end:
                break
            for step in sorted(links[here]):
                if step not in came:
                    came[step] = here
                    queue.append(step)
        if end not in came:
            return []
        path: list[str] = []
        here = came[end]
        while here is not None and here != start:
            path.append(here)
            here = came[here]
        return path[::-1]

    def lives(
        self, *, start: datetime, end: datetime, time_zone: str, seed: int | str
    ) -> Lives:
        """What everyone did over ``[start, end)`` (``timeline.Residents``)."""
        window: dict[str, Any] = {
            "start": start,
            "end": end,
            "time_zone": time_zone,
            "seed": seed,
        }
        from .timelines import pet_timeline, timelines  # noqa: PLC0415

        return Lives(timelines(self, **window), pet_timeline(self, **window))

    def person(self, role: str) -> Person:
        """The person with a role."""
        for person in self.people:
            if person.role == role:
                return person
        raise KeyError(role)


# Roles. Each has a plan below and a row in the place weights.
OFFICE_PARENT = "office_parent"
SCHOOL_RUN_PARENT = "school_run_parent"
INFANT = "infant"
SECONDARY = "secondary"
STUDENT = "student"

#: The couple's roles: a nurse on a rotating rota of day and night shifts,
#: and a partner who works from home and walks the dog.
SHIFT_WORKER = "shift_worker"
HOME_WORKER = "home_worker"

#: Visitor roles, and the pets'.
CLEANER = "cleaner"
GUEST = "guest"
SECONDARY_FRIEND = "secondary_friend"
INFANT_FRIEND = "infant_friend"
PET = "pet"
DOG = "dog"


# The couple's house: two floors, laid out unlike the family's. Downstairs a
# hall, an open-plan kitchen and living room, and a WC; upstairs a landing,
# the bedroom with its en suite, an office and a guest room.
HALL = "hall"
LIVING_KITCHEN = "living_kitchen"
WC = "wc"
LANDING = "landing"
ENSUITE = "ensuite"
OFFICE = "office"
GUEST_ROOM = "guest_room"
