"""Made-up houses whose presence sensors are as good, and as bad, as real ones."""

from __future__ import annotations

import csv
from datetime import UTC, datetime
import gzip
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from harness import cli
from harness.history import generate
from harness.house.loader import load_text
from harness.varied import invent

END = datetime(2026, 3, 16, tzinfo=UTC)
SEEDS = range(150)
#: What the option may change of a room.
OURS = {"sensors", "sees_still", "covers", "used_by"}


def _houses(level: str) -> list[dict[str, Any]]:
    return [yaml.safe_load(invent(seed, level)) for seed in SEEDS]


@pytest.fixture(scope="module")
def plain() -> list[dict[str, Any]]:
    return _houses("plain")


@pytest.mark.parametrize("level", ["mild", "rough"])
def test_only_the_presence_sensors_change(
    plain: list[dict[str, Any]], level: str
) -> None:
    changed = _houses(level)
    assert changed != plain
    for was, now in zip(plain, changed, strict=True):
        assert {k: v for k, v in now.items() if k != "rooms"} == {
            k: v for k, v in was.items() if k != "rooms"
        }
        assert now["rooms"].keys() == was["rooms"].keys()
        for slug, room in now["rooms"].items():
            before = was["rooms"][slug]
            assert {k: v for k, v in room.items() if k not in OURS} == {
                k: v for k, v in before.items() if k not in OURS
            }
            # What was there comes first and stays; only presence is added.
            kinds = list(before["sensors"])
            assert list(room["sensors"])[: len(kinds)] == kinds
            assert all(room["sensors"][k] == n for k, n in before["sensors"].items())
            assert set(room["sensors"]) - set(kinds) <= {
                "mmwave", "mmwave_steady", "bed_pad", "desk", "sofa", "chair",
            }  # fmt: skip


def test_rough_sensors_differ_widely_and_disagree() -> None:
    rooms = [r for house in _houses("rough") for r in house["rooms"].values()]
    radars = [r for r in rooms if "sees_still" in r]
    sees = sorted(m for r in radars for m in r["sees_still"].values())
    assert sees[0] < 0.3
    assert sees[-1] > 60
    assert 3 < sees[len(sees) // 2] < 15
    assert 0.15 < sum(len(r["sees_still"]) > 1 for r in radars) / len(radars) < 0.45
    assert any("covers" in r for r in radars)
    assert any("desk_1" in r.get("used_by", {}) for r in radars)


@pytest.mark.parametrize("seed", range(0, 24, 2))
def test_the_days_and_other_sensors_are_the_same(seed: int) -> None:
    plain, rough = (
        generate(
            load_text(invent(seed, level), thorough=False),
            days=2,
            time_zone="Europe/London",
            seed=seed,
            end=END,
        )
        for level in ("plain", "rough")
    )
    for slug, room in plain.items():
        assert rough[slug].people == room.people
        assert rough[slug].occupied == room.occupied
        after = {s.entity_id: s for s in rough[slug].sensors}
        for sensor in room.sensors:
            if "mmwave" in sensor.channel or sensor.samples:
                continue
            if sensor.channel in ("desk", "chair"):
                continue  # Now one person's.
            assert after[sensor.entity_id].runs == sensor.runs, sensor.entity_id


def _export(tmp_path: Path, name: str, *words: str) -> Path:
    folder = tmp_path / name
    given = [
        "export", str(folder), "--varied", "1", "--seed", "3", "--days", "1",
        "--until", "2026-03-16T00:00Z", "--workers", "1", *words,
    ]  # fmt: skip
    assert cli.main(given) == 0
    return folder


def test_an_export_says_which_it_used(tmp_path: Path) -> None:
    plain = _export(tmp_path, "plain")
    rough = _export(tmp_path, "rough", "--sensors", "rough")
    for folder, level in ((plain, "plain"), (rough, "rough")):
        manifest = json.loads((folder / "manifest.json").read_text())
        assert manifest["sensors"] == level
        assert ("--sensors" in manifest["command"]) == (level != "plain")

    def truth(folder: Path) -> list[list[str]]:
        path = folder / "homes" / "varied-3" / "answers" / "people.csv.gz"
        with gzip.open(path, "rt", encoding="utf-8") as file:
            return list(csv.reader(file))

    assert truth(plain) == truth(rough)


def test_it_is_only_for_made_up_houses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["export", str(tmp_path / "x"), "--sensors", "rough"]) == 1
    assert "add --varied" in capsys.readouterr().err
