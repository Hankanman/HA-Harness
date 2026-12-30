"""How a presence sensor loses someone who sits still.

An mmWave sees movement, down to a chest rising, but a real one often loses
someone who keeps still and only finds them again when they stir. Two things
decide when:

- **the person**: how often they stir, which goes by what they are doing. That is
  the same for every sensor in the room, so two of them tend to lose someone in
  the same quiet spell;
- **the sensor**: how long it goes on seeing someone after they last stirred,
  which is its own (``sees_still``).

There are no published figures for either, so the numbers here are assumptions.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
import random

from ...spans import merge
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
#: The least a sensor sees of someone stirring.
_GLIMPSE = timedelta(seconds=2)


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
) -> Iterator[tuple[datetime, datetime]]:
    """Each time someone in the room stirs, and when they next do or leave.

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
            yield moment, min(following, stay.end)
            moment = following


def seen(
    history: AreaHistory, minutes: float, seed: int | str, entity_id: str
) -> list[tuple[datetime, datetime]]:
    """When a sensor sees anyone in the room.

    Args:
        history: The room, with who was in it.
        minutes: How long it typically goes on seeing someone who has stopped
            moving. Half the time it is longer, now and then much longer.
        seed: The run's seed.
        entity_id: The sensor, whose own luck it is.
    """
    rng = random.Random(f"seen:{seed}:{entity_id}:{history.start.isoformat()}")
    spans: list[tuple[datetime, datetime]] = []
    for stir, following in stirrings(history, seed):
        # Drawn whatever the setting, so a better sensor sees all a worse one does.
        luck = rng.lognormvariate(0, _SEEN_SPREAD)
        spans.append((stir, min(following, stir + _GLIMPSE + _minutes(minutes * luck))))
    return merge(spans)


def _minutes(value: float) -> timedelta:
    return timedelta(minutes=min(value, 7 * 24 * 60))
