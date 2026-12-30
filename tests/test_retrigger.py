"""PIRs that hold on again each time they see someone move."""

from __future__ import annotations

from datetime import UTC, datetime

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
description: One person who cooks all day.
rooms:
  kitchen:
    purpose: food_prep
    sensors: {motion: 2, mmwave: 1, temperature: 1}
    hold: {motion_1: 60}
    MORE
people:
  - id: sam
    name: Sam
    bedroom: kitchen
    routine:
      - {wake: "7:00", bed: "22:30"}
      - stays:
          - {room: kitchen, label: cooking, from: "8:00", until: "20:00"}
"""


def _live(more: str = "") -> AreaHistory:
    house = load_text(HOUSE.replace("MORE", more), thorough=False)
    return generate(house, days=7, time_zone="UTC", seed=1, end=END)["kitchen"]


def _on(room: AreaHistory, name: str) -> list[Span]:
    found = next(s for s in room.sensors if s.entity_id.endswith(name))
    return [(r.start, r.end) for r in found.runs if r.active]


def test_it_stays_on_while_someone_is_busy() -> None:
    before, after = (
        [(b - a).total_seconds() for a, b in _on(room, "motion_1")]
        for room in (_live(), _live("retriggers: [motion_1]"))
    )
    assert max(before) <= 60
    assert min(after[1:-1]) >= 59.9
    assert max(after) > 300


def test_it_is_on_whenever_it_would_have_been_and_leaves_the_rest() -> None:
    before, after = _live(), _live("retriggers: [motion_1]")
    was, now = _on(before, "motion_1"), _on(after, "motion_1")
    assert intersect(was, now) == was
    assert was != now
    for old, new in zip(before.sensors, after.sensors, strict=True):
        if not old.entity_id.endswith("motion_1"):
            assert (old.runs, old.samples) == (new.runs, new.samples)


def test_a_kind_sets_all_of_them() -> None:
    def which(more: str) -> frozenset[str]:
        return (
            load_text(HOUSE.replace("MORE", more), thorough=False).areas[0].retriggers
        )

    assert which("retriggers: [motion]") == {"motion:1", "motion:2"}
    assert which("retriggers: [motion_2]") == {"motion:2"}
    assert which("") == frozenset()


@pytest.mark.parametrize(
    ("more", "says"),
    [
        ("[mmwave_1]", "only a PIR does"),
        ("[motion_3]", "not one of the room's sensors"),
        ("motion", "a list of sensors"),
    ],
)
def test_mistakes_are_explained(more: str, says: str) -> None:
    with pytest.raises(ProfileError, match=says):
        load_text(HOUSE.replace("MORE", f"retriggers: {more}"))


def test_some_lifelike_pirs_do() -> None:
    each: list[bool] = []
    for seed in range(100):
        text = invent(seed, "lifelike")
        _ = load_text(text, thorough=False)
        for room in yaml.safe_load(text)["rooms"].values():
            count = room["sensors"].get("motion", 0)
            found = room.get("retriggers", [])
            each += [f"motion_{n}" in found for n in range(1, count + 1)]
    assert 0.4 < sum(each) / len(each) < 0.6
