"""mmWave sensors that lose someone who sits still."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from harness.history import AreaHistory, generate
from harness.history.sensors.still import stirs_per_hour
from harness.house.loader import load_text
from harness.profiles import ProfileError
from harness.spans import complement, intersect
from harness.timeline import IN_BED, Segment

END = datetime(2026, 3, 16, tzinfo=UTC)
HOUSE = """
name: still
description: One person, a study and a bedroom.
rooms:
  study:
    purpose: working
    sensors: {mmwave: 3, motion: 1, desk: 1}
    hold: {mmwave: 5}
    SEES
  bedroom:
    purpose: sleeping
    sensors: {mmwave: 1, bed_pad: 1}
people:
  - {id: sam, name: Sam, role: home_worker, bedroom: bedroom}
"""


def _live(sees: str = "", days: int = 7, seed: int = 1) -> dict[str, AreaHistory]:
    house = load_text(HOUSE.replace("SEES", sees))
    return generate(house, days=days, time_zone="Europe/London", seed=seed, end=END)


def _on(history: AreaHistory, name: str) -> list[tuple[datetime, datetime]]:
    found = next(s for s in history.sensors if s.entity_id.endswith(name))
    return [(r.start, r.end) for r in found.runs if r.active]


def _missed(history: AreaHistory, name: str) -> list[tuple[datetime, datetime]]:
    """When someone was there and the sensor was off."""
    there = [(r.start, r.end) for r in history.occupied]
    off = complement(_on(history, name), history.start, history.end)
    return intersect(there, off)


def _hours(spans: list[tuple[datetime, datetime]]) -> float:
    return sum(((b - a) for a, b in spans), timedelta()).total_seconds() / 3600


def test_an_mmwave_loses_nobody_awake_unless_told_to() -> None:
    study = _live()["study"]
    assert _hours(_missed(study, "mmwave_1")) < 0.01


def test_the_worse_it_is_the_more_it_misses() -> None:
    study = _live("sees_still: {mmwave_1: 60, mmwave_2: 5, mmwave_3: 0}")["study"]
    there = sum(r.seconds for r in study.occupied) / 3600
    good, fair, poor = (
        _hours(_missed(study, f"mmwave_{n}")) / there for n in (1, 2, 3)
    )
    assert good < 0.05 < fair < 0.6 < poor < 1
    gaps = [(b - a).total_seconds() for a, b in _missed(study, "mmwave_2")]
    assert min(gaps) < 60
    assert max(gaps) > 600


def test_it_is_only_ever_on_for_someone_or_a_phantom() -> None:
    before, after = _live()["study"], _live("sees_still: {mmwave: 1}")["study"]
    for name in ("mmwave_1", "mmwave_2", "mmwave_3"):
        added = intersect(
            _on(after, name), complement(_on(before, name), after.start, after.end)
        )
        assert not added


def test_sensors_in_a_room_tend_to_lose_someone_together() -> None:
    study = _live("sees_still: {mmwave: 5}", days=21)["study"]
    there = sum(r.seconds for r in study.occupied) / 3600
    one, two = _missed(study, "mmwave_1"), _missed(study, "mmwave_2")
    by_chance = _hours(one) * _hours(two) / there
    assert one != two
    assert _hours(intersect(one, two)) > 1.3 * by_chance


def test_the_other_sensors_and_people_stay_as_they_were() -> None:
    before, after = _live(), _live("sees_still: {mmwave_2: 1}")
    for room, history in before.items():
        assert after[room].people == history.people
        assert after[room].occupied == history.occupied
        for was, now in zip(history.sensors, after[room].sensors, strict=True):
            assert (was.runs == now.runs) == (not was.entity_id.endswith("mmwave_2"))


def test_it_is_the_same_again_and_differs_by_seed() -> None:
    sees = "sees_still: {mmwave: 5}"
    first = _on(_live(sees)["study"], "mmwave_1")
    assert first == _on(_live(sees)["study"], "mmwave_1")
    assert first != _on(_live(sees, seed=2)["study"], "mmwave_1")


def test_a_house_without_people_has_it_too() -> None:
    house = """
name: nobody
description: A study nobody in particular uses.
rooms:
  study:
    purpose: working
    sensors: {mmwave: 1}
    sees_still: {mmwave: 1}
    occupancy: {night: 0.1, morning: 0.5, day: 0.7, evening: 0.3}
"""
    lived = generate(load_text(house), days=5, time_zone="UTC", seed=1, end=END)
    assert _hours(_missed(lived["study"], "mmwave_1")) > 1


def test_the_stiller_the_activity_the_less_someone_stirs() -> None:
    def rate(label: str, purpose: str = "social", asleep: bool = False) -> float:
        return stirs_per_hour(Segment(END, END, "x", asleep, label), purpose)

    assert (
        rate("cooking") > rate("tv") > rate("work") > rate(IN_BED)
        > rate("", asleep=True)
    )  # fmt: skip
    assert rate("", "food_prep") > rate("", "social") > rate("", "working")


@pytest.mark.parametrize(
    ("sees", "says"),
    [
        ("{motion: 5}", "only mmwave, mmwave_slow, mmwave_steady have"),
        ("{mmwave: -1}", "minutes, from 0 to 1440"),
        ("{mmwave: true}", "minutes, from 0 to 1440"),
        ("{mmwave_4: 5}", "not one of the room's sensors"),
        ("{mmwave: {from: 5, to: 1}}", "from is more than to"),
    ],
)
def test_a_wrong_setting_is_refused(sees: str, says: str) -> None:
    with pytest.raises(ProfileError, match=says):
        _ = load_text(HOUSE.replace("SEES", f"sees_still: {sees}"))
