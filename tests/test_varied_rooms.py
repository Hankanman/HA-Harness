"""The people, rooms and sensors of a made-up house, before anyone's week is."""

from __future__ import annotations

import random

import pytest

from harness.varied.family import CHILDREN, move_in
from harness.varied.rooms import ELSEWHERE, build
from harness.varied.sensors import fit

PRESENCE = {"motion", "mmwave", "mmwave_steady", "mmwave_slow"}


@pytest.fixture(scope="module")
def homes():
    """Each one's family, rooms and what is fitted in them."""
    found = []
    for seed in range(300):
        family = move_in(random.Random(f"family:{seed}"))
        house = build(family, random.Random(f"rooms:{seed}"))
        found.append((family, house, fit(family, house, random.Random(seed))))
    return found


def test_everyone_has_a_bed_and_somewhere_to_wash(homes) -> None:
    for family, house, _ in homes:
        slugs = {room.slug for room in house.rooms}
        for person in family.people:
            assert house.beds[person.slug] in slugs
            assert house.washing[person.slug] in slugs


def test_nobody_was_a_parent_before_twenty(homes) -> None:
    for family, _, _ in homes:
        children = [p.age for p in family.people if p.does in CHILDREN]
        if children:
            assert min(p.age for p in family.adults) - max(children) >= 20


def test_every_room_can_be_reached(homes) -> None:
    for _, house, _ in homes:
        reached = {ELSEWHERE}
        for _ in house.doors:
            reached |= {r for pair in house.doors if reached & set(pair) for r in pair}
        assert {room.slug for room in house.rooms} <= reached


def test_no_two_rooms_share_a_name(homes) -> None:
    for _, house, _ in homes:
        slugs = [room.slug for room in house.rooms]
        assert len(set(slugs)) == len(slugs)


def test_each_room_is_fitted_or_listed_as_without(homes) -> None:
    for _, house, fitted in homes:
        assert {*fitted.rooms} | {*fitted.unsensored} == {r.slug for r in house.rooms}
        assert not {*fitted.rooms} & {*fitted.unsensored}
        assert all(room["sensors"] for room in fitted.rooms.values())


def test_every_house_can_see_someone_and_most_not_everywhere(homes) -> None:
    blind = 0
    for _, _, fitted in homes:
        seen = [bool(PRESENCE & r["sensors"].keys()) for r in fitted.rooms.values()]
        assert any(seen)
        blind += not all(seen)
    assert blind > len(homes) / 2
