"""Tests for things that are unavailable rather than off."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.house.loader import load_text
from harness.integration.harness_devices.entity import MirrorEntity
from harness.mock_config import _template_entities, device_spec

HOUSE = """
name: tiny
description: One room
rooms:
  lounge:
    purpose: social
    sensors: {media: 2, desk: 1}
    faults:
      - {sensor: media, index: 2, kind: unavailable_when_off}
      - {sensor: desk, kind: unavailable_when_off}
people:
  - {id: ann, name: Ann, bedroom: lounge, role: home_worker, phone_unavailable_when_away: true}
  - {id: bob, name: Bob, bedroom: lounge, role: home_worker}
"""


@pytest.mark.parametrize(
    ("entity", "states"),
    [
        ("media_player.lounge_media_1", {"off": True, "playing": True}),
        (
            "media_player.lounge_media_2",
            {"off": False, "playing": True, "paused": True, "unknown": False},
        ),
        ("binary_sensor.lounge_desk_1", {"off": False, "on": True}),
    ],
)
def test_only_the_faulted_ones_drop_off(entity: str, states: dict[str, bool]) -> None:
    spec = device_spec(load_text(HOUSE))
    (one,) = (e for e in spec["entities"] if e["entity_id"] == entity)
    mirror = MirrorEntity(one, spec["devices"])
    for state, available in states.items():
        found = SimpleNamespace(state=state)
        mirror.hass = SimpleNamespace(states={one["knob"]: found})  # type: ignore[assignment]
        assert mirror.available is available, state


def test_a_phone_drops_off_with_its_room() -> None:
    entities = [
        entity
        for block in _template_entities(load_text(HOUSE))
        for kind in ("sensor", "device_tracker")
        for entity in block.get(kind, [])
    ]
    found = {entity["name"]: entity.get("availability") for entity in entities}
    away = "{{ is_state('input_boolean.mock_person_ann_phone_home', 'on') }}"
    assert found["Ann Phone"] == found["Ann Area"] == away
    assert found["Bob Phone"] is found["Bob Area"] is None
