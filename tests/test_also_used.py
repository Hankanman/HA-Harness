"""Rooms that people on built-in roles use besides those their role knows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

import pytest

from harness import storage
from harness.export import record
from harness.house.loader import load_text
from harness.profiles import Profile, ProfileError

HOUSE = """\
name: tall
description: A house with more rooms than the family's
rooms:
  hallway: {{purpose: passageway, floor: ground, sensors: {{motion: 1}}}}
  kitchen: {{purpose: food_prep, floor: ground, sensors: {{motion: 1}}}}
  living_room: {{purpose: social, floor: ground, sensors: {{motion: 1}}}}
  bathroom: {{purpose: bathroom, floor: first, sensors: {{motion: 1}}}}
  bedroom: {{purpose: sleeping, floor: first, sensors: {{motion: 1}}}}
  shower: {{purpose: bathroom, floor: basement, sensors: {{motion: 1}}}}
  den: {{purpose: social, floor: basement, sensors: {{motion: 1}}}}
layout: {{unsensored: [cellar]{also}}}
people:
  - {{id: a, name: A, bedroom: bedroom, role: {role}}}
"""


def _house(also: str = "", role: str = "home_worker", more: str = "") -> Profile:
    return load_text(HOUSE.format(also=also, role=role + more))


def _hours(profile: Profile) -> dict[str, float]:
    """How long someone was in each room over a fortnight."""
    found: dict[str, float] = {}
    lived = record(
        profile,
        start=datetime(2026, 11, 2, tzinfo=UTC),
        days=14,
        time_zone="UTC",
        seed=1,
    )
    for stays in lived.people.values():
        for stay in stays:
            spent = (stay.end - stay.start) / timedelta(hours=1)
            found[stay.place] = found.get(stay.place, 0) + spent
    return found


ALSO = ", also_used: [shower, den, cellar]"


@pytest.mark.parametrize("role", ["home_worker", "office_parent", "student"])
def test_rooms_a_role_does_not_know_are_used_once_listed(role: str) -> None:
    before, after = _hours(_house(role=role)), _hours(_house(ALSO, role))
    for room in ("shower", "den"):
        assert before.get(room, 0) == 0
        assert after[room] > 0.1
    # Beside the rooms it does know, not instead of them.
    for room in ("living_room", "kitchen", "bedroom"):
        assert after[room] > before[room] / 3
    assert after["shower"] < after["den"]


def test_a_room_the_role_knows_keeps_the_roles_weight() -> None:
    listed = _house(", also_used: [den, bedroom, cellar]")
    assert listed.household is not None
    (person,) = listed.household.people
    assert set(person.also_used) == {"den", "cellar"}


@pytest.mark.parametrize(
    ("also", "more", "message"),
    [
        (", also_used: [attic]", "", "no room 'attic'"),
        (", also_used: den", "", "a list of room names"),
        (", also_used: [den]", ", weights: {den: 1}", "only for people with a role"),
    ],
)
def test_what_makes_no_sense_is_refused(also: str, more: str, message: str) -> None:
    with pytest.raises(ProfileError, match=message):
        _ = _house(also, more=more)


def test_a_basement_is_below_the_ground(tmp_path: Path) -> None:
    (tmp_path / ".storage").mkdir()
    storage.write_area_registry(tmp_path, _house())
    floors = json.loads((tmp_path / ".storage/core.floor_registry").read_text())
    levels = {f["floor_id"]: f["level"] for f in floors["data"]["floors"]}
    assert levels == {"basement": -1, "ground_floor": 0, "first_floor": 1}
