"""Tests for how long a room's PIRs and mmWaves hold on."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest

from harness import history
from harness.house.loader import load_text
from harness.profiles import ProfileError

HOUSE = """
name: tiny
description: One room
rooms:
  hall:
    purpose: social
    sensors: {motion: 3, mmwave: 1, door: 1, temperature: 1}
    hold: HOLD
    occupancy: {night: 0, morning: 0.6, day: 0.6, evening: 0.6}
"""
UNTIL = datetime(2026, 12, 1, tzinfo=UTC)


def _area(hold: str):
    (area,) = load_text(HOUSE.replace("HOLD", hold)).areas
    return area


def _sensors(hold: str):
    found = history.generate(
        load_text(HOUSE.replace("HOLD", hold)),
        days=2,
        end=UNTIL,
        time_zone="UTC",
        seed=1,
    )
    return {sensor.entity_id: sensor for sensor in found["hall"].sensors}


def test_a_numbered_sensor_overrides_its_kind_in_any_order() -> None:
    for hold in ("{motion: 90, motion_2: 10}", "{motion_2: 10, motion: 90}"):
        assert _area(hold).holds == {"motion:1": 90, "motion:2": 10, "motion:3": 90}


def test_a_range_gives_each_its_own_and_the_same_every_time() -> None:
    holds = _area("{motion: {from: 5, to: 240}}").holds
    assert len(set(holds.values())) == 3
    assert all(5 <= seconds <= 240 for seconds in holds.values())
    assert holds == _area("{motion: {from: 5, to: 240}}").holds


def test_the_same_sensor_in_another_room_draws_its_own() -> None:
    text = HOUSE.replace("HOLD", "{motion: {from: 5, to: 240}}")
    other = text.replace("  hall:", "  den:")
    (hall,), (den,) = load_text(text).areas, load_text(other).areas
    assert hall.holds["motion:1"] != den.holds["motion:1"]


def test_only_the_sensor_it_names_changes() -> None:
    before, after = _sensors("{}"), _sensors("{motion_2: 200, mmwave: 300}")
    changed = {name for name in before if before[name].runs != after[name].runs}
    assert changed == {"binary_sensor.hall_motion_2", "binary_sensor.hall_mmwave_1"}
    assert all(before[n].samples == after[n].samples for n in before)


def test_a_pir_stays_on_that_long() -> None:
    runs = _sensors("{motion_1: 10}")["binary_sensor.hall_motion_1"].runs
    whole = [run.seconds for run in runs[1:-1] if run.active]
    assert whole
    assert set(whole) == {10.0}


def test_an_mmwave_clears_that_much_later() -> None:
    entity = "binary_sensor.hall_mmwave_1"
    long, short = (
        [r for r in _sensors(f"{{mmwave: {hold}}}")[entity].runs if r.active]
        for hold in (300, 30)
    )
    ends = {run.end for run in short}
    # Runs that a longer hold merges into the next have no end of their own.
    apart = [a for a, b in pairwise(short) if (b.start - a.end).total_seconds() > 300]
    assert apart
    assert {run.end + timedelta(seconds=270) for run in apart} <= {r.end for r in long}
    assert ends


@pytest.mark.parametrize(
    ("hold", "message"),
    [
        ("{motion_4: 10}", "hall.hold.motion_4: not one of the room's sensors"),
        ("{desk: 10}", "not one of the room's sensors"),
        ("{door: 10}", "only mmwave, mmwave_slow, mmwave_steady, motion have"),
        *(
            (f"{{motion: {bad}}}", "seconds, from 1 to 86400")
            for bad in ("0", "0.04", "10s", ".nan", ".inf", "1.0e+12", "true")
        ),
        ("{motion: {from: 1, to: .inf}}", "hold.motion.to: seconds, from 1"),
        ("{motion: {from: 1, to: 2, step: 1}}", "step"),
        ("{motion_0: 10}", "not one of the room's sensors"),
        ("{motion: {from: 9, to: 5}}", "from is more than to"),
        ("{motion: {from: 9}}", "to"),
        ("[motion]", "hall.hold"),
    ],
)
def test_nonsense_is_refused(hold: str, message: str) -> None:
    with pytest.raises(ProfileError, match=message):
        _area(hold)
