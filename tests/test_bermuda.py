"""Tests for the Bermuda stand-in."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import statistics
from types import SimpleNamespace
from typing import Any

from freezegun import freeze_time
import pytest
import yaml

from harness import mock_config, sources
from harness.house.loader import load_text
from harness.instance import Instance, process
from harness.integration.bermuda.device_tracker import PhoneTracker
from harness.integration.bermuda.entity import tracked
from harness.integration.bermuda.sensor import AreaSensor, ReceiverDistance, measured
from harness.plugins import BuildContext, PluginError
from harness.plugins.bermuda import (
    address,
    describe,
    plugin,
    rooms_apart,
    tracker_entities,
)

HOUSE = """
name: tiny
description: Three rooms in a row, and one on its own
rooms:
  hall: {purpose: utility, sensors: {motion: 1}}
  lounge: {purpose: social, sensors: {motion: 1}}
  bedroom: {purpose: sleeping, sensors: {motion: 1}}
  shed: {purpose: utility, sensors: {motion: 1}}
layout: {doors: [[hall, lounge], [lounge, bedroom]]}
people:
  - {id: ann, name: Ann, bedroom: bedroom, role: home_worker}
"""

ROOM = "input_select.mock_person_ann_area"


def _entry(noise: float = 0.0, **options: Any) -> Any:
    data = describe(load_text(HOUSE), noise)
    chosen = [phone["address"] for phone in data["phones"]]
    return SimpleNamespace(data=data, options={"configured_devices": chosen} | options)


def _in(entity: Any, room: str | None) -> Any:
    """The entity, with its owner's room tracker saying ``room``."""
    states = {ROOM: SimpleNamespace(state=room)} if room else {}
    entity.hass = SimpleNamespace(states=states)
    return entity


def test_rooms_apart_counts_doorways() -> None:
    house = load_text(HOUSE)
    assert rooms_apart(house, "hall", "hall") == 0
    assert rooms_apart(house, "hall", "bedroom") == 2
    assert rooms_apart(house, "bedroom", "hall") == 2
    assert rooms_apart(house, "hall", "shed") == 3


def test_a_phone_is_known_by_the_ids_bermuda_uses() -> None:
    entry = _entry()
    [phone] = entry.data["phones"]
    area, tracker = AreaSensor(entry, phone), PhoneTracker(entry, phone)
    # Sharing one id is how a tracked device is told from Bermuda's others.
    assert area.unique_id == tracker.unique_id == phone["address"]
    receiver = entry.data["receivers"][0]
    distance = ReceiverDistance(entry, phone, receiver, raw=False)
    mac = "(?:[0-9a-f]{2}:){5}[0-9a-f]{2}"
    assert re.fullmatch(f"{mac}_{mac}_range", distance.unique_id or "")
    assert not distance.entity_registry_enabled_default
    raw = ReceiverDistance(entry, phone, receiver, raw=True)
    assert raw.unique_id == f"{distance.unique_id}_raw"


def test_addresses_are_unique_and_no_real_makers() -> None:
    entry = _entry()
    found = [d["address"] for d in entry.data["phones"] + entry.data["receivers"]]
    assert len(set(found)) == 5
    assert all(a.startswith("02:") for a in found)
    assert address("phone", "ann") == address("phone", "ann")


@pytest.mark.parametrize(
    ("room", "area", "home"),
    [
        ("Lounge", "lounge", True),
        (mock_config.ROOM_UNKNOWN, None, True),
        (mock_config.ROOM_AWAY, None, False),
        ("unavailable", None, None),
        (None, None, None),
    ],
)
def test_the_room_it_is_in(room: str | None, area: str | None, home: bool) -> None:
    entry = _entry()
    [phone] = entry.data["phones"]
    sensor = _in(AreaSensor(entry, phone), room)
    assert sensor.extra_state_attributes["area_id"] == area
    assert sensor.native_value == (room if area else None)
    assert _in(PhoneTracker(entry, phone), room).is_connected is home


def test_distances_follow_the_room() -> None:
    entry = _entry()
    [phone] = entry.data["phones"]

    def metres(room: str) -> dict[str, float | None]:
        return {
            r["area_id"]: _in(
                ReceiverDistance(entry, phone, r, raw=False), room
            ).native_value
            for r in entry.data["receivers"]
        }

    assert metres("Hall") == {"hall": 2, "lounge": 6, "bedroom": 10, "shed": 14}
    assert set(metres(mock_config.ROOM_UNKNOWN).values()) == {None}


def test_the_error_is_log_normal_and_partly_shared() -> None:
    here = [math.log(measured(5, 0.4, "p", "a", t) / 5) for t in range(4000)]
    there = [math.log(measured(5, 0.4, "p", "b", t) / 5) for t in range(4000)]
    assert statistics.stdev(here) == pytest.approx(0.4, rel=0.05)
    assert statistics.mean(here) == pytest.approx(0, abs=0.03)
    assert statistics.correlation(here, there) == pytest.approx(0.5, abs=0.05)
    assert measured(5, 0.4, "p", "a", 7) == measured(5, 0.4, "p", "a", 7)
    assert measured(5, 0, "p", "a", 7) == 5


def test_another_seed_gives_other_errors() -> None:
    def distance(seed: int) -> float | None:
        entry = _entry()
        entry.data = describe(load_text(HOUSE), 0.4, seed)
        receiver = entry.data["receivers"][0]
        sensor = ReceiverDistance(entry, entry.data["phones"][0], receiver, raw=False)
        return _in(sensor, "Hall").native_value

    with freeze_time("2026-12-01 12:00:00"):
        assert distance(1) == distance(1) != distance(2)


def test_two_people_of_one_name_have_their_own_trackers() -> None:
    house = load_text(
        HOUSE
        + "  - {id: ann_b, name: Ann, bedroom: bedroom, role: home_worker}\n"
        + "  - {id: kid, name: Ann, bedroom: bedroom, role: home_worker, phone: false}\n"
        + "  - {id: sean, name: Seán O'Brien, bedroom: bedroom, role: home_worker}\n"
    )
    assert house.household is not None
    assert tracker_entities(house.household.people) == {
        "ann": "device_tracker.ann_s_phone_bermuda_tracker",
        "ann_b": "device_tracker.ann_s_phone_bermuda_tracker_2",
        "sean": "device_tracker.sean_o_brien_s_phone_bermuda_tracker",
    }


def test_only_the_chosen_devices_are_tracked() -> None:
    assert len(tracked(_entry())) == 1
    assert tracked(_entry(configured_devices=[])) == []


@pytest.mark.parametrize(
    ("house", "message"),
    [
        (
            HOUSE.replace("role: home_worker", "role: home_worker, phone: false"),
            "phone",
        ),
        (None, "people"),
    ],
)
def test_a_house_with_nobody_to_track_is_refused(
    tmp_path: Path, house: str | None, message: str
) -> None:
    context = BuildContext(
        config_dir=tmp_path,
        profile=load_text(house) if house else None,
        code_dir=tmp_path,
    )
    with pytest.raises(PluginError, match=message):
        plugin.configure(context)


class NotStartedError(Exception):
    """Home Assistant would have been started here."""


def _no_home_assistant(*_args: object, **_kwargs: object) -> None:
    raise NotStartedError


def test_an_instance_has_it_in_place_of_real_bluetooth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    house = tmp_path / "tiny.yaml"
    house.write_text(HOUSE)
    code = plugin.local_path(tmp_path)
    assert code is not None
    instance = Instance.create(
        tmp_path / "inst",
        profile_name=str(house),
        integrations=[(plugin, sources.Source(sources.LOCAL, str(code)))],
        days=0,
        seed="s",
        time_zone="UTC",
        port=1,
    )
    custom = instance.path / "custom_components"
    manifest = custom / "bluetooth" / "manifest.json"
    assert "stand-in" in json.loads(manifest.read_text())["name"]

    config = yaml.safe_load((instance.path / "configuration.yaml").read_text())
    [ann] = config["person"]
    assert ann["device_trackers"] == [
        "device_tracker.ann_phone",
        "device_tracker.ann_s_phone_bermuda_tracker",
    ]

    # A snapshot leaves the code out: restoring one has to bring both back,
    # or Home Assistant's own bluetooth would start.
    (custom / "bluetooth").unlink()
    instance.install_code()
    assert manifest.is_file()

    # As it would if the link led nowhere, which each start puts right.
    (custom / "bluetooth").unlink()
    (custom / "bluetooth").symlink_to(tmp_path / "gone")
    monkeypatch.setattr(process.subprocess, "Popen", _no_home_assistant)
    with pytest.raises(NotStartedError):
        instance.start()
    assert manifest.is_file()

    # And in safe mode, which leaves the stand-in out.
    (instance.path / "safe-mode").touch()
    with pytest.raises(PluginError, match="real Bluetooth"):
        instance.start()
