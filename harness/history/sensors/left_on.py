"""Computers, TVs and consoles: whose they are, and being left on."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import random

from ...house.channels import ChannelSpec
from ...spans import Span, merge
from ...timeline import area_presence
from ..model import AreaHistory, Run
from .appliances import _switched_on

#: How soon before someone leaves it may have gone off by itself (a pause, a lock
#: screen) and still count as in use when they went.
_JUST_NOW = timedelta(minutes=2)
#: How much one time it is left on differs from the next, as the spread of a
#: log-normal.
_SPREAD = 0.8


def for_one(history: AreaHistory, person: str) -> AreaHistory:
    """The room as if only this person were ever in it."""
    alone = {person: history.people.get(person, [])}
    return replace(history, presence=area_presence(alone, history.area.slug))


def left_on(
    runs: list[Run],
    states: list[str],
    spec: ChannelSpec,
    history: AreaHistory,
    seed: int | str,
    entity_id: str,
) -> tuple[list[Run], list[str]]:
    """Leave it on, some of the times whoever uses it goes.

    Args:
        runs: When it was on without.
        states: Each run's state, or empty.
        spec: The sensor, with ``left_on``.
        history: The room.
        seed: The run's seed.
        entity_id: The sensor, which has a stream of its own.

    Returns:
        The new runs and states.
    """
    assert spec.left_on is not None
    rng = random.Random(f"lefton:{seed}:{entity_id}:{history.start.isoformat()}")
    using = history if spec.used_by is None else for_one(history, spec.used_by)
    leaves = [end for _, end in merge((p.start, p.end) for p in using.presence)]
    active = [run for run in runs if run.active]
    spans: list[Span] = []
    for at in leaves:
        # Drawn whether or not it was on, so that it doesn't shift the rest.
        forgotten = rng.random() < spec.left_on.chance
        hours = spec.left_on.hours * rng.lognormvariate(0, _SPREAD)
        if forgotten and any(r.start < at and at - _JUST_NOW <= r.end for r in active):
            spans.append((at - _JUST_NOW, at + timedelta(hours=min(hours, 72))))
    return _switched_on(runs, states, spans, spec.active_states[0])


__all__ = ["for_one", "left_on"]
