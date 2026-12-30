"""What people do to a room while they stay in it, and where its doors lead."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any

import pytest
import yaml

from harness.history import AreaHistory, generate
from harness.house.loader import load_text
from harness.profiles import ProfileError
from harness.spans import Span
from harness.varied import invent

END = datetime(2026, 3, 16, tzinfo=UTC)
HOUSE = """
name: one
description: One person, whose kitchen has a door to the garden.
rooms:
  hall:
    purpose: passageway
    entrance: true
    sensors: {door: 2}
    HALL
  kitchen:
    purpose: food_prep
    sensors: {door: 2, button: 1, appliance: 3, motion: 1, window: 1, co2: 1}
    appliances: [kettle, lamp, oven]
    KITCHEN
  lounge:
    purpose: social
    sensors: {motion: 1}
layout:
  doors: [[hall, elsewhere], [hall, kitchen], [hall, lounge], [kitchen, lounge], [kitchen, elsewhere]]
  places: {hallway: hall, living_room: lounge}
PEOPLE
"""
PEOPLE = """
people:
  - id: sam
    name: Sam
    bedroom: lounge
    routine:
      - {wake: "7:00", bed: "22:30"}
      - out:
          - {label: shop, from: "14:00", until: "17:00"}
      - stays:
          - {room: kitchen, label: breakfast, from: "7:30", until: "9:00"}
          - {room: lounge, label: tv, from: "9:00", until: "12:00"}
          - {room: kitchen, label: lunch, from: "12:00", until: "14:00"}
          - {room: kitchen, label: dinner, from: "17:00", until: "21:00"}
"""


def _house(kitchen: str = "", hall: str = "", people: str = PEOPLE) -> str:
    text = HOUSE.replace("KITCHEN", kitchen).replace("HALL", hall)
    return text.replace("PEOPLE", people)


def _live(kitchen: str = "") -> dict[str, AreaHistory]:
    return generate(
        load_text(_house(kitchen), thorough=False),
        days=20,
        time_zone="UTC",
        seed=1,
        end=END,
    )


def _on(room: AreaHistory, name: str) -> list[Span]:
    found = next(s for s in room.sensors if s.entity_id.endswith(name))
    return [(r.start, r.end) for r in found.runs if r.active]


def _changes(room: AreaHistory, name: str) -> list[datetime]:
    return [t for span in _on(room, name) for t in span if room.start < t < room.end]


def _settled(room: AreaHistory, moment: datetime) -> bool:
    """Someone was there a minute before and is a minute after."""
    minute = timedelta(seconds=59)
    return any(
        r.start <= moment - minute and moment + minute <= r.end for r in room.occupied
    )


@pytest.mark.parametrize("name", ["button_1", "door_1", "appliance_2"])
def test_things_are_used_by_people_who_stay(name: str) -> None:
    kind = name if name == "appliance_2" else name.removesuffix("_1")
    before = _live()["kitchen"]
    after = _live(f"mid_stay: {{{kind}: 2}}")["kitchen"]
    was = {m for m in _changes(before, name) if _settled(before, m)}
    now = {m for m in _changes(after, name) if _settled(after, m)}
    assert len(now) > len(was) + 40


def test_windows_are_moved_by_someone_there() -> None:
    def alone(room: AreaHistory) -> tuple[int, int]:
        """How many changes there are, and how many with nobody there."""
        changes = _changes(room, "window_1")
        return len(changes), sum(
            not any(r.start <= at <= r.end for r in room.occupied) for at in changes
        )

    count, empty = alone(_live()["kitchen"])
    assert empty > count / 3
    room = _live("mid_stay: {window: 0.3}")["kitchen"]
    count, empty = alone(room)
    assert count > 20
    assert empty == 0
    # Some are left open when they go.
    left = [r.end for r in room.occupied if r.end < room.end]
    assert any(a < at < b for a, b in _on(room, "window_1") for at in left)


def test_a_window_changes_nothing_but_the_air() -> None:
    before, after = _live()["kitchen"], _live("mid_stay: {window: 0.3}")["kitchen"]
    assert after.occupied == before.occupied
    for was, now in zip(before.sensors, after.sensors, strict=True):
        ours = was.entity_id.endswith(("window_1", "co2_1"))
        assert ((was.runs, was.samples) != (now.runs, now.samples)) == ours


def test_nobody_uses_anything_in_an_empty_room() -> None:
    room = _live("mid_stay: {button: 5, appliance_1: 5}")["kitchen"]
    pressed = [a for a, _ in _on(room, "button_1")]
    assert pressed
    assert all(any(r.start <= at < r.end for r in room.occupied) for at in pressed)
    longest = max(b - a for a, b in _on(room, "appliance_1"))
    assert longest < timedelta(minutes=12)


def test_a_lamp_switched_off_for_good_does_not_come_on_as_they_leave() -> None:
    room = _live("mid_stay: {appliance_2: 1}")["kitchen"]
    left = [r.end for r in room.occupied if r.end < room.end]
    back = {r.start for r in room.occupied}
    assert not [
        a
        for a, _ in _on(room, "appliance_2")
        if a not in back
        and any(timedelta(0) <= a - end < timedelta(minutes=5) for end in left)
    ]


def test_a_back_door_is_not_the_way_in() -> None:
    before = _live()["kitchen"]
    room = _live("leads_to: {door_2: elsewhere}")["kitchen"]
    arrivals = room.entries
    assert arrivals

    def opened(history: AreaHistory) -> int:
        return sum(at in arrivals for at, _ in _on(history, "door_2"))

    # The other, that anyone walking in opens when it is shut, is the harness's own.
    assert opened(room) == 0
    spans = _on(room, "door_2")
    assert spans
    assert all(_settled(room, a) for a, _ in spans)
    assert sum((b - a for a, b in spans), timedelta()) < timedelta(hours=8)
    assert _on(before, "door_1") == _on(room, "door_1")


def test_a_door_opens_for_those_going_that_way() -> None:
    def opened(other: str) -> set[datetime]:
        room = _live(f"leads_to: {{door_1: {other}}}")
        return {a for a, _ in _on(room["kitchen"], "door_1")}

    people = _live()["kitchen"].people["sam"]
    ways = {
        other: {
            after.start
            for before, after in pairwise(people)
            if {before.place, after.place} == {"kitchen", other}
        }
        for other in ("hall", "lounge")
    }
    assert all(ways.values())
    assert not opened("hall") & ways["lounge"]
    assert not opened("lounge") & ways["hall"]


def test_everything_else_stays_as_it_was() -> None:
    before = _live()
    after = _live(
        "mid_stay: {button: 1, door_1: 1, appliance_2: 1}\n"
        "    leads_to: {door_1: hall, door_2: elsewhere}"
    )
    changed = {"button_1", "door_1", "door_2", "appliance_2"}
    for slug, room in before.items():
        assert after[slug].occupied == room.occupied
        assert after[slug].people == room.people
        for was, now in zip(room.sensors, after[slug].sensors, strict=True):
            same = (was.runs, was.samples) == (now.runs, now.samples)
            ours = slug == "kitchen" and any(was.entity_id.endswith(c) for c in changed)
            assert same != ours, was.entity_id


@pytest.mark.parametrize(
    ("kitchen", "says"),
    [
        (
            "mid_stay: {motion: 1}",
            "only appliance, button, door, window have a mid_stay rate",
        ),
        ("mid_stay: {button: 61}", "times an hour, from 0 to 60"),
        ("mid_stay: {button: -1}", "times an hour, from 0 to 60"),
        ("mid_stay: {appliance: 1}", "appliance_3 is oven"),
        ("leads_to: {motion_1: hall}", "only a door leads anywhere"),
        ("leads_to: {door_3: hall}", "not one of the room's sensors"),
        ("leads_to: {door_1: attic}", "no room 'attic'"),
        ("leads_to: {door_1: kitchen}", "leads to another room"),
    ],
)
def test_mistakes_are_explained(kitchen: str, says: str) -> None:
    with pytest.raises(ProfileError, match=says):
        load_text(_house(kitchen))


def test_the_front_door_is_the_front_door() -> None:
    with pytest.raises(ProfileError, match="is the front door"):
        load_text(_house(hall="leads_to: {door_1: kitchen}"))
    assert load_text(_house(hall="leads_to: {door_2: kitchen}"))


def test_lifelike_homes_have_doors_that_lead_somewhere() -> None:
    rooms: list[dict[str, Any]] = []
    for seed in range(150):
        house = yaml.safe_load(invent(seed, "lifelike"))
        plain = yaml.safe_load(invent(seed))
        assert {k: v for k, v in house.items() if k != "rooms"} == {
            k: v for k, v in plain.items() if k != "rooms"
        }
        _ = load_text(invent(seed, "lifelike"), thorough=False)
        rooms += house["rooms"].values()
    kitchens = [r for r in rooms if r["purpose"] == "food_prep" and "leads_to" in r]
    back = sum(r["leads_to"]["door_1"] == "elsewhere" for r in kitchens)
    assert 0.2 < back / len(kitchens) < 0.8
    assert all("door_1" in r["mid_stay"] for r in rooms if "leads_to" in r)
    assert any("button_1" in r.get("mid_stay", {}) for r in rooms)
    assert any("sees_still" in r for r in rooms)
