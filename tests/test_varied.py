"""Houses made up from a seed."""

from __future__ import annotations

from datetime import UTC, datetime
import hashlib
from pathlib import Path
import re
from typing import Any

import pytest
import yaml

from harness import cli, history
from harness.house.loader import load_text
from harness.varied import GENERATOR, invent

PRESENCE = {"motion", "mmwave", "mmwave_steady", "mmwave_slow"}


@pytest.fixture(scope="module")
def houses() -> list[dict[str, Any]]:
    """A good many, as their files say."""
    return [yaml.safe_load(invent(seed)) for seed in range(150)]


def test_the_same_house_every_time_until_the_generator_says_otherwise() -> None:
    """If this fails, seeds now give other houses.

    Raise ``GENERATOR`` in ``harness/varied/__init__.py`` and update the digest.
    """
    text = "".join(invent(seed) for seed in range(40))
    digest = hashlib.sha256(text.encode()).hexdigest()[:16]
    assert (GENERATOR, digest) == (2, "e410c7bfa8a7da4c")


@pytest.mark.parametrize("seed", range(24))
def test_it_is_a_house_like_any_other(seed: int) -> None:
    profile = load_text(invent(seed))
    assert profile.name == f"varied-{seed}"
    assert profile.household is not None


@pytest.mark.parametrize("seed", [2, 11, 30])
def test_people_live_in_it(seed: int) -> None:
    profile = load_text(invent(seed), thorough=False)
    found = history.generate(
        profile, days=7, end=datetime(2026, 6, 1, tzinfo=UTC), time_zone="UTC", seed=1
    )
    assert any(area.occupied for area in found.values())
    assert any(run.active for a in found.values() for s in a.sensors for run in s.runs)


def test_no_two_are_the_same(houses) -> None:
    # The name and description aside, which hold the seed.
    found = {
        yaml.safe_dump({k: v for k, v in h.items() if k not in ("name", "description")})
        for h in houses
    }
    assert len(found) == len(houses)


def test_they_differ_in_what_matters(houses) -> None:
    rooms = [room for house in houses for room in house["rooms"].values()]
    # Each of these is common, and none is everywhere.
    for name, share in {
        "a room with sensors but none for presence": _share(
            not PRESENCE & h["rooms"][r]["sensors"].keys()
            for h in houses
            for r in h["rooms"]
        ),
        "a house with a room with no sensor": _share(
            bool(h["layout"]["unsensored"]) for h in houses
        ),
        "a house with a pet": _share("pets" in h for h in houses),
        "a house with a fault": _share(
            any("faults" in r for r in h["rooms"].values()) for h in houses
        ),
        "a house with untidy sensors": _share(
            any("metadata" in r for r in h["rooms"].values()) for h in houses
        ),
        "an air sensor's room with drift": _share(
            "drift" in r for r in rooms if "noise" in r
        ),
        "an en suite": _share(
            ["bedroom", s] in h["layout"]["doors"]
            for h in houses
            for s in ("ensuite", "shower_room")
        ),
        "one floor": _share(
            "landing" not in str(h["layout"]) and "upstairs" not in str(h["layout"])
            for h in houses
        ),
        "a power sensor": _share(
            any("power" in r["sensors"] for r in h["rooms"].values()) for h in houses
        ),
        "an open plan": _share(
            h["layout"]["places"]["kitchen"] == h["layout"]["places"]["living_room"]
            for h in houses
        ),
    }.items():
        assert 0.1 < share < 0.9, name
    assert {len(house["people"]) for house in houses} >= {1, 2, 3, 4}
    assert any("downtime" in house for house in houses)
    assert 0.03 < _share("basement" in h["description"] for h in houses) < 0.3


def _share(found) -> float:
    found = list(found)
    return sum(found) / len(found)


def test_no_room_is_one_nobody_goes_in(houses) -> None:
    """A sensor in such a room would stay quiet for ever."""
    for house in houses:
        used = {
            room
            for person in house["people"]
            for table in person["weights"].values()
            for room in table
        }
        doors = house["layout"]["doors"]
        for room in (*house["rooms"], *house["layout"]["unsensored"]):
            passed_through = sum(room in pair for pair in doors) > 1
            assert room in used or passed_through, (house["name"], room)


def test_nobody_can_wake_before_the_day_starts(houses) -> None:
    """A day starts at 04:00, and a routine that wakes someone sooner fails.

    The loader tries 400 days under three seeds, which a rare draw can pass;
    an export of thousands of homes would then find it. So by a margin.
    """
    for house in houses:
        for person in house["people"]:
            for block in person["routine"]:
                for choice in block.get("first", ()):
                    if "wake" not in choice:
                        continue
                    hour, minute, jitter = map(int, re.findall(r"\d+", choice["wake"]))
                    assert (hour - 4) * 60 + minute > 5.5 * jitter


def test_the_command_writes_files_and_never_over_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "new"
    assert cli.main(["invent", str(out), "--seed", "5", "--count", "2"]) == 0
    assert sorted(p.name for p in out.iterdir()) == ["varied-5.yaml", "varied-6.yaml"]
    assert (out / "varied-5.yaml").read_text(encoding="utf-8") == invent(5)

    (out / "varied-6.yaml").write_text("mine")
    assert cli.main(["invent", str(out), "--seed", "6", "--count", "2"]) == 1
    assert "varied-6.yaml is already there" in capsys.readouterr().err
    assert (out / "varied-6.yaml").read_text() == "mine"
    assert not (out / "varied-7.yaml").exists()
