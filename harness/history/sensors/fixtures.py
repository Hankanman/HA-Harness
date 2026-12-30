"""What is fixed to the house: doors, locks, blinds and switches."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
import random
from zoneinfo import ZoneInfo

from ...profiles import ChannelSpec
from ...spans import complement, merge
from ...timeline import awake_at_home, blind_moves, crossings, is_dark
from ..model import AreaHistory, Run
from ..signals import _alternating, _walk


def _door_runs(
    spec: ChannelSpec, history: AreaHistory, rng: random.Random, index: int
) -> list[Run]:
    """A door's resting state as a household leaves it, opened as people pass.

    Open counts as evidence, so where a door rests matters as much as when
    it moves:

    - the front door (an entrance's first) is shut, open for a moment at
      every coming and going;
    - a bathroom door is shut while someone's in and stands open otherwise
      (now and then someone doesn't bother);
    - a bedroom door is shut while someone sleeps, and some days left shut;
    - a study door is shut for calls;
    - anything else stands open, and some nights is shut once everyone's
      gone up;

    and a shut internal door is opened for a moment by anyone going through.
    """
    start, end = history.start, history.end
    moment = timedelta(seconds=rng.uniform(15, 40))
    if history.area.entrance:
        if index > 1:
            # A back door: the chain, as before.
            return list(
                _walk(
                    start,
                    end,
                    lambda _: spec.p_active_empty,
                    spec.mean_active_minutes,
                    rng,
                )
            )
        opened = [(at, at + moment) for at in history.departures]
        return _alternating(opened, start, end)

    return _internal_door_runs(
        history, sorted([*history.entries, *history.exits]), moment, rng
    )


def door_between_runs(
    history: AreaHistory, other: str, seed: int | str, entity_id: str
) -> list[Run]:
    """A door to one other room: it rests as any does, but opens for those using it.

    From a stream of its own, so it leaves the room's others as they were.
    """
    rng = random.Random(f"between:{seed}:{entity_id}:{history.start.isoformat()}")
    through = crossings(history.people, history.area.slug, other)
    moment = timedelta(seconds=rng.uniform(15, 40))
    return _internal_door_runs(history, through, moment, rng)


def _internal_door_runs(
    history: AreaHistory,
    through: list[datetime],
    moment: timedelta,
    rng: random.Random,
) -> list[Run]:
    """Where a door inside the house rests, opened for a ``moment`` to go through."""
    tz = ZoneInfo(history.time_zone)
    start, end = history.start, history.end
    purpose = history.area.purpose
    shut: list[tuple[datetime, datetime]] = []
    if purpose == "bathroom":
        shut = [(r.start, r.end) for r in history.occupied if rng.random() < 0.9]
    elif purpose == "working":
        shut = [(r.start, r.end) for r in history.occupied if rng.random() < 0.6]
    elif purpose == "sleeping":
        asleep = merge((p.start, p.end) for p in history.presence if p.asleep > 0)
        shut = [span for span in asleep if rng.random() < 0.85]
        day = start.astimezone(tz).date()
        while day <= end.astimezone(tz).date():
            if rng.random() < 0.35:
                midnight = datetime.combine(day, time(), tzinfo=tz)
                daytime = (
                    (midnight + timedelta(hours=9)).astimezone(UTC),
                    (midnight + timedelta(hours=17)).astimezone(UTC),
                )
                shut += complement(
                    [(r.start, r.end) for r in history.occupied], *daytime
                )
            day += timedelta(days=1)
    else:
        # Some nights the last one up shuts it.
        empty = complement([(r.start, r.end) for r in history.occupied], start, end)
        for a, b in empty:
            local = a.astimezone(tz)
            if (local.hour >= 22 or local.hour < 2) and (b - a) > timedelta(hours=4):
                if rng.random() < 0.6:
                    shut.append((a, b))
    # One that would be opened by someone walking in stays shut if they came another way.
    others = set(history.entries) - set(through)
    shut = merge(
        (a, next((t for t in through if t > b), end) if b in others else b)
        for a, b in shut
    )
    opened = complement(shut, start, end)
    opened += [(at, at + moment) for at in through]
    return _alternating(opened, start, end)


def _lock_runs(
    spec: ChannelSpec, history: AreaHistory, rng: random.Random
) -> list[Run]:
    """A front door smart lock: unlocked while the house is up, locked otherwise.

    Unlocked while someone is home and awake in the daytime (07:00-22:30),
    locked overnight and whenever the house empties, and unlocked for half a
    minute or so at every coming and going.
    """
    tz = ZoneInfo(history.time_zone)
    unlocked: list[tuple[datetime, datetime]] = []
    for a, b in awake_at_home(history.people):
        day = a.astimezone(tz).date()
        while day <= b.astimezone(tz).date():
            midnight = datetime.combine(day, time(), tzinfo=tz)
            lo = (midnight + timedelta(hours=7)).astimezone(UTC)
            hi = (midnight + timedelta(hours=22.5)).astimezone(UTC)
            if min(b, hi) > max(a, lo):
                unlocked.append((max(a, lo), min(b, hi)))
            day += timedelta(days=1)
    unlocked += [
        (moment, moment + timedelta(seconds=rng.uniform(30, 75)))
        for moment in history.departures
    ]
    return _alternating(unlocked, history.start, history.end)


#: How long a motorised blind takes to open or close.
_BLIND_TRAVEL = timedelta(seconds=20)


def _cover_runs(history: AreaHistory) -> tuple[list[Run], list[str]]:
    """Blinds: their moves (the active runs) and whether open or closed between."""
    assert history.residents is not None
    bedroom = any(p.bedroom == history.area.slug for p in history.residents.people)
    is_open, moves = blind_moves(
        history.people,
        history.area.slug,
        bedroom=bedroom,
        start=history.start,
        end=history.end,
        tz=ZoneInfo(history.time_zone),
    )
    runs: list[Run] = []
    states: list[str] = []
    moment = history.start
    for at, opened in moves:
        if opened == is_open or at < moment:
            continue
        if at > moment:
            runs.append(Run(active=False, start=moment, end=at))
            states.append("open" if is_open else "closed")
        finish = min(at + _BLIND_TRAVEL, history.end)
        runs.append(Run(active=True, start=at, end=finish))
        states.append("opening" if opened else "closing")
        moment, is_open = finish, opened
    if moment < history.end:
        runs.append(Run(active=False, start=moment, end=history.end))
        states.append("open" if is_open else "closed")
    return runs, states


def _button_runs(
    spec: ChannelSpec, history: AreaHistory, rng: random.Random
) -> list[Run]:
    """A light switch button, pressed on walking into a dark, unlit room.

    The light is off once the room has been empty for a while
    (``_LIGHT_OFF_AFTER``); walking in after dark then, someone presses the
    switch (most times). Passing through while the light is still on
    needs no press.
    """
    tz = ZoneInfo(history.time_zone)
    presses: list[tuple[datetime, datetime]] = []
    empty_since: datetime | None = None
    for run in history.occupied:
        unlit = empty_since is None or run.start - empty_since >= _LIGHT_OFF_AFTER
        if (
            unlit
            and run.start > history.start
            and is_dark(run.start, tz)
            and rng.random() < spec.pulse_probability
        ):
            presses.append((run.start, run.start + timedelta(seconds=1)))
        empty_since = run.end
    return _alternating(presses, history.start, history.end)


#: How long a room stays empty before its light is off again.
_LIGHT_OFF_AFTER = timedelta(minutes=10)
