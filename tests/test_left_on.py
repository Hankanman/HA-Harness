"""Computers, TVs and consoles left on, whose they are, and sensors that rarely stick."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import yaml

from harness.history import AreaHistory, generate
from harness.house.loader import load_text
from harness.profiles import ProfileError
from harness.spans import Span, complement, intersect
from harness.varied import invent

END = datetime(2026, 3, 16, tzinfo=UTC)
HOUSE = """
name: two
description: Two people and one den.
rooms:
  den:
    purpose: social
    sensors: {motion: 1, desk: 1, media: 1, appliance: 2, co2: 1}
    appliances: [screen, lamp]
    MORE
  bedroom:
    purpose: sleeping
    sensors: {motion: 1}
people:
  - id: sam
    name: Sam
    bedroom: bedroom
    routine:
      - {wake: "7:00", bed: "22:30"}
      - stays:
          - {room: den, label: work, from: "8:00", until: "11:00"}
          - {room: den, label: tv, from: "18:00", until: "20:00"}
  - id: alex
    name: Alex
    bedroom: bedroom
    routine:
      - {wake: "7:00", bed: "22:30"}
      - stays:
          - {room: den, label: tv, from: "13:00", until: "15:00"}
"""


def _live(more: str = "", days: int = 20) -> AreaHistory:
    house = load_text(HOUSE.replace("MORE", more), thorough=False)
    return generate(house, days=days, time_zone="UTC", seed=1, end=END)["den"]


def _on(room: AreaHistory, name: str) -> list[Span]:
    found = next(s for s in room.sensors if s.entity_id.endswith(name))
    return [(r.start, r.end) for r in found.runs if r.active]


def _hours(spans: list[Span]) -> float:
    return sum((b - a for a, b in spans), timedelta()).total_seconds() / 3600


def _alone(room: AreaHistory, name: str) -> float:
    """Hours it was on in an empty room."""
    there = [(r.start, r.end) for r in room.occupied]
    return _hours(intersect(_on(room, name), complement(there, room.start, room.end)))


@pytest.mark.parametrize("name", ["desk_1", "media_1", "appliance_1"])
def test_it_is_left_on_in_an_empty_room(name: str) -> None:
    before = _live()
    after = _live(f"left_on: {{{name}: {{chance: 0.5, hours: 2}}}}")
    assert _alone(after, name) > _alone(before, name) + 8
    # It is still on whenever it was.
    was = _on(before, name)
    assert intersect(was, _on(after, name)) == was
    sensor = next(s for s in after.sensors if s.entity_id.endswith(name))
    if sensor.states:
        assert len(sensor.states) == len(sensor.runs)
        assert all(
            (s in ("playing", "paused")) == r.active
            for s, r in zip(sensor.states, sensor.runs, strict=True)
        )


def test_a_room_nobody_goes_into() -> None:
    empty = "\n  attic:\n    purpose: utility\n    sensors: {media: 1}\n    MORE"
    more = "left_on: {media_1: {chance: 1, hours: 2}}"
    text = HOUSE.replace("    MORE", empty.replace("MORE", more))
    rooms = generate(
        load_text(text, thorough=False), days=5, time_zone="UTC", seed=1, end=END
    )
    assert not rooms["attic"].occupied
    assert not _on(rooms["attic"], "media_1")


def test_never_is_never() -> None:
    before, after = _live(), _live("left_on: {desk_1: {chance: 0, hours: 2}}")
    assert _on(before, "desk_1") == _on(after, "desk_1")


@pytest.mark.parametrize("name", ["media_1", "appliance_1"])
def test_one_person_s_is_off_for_everyone_else(name: str) -> None:
    room = _live(f"used_by: {{{name}: alex}}")

    def during(who: str) -> float:
        stays = [
            (s.start, s.end) for s in room.people[who] if s.label in ("tv", "work")
        ]
        return _hours(intersect(_on(room, name), stays))

    assert during("alex") > 5
    assert during("sam") < 2


def test_everything_else_stays_as_it_was() -> None:
    before = _live()
    after = _live(
        "used_by: {media_1: sam, appliance_1: alex}\n"
        "    left_on: {desk_1: {chance: 0.5, hours: 2}}"
    )
    assert after.occupied == before.occupied
    for was, now in zip(before.sensors, after.sensors, strict=True):
        ours = was.entity_id.endswith(("media_1", "appliance_1", "desk_1"))
        assert ((was.runs, was.samples) != (now.runs, now.samples)) == ours


def test_it_sticks_rarely() -> None:
    def stuck(kind: str) -> int:
        room = _live(f"faults: [{{sensor: motion, kind: {kind}}}]", days=120)
        return sum(b - a > timedelta(hours=1) for a, b in _on(room, "motion_1"))

    assert 1 <= stuck("sticks_rarely") <= 14
    assert stuck("stuck") > 25


@pytest.mark.parametrize(
    ("more", "says"),
    [
        ("left_on: {motion_1: {chance: 0.1, hours: 1}}", "is left on"),
        ("left_on: {appliance_2: {chance: 0.1, hours: 1}}", "is left on"),
        ("left_on: {desk_1: {chance: 2, hours: 1}}", "from 0 to 1"),
        ("left_on: {desk_1: {chance: 0.1, hours: 25}}", "from 0 to 24"),
        ("left_on: {desk_1: {chance: 0.1}}", "hours"),
        ("used_by: {appliance_2: sam}", "can be someone's"),
    ],
)
def test_mistakes_are_explained(more: str, says: str) -> None:
    with pytest.raises(ProfileError, match=says):
        load_text(HOUSE.replace("MORE", more), thorough=False)


def test_lifelike_homes_have_all_of_these() -> None:
    left = consoles = sticks = 0
    for seed in range(150):
        text = invent(seed, "lifelike")
        _ = load_text(text, thorough=False)
        for room in yaml.safe_load(text)["rooms"].values():
            left += len(room.get("left_on", {}))
            consoles += "appliance_1" in room.get("used_by", {})
            sticks += any(f["kind"] == "sticks_rarely" for f in room.get("faults", []))
    assert left > 60
    assert 10 < consoles < 60
    assert sticks > 10
