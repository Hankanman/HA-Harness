"""Presence sensors in one room that see different things."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from harness.history import AreaHistory, generate
from harness.house.loader import load_text
from harness.profiles import ProfileError
from harness.spans import Span, complement, intersect, merge
from harness.timeline import IN_BED

END = datetime(2026, 3, 16, tzinfo=UTC)
HOUSE = """
name: two
description: Two people, one of whom works in the bedroom.
rooms:
  bedroom:
    purpose: sleeping
    sensors: {mmwave_steady: 3, bed_pad: 2, desk: 2, chair: 2, motion: 1}
    MORE
  living_room:
    purpose: social
    sensors: {mmwave: 1}
people:
  - id: sam
    name: Sam
    bedroom: bedroom
    routine:
      - {wake: "7:00", bed: "22:30"}
      - stays:
          - {room: bedroom, label: work, from: "9:00", until: "12:00"}
          - {room: living_room, label: tv, from: "19:00", until: "22:00"}
  - id: alex
    name: Alex
    bedroom: bedroom
    routine:
      - {wake: "7:00", bed: "22:30"}
      - stays:
          - {room: bedroom, label: work, from: "13:00", until: "16:00"}
          - {room: living_room, label: tv, from: "19:00", until: "22:00"}
"""


def _bedroom(more: str = "") -> AreaHistory:
    house = load_text(HOUSE.replace("MORE", more))
    return generate(house, days=10, time_zone="UTC", seed=1, end=END)["bedroom"]


def _on(room: AreaHistory, name: str) -> list[Span]:
    found = next(s for s in room.sensors if s.entity_id.endswith(name))
    return [(r.start, r.end) for r in found.runs if r.active]


def _share(sensor: list[Span], of: list[Span]) -> float:
    def total(spans: list[Span]) -> float:
        return sum(((b - a) for a, b in spans), timedelta()).total_seconds()

    return total(intersect(sensor, of)) / total(of)


def _when(room: AreaHistory, *, bed: bool, who: str | None = None) -> list[Span]:
    """When someone was in bed, or was working."""
    return merge(
        (s.start, s.end)
        for slug, timeline in room.people.items()
        if who in (None, slug)
        for s in timeline
        if s.place == "bedroom"
        and ((s.asleep or s.label == IN_BED) if bed else s.label == "work")
    )


def test_an_mmwave_sees_the_part_of_the_room_it_covers() -> None:
    room = _bedroom("covers: {mmwave_steady_1: [bed], mmwave_steady_2: [desk]}")
    in_bed, at_work = _when(room, bed=True), _when(room, bed=False)
    bed, desk, whole = (_on(room, f"mmwave_steady_{n}") for n in (1, 2, 3))
    assert _share(bed, in_bed) > 0.99
    assert _share(bed, at_work) < 0.05
    assert _share(desk, in_bed) < 0.05
    assert _share(desk, at_work) > 0.99
    assert _share(whole, at_work) > 0.99
    assert _share(whole, in_bed) > 0.95


def test_a_partial_one_can_lose_someone_still_as_well() -> None:
    cover = "covers: {mmwave_steady_1: [desk]}"
    sure = _on(_bedroom(cover), "mmwave_steady_1")
    room = _bedroom(cover + "\n    sees_still: {mmwave_steady: 2}")
    unsure, at_work = _on(room, "mmwave_steady_1"), _when(room, bed=False)
    assert 0.1 < _share(unsure, at_work) < 0.8 < _share(sure, at_work)
    assert not intersect(unsure, complement(sure, room.start, room.end))


def test_a_computer_and_a_chair_can_be_one_persons() -> None:
    room = _bedroom("used_by: {desk_1: sam, desk_2: alex, chair_1: sam}")
    sam, alex = (_when(room, bed=False, who=who) for who in ("sam", "alex"))
    assert _share(_on(room, "desk_1"), sam) > 0.4
    assert _share(_on(room, "desk_1"), alex) < 0.01
    assert _share(_on(room, "desk_2"), alex) > 0.4
    assert _share(_on(room, "desk_2"), sam) < 0.01
    there = merge(
        (s.start, s.end + timedelta(seconds=15))
        for s in room.people["sam"]
        if s.place == "bedroom" and not s.asleep
    )
    chair = _on(room, "chair_1")
    assert chair
    assert _share(there, chair) > 0.999


def test_the_other_sensors_and_people_stay_as_they_were() -> None:
    before = _bedroom()
    after = _bedroom("covers: {mmwave_steady_2: [bed]}\n    used_by: {chair_2: sam}")
    assert after.people == before.people
    for was, now in zip(before.sensors, after.sensors, strict=True):
        changed = was.entity_id.endswith(("mmwave_steady_2", "chair_2"))
        assert (was.runs != now.runs) == changed, was.entity_id


@pytest.mark.parametrize(
    ("more", "says"),
    [
        ("covers: {motion_1: [bed]}", "only an mmWave covers part of a room"),
        ("covers: {mmwave_steady_1: [sofa]}", "any of bed, desk, seats"),
        ("covers: {mmwave_steady_1: []}", "any of bed, desk, seats"),
        ("covers: {mmwave_steady_4: [bed]}", "not one of the room's sensors"),
        (
            "used_by: {bed_pad_1: sam}",
            "only chair, desk, media, screen, sofa, toilet_seat can be",
        ),
        ("used_by: {desk_1: jo}", "used_by.desk_1: nobody has the id 'jo'"),
    ],
)
def test_a_wrong_setting_is_refused(more: str, says: str) -> None:
    with pytest.raises(ProfileError, match=says):
        _ = load_text(HOUSE.replace("MORE", more))
