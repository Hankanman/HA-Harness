"""Occupancy over time as the sensor models ask about it, and random chains."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from datetime import datetime, timedelta
from math import exp
import random
from zoneinfo import ZoneInfo

from ..profiles import AreaSpec
from ..spans import merge
from ..timeline import Presence, sun_times
from .model import STEP, AreaHistory, Run


def _transition_probabilities(
    target: float, mean_active_minutes: float, step_minutes: float
) -> tuple[float, float]:
    """Solve per-step transition probabilities for a two-state chain.

    The chain is parameterised by where it should settle and how long an
    active stretch lasts: the leave rate follows from the mean duration, and
    the enter rate is whatever makes the stationary fraction equal ``target``.

    Args:
        target: Stationary probability of being active, in [0, 1].
        mean_active_minutes: Mean length of an active stretch.
        step_minutes: Chain step size in minutes.

    Returns:
        Tuple of ``(p_enter, p_leave)`` per step.
    """
    if target <= 0.0:
        return (0.0, 1.0)
    if target >= 1.0:
        return (1.0, 0.0)
    leave_rate = 1.0 / max(mean_active_minutes, step_minutes)
    enter_rate = leave_rate * target / (1.0 - target)
    return (
        1.0 - exp(-enter_rate * step_minutes),
        1.0 - exp(-leave_rate * step_minutes),
    )


def _walk(
    start: datetime,
    end: datetime,
    target_at: Callable[[datetime], float],
    mean_active_minutes: float,
    rng: random.Random,
) -> Iterator[Run]:
    """Step a two-state chain across a window, yielding merged runs.

    Args:
        start: Window start, aware UTC.
        end: Window end, aware UTC.
        target_at: Stationary active probability at a given moment.
        mean_active_minutes: Mean length of an active stretch.
        rng: Seeded random source.

    Yields:
        Consecutive runs covering the whole window, alternating state.
    """
    step_minutes = STEP.total_seconds() / 60.0
    moment = start
    active = rng.random() < target_at(start)
    run_start = start

    while moment < end:
        enter, leave = _transition_probabilities(
            target_at(moment), mean_active_minutes, step_minutes
        )
        flips = rng.random() < (leave if active else enter)
        moment += STEP
        if flips:
            yield Run(active=active, start=run_start, end=min(moment, end))
            active = not active
            run_start = moment

    if run_start < end:
        yield Run(active=active, start=run_start, end=end)


def _occupancy_target(area: AreaSpec, tz: ZoneInfo) -> Callable[[datetime], float]:
    """Build the area's routine lookup in local time.

    Args:
        area: The area whose routine to read.
        tz: Instance time zone. Routines are a local-time notion, and so are
            the prior slots they end up in.

    Returns:
        A callable from UTC moment to occupancy fraction.
    """

    def target(moment: datetime) -> float:
        local = moment.astimezone(tz)
        return area.occupancy.fraction_at(local.hour, local.weekday())

    return target


def _occupied_at(occupied: Sequence[Run]) -> Callable[[datetime], bool]:
    """Build a fast membership test over occupied stretches.

    Args:
        occupied: Occupied runs in ascending order.

    Returns:
        A callable answering whether a moment falls inside one of them. It
        assumes it is called with non-decreasing moments, which every caller
        here does, and walks the list once.
    """
    cursor = 0

    def is_occupied(moment: datetime) -> bool:
        nonlocal cursor
        while cursor < len(occupied) and occupied[cursor].end <= moment:
            cursor += 1
        return cursor < len(occupied) and occupied[cursor].start <= moment

    return is_occupied


def _presence_at(presence: Sequence[Presence]) -> Callable[[datetime], tuple[int, int]]:
    """Build a fast head-count lookup over presence stretches.

    Args:
        presence: Presence stretches in ascending order.

    Returns:
        A callable from moment to ``(awake, asleep)``, zero outside every
        stretch. Like ``_occupied_at`` it must be called with
        non-decreasing moments.
    """
    cursor = 0

    def at(moment: datetime) -> tuple[int, int]:
        nonlocal cursor
        while cursor < len(presence) and presence[cursor].end <= moment:
            cursor += 1
        if cursor < len(presence) and presence[cursor].start <= moment:
            return (presence[cursor].awake, presence[cursor].asleep)
        return (0, 0)

    return at


def _overlap_seconds(first: Sequence[Run], second: Sequence[Run]) -> float:
    """Seconds two ascending, non-overlapping run lists share."""
    total = 0.0
    i = j = 0
    while i < len(first) and j < len(second):
        start = max(first[i].start, second[j].start)
        end = min(first[i].end, second[j].end)
        if end > start:
            total += (end - start).total_seconds()
        if first[i].end <= second[j].end:
            i += 1
        else:
            j += 1
    return total


def _with_pulses(
    runs: list[Run],
    pulses: Sequence[datetime],
    seconds: float,
    probability: float,
    rng: random.Random,
    start: datetime,
    end: datetime,
) -> list[Run]:
    """Hold a sensor on for ``seconds`` after each pulse that fires.

    Args:
        runs: The sensor's chain, covering ``[start, end)``.
        pulses: Moments that may fire it, ascending.
        seconds: How long a pulse holds it on.
        probability: Chance each pulse fires.
        rng: Seeded random source.
        start: Window start.
        end: Window end.

    Returns:
        Alternating runs covering the window again, with the pulses merged
        into the active stretches.
    """
    hold = timedelta(seconds=seconds)
    active = [(run.start, run.end) for run in runs if run.active]
    active += [
        (moment, min(moment + hold, end))
        for moment in pulses
        if start <= moment < end and rng.random() < probability
    ]
    active.sort()
    merged: list[tuple[datetime, datetime]] = []
    for a, b in active:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    result: list[Run] = []
    moment = start
    for a, b in merged:
        if a > moment:
            result.append(Run(active=False, start=moment, end=a))
        result.append(Run(active=True, start=a, end=b))
        moment = b
    if moment < end:
        result.append(Run(active=False, start=moment, end=end))
    return result


def _alternating(
    active: Sequence[tuple[datetime, datetime]], start: datetime, end: datetime
) -> list[Run]:
    """Merge active stretches and fill the gaps, covering ``[start, end)``."""
    merged: list[tuple[datetime, datetime]] = []
    for a, b in sorted(active):
        a, b = max(a, start), min(b, end)
        if b <= a:
            continue
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    runs: list[Run] = []
    moment = start
    for a, b in merged:
        if a > moment:
            runs.append(Run(active=False, start=moment, end=a))
        runs.append(Run(active=True, start=a, end=b))
        moment = b
    if moment < end:
        runs.append(Run(active=False, start=moment, end=end))
    return runs


def _dark_spans(history: AreaHistory) -> list[tuple[datetime, datetime]]:
    """Sunset to sunrise over the window."""
    tz = ZoneInfo(history.time_zone)
    spans = []
    day = history.start.astimezone(tz).date() - timedelta(days=1)
    while day <= history.end.astimezone(tz).date():
        _, sunset = sun_times(day, tz)
        sunrise, _ = sun_times(day + timedelta(days=1), tz)
        spans.append((sunset, sunrise))
        day += timedelta(days=1)
    return spans


def labelled_spans(
    history: AreaHistory, label: str, by: str | None = None
) -> list[tuple[datetime, datetime]]:
    """When someone in the area was doing ``label`` (dinner, breakfast).

    Args:
        history: The area.
        label: What they were doing.
        by: Only this person, by id; ``None`` for anyone.
    """
    return merge(
        (segment.start, segment.end)
        for slug, timeline in history.people.items()
        if by is None or slug == by
        for segment in timeline
        if segment.place == history.area.slug and segment.label == label
    )


def _episodes(
    history: AreaHistory,
    rng: random.Random,
    *,
    per_day: float,
    minutes: tuple[float, float],
) -> list[tuple[datetime, datetime]]:
    """Random episodes over the window: ``per_day`` on average, each a while long."""
    rate = per_day / 86400.0
    spans = []
    moment = history.start + timedelta(seconds=rng.expovariate(rate))
    while moment < history.end:
        length = timedelta(minutes=rng.uniform(*minutes))
        spans.append((moment, min(moment + length, history.end)))
        moment += length + timedelta(seconds=rng.expovariate(rate))
    return spans
