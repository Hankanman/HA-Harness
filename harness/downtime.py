"""When a house's Home Assistant is off, for the history an instance lives.

People switch it off at night, lose power, or restart it to update. The house
goes on being lived in and Home Assistant sees none of it, which an
integration that learns from history has to cope with. A profile's
``downtime`` says when.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
import random
from typing import Literal, Protocol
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
    """When Home Assistant goes off between two moments, in order and apart.

    One that has begun by ``start`` is left out; one that begins before
    ``end`` is given in full, even if it isn't over by then. The days drawn
    depend only on the seed and the date, not on where the history begins. One
    that lies in the hour the clocks skip in spring doesn't happen.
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
    return [(off, on) for off, on in merge(found) if start < off < end]


class Dated(Protocol):
    """Something that happens in the house at a moment."""

    @property
    def at(self) -> datetime:
        """When."""
        ...


@dataclass(frozen=True, slots=True)
class Step[T: Dated]:
    """What the replay does next.

    Attributes:
        kind: ``live`` applies a change, ``missed`` one that happens while
            Home Assistant is off, ``down`` stops it and ``up`` starts it.
        at: When.
        change: The change, for the first two.
        until: When it is to be back, for ``down``.
    """

    kind: Literal["live", "missed", "down", "up"]
    at: datetime
    change: T | None = None
    until: datetime | None = None


def steps[T: Dated](
    changes: Iterable[T],
    off: Iterable[Span],
    last: datetime,
    *,
    down_until: datetime | None = None,
) -> Iterator[Step[T]]:
    """A stretch of history with its outages, step by step.

    A change at the very moment it goes off or comes back is missed. If an
    outage isn't over by ``last`` the steps end with Home Assistant down, and
    the next stretch goes on from there.

    Args:
        changes: What happens in the house, in order.
        off: When Home Assistant goes off in this stretch, in order and apart.
        last: Where the stretch ends.
        down_until: When it is to be back, if the stretch begins with it down.
    """
    ahead, back = deque(off), down_until
    for change in changes:
        while True:
            if back is not None and change.at <= back:
                yield Step("missed", change.at, change)
                break
            if back is not None:
                yield Step("up", back)
                back = None
            elif ahead and ahead[0][0] <= change.at:
                down, back = ahead.popleft()
                yield Step("down", down, until=back)
            else:
                yield Step("live", change.at, change)
                break
    while back is None or back <= last:
        if back is not None:
            yield Step("up", back)
            back = None
        elif ahead:
            down, back = ahead.popleft()
            yield Step("down", down, until=back)
        else:
            return
