"""What people do to a room while they stay in it.

The other sensors here go by people walking in and out. Someone settled in a room also
presses a button, switches the lamp off for a film or shuts the door, and is still there
afterwards.

How often is the house's to say (``mid_stay``); how long it lasts is assumed.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import random

from ...house.channels import (
    APPLIANCE_KETTLE,
    ELSEWHERE_DOOR_RATE,
    MODEL_APPLIANCE,
    MODEL_BUTTON,
    ChannelSpec,
)
from ...spans import Span, complement, intersect, merge
from ..model import AreaHistory, Run
from ..signals import _alternating

#: Nothing within this long of walking in or out: that is what the others are for.
_SETTLED = timedelta(minutes=1)
#: How often what someone changes stays that way until they leave.
_FOR_GOOD = 0.4
#: How long it lasts otherwise, in minutes: the middle value and the spread of a
#: log-normal.
_CHANGED = (8.0, 0.9)
#: How long someone who steps outside leaves the door open, likewise.
_OUTSIDE = (0.7, 1.1)

#: How long a window is open for, likewise, and how often whoever opened it shuts it
#: before they go.
_AIRING = (45.0, 0.9)
_SHUT_ON_LEAVING = 0.5


def _moments(
    history: AreaHistory, per_hour: float, rng: random.Random
) -> list[tuple[datetime, datetime]]:
    """When someone awake in the room does something, and when that stay ends."""
    found: list[tuple[datetime, datetime]] = []
    if per_hour <= 0:
        return found
    for a, b in merge((p.start, p.end) for p in history.presence if p.awake > 0):
        moment = a + _SETTLED + timedelta(hours=rng.expovariate(per_hour))
        while moment < b - _SETTLED:
            found.append((moment, b))
            moment += timedelta(hours=rng.expovariate(per_hour))
    return found


def _changed(
    active: list[Span],
    moments: list[tuple[datetime, datetime]],
    history: AreaHistory,
    rng: random.Random,
    *,
    runs_on: bool,
) -> list[Span]:
    """Switched to however it wasn't at each moment, for a while or until they leave.

    Args:
        active: When it was on, or open, without.
        moments: When someone changes it, and when they leave.
        history: The room.
        rng: The sensor's own stream.
        runs_on: Whether it stays on for a little after people leave, as a lamp does.
            One switched off for good doesn't come back on to do that.
    """
    active = merge(active)
    middle, spread = _CHANGED
    turned: dict[bool, list[Span]] = {True: [], False: []}
    until = history.start
    for at, leaves in moments:
        lasts = timedelta(minutes=middle * rng.lognormvariate(0, spread))
        for_good = rng.random() < _FOR_GOOD
        if at < until:
            continue  # As someone left it a moment ago.
        on = not any(a <= at < b for a, b in active)
        until = min(at + lasts, leaves)
        if for_good or until == leaves:
            until = leaves
            if runs_on and not on:
                until = next((b for a, b in active if a <= leaves < b), leaves)
        turned[on].append((at, until))
    off = complement(turned[False], history.start, history.end)
    return merge([*intersect(active, off), *turned[True]])


def used_mid_stay(
    runs: list[Run],
    spec: ChannelSpec,
    history: AreaHistory,
    kind: str | None,
    seed: int | str,
    entity_id: str,
) -> list[Run]:
    """A button, door or appliance, with what people do to it while they stay.

    Args:
        runs: What it did without.
        spec: The sensor, with ``mid_stay``, in times an hour someone awake is there.
        history: The room.
        kind: What it is, for an appliance.
        seed: The run's seed.
        entity_id: The sensor. It has a stream of its own, so the room's others stay
            as they were.
    """
    assert spec.mid_stay is not None
    rng = random.Random(f"midstay:{seed}:{entity_id}:{history.start.isoformat()}")
    active = [(run.start, run.end) for run in runs if run.active]
    moments = _moments(history, spec.mid_stay, rng)
    if spec.model == MODEL_BUTTON:
        active += [(at, at + timedelta(seconds=1)) for at, _ in moments]
    elif spec.model == MODEL_APPLIANCE and kind == APPLIANCE_KETTLE:
        active += [
            (at, at + timedelta(minutes=rng.uniform(2.5, 4.0))) for at, _ in moments
        ]
    else:
        active = _changed(
            active, moments, history, rng, runs_on=spec.model == MODEL_APPLIANCE
        )
    return _alternating(active, history.start, history.end)


def window_runs(
    spec: ChannelSpec, history: AreaHistory, seed: int | str, entity_id: str
) -> list[Run]:
    """A window that someone in the room opens, and someone in the room shuts.

    It is open for as long as they like, or until they go. If they go and leave it open,
    it stays open until someone awake is there to shut it, a minute or few after they
    walk in.
    """
    assert spec.mid_stay is not None
    rng = random.Random(f"window:{seed}:{entity_id}:{history.start.isoformat()}")
    middle, spread = _AIRING
    awake = merge((p.start, p.end) for p in history.presence if p.awake > 0)
    opened: list[Span] = []
    for at, leaves in _moments(history, spec.mid_stay, rng):
        shut = at + timedelta(minutes=middle * rng.lognormvariate(0, spread))
        remembers = rng.random() < _SHUT_ON_LEAVING
        settling = timedelta(minutes=rng.uniform(1, 5))
        if opened and at < opened[-1][1]:
            continue  # It is open already.
        if shut >= leaves and remembers:
            shut = leaves - _SETTLED / 2
        elif shut >= leaves:
            shut = next(
                (
                    max(shut, a + settling)
                    for a, b in awake
                    if a >= leaves and max(shut, a + settling) < b
                ),
                history.end,
            )
        opened.append((at, shut))
    return _alternating(opened, history.start, history.end)


def back_door_runs(
    spec: ChannelSpec, history: AreaHistory, seed: int | str, entity_id: str
) -> list[Run]:
    """A door to the garden: shut, but when someone in the room opens it for a while."""
    rng = random.Random(f"backdoor:{seed}:{entity_id}:{history.start.isoformat()}")
    rate = ELSEWHERE_DOOR_RATE if spec.mid_stay is None else spec.mid_stay
    middle, spread = _OUTSIDE
    opened = [
        (
            at,
            min(leaves, at + timedelta(minutes=middle * rng.lognormvariate(0, spread))),
        )
        for at, leaves in _moments(history, rate, rng)
    ]
    return _alternating(opened, history.start, history.end)


__all__ = ["back_door_runs", "used_mid_stay", "window_runs"]
