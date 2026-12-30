"""mmWave sensors that come and go while someone sits still."""

from __future__ import annotations

from datetime import UTC, datetime
from statistics import median

import pytest
import yaml

from harness.history import AreaHistory, generate
from harness.house.loader import load_text
from harness.profiles import ProfileError
from harness.spans import Span, complement, intersect
from harness.varied import invent

END = datetime(2026, 3, 16, tzinfo=UTC)
HOUSE = """
name: one
description: One person at a desk, who cooks.
rooms:
  study:
    purpose: working
    sensors: {mmwave: 2, motion: 1, desk: 1, co2: 1}
    hold: {mmwave: 5}
    MORE
  kitchen:
    purpose: food_prep
    sensors: {mmwave_steady: 1}
    hold: {mmwave_steady: 5}
    flickers: {mmwave_steady_1: {sees: 30, loses: 20}}
people:
  - id: sam
    name: Sam
    bedroom: study
    routine:
      - {wake: "7:00", bed: "22:30"}
      - stays:
          - {room: study, label: work, from: "8:00", until: "16:00"}
          - {room: kitchen, label: cooking, from: "17:00", until: "18:00"}
"""


def _live(more: str = "") -> dict[str, AreaHistory]:
    house = load_text(HOUSE.replace("MORE", more), thorough=False)
    return generate(house, days=10, time_zone="UTC", seed=1, end=END)


def _spells(
    rooms: dict[str, AreaHistory], name: str, label: str
) -> tuple[list[float], list[float]]:
    """How long a sensor was on and off for while Sam did something, in seconds."""
    room = next(
        r for r in rooms.values() if any(name in s.entity_id for s in r.sensors)
    )
    sensor = next(s for s in room.sensors if s.entity_id.endswith(name))
    on: list[Span] = [(r.start, r.end) for r in sensor.runs if r.active]
    stays = [(s.start, s.end) for s in room.people["sam"] if s.label == label]

    def lengths(spans: list[Span]) -> list[float]:
        return [(b - a).total_seconds() for a, b in intersect(stays, spans)]

    return lengths(on), lengths(complement(on, room.start, room.end))


def test_it_comes_and_goes_as_told() -> None:
    rooms = _live("flickers: {mmwave_1: {sees: 30, loses: 20}}")
    on, off = _spells(rooms, "mmwave_1", "work")
    assert 25 < median(on) < 35
    assert 16 < median(off) < 24
    assert 0.52 < sum(on) / (sum(on) + sum(off)) < 0.68
    assert max(off) < 400


def test_one_that_goes_blind_too() -> None:
    rooms = _live("flickers: {mmwave_1: {sees: 30, loses: 20, blind: 35, every: 10}}")
    on, off = _spells(rooms, "mmwave_1", "work")
    assert 25 < median(on) < 35
    long = [s / 60 for s in off if s > 600]
    assert len(long) > 40
    assert 25 < median(long) < 50
    assert 0.05 < sum(on) / (sum(on) + sum(off)) < 0.3


def test_it_sees_someone_who_is_up_and_about() -> None:
    _, off = _spells(_live(), "mmwave_steady_1", "cooking")
    assert sum(off) < 60


def test_it_is_never_on_when_a_steady_one_is_off_and_leaves_the_rest() -> None:
    before, after = _live(), _live("flickers: {mmwave_2: {sees: 30, loses: 20}}")
    for slug, room in before.items():
        assert after[slug].people == room.people
        for was, now in zip(room.sensors, after[slug].sensors, strict=True):
            if not was.entity_id.endswith("study_mmwave_2"):
                assert (was.runs, was.samples) == (now.runs, now.samples)
                continue
            # By day: a steady one has dropouts of its own on a sleeper.
            day = [(s.start, s.end) for s in room.people["sam"] if s.label == "work"]
            steady, flickering = (
                intersect(day, [(r.start, r.end) for r in sensor.runs if r.active])
                for sensor in (was, now)
            )
            assert intersect(steady, flickering) == flickering
            assert steady != flickering


@pytest.mark.parametrize(
    ("more", "says"),
    [
        ("{motion_1: {sees: 30, loses: 20}}", "only an mmWave flickers"),
        ("{mmwave_1: {sees: 30}}", "loses"),
        ("{mmwave_1: {sees: 0, loses: 20}}", "seconds, from 1 to 3600"),
        ("{mmwave_1: {sees: 30, loses: true}}", "seconds, from 1 to 3600"),
        ("{mmwave_1: {sees: 30, loses: 20, blind: 5}}", "blind and every go together"),
        ("{mmwave_3: {sees: 30, loses: 20}}", "not one of the room's sensors"),
    ],
)
def test_mistakes_are_explained(more: str, says: str) -> None:
    with pytest.raises(ProfileError, match=says):
        load_text(HOUSE.replace("MORE", f"flickers: {more}"))


def test_some_lifelike_sensors_flicker() -> None:
    each: list[bool] = []
    for seed in range(150):
        text = invent(seed, "lifelike")
        _ = load_text(text, thorough=False)
        for room in yaml.safe_load(text)["rooms"].values():
            flickers = room.get("flickers", {})
            assert not flickers.keys() & room.get("sees_still", {}).keys()
            assert all(room["hold"][name] <= 10 for name in flickers)
            each += [True] * len(flickers) + [False] * len(room.get("sees_still", {}))
    assert 0.1 < sum(each) / len(each) < 0.3
