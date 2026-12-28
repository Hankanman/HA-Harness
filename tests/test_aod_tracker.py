"""Tests for ``harness aod``: reading and comparing the room tracker."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from harness import cli
from harness.client import ApiError
from harness.instance import Instance
from harness.plugins import PluginError, aod_tracker

MOTION = "binary_sensor.kitchen_motion_1"


def _table(base: float = 0.0) -> list[list[list[float]]]:
    """A table whose every cell says where it is: state, time, previous."""
    return [
        [[base + (s * 4 + t * 2 + p) / 100 for p in range(2)] for t in range(2)]
        for s in range(4)
    ]


STORE: dict[str, Any] = {
    "Kitchen": {
        "channels": [MOTION],
        "kinds": ["pir"],
        "group": "other",
        "fitted_at": "2026-12-23T15:09:18+00:00",
        "params": {"transitions": [], "emissions": [_table()]},
    },
    "Hall": {
        "channels": [],
        "kinds": [],
        "group": "passageway",
        "fitted_at": None,
        "params": None,
    },
}
AREAS: list[dict[str, Any]] = [
    {
        "area_name": "Kitchen",
        "current": {
            "room_tracker": {
                "engaged": False,
                "reason": "collecting history (1.0 of 7 days)",
                "group": "other",
                "channels": {MOTION: "pir"},
                "partial": {MOTION: "learned"},
                "history_days": 1.0,
                "probability": 0.25,
                "on_threshold": 0.5,
                "clear_threshold": 0.03,
                "in_use": False,
            },
            "sensor_kinds": {MOTION: {"kind": "pir", "why": "it says so"}},
        },
    },
    {"area_name": "Hall", "current": {}},
]


class FakeInstance(SimpleNamespace):
    """An instance built ``--with aod``, with ``AREAS`` for its diagnostics."""

    def is_running(self) -> bool:
        return self.running

    def client(self) -> Any:
        def get(path: str) -> Any:
            assert path == "/api/diagnostics/config_entry/E1"
            if self.fails:
                raise ApiError("no")
            return {"data": {"areas": self.areas}}

        return SimpleNamespace(get=get)


@pytest.fixture
def instance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeInstance:
    (tmp_path / ".storage").mkdir()
    made = FakeInstance(
        path=tmp_path,
        running=True,
        fails=False,
        areas=AREAS,
        integrations={"aod": {"entry_id": "E1", "version": "2026.12.4"}},
        profile=SimpleNamespace(
            areas=[SimpleNamespace(slug="kitchen", name="Kitchen")]
        ),
    )
    _store(made, STORE)
    monkeypatch.setattr(Instance, "load", lambda _path: made)
    return made


def _store(instance: FakeInstance, data: Any) -> None:
    path = instance.path / ".storage" / "area_occupancy.room_tracker.E1"
    path.write_text(json.dumps({"version": 1, "data": data}))


def _json(capsys: pytest.CaptureFixture[str], *argv: str) -> Any:
    assert cli.main(["aod", *argv, "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def test_each_cell_is_named_for_where_it_is(instance, capsys) -> None:
    dump = _json(capsys, "emissions")
    assert (dump["kind"], dump["version"]) == ("emissions", "2026.12.4")
    p_on = dump["areas"]["Kitchen"]["sensors"][MOTION]["p_on"]
    assert p_on["active"]["day"] == {"was_off": 0.0, "was_on": 0.01}
    assert p_on["active"]["night"]["was_off"] == 0.02
    assert p_on["phantom"]["night"]["was_on"] == 0.15
    assert dump["areas"]["Hall"]["sensors"] == {}


def test_the_tracker_comes_with_why_a_sensor_is_its_kind(instance, capsys) -> None:
    kitchen = _json(capsys, "tracker")["areas"]["Kitchen"]
    assert kitchen["sensors"] == {MOTION: {"kind": "pir", "why": "it says so"}}
    assert kitchen["on_threshold"] == 0.5
    assert "channels" not in kitchen


def test_as_text(instance, capsys) -> None:
    assert cli.main(["aod", "tracker"]) == 0
    out = capsys.readouterr().out
    assert "Kitchen: not engaged: collecting history" in out
    assert "on at 50.0%, clear at 3.0%, now 25.0%" in out
    assert "pir (part of the room): it says so" in out
    assert "Hall: no tracker" in out
    assert cli.main(["aod", "emissions"]) == 0
    out = capsys.readouterr().out
    assert "phantom       0.1200      0.1300      0.1400      0.1500" in out
    assert "nothing learned yet" in out


def test_engaged_but_not_in_use_says_so() -> None:
    area = {"engaged": True, "in_use": False, "sensors": {}}
    assert "engaged, but not in use" in aod_tracker.format_tracker({"Kitchen": area})


@pytest.mark.parametrize("name", ["kitchen", "Kitchen"])
def test_one_area_by_slug_or_name(instance, capsys, name: str) -> None:
    assert list(_json(capsys, "emissions", "--area", name)["areas"]) == ["Kitchen"]


def test_what_changed_between_two_dumps(instance, capsys, tmp_path) -> None:
    files = tmp_path / "a.json", tmp_path / "b.json"
    files[0].write_text(json.dumps(_json(capsys, "emissions")))
    changed = copy.deepcopy(STORE)
    changed["Kitchen"]["kinds"] = ["presence"]
    table = changed["Kitchen"]["params"]["emissions"][0]
    table[0][0][0] += 0.2
    table[1][0][0] += 0.001  # too little to tell
    changed["Hall"]["fitted_at"] = "now"
    _store(instance, changed)
    files[1].write_text(json.dumps(_json(capsys, "emissions")))
    argv = ["diff", *map(str, files)]
    assert _json(capsys, *argv) == [
        {"area": area, "at": at, "before": before, "after": after}
        for area, at, before, after in (
            ("Kitchen", ["sensors", MOTION, "kind"], "pir", "presence"),
            (
                "Kitchen",
                ["sensors", MOTION, "p_on", "active", "day", "was_off"],
                0,
                0.2,
            ),
            ("Hall", ["fitted_at"], None, "now"),
        )
    ]
    assert len(_json(capsys, *argv, "--min-change", "0.0005")) == 4
    assert cli.main(["aod", *argv]) == 0
    assert f'  sensors {MOTION} kind: "pir" -> "presence"' in capsys.readouterr().out


def test_an_engaged_flag_is_a_change_not_a_number() -> None:
    dumps = [
        {"kind": "tracker", "areas": {"Hall": {"engaged": on, "sensors": {}}}}
        for on in (False, True)
    ]
    found = aod_tracker.differences(*dumps, min_change=5.0)
    assert found == [("Hall", ("engaged",), False, True)]


def test_dumps_of_different_kinds_are_not_compared() -> None:
    with pytest.raises(PluginError, match="the same command"):
        aod_tracker.differences(
            {"kind": "tracker", "areas": {}},
            {"kind": "emissions", "areas": {}},
            min_change=0.1,
        )


@pytest.mark.parametrize(
    ("change", "argv", "message"),
    [
        ({"running": False}, ["tracker"], "not running"),
        ({"fails": True}, ["tracker"], "no diagnostics"),
        ({"areas": None}, ["tracker"], "no areas"),
        ({"areas": []}, ["tracker"], "no areas"),
        ({"integrations": {"aod": {"entry_id": ""}}}, ["tracker"], "not built"),
        (
            {"areas": [{"area_name": "X", "current_error": "bad"}]},
            ["tracker"],
            "X: bad",
        ),
        ({"integrations": {}}, ["emissions"], "not built --with aod"),
        ({}, ["emissions", "--area", "attic"], "no area 'attic'"),
        ({}, ["diff", "nope.json", "nope.json"], "nope.json"),
    ],
)
def test_what_cannot_be_read_says_why(
    instance, capsys, change: dict[str, Any], argv: list[str], message: str
) -> None:
    vars(instance).update(change)
    assert cli.main(["aod", *argv]) == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(
    "broken",
    [
        {"emissions": [_table()[:3]]},
        {"emissions": [_table(), _table()]},
        {"emissions": [0.5]},
        [],
    ],
)
def test_a_store_of_another_shape_is_refused(instance, capsys, broken: Any) -> None:
    store = copy.deepcopy(STORE)
    store["Kitchen"]["params"] = broken or [1]
    _store(instance, store)
    assert cli.main(["aod", "emissions"]) == 2
    assert "shape the harness doesn't know" in " ".join(capsys.readouterr().err.split())


def test_no_store_yet(instance, capsys) -> None:
    (instance.path / ".storage" / "area_occupancy.room_tracker.E1").unlink()
    assert cli.main(["aod", "emissions"]) == 2
    assert "no room tracker store yet" in capsys.readouterr().err


def test_every_label_is_the_integrations_index(instance, capsys) -> None:
    """Its tables are ``[state, night, previous]``: active, still, empty, phantom."""
    p_on = _json(capsys, "emissions")["areas"]["Kitchen"]["sensors"][MOTION]["p_on"]
    found = {
        (state, time, before): round(value * 100)
        for state, times in p_on.items()
        for time, pair in times.items()
        for before, value in pair.items()
    }
    assert found == {
        (state, time, before): s * 4 + t * 2 + p
        for s, state in enumerate(("active", "still", "empty", "phantom"))
        for t, time in enumerate(("day", "night"))
        for p, before in enumerate(("was_off", "was_on"))
    }
    assert cli.main(["aod", "emissions"]) == 0
    heads = [line.split("  ") for line in capsys.readouterr().out.splitlines()]
    head = next(line for line in heads if "day, off" in line)
    assert [part.strip() for part in head if part.strip()] == [
        "day, off",
        "day, on",
        "night, off",
        "night, on",
    ]


def _dumps(before: Any, after: Any) -> list[dict[str, Any]]:
    return [{"kind": "tracker", "areas": areas} for areas in (before, after)]


def test_an_area_only_one_of_them_has() -> None:
    found = aod_tracker.differences(
        *_dumps({"A": {"on": None}, "B": {}}, {"C": {"x": 1}}), min_change=0.1
    )
    assert found == [
        ("A", ("in this file",), True, False),
        ("B", ("in this file",), True, False),
        ("C", ("in this file",), False, True),
    ]


def test_a_first_fit_adds_and_takes_nothing_away() -> None:
    found = aod_tracker.differences(
        *_dumps({"A": {"sensors": {}}}, {"A": {"sensors": {"m": {"kind": "pir"}}}}),
        min_change=0.1,
    )
    assert found == [("A", ("sensors", "m", "kind"), None, "pir")]


@pytest.mark.parametrize(
    ("before", "after", "changed"),
    [(0.5, 0.25, True), (0.25, 0.5, True), (0.5, 0.375, False), (1, True, True)],
)
def test_what_counts_as_a_change(before: Any, after: Any, changed: bool) -> None:
    dumps = _dumps({"A": {"p": before}}, {"A": {"p": after}})
    assert bool(aod_tracker.differences(*dumps, min_change=0.25)) is changed


@pytest.mark.parametrize("cell", [float("nan"), 7, -0.1, "0.5", True, None])
def test_a_chance_that_is_none_is_refused(instance, capsys, cell: Any) -> None:
    store = copy.deepcopy(STORE)
    store["Kitchen"]["params"]["emissions"][0][2][1][0] = cell
    _store(instance, store)
    assert cli.main(["aod", "emissions"]) == 2
    assert "doesn't know" in capsys.readouterr().err


@pytest.mark.parametrize("data", [None, [], "x"])
def test_a_store_without_areas_is_refused(instance, capsys, data: Any) -> None:
    _store(instance, data)
    assert cli.main(["aod", "emissions"]) == 2
    assert "not a store this module knows" in capsys.readouterr().err


@pytest.mark.parametrize(
    "text",
    [
        '{"kind": ["x"], "areas": {}}',
        '{"kind": {}, "areas": {}}',
        '{"kind": "tracker", "areas": []}',
        '{"kind": "tracker", "areas": {"A": {"p": NaN}}}',
        "[]",
        "nonsense",
    ],
)
def test_a_file_no_command_saved_is_refused(capsys, tmp_path, text: str) -> None:
    path = tmp_path / "x.json"
    path.write_text(text)
    assert cli.main(["aod", "diff", str(path), str(path)]) == 2
    assert "error" in capsys.readouterr().err
