"""Tests for ``harness realism``. Every recording in here is made up."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import json
from pathlib import Path
import sqlite3

import pytest

from harness import cli
from harness.realism import command
from harness.realism.measure import DAY, HOUR
from harness.realism.recorder import RecorderError, read

START = datetime(2026, 11, 2, tzinfo=UTC).timestamp()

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


def _recorder(
    path: Path,
    entities: Mapping[str, tuple[str | None, Rows]],
    runs: Sequence[tuple[float, float | None]] = ((0, None),),
) -> Path:
    """A recorder in Home Assistant's schema, as much of it as is read."""

    def written(at: float) -> str:
        return datetime.fromtimestamp(START + at, UTC).strftime("%Y-%m-%d %H:%M:%S.%f")

    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE recorder_runs (run_id INTEGER, start TEXT, "end" TEXT);
        CREATE TABLE states_meta (metadata_id INTEGER, entity_id TEXT);
        CREATE TABLE state_attributes (attributes_id INTEGER, shared_attrs TEXT);
        CREATE TABLE states (metadata_id INTEGER, state TEXT, last_updated_ts REAL,
                             attributes_id INTEGER);
        """
    )
    for number, (a, b) in enumerate(runs):
        ended = None if b is None else written(b)
        db.execute(
            "INSERT INTO recorder_runs VALUES (?, ?, ?)", (number, written(a), ended)
        )
    for number, (entity, (device_class, rows)) in enumerate(entities.items()):
        attributes = {"friendly_name": "Secret"}
        if device_class:
            attributes["device_class"] = device_class
        db.execute("INSERT INTO states_meta VALUES (?, ?)", (number, entity))
        db.execute(
            "INSERT INTO state_attributes VALUES (?, ?)",
            (number, json.dumps(attributes)),
        )
        db.executemany(
            "INSERT INTO states VALUES (?, ?, ?, ?)",
            [(number, state, START + at, number) for at, state in rows],
        )
    db.commit()
    db.close()
    return path


@pytest.fixture
def recorder(tmp_path: Path) -> Path:
    return _recorder(
        tmp_path / "real.db",
        {
            "binary_sensor.secret_hall_pir": ("motion", _pulses(HOUR, 60, 3 * DAY)),
            "binary_sensor.secret_result": ("occupancy", _pulses(HOUR, 60, 3 * DAY)),
            "sensor.secret_battery": ("battery", [(0.0, "90")]),
            "light.secret_lamp": (None, [(0.0, "on"), (3 * DAY, "off")]),
        },
        runs=[(0, DAY), (1.5 * DAY, None)],
    )


class TestReading:
    def test_kinds_outages_and_window(self, recorder) -> None:
        home, others = read(recorder, days=2)
        assert [sensor.kind.label for sensor in home.sensors] == ["motion", "occupancy"]
        assert others == 1
        assert home.end - home.start == 2 * DAY
        assert home.start == START + DAY
        # Off as the window opens, and it knows the state it was in then.
        assert home.outages == [(START + DAY, START + 1.5 * DAY)]
        assert home.sensors[0].states[0][0] <= home.start

    def test_what_is_excluded(self, recorder) -> None:
        home, _ = read(recorder, days=2, exclude=["binary_sensor.*_result"])
        assert [sensor.kind.label for sensor in home.sensors] == ["motion"]

    def test_nothing_is_written(self, recorder) -> None:
        before = recorder.read_bytes()
        recorder.chmod(0o400)
        _ = read(recorder, days=14)
        assert recorder.read_bytes() == before
        assert [path.name for path in recorder.parent.iterdir()] == ["real.db"]

    def test_what_cannot_be_read(self, tmp_path) -> None:
        with pytest.raises(RecorderError, match="no such file"):
            _ = read(tmp_path / "none.db", days=2)
        (tmp_path / "text.db").write_text("not a database, but long enough" * 9)
        with pytest.raises(RecorderError, match="can't be read"):
            _ = read(tmp_path / "text.db", days=2)
        short = _recorder(
            tmp_path / "s.db", {"lock.a": (None, [(0, "locked"), (9, "unlocked")])}
        )
        with pytest.raises(RecorderError, match="less than two days"):
            _ = read(short, days=2)


class TestCommand:
    @pytest.fixture(autouse=True)
    def here(self, monkeypatch, tmp_path) -> None:
        """Live the homes in this process, which the tests can afford few of."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(
            command,
            "_live",
            lambda text, start, days, args: command.generated(
                text or command.invent(3), 3, start, days, args.time_zone
            ),
        )

    def test_figures_and_nothing_else_come_out(self, recorder, capsys) -> None:
        assert cli.main(["realism", str(recorder), "--save", "f.json"]) == 0
        shown = capsys.readouterr().out
        saved = Path("f.json").read_text()
        assert "motion  (1 here" in shown
        assert "not compared: 1 of other kinds, 0 with" in shown
        for text in (shown.replace(str(recorder), ""), saved):
            assert "secret" not in text.lower()
            assert "2026-" not in text  # a date; the version has a dot
            assert "sensor." not in text
        figures = json.loads(saved)["figures"]
        assert {f["kind"] for f in figures} == {"motion", "occupancy"}
        allowed = {
            "kind",
            "sensors",
            "generated_sensors",
            "measure",
            "real",
            "generated",
        }
        assert all(set(f) == allowed | {"verdict"} for f in figures)

    def test_a_house_of_your_own(self, recorder, capsys) -> None:
        assert cli.main(["realism", str(recorder), "--profile", "minimal"]) == 0
        assert "generated homes" in capsys.readouterr().out

    def test_refusals(self, recorder, capsys) -> None:
        Path("f.json").write_text("mine")
        assert cli.main(["realism", str(recorder), "--save", "f.json"]) == 1
        assert "already there" in capsys.readouterr().err
        assert Path("f.json").read_text() == "mine"
        assert cli.main(["realism", str(recorder), "--exclude", "*"]) == 1
        assert "no sensors" in capsys.readouterr().err
        assert cli.main(["realism", str(recorder), "--profile", "nope"]) == 1
        assert "unknown profile" in capsys.readouterr().err
