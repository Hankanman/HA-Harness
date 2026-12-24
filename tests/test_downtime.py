"""Tests for a house whose Home Assistant is off for part of its history."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, time

import pytest

from harness import backfill
from harness.downtime import Downtime, outages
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


def test_the_history_begins_and_ends_with_it_on() -> None:
    # Neither the night it begins in nor the one it ends in.
    assert _off([LATE], _at(1, 2), _at(3, 2)) == [(_at(1, 23), _at(2, 5))]
    assert _off([NIGHT], _at(1, 1), _at(1, 12)) == []
    assert _off([NIGHT], _at(1), _at(1, 6, 30)) == []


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

    assert asyncio.run(stop_and_go()) == 7
