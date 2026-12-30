"""PIRs and mmWaves that see into the next room."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import yaml

from harness.history import AreaHistory, generate
from harness.house.loader import load_text
from harness.profiles import ProfileError
from harness.spans import Span, intersect
from harness.varied import invent

END = datetime(2026, 3, 16, tzinfo=UTC)
HOUSE = """
name: one
description: One person in an open-plan kitchen and dining room.
rooms:
  kitchen:
    purpose: food_prep
    sensors: {motion: 1, mmwave_steady: 1, mmwave: 1, temperature: 1}
    hold: {mmwave_steady: 5}
    MORE
  dining_room:
    purpose: eating
    sensors: {mmwave_steady: 1, motion: 1}
  bedroom:
    purpose: sleeping
    sensors: {motion: 1}
layout:
  doors: [[kitchen, dining_room], [kitchen, bedroom], [kitchen, porch], [kitchen, elsewhere]]
  unsensored: [porch]
  places: {hallway: kitchen}
PEOPLE
"""
PEOPLE = """
people:
  - id: sam
    name: Sam
    bedroom: bedroom
    routine:
      - {wake: "7:00", bed: "22:30"}
      - stays:
          - {room: kitchen, label: cooking, from: "8:00", until: "11:00"}
          - {room: dining_room, label: lunch, from: "12:00", until: "15:00"}
          - {room: porch, label: boots, from: "16:00", until: "18:00"}
"""


def _live(more: str = "") -> dict[str, AreaHistory]:
    text = HOUSE.replace("MORE", more).replace("PEOPLE", PEOPLE)
    house = load_text(text, thorough=False)
    return generate(house, days=7, time_zone="UTC", seed=1, end=END)


def _on(room: AreaHistory, name: str) -> list[Span]:
    found = next(s for s in room.sensors if s.entity_id.endswith(name))
    return [(r.start, r.end) for r in found.runs if r.active]


def _share(on: list[Span], rooms: dict[str, AreaHistory], place: str) -> float:
    stays = [
        (s.start, s.end)
        for s in rooms["kitchen"].people["sam"]
        if s.place == place and s.label in ("cooking", "lunch", "boots")
    ]

    def total(spans: list[Span]) -> timedelta:
        return sum((b - a for a, b in spans), timedelta())

    return total(intersect(stays, on)) / total(stays)


@pytest.mark.parametrize("place", ["dining_room", "porch"])
def test_it_sees_the_other_room_as_well(place: str) -> None:
    before = _live()
    after = _live(f"sees_into: {{mmwave_steady_1: [{place}], motion_1: [{place}]}}")
    for name, most in (("mmwave_steady_1", 0.95), ("motion_1", 0.1)):
        was, now = (_on(rooms["kitchen"], name) for rooms in (before, after))
        assert _share(was, before, place) < 0.05
        assert _share(now, after, place) > most
        assert _share(now, after, "kitchen") >= _share(was, before, "kitchen") - 0.05


def test_everyone_else_and_the_truth_stay_the_same() -> None:
    before = _live()
    after = _live("sees_into: {mmwave_1: [dining_room], motion_1: [dining_room]}")
    for slug, room in before.items():
        assert after[slug].occupied == room.occupied
        assert after[slug].people == room.people
        for was, now in zip(room.sensors, after[slug].sensors, strict=True):
            ours = was.entity_id.endswith(("kitchen_mmwave_1", "kitchen_motion_1"))
            assert ((was.runs, was.samples) != (now.runs, now.samples)) == ours


def test_a_pir_still_has_its_hold_time() -> None:
    room = _live("sees_into: {motion_1: [dining_room]}")["kitchen"]
    assert max(b - a for a, b in _on(room, "motion_1")) <= timedelta(seconds=45)


@pytest.mark.parametrize(
    ("more", "says"),
    [
        ("{temperature_1: [porch]}", "only a PIR or an mmWave"),
        ("{motion_1: [kitchen]}", "its own room already"),
        ("{motion_1: [attic]}", "no room 'attic'"),
        ("{motion_1: []}", "each once"),
        ("{motion_1: [porch, porch]}", "each once"),
        ("{motion_1: elsewhere}", "a list of room names"),
    ],
)
def test_mistakes_are_explained(more: str, says: str) -> None:
    text = HOUSE.replace("MORE", f"sees_into: {more}").replace("PEOPLE", PEOPLE)
    with pytest.raises(ProfileError, match=says):
        load_text(text, thorough=False)


def test_some_lifelike_sensors_do() -> None:
    houses = 0
    for seed in range(150):
        text = invent(seed, "lifelike")
        _ = load_text(text, thorough=False)
        house = yaml.safe_load(text)
        doors = {frozenset(pair) for pair in house["layout"]["doors"]}
        seen = [
            {slug, other}
            for slug, room in house["rooms"].items()
            for others in room.get("sees_into", {}).values()
            for other in others
        ]
        assert all(frozenset(pair) in doors for pair in seen)
        houses += bool(seen)
    assert 10 < houses < 75
