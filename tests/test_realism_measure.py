"""Tests for what ``harness realism`` measures. Every recording in here is made up."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from harness.realism.measure import (
    DAY,
    HOUR,
    MEASURES,
    Finding,
    Home,
    Kind,
    Sensor,
    compare,
    kind_of,
    measure,
)

MOTION = Kind("motion", "on")
WARMTH = Kind("temperature")

type Rows = Sequence[tuple[float, str]]


def _pulses(
    every: float, lasting: float, until: float = 2 * DAY
) -> list[tuple[float, str]]:
    """Off, then on for ``lasting`` once in ``every``."""
    rows = [(0.0, "off")]
    at = every
    while at + lasting < until:
        rows += [(at, "on"), (at + lasting, "off")]
        at += every
    return rows


def _measure(*sensors: tuple[Kind, Rows], end: float = 2 * DAY, outages=()):
    return measure(Home([Sensor(k, rows) for k, rows in sensors], 0.0, end, outages))


class TestMeasures:
    def test_how_often_and_how_long(self) -> None:
        ((_, found),) = _measure((MOTION, _pulses(HOUR, 60)))
        assert found["changes_per_hour"] == pytest.approx(2, rel=0.05)
        assert found["on_median"] == found["on_p90"] == 60
        assert found["on_share"] == pytest.approx(100 / 60, rel=0.05)
        assert found["lost_share"] == found["losses_per_day"] == 0

    def test_a_state_written_again_is_not_a_change(self) -> None:
        rows = _pulses(HOUR, 60)
        again = sorted([*rows, *((at + 5, state) for at, state in rows)])
        assert _measure((MOTION, again)) == _measure((MOTION, rows))

    def test_time_off_is_nobodys(self) -> None:
        # Off for half a day while on: neither on time, nor a length, nor a loss.
        rows = [(0.0, "off"), (HOUR, "on"), (13 * HOUR, "unavailable")]
        rows += [(13 * HOUR + 30, "on"), (14 * HOUR, "off")]
        ((_, found),) = _measure((MOTION, rows), outages=[(2 * HOUR, 13 * HOUR)])
        assert "on_median" not in found
        assert found["on_share"] == pytest.approx(100 * 2 / 37, rel=0.02)
        assert found["losses_per_day"] == 0

    def test_dropouts(self) -> None:
        rows = [(0.0, "off"), (DAY, "unavailable"), (1.5 * DAY, "off")]
        ((_, found),) = _measure((MOTION, rows))
        assert found["lost_share"] == 25
        assert found["losses_per_day"] == 0.5
        assert found["changes_per_hour"] == 0

    def test_going_on_together(self) -> None:
        rows = _pulses(HOUR, 60)
        after = [(at + 3 if at else 0.0, state) for at, state in rows]
        apart = [(at + 600 if at else 0.0, state) for at, state in rows]
        both = _measure((MOTION, rows), (MOTION, after))
        assert [found["together"] for _, found in both] == [100, 100]
        alone = _measure((MOTION, rows), (MOTION, apart), (WARMTH, [(0.0, "20")]))
        assert [found["together"] for kind, found in alone if kind == MOTION] == [0, 0]

    def test_numbers(self) -> None:
        # Up and down by one all day, and half a degree warmer each day.
        rows = [
            (day * DAY + n * HOUR, str(20 + n % 2 + day / 2))
            for day in range(4)
            for n in range(24)
        ]
        ((_, found),) = _measure((WARMTH, rows), end=4 * DAY)
        assert (found["step"], found["daily_range"]) == (1, 1)
        assert found["daily_shift"] == 0.5
        assert "on_share" not in found

    def test_too_little_is_not_measured(self) -> None:
        assert _measure((MOTION, [(0.0, "unavailable"), (1.5 * DAY, "off")])) == []
        assert _measure((WARMTH, [])) == []

    @pytest.mark.parametrize(
        ("entity", "device_class", "label"),
        [
            ("binary_sensor.a", "motion", "motion"),
            ("binary_sensor.a", "power", "power on/off"),
            ("sensor.a", "power", "power"),
            ("lock.a", None, "lock"),
            ("binary_sensor.a", None, None),
            ("sensor.a", "battery", None),
            ("light.a", None, None),
        ],
    )
    def test_kinds(self, entity: str, device_class: str | None, label) -> None:
        kind = kind_of(entity, device_class)
        assert (kind and kind.label) == label


class TestVerdict:
    @pytest.mark.parametrize(
        ("real", "verdict"),
        [(5.0, ""), (10.1, ""), (12.0, "above"), (0.99, ""), (0.5, "below")],
    )
    def test_only_well_outside_counts(self, real: float, verdict: str) -> None:
        finding = Finding(WARMTH, MEASURES[0], real, (4.0, 1.0, 10.0))
        assert finding.verdict == verdict

    def test_a_kind_nobody_generated_has_no_verdict(self) -> None:
        found = compare([(MOTION, {"on_share": 3.0})], [(WARMTH, {"step": 1.0})])
        assert [(f.real, f.usual, f.verdict) for f in found] == [(3.0, None, "")]
