"""Sensors on furniture, which see part of a stay: desks, beds, pads and seats."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable
from datetime import datetime, timedelta
import random

from ...profiles import (
    APPLIANCE_DRYER,
    APPLIANCE_HOB,
    APPLIANCE_WASHER,
    MODEL_APPLIANCE,
    MODEL_PAD,
    MODEL_SEAT,
    ChannelSpec,
)
from ...spans import merge
from ...timeline import IN_BED, LOADING, TO_DRYER, UNLOADING, bed_side
from ..model import AreaHistory, Run
from ..sensors.appliances import _cooking_spells
from ..signals import _alternating, labelled_spans

#: The shortest a seated block or a time away from it lasts.
DESK_MIN_SEATED = timedelta(minutes=2)
DESK_MIN_AWAY = timedelta(minutes=1)
#: A sensor that caught the start of a stay comes on within this long of it:
#: the first mouse move or keystroke after sitting down. Short, because a
#: room-wide sensor and the PC are on together at most real onsets; a lag of
#: minutes would make the PC look off at nearly every one.
DESK_ONSET_LAG_SECONDS = 15.0
#: One that missed it stays off at least this long, so "on within five minutes
#: of the start" is exactly the sensor having caught the onset.
DESK_MISSED_MIN = timedelta(minutes=5)


def _desk_runs(
    spec: ChannelSpec, history: AreaHistory, rng: random.Random
) -> list[Run]:
    """A PC-in-use sensor: on while seated at a desk, not for the whole stay.

    It is tied to an activity (``spec.activity``, ``"work"``): only during
    stays labelled with it, so nothing at a weekend or in the evening. In a
    stay it is on at the start with probability ``spec.onset_share``; the
    rest it misses, and its first on comes after a gap, if the stay is long
    enough. From there it alternates seated blocks (exponential, averaging
    ``mean_active_minutes``) with time off the desk, standing, fidgeting or on
    a call, sized so the on-task share of the stay is
    ``p_active_occupied``. It clears ``release_seconds`` after the person
    leaves, as a lock screen takes to.

    The room's own occupancy sensors see him throughout, which is the point:
    this one has gaps while he is still there.
    """
    stays = (
        labelled_spans(history, spec.activity, spec.used_by) if spec.activity else []
    )
    share = min(max(spec.p_active_occupied, 0.01), 0.99)
    seated_mean = spec.mean_active_minutes * 60.0
    away_mean = seated_mean * (1.0 - share) / share
    release = timedelta(seconds=spec.release_seconds)
    detected: list[tuple[datetime, datetime]] = []
    for a, b in stays:
        if rng.random() < spec.onset_share:
            moment = a + timedelta(seconds=rng.uniform(0, DESK_ONSET_LAG_SECONDS))
        else:
            moment = (
                a
                + DESK_MISSED_MIN
                + timedelta(seconds=rng.expovariate(1.0 / away_mean))
            )
        while moment < b:
            seated = max(
                DESK_MIN_SEATED, timedelta(seconds=rng.expovariate(1.0 / seated_mean))
            )
            off = moment + seated
            if off >= b:
                detected.append((moment, b + release))
                break
            detected.append((moment, off))
            moment = off + max(
                DESK_MIN_AWAY, timedelta(seconds=rng.expovariate(1.0 / away_mean))
            )
    return _alternating(detected, history.start, history.end)


def _in_bed_counter(history: AreaHistory) -> Callable[[datetime], int] | None:
    """How many people are lying in bed awake in this area at a moment.

    ``None`` when nobody ever is (a household that doesn't give anyone a
    ``bed_screen_minutes``), so the sensors that use it behave exactly as
    they did before.
    """
    lists = []
    for timeline in history.people.values():
        spans = sorted(
            (s.start, s.end)
            for s in timeline
            if s.place == history.area.slug and s.label == IN_BED
        )
        if spans:
            lists.append((spans, [a for a, _ in spans]))
    if not lists:
        return None

    def count(moment: datetime) -> int:
        total = 0
        for spans, starts in lists:
            i = bisect_right(starts, moment) - 1
            if i >= 0 and moment < spans[i][1]:
                total += 1
        return total

    return count


def _bed_spans(history: AreaHistory, side: int) -> list[tuple[datetime, datetime]]:
    """When the person who sleeps on one side of the bed was in it.

    Asleep or lying awake (``IN_BED``), merged, so a night is one stretch
    broken only by a trip to the loo.
    """
    if history.residents is None:
        return []
    spans: list[tuple[datetime, datetime]] = []
    for slug, timeline in history.people.items():
        if bed_side(history.residents, slug, history.area.slug) != side:
            continue
        spans += [
            (s.start, s.end)
            for s in timeline
            if s.place == history.area.slug and (s.asleep or s.label == IN_BED)
        ]
    return merge(spans)


def _pad_runs(
    spec: ChannelSpec, history: AreaHistory, rng: random.Random, index: int
) -> list[Run]:
    """A pressure pad under one side of the bed: on while its sleeper is in it.

    Index 1 is the left side, 2 the right, and each is on only while the
    person who sleeps on that side is in bed, asleep or lying awake: a
    partner on nights leaves their side off while the other's is on, and a
    child climbing in presses neither. It notices someone settling after a
    few seconds, clears ``release_seconds`` after they get up, and now and
    then loses a sleeper who turns over (``sleeper_dropouts_per_hour``), for
    a minute or few.

    The room's PIR sees almost none of this, and its mmWave all of it.
    """
    release = timedelta(seconds=spec.release_seconds)
    dropout_rate = spec.sleeper_dropouts_per_hour / 3600.0
    detected: list[tuple[datetime, datetime]] = []
    for a, b in _bed_spans(history, index):
        moment = a + timedelta(seconds=rng.uniform(5, 60))
        if moment >= b:
            continue
        if dropout_rate > 0:
            drop = moment + timedelta(seconds=rng.expovariate(dropout_rate))
            while drop < b:
                detected.append((moment, drop))
                moment = drop + timedelta(seconds=rng.uniform(60, 300))
                drop = moment + timedelta(seconds=rng.expovariate(dropout_rate))
        if moment < b:
            detected.append((moment, b + release))
    return _alternating(detected, history.start, history.end)


def _seat_runs(
    spec: ChannelSpec, history: AreaHistory, rng: random.Random
) -> tuple[list[Run], list[tuple[datetime, datetime]]]:
    """A pressure sensor on a seat: on for a while at a time, part of a stay.

    Someone awake in the room for at least ``min_stay_minutes`` sits down in
    a ``use_share`` of such stays. While they are there it is on in bursts of
    about ``mean_active_minutes`` (they sit, get up, sit again, lean away),
    adding up to ``p_active_occupied`` of the stay, and it clears
    ``release_seconds`` after the weight goes. Whoever is in the room counts,
    awake together or not, and a pet does not; if the seat is someone's
    (``used_by``), only they do.

    Returns:
        Its runs, and the stays it was used in.
    """
    release = timedelta(seconds=spec.release_seconds)
    share = spec.p_active_occupied
    mean_on = spec.mean_active_minutes
    mean_off = mean_on * (1.0 - share) / share
    min_stay = timedelta(minutes=spec.min_stay_minutes)
    if spec.used_by is None:
        awake = merge((p.start, p.end) for p in history.presence if p.awake > 0)
    else:
        awake = merge(
            (s.start, s.end)
            for s in history.people.get(spec.used_by, ())
            if s.place == history.area.slug and not s.asleep and s.label != IN_BED
        )
    used: list[tuple[datetime, datetime]] = []
    detected: list[tuple[datetime, datetime]] = []
    for a, b in awake:
        if b - a < min_stay or rng.random() >= spec.use_share:
            continue
        used.append((a, b))
        moment = a + timedelta(seconds=rng.uniform(5, 40))
        while moment < b:
            burst = timedelta(minutes=max(0.25, rng.expovariate(1.0 / mean_on)))
            detected.append((moment, min(moment + burst, b)))
            moment += burst + timedelta(minutes=rng.expovariate(1.0 / mean_off))
    runs = _alternating(
        [(a, b + release) for a, b in detected], history.start, history.end
    )
    return runs, used


def _activities(
    spec: ChannelSpec, history: AreaHistory, index: int, entity_id: str
) -> dict[str, list[tuple[datetime, datetime]]]:
    """The activity spans a partial-coverage sensor's truth is written as.

    A pad gives each side's time in bed (``in_bed_left``, ``in_bed_right``)
    and when anyone was lying awake (``in_bed_awake``), the evenings a PIR
    can't see. A hob gives when the cook was in the kitchen (``cooking``)
    and each dinner's whole spell, steps out included (``cooking_spell``). A
    washer or dryer gives when someone was in the room with it
    (``laundry``), which is not when it was running.
    A seat gives the stays it was used in (``on_sofa``, ``in_chair``,
    ``on_toilet``). Anything else with an ``activity`` is tied to one label
    (a desk's ``work``), and nothing else has any.
    """
    if spec.model == MODEL_SEAT:
        used = next(s.used for s in history.sensors if s.entity_id == entity_id)
        assert spec.activity is not None
        return {spec.activity: used}
    if spec.model == MODEL_PAD:
        side = "left" if index == 1 else "right"
        return {
            f"in_bed_{side}": _bed_spans(history, index),
            "in_bed_awake": labelled_spans(history, IN_BED),
        }
    if spec.model == MODEL_APPLIANCE:
        kinds = history.area.appliances
        kind = kinds[index - 1] if index <= len(kinds) else None
        if kind == APPLIANCE_HOB:
            return {
                "cooking": labelled_spans(history, "cooking"),
                "cooking_spell": _cooking_spells(history),
            }
        if kind in (APPLIANCE_WASHER, APPLIANCE_DRYER):
            return {
                "laundry": merge(
                    span
                    for label in (
                        LOADING,
                        TO_DRYER,
                        UNLOADING,
                    )
                    for span in labelled_spans(history, label)
                )
            }
        return {}
    if spec.activity is None:
        return {}
    return {spec.activity: labelled_spans(history, spec.activity)}
