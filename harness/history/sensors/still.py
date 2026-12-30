"""How a presence sensor loses someone who sits still.

An mmWave sees movement, down to a chest rising, but a real one often loses
someone who keeps still and only finds them again when they stir. Two things
decide when:

- **the person**: how often they stir, which goes by what they are doing. That is
  the same for every sensor in the room, so two of them tend to lose someone in
  the same quiet spell;
- **the sensor**: how long it goes on seeing someone after they last stirred,
  which is its own (``sees_still``).

Some flicker instead (``flicker``): they come on for half a minute and drop out again,
over and over, and may go blind for much longer.

One that covers part of a room (``covers``) sees whoever is in that part, and only
now and then someone walking about.

There are no published figures for either, so the numbers here are assumptions.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
import random

from ...house.channels import BED, DESK, SEATS, ChannelSpec
from ...spans import Span, intersect, merge
from ...timeline import IN_BED, Segment
from ..model import AreaHistory

#: Times an hour someone stirs enough for any presence sensor to see.
MOVING, SITTING, AT_A_DESK, LYING_AWAKE, ASLEEP = 60.0, 15.0, 10.0, 6.0, 3.0

_LABELS = {
    "work": AT_A_DESK,
    IN_BED: LYING_AWAKE,
    "bath": LYING_AWAKE,
    **dict.fromkeys(
        (
            "tv", "breakfast", "lunch", "dinner", "snack", "guests", "winding down",
            "story", "story time",
        ),
        SITTING,
    ),
    **dict.fromkeys(
        (
            "cooking", "shower", "heading out", "home", "getting ready", "bedtime",
            "bath time", "feeding the dogs",
        ),
        MOVING,
    ),
}  # fmt: skip
#: For time nothing more is said of, by what the room is for.
_PURPOSES = {
    "social": SITTING,
    "sleeping": SITTING,
    "eating": SITTING,
    "working": AT_A_DESK,
}

#: How much one stay differs from the next, and one quiet spell from the next, as
#: the spread of a log-normal: some evenings someone hardly moves.
_STAY_SPREAD = 0.6
_SEEN_SPREAD = 1.0
#: How much one spell of a sensor that flickers differs from the next, likewise.
_FLICKER_SPREAD = 0.6
#: The least a sensor sees of someone stirring.
_GLIMPSE = timedelta(seconds=2)


#: How often someone walking about, or just come in, is in the part of the room a
#: sensor covers.
_PASSING = 0.5


def spot(stay: Segment, purpose: str) -> str | None:
    """The part of the room someone is in, or ``None`` when they are all over it."""
    if stay.asleep or stay.label == IN_BED:
        return BED
    return {SITTING: SEATS, AT_A_DESK: DESK}.get(stirs_per_hour(stay, purpose))


def stirs_per_hour(stay: Segment, purpose: str) -> float:
    """How often someone stirs while doing this."""
    if stay.asleep:
        return ASLEEP
    return _LABELS.get(stay.label, _PURPOSES.get(purpose, MOVING))


def _stays(history: AreaHistory) -> Iterator[tuple[str, Segment]]:
    """Everyone's time in the room; without people, whoever it is occupied by."""
    if history.people:
        for slug, timeline in history.people.items():
            for segment in timeline:
                if segment.place == history.area.slug:
                    yield slug, segment
        return
    for run in history.occupied:
        yield "anyone", Segment(run.start, run.end, history.area.slug)


def stirrings(
    history: AreaHistory, seed: int | str
) -> Iterator[tuple[datetime, datetime, Segment]]:
    """Each time someone in the room stirs, when they next do or leave, and the stay.

    It depends on the room and the seed only, not on which sensor asks.
    """
    draws: dict[str, random.Random] = {}
    for slug, stay in _stays(history):
        rng = draws.setdefault(
            slug,
            random.Random(
                f"stirs:{seed}:{history.area.slug}:{slug}:{history.start.isoformat()}"
            ),
        )
        rate = stirs_per_hour(stay, history.area.purpose) / 3600.0
        rate *= rng.lognormvariate(0, _STAY_SPREAD)
        moment = stay.start
        while moment < stay.end:
            following = moment + timedelta(seconds=rng.expovariate(rate))
            yield moment, min(following, stay.end), stay
            moment = following


def seen(
    history: AreaHistory, spec: ChannelSpec, seed: int | str, entity_id: str
) -> list[tuple[datetime, datetime]]:
    """When a sensor sees anyone in the room.

    Args:
        history: The room, with who was in it.
        spec: The sensor. ``sees_still`` is a typical time: half the time it is
            longer, now and then much longer.
        seed: The run's seed.
        entity_id: The sensor, whose own luck it is.
    """
    rng = random.Random(f"seen:{seed}:{entity_id}:{history.start.isoformat()}")
    passing = random.Random(f"passing:{seed}:{entity_id}:{history.start.isoformat()}")
    flickers = random.Random(f"flicker:{seed}:{entity_id}:{history.start.isoformat()}")
    spans: list[Span] = []
    here_now: Segment | None = None
    on: list[Span] = []
    for stir, following, stay in stirrings(history, seed):
        if spec.flicker is not None and stay is not here_now:
            here_now = stay
            on = _on_spells(stay, spec, history.area.purpose, flickers)
        # Drawn whatever the setting, so a better sensor sees all a worse one does.
        luck = rng.lognormvariate(0, _SEEN_SPREAD)
        until = following
        if spec.sees_still is not None:
            until = min(following, stir + _GLIMPSE + _minutes(spec.sees_still * luck))
        if spec.covers:
            here = spot(stay, history.area.purpose)
            if here is None and passing.random() >= _PASSING:
                continue
            if here is not None and here not in spec.covers:
                # Somewhere else in the room: caught on the way there, or not.
                if stir != stay.start or passing.random() >= _PASSING:
                    continue
                until = min(following, stir + _GLIMPSE)
        spans += (
            [(stir, until)] if spec.flicker is None else intersect([(stir, until)], on)
        )
    return merge(spans)


def _on_spells(
    stay: Segment, spec: ChannelSpec, purpose: str, rng: random.Random
) -> list[Span]:
    """When a sensor that flickers has hold of someone, over a stay of theirs.

    The hold time is taken off, so that what it reports is on and off for as long as
    ``spec.flicker`` says; it is never on for less than its hold time.
    """
    how = spec.flicker
    if how is None or stirs_per_hour(stay, purpose) >= MOVING:
        return [(stay.start, stay.end)]

    def about(typical: float) -> float:
        return typical * rng.lognormvariate(0, _FLICKER_SPREAD)

    hold = timedelta(seconds=spec.release_seconds)
    spells: list[Span] = []
    moment = stay.start
    blind_at = moment + _minutes(about(how.every)) if how.blind else stay.end
    while moment < stay.end:
        lasts = max(_GLIMPSE, timedelta(seconds=about(how.sees)) - hold)
        spells.append((moment, min(moment + lasts, stay.end)))
        moment += lasts + hold
        if moment >= blind_at:
            moment += _minutes(about(how.blind))
            blind_at = moment + _minutes(about(how.every))
        else:
            moment += timedelta(seconds=about(how.loses))
    return spells


def _minutes(value: float) -> timedelta:
    return timedelta(minutes=min(value, 7 * 24 * 60))
