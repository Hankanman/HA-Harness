"""``harness export``: homes written to files, without Home Assistant.

That they match what a lived home records is ``scripts/check_export.py``'s to
check; these are about the files, and what goes where.
"""

from __future__ import annotations

import csv
from datetime import UTC, datetime, timedelta
import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from harness import cli
from harness.export.command import ExportError, export, homes, profile_text
from harness.export.files import GENERATOR, Home, likeness, micros, write_home
from harness.house.loader import load_text
from harness.profiles import PROFILES, ProfileError
from harness.varied import invent

UNTIL = datetime(2026, 3, 9, tzinfo=UTC)
ZONE = "Europe/London"


def _home(text: str, days: int = 2, seed: int = 7) -> Home:
    (home,) = homes([text], seeds=[seed], until=UNTIL, days=days, time_zone=ZONE)
    return home


def _rows(path: Path) -> list[dict[str, str]]:
    data = path.read_bytes()
    text = gzip.decompress(data) if path.suffix == ".gz" else data
    return list(csv.DictReader(text.decode().splitlines()))


def _changed(name: str, **changes: Any) -> str:
    """A bundled house's file with some of it replaced."""
    house = yaml.safe_load(profile_text(name))
    for key, value in changes.items():
        if key in house["rooms"]:
            house["rooms"][key] |= value
        else:
            house[key] = value
    return yaml.safe_dump(house, sort_keys=False)


def _bytes(folder: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def test_the_same_home_every_time_until_the_generator_says_otherwise(
    tmp_path: Path,
) -> None:
    """A dataset's ``generator`` promises that its homes can be made again.

    If this fails, the same profile, seed and days now give another home: raise
    ``GENERATOR`` in ``harness/export/files.py`` and update the digest.
    """
    digest = hashlib.sha256()
    for name in ("couple", "family"):
        folder = tmp_path / name
        _ = write_home(folder, _home(profile_text(name)))
        for path in ("events.csv.gz", "answers/people.csv.gz", "answers/rooms.csv.gz"):
            digest.update(gzip.decompress((folder / path).read_bytes()))
    assert (GENERATOR, digest.hexdigest()[:16]) == (1, "df88a71ced577aa3")


def test_the_files_of_a_home(tmp_path: Path) -> None:
    folder = tmp_path / "home"
    entry = write_home(folder, _home(profile_text("couple")))

    start, end = micros(UNTIL - timedelta(days=2)), micros(UNTIL)
    assert (entry["start"], entry["end"]) == (start, end)
    known = json.loads((folder / "home.json").read_text())
    events = _rows(folder / "events.csv.gz")
    assert entry["events"] == len(events)
    assert entry["sensors"] == len(known["sensors"])

    times = [int(row["t"]) for row in events]
    assert times == sorted(times)
    assert start <= times[0]
    assert times[-1] < end
    # Every sensor's state comes first.
    count = len(known["sensors"])
    assert [int(row["sensor"]) for row in events[:count]] == list(range(count))
    assert {row["t"] for row in events[:count]} == {str(start)}
    # Not rounded: most moments are not whole milliseconds.
    assert any(at % 1000 for at in times)

    assert load_text((folder / "answers" / "profile.yaml").read_text()) is not None
    people = _rows(folder / "answers" / "people.csv.gz")
    assert {row["kind"] for row in people} == {"resident", "visitor", "pet"}
    assert {row["asleep"] for row in people} == {"0", "1"}


def test_what_a_real_home_could_not_say_is_only_in_the_answers(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "home"
    _ = write_home(folder, _home(profile_text("family")))

    known = json.loads((folder / "home.json").read_text())
    answers = json.loads((folder / "answers" / "answers.json").read_text())
    faulty = [s for s in answers["sensors"] if s["fault"]]
    assert faulty
    assert "mmwave_slow" in {s["channel"] for s in answers["sensors"]}
    assert {"resident", "visitor"} <= {p["kind"] for p in answers["people"]}

    assert set(known) == {"rooms", "people", "sensors"}
    assert {key for room in known["rooms"] for key in room} == {
        "id", "name", "purpose", "floor", "adjacent", "entrance",
    }  # fmt: skip
    assert {key for sensor in known["sensors"] for key in sensor} == {
        "entity_id", "name", "kind", "room", "also_in", "person", "device",
        "device_class", "unit",
    }  # fmt: skip
    assert "mmwave_slow" not in {s["kind"] for s in known["sensors"]}
    residents = {p["id"] for p in answers["people"] if p["kind"] == "resident"}
    assert {p["id"] for p in known["people"]} == residents


def test_hold_times_are_the_sensors_own(tmp_path: Path) -> None:
    text = _changed("couple", office={"hold": {"motion": 90, "mmwave": 12}})
    _ = write_home(tmp_path / "home", _home(text))
    answers = json.loads((tmp_path / "home" / "answers" / "answers.json").read_text())
    holds = {s["entity_id"]: s["hold_seconds"] for s in answers["sensors"]}
    assert holds["binary_sensor.office_motion_1"] == 90
    assert holds["binary_sensor.office_mmwave_1"] == 12
    assert holds["binary_sensor.office_door_1"] is None


def test_a_house_nobody_in_particular_lives_in(tmp_path: Path) -> None:
    _ = write_home(tmp_path / "home", _home(profile_text("minimal")))
    answers = tmp_path / "home" / "answers"
    assert _rows(answers / "people.csv.gz") == []
    rooms = _rows(answers / "rooms.csv.gz")
    assert {(row["awake"], row["asleep"]) for row in rooms} == {("1", "0")}


def test_many_at_once_are_the_same_as_one_at_a_time(tmp_path: Path) -> None:
    wanted = homes(
        [profile_text("couple"), profile_text("minimal")],
        seeds=[1, 2],
        until=UNTIL,
        days=1,
        time_zone=ZONE,
    )
    for workers in (1, 4):
        _ = export(tmp_path / str(workers), wanted, workers=workers, command="x")
    assert _bytes(tmp_path / "1") == _bytes(tmp_path / "4")

    manifest = json.loads((tmp_path / "1" / "manifest.json").read_text())
    assert manifest["format"] == 1
    assert [home["id"] for home in manifest["homes"]] == [
        "couple-1", "couple-2", "minimal-1", "minimal-2",
    ]  # fmt: skip


def test_made_up_houses_are_each_their_own(tmp_path: Path) -> None:
    arguments = ["export", str(tmp_path / "out"), "--varied", "3", "--seed", "40"]
    assert cli.main([*arguments, "--days", "1", "--until", "2026-03-09T00:00Z"]) == 0
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text())
    assert [home["id"] for home in manifest["homes"]] == [
        "varied-40", "varied-41", "varied-42",
    ]  # fmt: skip
    assert "--varied 3 --seed 40" in manifest["command"]
    text = (tmp_path / "out/homes/varied-41/answers/profile.yaml").read_text()
    assert text == invent(41)


def test_homes_much_alike_share_a_key() -> None:
    house = yaml.safe_load(profile_text("couple"))
    before = likeness(load_text(yaml.safe_dump(house)))
    # Names, sizes and quality are not what makes it another house.
    house["name"] = "other"
    house["rooms"]["office"]["volume"] = 99
    house["rooms"]["office"]["hold"] = {"motion": 5}
    assert likeness(load_text(yaml.safe_dump(house))) == before
    house["rooms"]["office"]["sensors"]["temperature"] = 1
    assert likeness(load_text(yaml.safe_dump(house))) != before


def test_a_folder_with_something_in_it_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "mine.txt").write_text("mine")
    with pytest.raises(ExportError, match="not empty"):
        _ = export(tmp_path, [_home(profile_text("minimal"))], workers=1, command="x")
    assert _bytes(tmp_path) == {"mine.txt": b"mine"}


def test_a_home_that_fails_leaves_no_manifest(tmp_path: Path) -> None:
    broken = Home("broken-1", "name: broken", 1, UNTIL, 1, ZONE)
    with pytest.raises(ExportError, match="broken-1"):
        _ = export(tmp_path / "out", [broken], workers=1, command="x")
    assert not (tmp_path / "out" / "manifest.json").exists()


def test_two_houses_of_one_name_are_refused() -> None:
    text = profile_text("minimal")
    with pytest.raises(ExportError, match="minimal"):
        _ = homes([text, text], seeds=[1], until=UNTIL, days=1, time_zone=ZONE)


@pytest.mark.parametrize("name", ["couple", "family", "home", "minimal"])
def test_a_house_is_found_by_name(name: str) -> None:
    text = load_text(profile_text(name))
    assert text.areas == PROFILES[name].areas


def test_a_projects_own_house_and_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = profile_text("minimal").replace("name: minimal", "name: mine")
    (tmp_path / "profiles").mkdir()
    path = tmp_path / "profiles" / "a.yaml"
    path.write_text(text)
    monkeypatch.setattr(cli, "project", lambda: tmp_path)
    assert profile_text("mine") == text
    assert profile_text(str(path)) == text
    with pytest.raises(ProfileError, match="unknown profile 'nobodys'"):
        _ = profile_text("nobodys")


def test_the_command_says_what_was_run_in_full(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    arguments = ["export", str(out), "--profile", "minimal", "--seeds", "2"]
    assert cli.main([*arguments, "--days", "1", "--until", "2026-03-09T00:00Z"]) == 0
    assert "wrote 2 homes" in capsys.readouterr().out
    command = json.loads((out / "manifest.json").read_text())["command"]
    assert "--seed 1234 --seeds 2 --days 1 --until 2026-03-09T00:00:00+00:00" in command

    assert cli.main(arguments) == 1
    assert "not empty" in capsys.readouterr().err
