"""Tests for a room's ``metadata``: what its sensors are called and say they are."""

from __future__ import annotations

from typing import Any

import pytest

from harness.house.loader import load_text
from harness.mock_config import device_spec
from harness.profiles import ProfileError

HOUSE = """
name: tiny
description: One room
rooms:
  hall:
    purpose: utility
    sensors: {motion: 2, mmwave: 1, temperature: 1, media: 1}
    metadata: META
    occupancy: {night: 0, morning: 0, day: 0, evening: 0}
"""


def _spec(metadata: str) -> dict[str, Any]:
    return device_spec(load_text(HOUSE.replace("META", metadata)))


def _entity(spec: dict[str, Any], name: str) -> dict[str, Any]:
    return next(e for e in spec["entities"] if e["entity_id"].endswith(name))


def test_only_what_is_given_changes() -> None:
    usual = _spec("{}")
    spec = _spec("{motion_1: {name: Sensor 3}, mmwave_1: {device_class: none}}")
    motion, plain = _entity(spec, "hall_motion_1"), _entity(usual, "hall_motion_1")
    assert motion == plain | {"name": "Sensor 3"}
    assert spec["devices"][motion["device"]]["name"] == "Sensor 3"
    mmwave = _entity(spec, "hall_mmwave_1")
    assert "device_class" not in mmwave
    assert mmwave["name"] == _entity(usual, "hall_mmwave_1")["name"]
    for name in ("hall_motion_2", "hall_temperature_1", "hall_media_1"):
        assert _entity(spec, name) == _entity(usual, name)


def test_a_class_that_misleads() -> None:
    spec = _spec(
        "{motion_1: {device_class: occupancy}, temperature_1: {device_class: none}}"
    )
    assert _entity(spec, "hall_motion_1")["device_class"] == "occupancy"
    assert "device_class" not in _entity(spec, "hall_temperature_1")


@pytest.mark.parametrize(
    ("metadata", "message"),
    [
        ("{motion_3: {name: X}}", "metadata.motion_3: not one of the room's"),
        ("{motion: {name: X}}", "metadata.motion: not one of the room's"),
        ("{motion_0: {name: X}}", "not one of the room's"),
        ("{motion_1: {name: 3}}", "expected some text"),
        ("{motion_1: {name: ' '}}", "expected some text"),
        ("{motion_1: {label: X}}", "label"),
        ("{motion_1: {device_class: pir}}", "none, or one of .*motion"),
        ("{motion_1: {device_class: null}}", "none, or one of"),
        ("{temperature_1: {device_class: humidity}}", "can only have none"),
        ("{media_1: {device_class: none}}", "has none to change"),
    ],
)
def test_what_is_refused(metadata: str, message: str) -> None:
    with pytest.raises(ProfileError, match=message):
        _spec(metadata)
