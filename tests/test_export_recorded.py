"""The states a home's recorder would hold, worked out without Home Assistant.

That they are what a lived home records is ``scripts/check_export.py``'s to
check; these are about the cases a short home may not have.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import yaml

from harness.export import Recording, record
from harness.house.bundled import BUNDLED
from harness.house.loader import load_text
from harness.profiles import Profile
from harness.spans import merge

UNTIL = datetime(2026, 3, 9, tzinfo=UTC)
ZONE = "Europe/London"


def profile_text(name: str) -> str:
    """A bundled house's file."""
    return (BUNDLED / f"{name}.yaml").read_text(encoding="utf-8")


def _changed(name: str, **changes: Any) -> str:
    """A bundled house's file with some of it replaced."""
    house = yaml.safe_load(profile_text(name))
    for key, value in changes.items():
        if key in house["rooms"]:
            house["rooms"][key] |= value
        else:
            house[key] = value
    return yaml.safe_dump(house, sort_keys=False)


def _record(text: str, days: int = 2) -> tuple[Profile, Recording]:
    profile = load_text(text)
    return profile, record(
        profile, start=UNTIL - timedelta(days=days), days=days, time_zone=ZONE, seed=7
    )


def _states(recording: Recording, entity: str) -> list[str]:
    (index,) = [i for i, s in enumerate(recording.sensors) if s.entity_id == entity]
    return [event.state for event in recording.events if event.sensor == index]


def test_an_outage_hides_events_and_not_the_truth() -> None:
    profile, home = _record(
        _changed("couple", downtime=[{"from": "18:00", "to": "19:30"}])
    )
    whole = _record(profile_text("couple"))[1]

    assert len(home.outages) == 2
    count = len(home.sensors)
    for off, back in home.outages:
        assert not [event for event in home.events if off <= event.at < back]
        # Then every sensor again, as the house has become.
        again = [event for event in home.events if event.at == back]
        assert [event.sensor for event in again[:count]] == list(range(count))
        before: dict[int, str] = {}
        for event in whole.events:
            if event.at <= back:
                before[event.sensor] = event.state
        assert {event.sensor: event.state for event in again} == before
    assert home.people == whole.people
    assert home.rooms == whole.rooms
    assert {area.slug for area in profile.areas} == set(home.rooms)


def test_an_outage_at_the_end_is_cut_short() -> None:
    _, home = _record(_changed("couple", downtime=[{"from": "23:00", "to": "01:00"}]))
    assert home.outages[-1] == (UNTIL - timedelta(hours=1), UNTIL)
    assert home.events[-1].at < UNTIL - timedelta(hours=1)


def test_a_state_is_only_written_when_it_changes() -> None:
    _, home = _record(profile_text("family"))
    shown: dict[int, str] = {}
    for event in home.events:
        assert shown.get(event.sensor) != event.state
        shown[event.sensor] = event.state


def test_faults_show_as_they_do_in_home_assistant() -> None:
    _, home = _record(
        _changed(
            "couple",
            office={
                "faults": [
                    {"sensor": "motion", "index": 1, "kind": "offline"},
                    {"sensor": "appliance", "index": 1, "kind": "unavailable_when_off"},
                    {"sensor": "mmwave", "index": 1, "kind": "silent"},
                    {"sensor": "power", "index": 1, "kind": "dropouts"},
                ]
            },
        ),
        days=7,
    )
    assert _states(home, "binary_sensor.office_motion_1") == ["unavailable"]
    assert set(_states(home, "binary_sensor.office_appliance_1")) == {
        "on",
        "unavailable",
    }
    assert _states(home, "binary_sensor.office_mmwave_1") == ["off"]
    assert "unavailable" in _states(home, "sensor.office_power_1")


def test_a_phone_that_drops_off_when_away() -> None:
    house = yaml.safe_load(profile_text("couple"))
    for person in house["people"]:
        person["phone_unavailable_when_away"] = True
    _, home = _record(yaml.safe_dump(house))
    assert set(_states(home, "device_tracker.priya_phone")) == {"home", "unavailable"}
    assert set(_states(home, "person.priya")) == {"home", "unknown"}
    assert "Away" not in _states(home, "sensor.priya_area")


def test_rooms_are_occupied_when_people_are_in_them() -> None:
    _, home = _record(profile_text("family"))
    for room, spans in home.rooms.items():
        there = [
            (stay.start, stay.end)
            for stays in home.people.values()
            for stay in stays
            if stay.place == room and stay.kind != "pet"
        ]
        assert merge((s.start, s.end) for s in spans) == merge(there)
        # Head counts too: person-time comes out the same.
        assert sum(
            ((s.end - s.start) * (s.awake + s.asleep) for s in spans), timedelta()
        ) == sum((b - a for a, b in there), timedelta())
