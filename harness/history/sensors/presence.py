"""Motion and mmWave sensors."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
import random

from ...profiles import ChannelSpec
from ..model import AreaHistory, Run
from ..sensors.furniture import _in_bed_counter
from ..signals import _alternating, _presence_at, _walk
from . import still

#: How often a PIR catches the cat walking into its room, how often it
#: triggers while the cat prowls, and how often an mmWave sees it at all.
PET_PIR_CHANCE = 0.6
#: How long after someone walks in a PIR reports them.
PIR_ENTRY_LATENCY_SECONDS = (0.5, 3.0)
PET_TRIGGERS_PER_SECOND = 0.5 / 60.0
PET_MMWAVE_CHANCE = 0.3


def _pir_runs(
    spec: ChannelSpec,
    history: AreaHistory,
    rng: random.Random,
    seed: int | str,
    entity_id: str,
) -> list[Run]:
    """A PIR: fixed-length detections while someone moves, blind between.

    People in a room alternate between moving about and sitting still
    (a chain over "someone is moving", busier with more people awake,
    nearly still with only sleepers). While someone moves, the PIR is
    triggered at random, at ``trigger_rate`` per minute per person awake.
    Like most Zigbee PIRs, a trigger holds it on for ``hold_seconds``,
    then it is blind for ``blind_seconds`` before it can fire again. So its
    "on" stretches are short and all alike, which is how the integration
    tells a PIR from a presence sensor, and it goes quiet while someone
    sits still: the gap the motion timeout bridges.

    One that ``retriggers`` holds on again at each trigger instead, and so for
    minutes while someone is busy.

    With a household, it also fires as someone walks in.

    One that ``sees_into`` other rooms is triggered by who is in them too.
    """
    triggers = _pir_triggers(spec, history, rng)
    for other, own in _others(spec, history, seed, entity_id):
        triggers += _pir_triggers(replace(spec, p_active_empty=0.0), other, own)
    triggers.sort()

    hold = timedelta(seconds=spec.hold_seconds)
    if spec.retriggers:
        spans = [(moment, moment + hold) for moment in triggers]
        return _alternating(spans, history.start, history.end)
    blind = timedelta(seconds=spec.blind_seconds)
    detections: list[tuple[datetime, datetime]] = []
    ready = history.start
    for moment in triggers:
        if moment < ready:
            continue
        detections.append((moment, moment + hold))
        ready = moment + hold + blind
    return _alternating(detections, history.start, history.end)


def _others(
    spec: ChannelSpec, history: AreaHistory, seed: int | str, entity_id: str
) -> Iterator[tuple[AreaHistory, random.Random]]:
    """The other rooms a sensor sees into, each with a stream of its own."""
    for slug in spec.sees_into:
        yield (
            history.beside[slug],
            random.Random(
                f"into:{seed}:{entity_id}:{slug}:{history.start.isoformat()}"
            ),
        )


def _pir_triggers(
    spec: ChannelSpec, history: AreaHistory, rng: random.Random
) -> list[datetime]:
    """Each time a PIR sees something move in a room, in no order."""
    head_count = _presence_at(history.presence)
    # Someone lying in bed awake on a tablet barely moves: to a PIR they are as
    # still as a sleeper. (None unless a household has people do this.)
    in_bed = _in_bed_counter(history)

    def moving(moment: datetime) -> float:
        awake, asleep = head_count(moment)
        if in_bed is not None:
            still = min(in_bed(moment), awake)
            awake, asleep = awake - still, asleep + still
        return spec.p_active(awake, asleep)

    bouts = _walk(history.start, history.end, moving, spec.mean_active_minutes, rng)
    awake_at = _presence_at(history.presence)
    triggers: list[datetime] = []
    for bout in bouts:
        if not bout.active:
            continue
        awake, _ = awake_at(bout.start)
        if in_bed is not None:
            awake -= min(in_bed(bout.start), awake)
        per_second = spec.trigger_rate * max(1, awake) / 60.0
        moment = bout.start + timedelta(seconds=rng.expovariate(per_second))
        while moment < bout.end:
            triggers.append(moment)
            moment += timedelta(seconds=rng.expovariate(per_second))
    # Walking in: caught a moment later, not on the step through the door
    # (the person has to cross the PIR's zones, and Zigbee reports lag).
    triggers += [
        moment + timedelta(seconds=rng.uniform(*PIR_ENTRY_LATENCY_SECONDS))
        for moment in history.entries
        if rng.random() < spec.pulse_probability
    ]
    # The cat: caught walking in (most PIRs aren't pet-immune) and while it
    # prowls, not while it naps.
    for stay in history.pet:
        if stay.asleep:
            continue
        if rng.random() < PET_PIR_CHANCE:
            triggers.append(stay.start)
        moment = stay.start + timedelta(
            seconds=rng.expovariate(PET_TRIGGERS_PER_SECOND)
        )
        while moment < stay.end:
            triggers.append(moment)
            moment += timedelta(seconds=rng.expovariate(PET_TRIGGERS_PER_SECOND))
    return triggers


def _mmwave_runs(
    spec: ChannelSpec,
    history: AreaHistory,
    rng: random.Random,
    seed: int | str,
    entity_id: str,
) -> list[Run]:
    """An mmWave presence sensor: on while anyone is there, asleep or not.

    It sees people sitting still and, at 60 GHz, sleepers breathing, so it
    holds "on" for as long as someone is in the room, and clears
    ``release_seconds`` after they go (its "unoccupied delay"). Its flaws
    are real ones: brief phantom detections in an empty room (a fan, a
    curtain, a radiator), ``phantoms_per_hour``, and dropouts on a very still
    sleeper, ``sleeper_dropouts_per_hour``, which a long release delay
    hides.

    One that ``sees_into`` other rooms is on for anyone in them as well.

    One with ``sees_still`` set also loses people who are awake, and one with
    ``covers`` doesn't see all of the room (``still``), which takes the place of the dropouts on a sleeper.
    """
    detected: list[tuple[datetime, datetime]] = []
    dropout_rate = spec.sleeper_dropouts_per_hour / 3600.0
    for stretch in history.presence:
        if stretch.awake > 0 or dropout_rate <= 0:
            detected.append((stretch.start, stretch.end))
            continue
        moment = stretch.start
        drop = moment + timedelta(seconds=rng.expovariate(dropout_rate))
        while drop < stretch.end:
            detected.append((moment, drop))
            moment = drop + timedelta(seconds=rng.uniform(60, 300))
            drop = moment + timedelta(seconds=rng.expovariate(dropout_rate))
        if moment < stretch.end:
            detected.append((moment, stretch.end))

    seen = len(detected)

    # A cat is a small target: some stays it's seen, most it isn't.
    detected += [
        (stay.start, stay.end)
        for stay in history.pet
        if rng.random() < PET_MMWAVE_CHANCE
    ]

    phantom_rate = spec.phantoms_per_hour / 3600.0
    if phantom_rate > 0:
        gaps: list[tuple[datetime, datetime]] = []
        moment = history.start
        for run in history.occupied:
            if run.start > moment:
                gaps.append((moment, run.start))
            moment = max(moment, run.end)
        if moment < history.end:
            gaps.append((moment, history.end))
        for a, b in gaps:
            moment = a + timedelta(seconds=rng.expovariate(phantom_rate))
            while moment < b:
                detected.append(
                    (moment, moment + timedelta(seconds=rng.uniform(5, 40)))
                )
                moment += timedelta(seconds=rng.expovariate(phantom_rate))

    if spec.sees_still is not None or spec.covers or spec.flicker is not None:
        # In place of what it saw of people, once that is drawn: the room's other
        # sensors use the same stream, so they stay as they were.
        detected[:seen] = still.seen(history, spec, seed, entity_id)

    release = timedelta(seconds=spec.release_seconds)
    held = [(a, b + release) for a, b in detected]
    there = replace(spec, sees_into=(), covers=(), phantoms_per_hour=0.0)
    for other, own in _others(spec, history, seed, entity_id):
        runs = _mmwave_runs(there, other, own, seed, entity_id)
        held += [(run.start, run.end) for run in runs if run.active]
    return _alternating(held, history.start, history.end)
