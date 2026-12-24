"""Tests for a house whose Home Assistant is off for part of its history."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, time
import logging

import pytest

from harness import backfill
from harness.downtime import Downtime, outages, steps
from harness.house.loader import load_text
from harness.profiles import ProfileError
from homeassistant import block_async_io
from homeassistant.util.async_ import (
    run_callback_threadsafe,
    shutdown_run_callback_threadsafe,
)

HOUSE = """
name: tiny
description: One room
rooms:
  hall:
    purpose: utility
    sensors: {motion: 1}
    occupancy: {night: 0, morning: 0, day: 0, evening: 0}
downtime: DOWN
"""

NIGHT = Downtime(time(1), time(6, 30))
LATE = Downtime(time(23), time(5))


def _at(day: int, hour: int = 0, minute: int = 0, month: int = 1) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


def _off(downtime, start, end, seed="s", zone="Europe/London"):
    return outages(downtime, start, end, time_zone=zone, seed=seed)


def test_every_night_within_the_history() -> None:
    assert _off([NIGHT], _at(1), _at(3)) == [
        (_at(1, 1), _at(1, 6, 30)),
        (_at(2, 1), _at(2, 6, 30)),
    ]


def test_the_history_begins_with_it_on() -> None:
    # Not the night it begins in, and all of the one it ends in.
    assert _off([LATE], _at(1, 2), _at(3, 2)) == [
        (_at(1, 23), _at(2, 5)),
        (_at(2, 23), _at(3, 5)),
    ]
    assert _off([NIGHT], _at(1, 1), _at(1, 12)) == []
    assert _off([NIGHT], _at(1), _at(1, 1)) == []


def test_when_the_clocks_change() -> None:
    # Skipped from 1:00 to 2:00 on 29 March 2026, and had twice on 25 October.
    skipped = [Downtime(time(1, 10), time(1, 50))]
    assert len(_off(skipped, _at(28, month=3), _at(31, month=3))) == 3
    late = [Downtime(time(1, 55), time(2, 5))]
    assert len(_off(late, _at(28, month=3), _at(31, month=3))) == 2
    [(off, on), *_] = _off([NIGHT], _at(24, month=10), _at(27, month=10))
    assert (on - off).total_seconds() == 6.5 * 3600


def test_times_are_the_houses_own() -> None:
    [(off, on)] = _off([NIGHT], _at(30, 12, month=6), _at(1, 12, month=7))
    assert (off, on) == (_at(1, 0, 0, 7), _at(1, 5, 30, 7))
    [(off, on)] = _off([NIGHT], _at(1, month=7), _at(2, month=7), zone="Asia/Tokyo")
    assert (off, on) == (_at(1, 16, 0, 7), _at(1, 21, 30, 7))


def test_a_chance_is_drawn_by_day_not_by_where_the_history_begins() -> None:
    some = [Downtime(time(1), time(6), 0.5)]
    whole = _off(some, _at(1), _at(31))
    assert 5 < len(whole) < 25
    assert _off(some, _at(10), _at(31)) == [o for o in whole if o[0] > _at(10)]
    assert _off(some, _at(1), _at(31), seed="other") != whole
    assert _off([Downtime(time(1), time(6), 0)], _at(1), _at(31)) == []


def test_ones_that_meet_are_one() -> None:
    both = [NIGHT, Downtime(time(6), time(7))]
    assert _off(both, _at(1), _at(2)) == [(_at(1, 1), _at(1, 7))]


def test_a_house_says_when() -> None:
    house = load_text(
        HOUSE.replace(
            "DOWN", "[{from: 1:00, to: 06:30}, {from: 23:00, to: 5:00, chance: 0.2}]"
        )
    )
    assert house.downtime == (NIGHT, Downtime(time(23), time(5), 0.2))
    assert load_text(HOUSE.replace("DOWN", "[]")).downtime == ()


@pytest.mark.parametrize(
    ("downtime", "message"),
    [
        ("{from: 1:00, to: 2:00}", "downtime: a list"),
        ("[{from: 1:00}]", "to"),
        ("[{from: 1:00, to: 1:00}]", "the same time"),
        ("[{from: 25:00, to: 1:00}]", "a time of day"),
        ("[{from: 1:60, to: 2:00}]", "a time of day"),
        ("[{from: 60, to: 2:00}]", "a time of day"),
        ("[{from: 1:00, to: 2:00, chance: 2}]", "from 0 to 1"),
        ("[{from: 1:00, to: 2:00, chance: .nan}]", "from 0 to 1"),
        ("[{from: 1:00, to: 2:00, chance: true}]", "from 0 to 1"),
        ("[{from: 1:00, to: 2:00, days: 3}]", "days"),
    ],
)
def test_what_is_refused(downtime: str, message: str) -> None:
    with pytest.raises(ProfileError, match=message):
        load_text(HOUSE.replace("DOWN", downtime))


def test_home_assistant_can_be_set_up_again_after_it_stopped() -> None:
    """Else the recorder writes no statistics once it is back from an outage."""

    async def stop_and_go() -> int:
        loop = asyncio.get_running_loop()
        block_async_io.enable()
        shutdown_run_callback_threadsafe(loop)
        backfill.allow_another_setup()
        block_async_io.enable()  # refuses a second time otherwise
        backfill.allow_another_setup()
        call = await loop.run_in_executor(
            None, run_callback_threadsafe, loop, lambda: 7
        )
        return await asyncio.wrap_future(call)

    root = logging.getLogger()
    before = list(root.handlers)
    root.addHandler(mine := logging.NullHandler())
    try:
        assert asyncio.run(stop_and_go()) == 7
        assert mine not in root.handlers
    finally:
        root.handlers[:] = before


@dataclass(frozen=True)
class Change:
    """Something that happens."""

    at: datetime


def _steps(minutes, off, last, down_until=None):
    """The steps as ``(kind, minute)``, given and got in minutes."""
    found = steps(
        [Change(_at(1, 0, m)) for m in minutes],
        [(_at(1, 0, a), _at(1, 0, b)) for a, b in off],
        _at(1, 0, last),
        down_until=None if down_until is None else _at(1, 0, down_until),
    )
    return [(step.kind, step.at.minute) for step in found]


def test_what_happens_while_it_is_off_is_missed_once() -> None:
    # Those at the very start and end of it too.
    assert _steps([5, 10, 15, 20, 25], [(10, 20)], 30) == [
        ("live", 5),
        ("down", 10),
        ("missed", 10),
        ("missed", 15),
        ("missed", 20),
        ("up", 20),
        ("live", 25),
    ]


def test_outages_with_nothing_happening_in_or_after_them() -> None:
    down_up = [("down", 10), ("up", 20), ("down", 30), ("up", 40)]
    assert _steps([], [(10, 20), (30, 40)], 40) == down_up
    assert _steps([50], [(10, 20), (30, 40)], 55) == [*down_up, ("live", 50)]


def test_an_outage_goes_on_into_the_next_stretch() -> None:
    """A long build's catch-up begins where it ended, perhaps during one."""
    assert _steps([5, 25], [(20, 45)], 30) == [
        ("live", 5),
        ("down", 20),
        ("missed", 25),
    ]
    # Still not over, over with something left to do, and over at the end.
    assert _steps([35], [], 40, down_until=45) == [("missed", 35)]
    assert _steps([42, 50], [], 55, down_until=45) == [
        ("missed", 42),
        ("up", 45),
        ("live", 50),
    ]
    assert _steps([], [], 45, down_until=45) == [("up", 45)]
