"""When a house's Home Assistant is off, for the history an instance lives.

People switch it off at night, lose power, or restart it to update. The house
goes on being lived in and Home Assistant sees none of it, which an
integration that learns from history has to cope with. A profile's
``downtime`` says when.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
import random
from zoneinfo import ZoneInfo

from .spans import Span, merge


@dataclass(frozen=True, slots=True)
class Downtime:
    """A stretch of the day Home Assistant is off for.

    Attributes:
        start: When it goes off, local time.
        end: When it is back; the next day if that is no later than ``start``.
        chance: How likely that is on any one day, from 0 to 1.
    """

    start: time
    end: time
    chance: float = 1.0


def outages(
    downtime: Sequence[Downtime],
    start: datetime,
    end: datetime,
    *,
    time_zone: str,
    seed: str,
) -> list[Span]:
    """When Home Assistant is off between two moments, in order and apart.

    One that has begun by ``start`` or isn't over by ``end`` is left out, as
    the history has to begin and end with it on. The days drawn depend only on
    the seed and the date, not on where the history begins.
    """
    zone = ZoneInfo(time_zone)
    found: list[Span] = []
    first = start.astimezone(zone).date() - timedelta(days=1)
    last = end.astimezone(zone).date()

    def at(day: date, clock: time) -> datetime:
        return datetime.combine(day, clock, zone).astimezone(UTC)

    for number, each in enumerate(downtime):
        overnight = timedelta(days=each.end <= each.start)
        day = first
        while day <= last:
            draw = random.Random(f"{seed}:downtime:{number}:{day}").random()
            off, on = at(day, each.start), at(day + overnight, each.end)
            if draw < each.chance and off < on:
                found.append((off, on))
            day += timedelta(days=1)
    return [(off, on) for off, on in merge(found) if start < off and on < end]
