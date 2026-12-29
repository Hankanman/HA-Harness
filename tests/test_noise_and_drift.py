"""Tests for how far a room's air sensors are out."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise
import statistics

import pytest
import yaml

from harness import history
from harness.house.bundled import BUNDLED
from harness.house.loader import load_text
from harness.profiles import ProfileError

UNTIL = datetime(2026, 12, 1, tzinfo=UTC)
CO2 = "sensor.bedroom_co2_1"


def _house(**bedroom):
    house = yaml.safe_load((BUNDLED / "family.yaml").read_text(encoding="utf-8"))
    house["rooms"]["bedroom"]["sensors"] = {
        "motion": 1, "co2": 2, "temperature": 1, "humidity": 1, "illuminance": 1,
    }  # fmt: skip
    for key in ("devices", "faults", "metadata", "hold"):
        house["rooms"]["bedroom"].pop(key, None)
    house["rooms"]["bedroom"] |= bedroom
    return load_text(yaml.safe_dump(house, sort_keys=False))


def _sensors(profile, *, days=2, end=UNTIL, start=None, seed=1):
    found = history.generate(
        profile, days=days, end=end, start=start, time_zone="UTC", seed=seed
    )
    return {s.entity_id: s for area in found.values() for s in area.sensors}


def _area(**bedroom):
    return next(a for a in _house(**bedroom).areas if a.slug == "bedroom")


def test_only_the_sensor_it_names_changes() -> None:
    before = _sensors(_house())
    after = _sensors(_house(noise={"co2_1": 40}, drift={"humidity": 5}))
    assert before.keys() == after.keys()
    changed = {
        name
        for name in before
        if (before[name].runs, before[name].samples)
        != (after[name].runs, after[name].samples)
    }
    assert changed == {CO2, "sensor.bedroom_humidity_1"}


def test_noise_is_the_scatter_in_the_sensors_unit() -> None:
    truth = _sensors(_house(noise={"co2": 0}))[CO2].samples
    noisy = _sensors(_house(noise={"co2": 40}))[CO2].samples
    # A reading held to what the helper accepts is not scatter.
    off = [b - a for (_, a), (_, b) in zip(truth, noisy, strict=True) if a > 550]
    assert len(off) > 50
    assert statistics.stdev(off) == pytest.approx(40, rel=0.25)


def test_drift_wanders_up_to_the_amount_both_ways() -> None:
    truth = _sensors(_house(noise={"temperature": 0}), days=60)
    drifting = _sensors(
        _house(noise={"temperature": 0}, drift={"temperature": 2}), days=60
    )
    entity = "sensor.bedroom_temperature_1"
    off = [
        b - a
        for (_, a), (_, b) in zip(
            truth[entity].samples, drifting[entity].samples, strict=True
        )
    ]
    assert -2.2 <= min(off) < -1.8
    assert 1.8 < max(off) <= 2.2
    # Slowly: never a jump, beyond the rounding of each reading.
    assert max(abs(b - a) for a, b in pairwise(off)) < 0.25


def test_drift_carries_on_from_one_window_to_the_next() -> None:
    """A running instance makes its history a window at a time."""
    drift = _area(drift={"co2": 100}).behaviour("co2", 1).drift
    again = _area(drift={"co2": 100}).behaviour("co2", 1).drift
    assert drift is not None
    assert drift == again
    before, after = (drift.at(UNTIL + timedelta(minutes=m)) for m in (-1, 1))
    assert before == pytest.approx(after, abs=0.1)


def test_each_sensor_drifts_its_own_way() -> None:
    area = _area(drift={"co2": 100})
    assert area.behaviour("co2", 1).drift != area.behaviour("co2", 2).drift


def test_a_range_gives_each_its_own_and_the_same_every_time() -> None:
    noise = {"co2": {"from": 5, "to": 50}}
    found = _area(noise=noise).noise
    assert len(set(found.values())) == 2
    assert all(5 <= each <= 50 for each in found.values())
    assert found == _area(noise=noise).noise


def test_readings_stay_in_what_the_helper_accepts() -> None:
    readings = _sensors(_house(noise={"humidity": 200}, drift={"humidity": 200}))
    values = [value for _, value in readings["sensor.bedroom_humidity_1"].samples]
    assert min(values) == 0
    assert max(values) == 100


def test_a_house_without_people_has_them_too() -> None:
    def house(**hall):
        return load_text(
            yaml.safe_dump(
                {
                    "name": "tiny",
                    "description": "One room",
                    "rooms": {
                        "hall": {
                            "purpose": "social",
                            "sensors": {"temperature": 1},
                            "occupancy": dict.fromkeys(
                                ("night", "morning", "day", "evening"), 0
                            ),
                            **hall,
                        }
                    },
                }
            )
        )

    def readings(profile):
        return [v for _, v in _sensors(profile)["sensor.hall_temperature_1"].samples]

    assert len(set(readings(house(noise={"temperature": 0})))) == 1
    assert statistics.stdev(readings(house(noise={"temperature": 3}))) == pytest.approx(
        3, rel=0.25
    )
    assert (
        len(set(readings(house(noise={"temperature": 0}, drift={"temperature": 9}))))
        > 1
    )


@pytest.mark.parametrize("setting", ["noise", "drift"])
@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"co2_3": 10}, "co2_3: not one of the room's sensors"),
        ({"motion": 10}, "only co2, humidity, temperature have a"),
        *(
            ({"co2": bad}, "in the sensor's unit, from 0 to 1000")
            for bad in (-1, 1001, "10ppm", float("nan"), float("inf"), True)
        ),
        ({"co2": {"from": 9, "to": 5}}, "from is more than to"),
        ({"co2": {"from": 9}}, "to"),
        ([1], "bedroom"),
    ],
)
def test_nonsense_is_refused(setting, value, message) -> None:
    with pytest.raises(ProfileError, match=message):
        _house(**{setting: value})
