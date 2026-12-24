"""Tests for playing a scenario against an instance."""

from __future__ import annotations

import contextlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sqlite3
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from harness import cli, play, scenario, score
from harness.client import ApiError
from harness.instance import Instance
from harness.instance.base import MARKER
from harness.mock_config import device_spec, knob_entity
from harness.plugins import household
from harness.profiles import CHANNELS, PROFILES

HOUSE = """
name: tiny
description: Two rooms
rooms:
  lounge:
    purpose: social
    sensors: {motion: 2, media: 1, temperature: 1, button: 1}
    faults: [{sensor: motion, index: 2, kind: dropouts}]
    occupancy: {night: 0, morning: 0.5, day: 0.5, evening: 0.5}
  hall:
    purpose: utility
    sensors: {motion: 1}
    occupancy: {night: 0, morning: 0, day: 0, evening: 0}
"""


NEVER = play.Played(
    datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 1, 0, 10, tzinfo=UTC), 0.0
)


def entity_for(slug: str) -> str:
    return f"binary_sensor.{slug}_occupied"


class Clock:
    """A clock that only moves when something sleeps on it."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class House:
    """Home Assistant as the player sees it: sensors that mirror helpers."""

    def __init__(self, profile, clock: Clock) -> None:
        self.clock = clock
        self.found: dict[str, str] = {entity_for(a.slug): "off" for a in profile.areas}
        self.mirrors: dict[str, str] = {}
        self.calls: list[tuple[float, str, str]] = []
        self.presses = 0
        self.broken: set[str] = set()
        for area in profile.areas:
            for channel, count in area.channels.items():
                spec = CHANNELS[channel]
                for index in range(1, count + 1):
                    knob = knob_entity(area, channel, index)
                    self.found[knob] = "20.0" if spec.is_numeric else spec.idle_state
                    self.found[f"{knob}_online".replace("select", "boolean")] = "on"
        for entity in device_spec(profile)["entities"]:
            self.mirrors[entity["knob"]] = entity["entity_id"]
            self.found[entity["entity_id"]] = self.found[entity["knob"]]

    def states(self) -> list[dict[str, Any]]:
        return [{"entity_id": e, "state": s} for e, s in self.found.items()]

    def state(self, entity: str) -> dict[str, Any] | None:
        if entity not in self.found:
            return None
        return {"state": self.found[entity], "attributes": {"friendly_name": entity}}

    def set_state(self, knob: str, state: str) -> None:
        self.calls.append((self.clock() - 100, knob, state))
        if knob in self.broken:
            raise ApiError("no")
        if state == scenario.PRESS:
            self.presses += 1
            return
        changed, self.found[knob] = self.found[knob] != state, state
        # As in Home Assistant, setting a helper to what it is changes nothing.
        if changed and knob in self.mirrors:
            self.found[self.mirrors[knob]] = state

    def post(self, path: str, payload: dict[str, Any]) -> None:
        assert payload["attributes"], "an overwritten state keeps its attributes"
        self.found[path.removeprefix("/api/states/")] = payload["state"]

    def call_service(self, domain: str, service: str, data: dict[str, str]) -> None:
        assert (domain, service) == ("homeassistant", "update_entity")
        knob = next(k for k, e in self.mirrors.items() if e == data["entity_id"])
        self.found[data["entity_id"]] = self.found[knob]


@pytest.fixture
def load(tmp_path: Path):
    (tmp_path / "tiny.yaml").write_text(HOUSE)

    def _load(events: str = "[]", extra: str = "", top: str = "") -> scenario.Scenario:
        path = tmp_path / "it.yaml"
        path.write_text(
            f"profile: tiny.yaml\nduration: 10m\n{top}\n"
            f"rooms:\n  lounge:\n    events: {events}\n{extra}"
        )
        return scenario.load(path)

    return _load


def _play(script: scenario.Scenario, watch: str | None = None):
    """Play a script; returns the house, what was played and what ``watch`` showed."""
    clock = Clock()
    house = House(script.profile, clock)
    seen: list[str] = []
    played = play.play(
        house,  # type: ignore[arg-type]
        script,
        log=lambda _line: seen.append(house.found[watch]) if watch else None,
        sleep=clock.sleep,
        clock=clock,
    )
    return house, played, seen


class TestPlaying:
    def test_events_land_when_they_say_and_it_runs_to_the_end(self, load) -> None:
        script = load(
            "[{at: 3s, sensor: motion_1, state: on, for: 7s},"
            " {at: 5s, sensor: media_1, state: playing}]"
        )
        house, played, _ = _play(script)
        assert house.calls == [
            (3, "input_boolean.mock_lounge_motion_1", "on"),
            (5, "input_select.mock_lounge_media_1", "playing"),
            (10, "input_boolean.mock_lounge_motion_1", "off"),
        ]
        assert house.clock() == 700
        assert played.end - played.start == timedelta(minutes=10)
        assert played.latest == 0

    def test_unavailable_and_back_to_the_same_state(self, load) -> None:
        # The helper never moved, so nothing but being told brings it back.
        script = load(
            "[{at: 1s, sensor: media_1, state: playing},"
            " {at: 2s, sensor: media_1, state: unavailable, for: 5s}]"
        )
        _, _, seen = _play(script, "media_player.lounge_media_1")
        assert seen == ["playing", "unavailable", "playing"]

    def test_a_number_goes_back_to_its_reading(self, load) -> None:
        script = load("[{at: 1s, sensor: temperature_1, state: 25, for: 5s}]")
        _, _, seen = _play(script, "sensor.lounge_temperature_1")
        assert seen == ["25", "20.0"]

    def test_a_button_coming_back_is_not_pressed_again(self, load) -> None:
        script = load(
            "[{at: 1s, sensor: button_1, state: press},"
            " {at: 2s, sensor: button_1, state: unavailable, for: 5s}]"
        )
        house, _, _ = _play(script)
        assert house.presses == 1

    def test_a_failed_change_stops_it_and_says_when(self, load) -> None:
        script = load("[{at: 90s, sensor: motion_1, state: on}]")
        clock = Clock()
        house = House(script.profile, clock)
        house.broken.add("input_boolean.mock_lounge_motion_1")
        with pytest.raises(play.PlayError, match="at 0:01:30: no"):
            play.play(house, script, sleep=clock.sleep, clock=clock)  # type: ignore[arg-type]

    def test_a_sensor_that_does_not_follow_stops_it(self, load) -> None:
        script = load("[{at: 0s, sensor: motion_1, state: on}]")
        clock = Clock()
        house = House(script.profile, clock)
        house.mirrors.clear()
        with pytest.raises(play.PlayError, match="shows 'off', not 'on'"):
            play.play(house, script, sleep=clock.sleep, clock=clock)  # type: ignore[arg-type]

    def test_a_thing_that_drops_off_when_off_shows_that(self, tmp_path) -> None:
        house = HOUSE.replace(
            "{sensor: motion, index: 2, kind: dropouts}",
            "{sensor: media, kind: unavailable_when_off}",
        )
        (tmp_path / "tiny.yaml").write_text(house)
        path = tmp_path / "it.yaml"
        path.write_text(
            "profile: tiny.yaml\nduration: 10m\nrooms:\n  lounge:\n    events:\n"
            "      - {at: 1s, sensor: media_1, state: playing, for: 5s}\n"
        )
        script = scenario.load(path)
        clock = Clock()
        house = House(script.profile, clock)
        real = house.set_state

        def set_state(knob: str, state: str) -> None:
            real(knob, state)
            house.found["media_player.lounge_media_1"] = (
                "unavailable" if state == "off" else state
            )

        house.set_state = set_state  # type: ignore[method-assign]
        play.play(house, script, log=lambda _: None, sleep=clock.sleep, clock=clock)  # type: ignore[arg-type]
        assert house.found["media_player.lounge_media_1"] == "unavailable"


class TestSettling:
    def _settle(self, script, clear_after: float | None, left_on: str | None = None):
        clock = Clock()
        house = House(script.profile, clock)
        house.found[entity_for("hall")] = "on"
        if left_on:
            house.found[left_on] = "on"

        def sleep(seconds: float) -> None:
            clock.sleep(seconds)
            if clear_after is not None and clock() - 100 >= clear_after:
                house.found[entity_for("hall")] = "off"

        busy = play.settle(
            house,  # type: ignore[arg-type]
            script,
            entity_for,
            sleep=sleep,
            clock=clock,
        )
        return busy, clock() - 100, house

    def test_it_waits_for_every_room_to_stay_clear(self, load) -> None:
        busy, took, house = self._settle(
            load(), 60, left_on="input_boolean.mock_lounge_motion_1"
        )
        assert busy == []
        assert took == 60 + play.QUIET_SECONDS
        # A sensor left on is stilled; ones already idle are left alone.
        assert house.calls == [(0, "input_boolean.mock_lounge_motion_1", "off")]

    def test_it_names_a_room_that_never_clears(self, load) -> None:
        busy, took, _ = self._settle(load(top="settle: 1m"), None)
        assert (busy, took) == ([entity_for("hall")], 60)

    def test_a_scripted_room_needs_an_entity(self, load) -> None:
        script = load()
        clock = Clock()
        with pytest.raises(play.PlayError, match=r"sensor\.lounge doesn't exist"):
            play.settle(House(script.profile, clock), script, "sensor.{}".format)  # type: ignore[arg-type]

    def test_a_peak_that_does_not_exist_is_refused_before_the_wait(self, load) -> None:
        script = load(extra="    peak: sensor.nothing\n")
        clock = Clock()
        with pytest.raises(play.PlayError, match=r"sensor\.nothing doesn't exist"):
            play.settle(
                House(script.profile, clock),  # type: ignore[arg-type]
                script,
                entity_for,
                sleep=clock.sleep,
                clock=clock,
            )
        assert clock() == 100

    def test_a_household_is_home_and_awake(self) -> None:
        profile = PROFILES["family"]
        assert profile.household is not None
        wanted = play.still_house(profile)
        home = [k for k in wanted if k.endswith("_home") and "_person_" in k]
        assert len(home) >= len(profile.household.people)
        assert all(wanted[knob] == "on" for knob in home)
        assert all(wanted[k] in ("off", "0") for k in wanted if "sleep" in k)


def _record(path: Path, start: datetime, states: list[tuple[str, float, str]]) -> None:
    """A recorder database holding ``(entity, seconds after start, state)``."""
    db = sqlite3.connect(path / "home-assistant_v2.db")
    db.execute("CREATE TABLE states_meta (metadata_id INTEGER, entity_id TEXT)")
    db.execute(
        "CREATE TABLE states (metadata_id INTEGER, state TEXT, last_updated_ts REAL)"
    )
    ids = {entity: n for n, entity in enumerate(dict.fromkeys(e for e, _, _ in states))}
    db.executemany(
        "INSERT INTO states_meta VALUES (?, ?)", [(n, e) for e, n in ids.items()]
    )
    db.executemany(
        "INSERT INTO states VALUES (?, ?, ?)",
        [(ids[e], state, start.timestamp() + at) for e, at, state in states],
    )
    db.commit()
    db.close()


class TestResults:
    def test_the_truth_the_answer_and_the_peak(self, load, tmp_path) -> None:
        script = load(
            extra=(
                "    occupied: [{from: 0s, to: 2m}]\n    peak: sensor.lounge_chance\n"
            )
        )
        start = datetime.now(UTC) - timedelta(hours=1)
        played = play.Played(start, start + timedelta(minutes=10), 0.0)
        play.write_truth(tmp_path, script, played)
        lounge, chance = entity_for("lounge"), "sensor.lounge_chance"
        _record(
            tmp_path,
            start,
            [
                (lounge, -900, "on"),
                (lounge, -600, "off"),
                (lounge, 30, "on"),
                (lounge, 40, "on"),  # only an attribute changed
                (lounge, 240, "off"),
                (lounge, 700, "on"),  # after the script
                (chance, -900, "0.99"),
                (chance, -600, "0.1"),
                (chance, 30.2, "0.8"),
                (chance, 30.4, "0.95"),  # for a fifth of a second
                (chance, 30.6, "0.7"),
                (chance, 50, "unavailable"),
                (chance, 700, "1"),
            ],
        )
        (result,) = play.results(tmp_path, script, played, entity_for)
        assert result.before == "off"
        assert [(round(at), state) for at, state in result.changes] == [
            (30, "on"),
            (240, "off"),
        ]
        assert result.score.missed_minutes == 0.5
        assert result.score.false_minutes == 2
        assert result.peak == (0.95, pytest.approx(30.4, abs=0.01))
        text = play.format_results([result])
        assert "0:00:30  on" in text
        assert "0.5 min missed, 2.0 min falsely on" in text
        assert "peaked at 0.95, 0:00:30.4 in" in text

    def test_an_entity_with_no_history_is_an_error(self, load, tmp_path) -> None:
        script = load()
        start = datetime.now(UTC) - timedelta(hours=1)
        played = play.Played(start, start + timedelta(minutes=10), 0.0)
        play.write_truth(tmp_path, script, played)
        _record(tmp_path, start, [("sensor.x", 0, "1")])
        with pytest.raises(play.PlayError, match="nothing was recorded"):
            play.results(tmp_path, script, played, entity_for)


class TestCommand:
    @pytest.fixture
    def built(self, monkeypatch, tmp_path) -> list[dict[str, Any]]:
        """Stand in for building and running Home Assistant."""
        monkeypatch.chdir(tmp_path)
        made: list[dict[str, Any]] = []

        def create(path: Path, **options: Any) -> Any:
            made.append(options)
            path.mkdir(parents=True)
            (path / MARKER).write_text(json.dumps({"building": True}))
            return SimpleNamespace(path=path)

        monkeypatch.setattr(Instance, "create", create)
        monkeypatch.setattr(
            "harness.plugins.household.play_in",
            lambda *_: [household.Run(NEVER, [], ["it was late"])],
        )
        return made

    def _run(self, tmp_path: Path, *options: str) -> int:
        return cli.main(["scenario", str(tmp_path / "it.yaml"), *options])

    def test_without_an_integration_nothing_is_built(
        self, load, built, tmp_path
    ) -> None:
        load()
        assert self._run(tmp_path) == 0
        assert built == []

    @pytest.mark.parametrize("keep", [False, True])
    def test_it_learns_in_the_scenarios_house(
        self, load, built, tmp_path, capsys, keep: bool
    ) -> None:
        load(top="learn: 3")
        options = ["--with", "household", "--entity", "binary_sensor.{area}_x"]
        assert self._run(tmp_path, *options, *(["--keep"] if keep else [])) == 0
        assert "warning: it was late" in capsys.readouterr().err
        assert built[0]["days"] == 3
        assert built[0]["profile_name"] == str(tmp_path / "tiny.yaml")
        assert bool(list((tmp_path / "instances").iterdir())) is keep

    def test_ctrl_c_deletes_what_it_was_building(
        self, load, built, tmp_path, monkeypatch
    ) -> None:
        def interrupted(*_: Any) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr("harness.plugins.household.play_in", interrupted)
        load()
        options = ("--with", "household", "--entity", "binary_sensor.{area}_x")
        with contextlib.suppress(KeyboardInterrupt):
            self._run(tmp_path, *options)
        assert built
        assert not list((tmp_path / "instances").iterdir())

    def test_nothing_to_grade_is_refused_before_building(
        self, load, built, tmp_path, capsys
    ) -> None:
        load()
        assert self._run(tmp_path, "--with", "household") == 2
        assert "pass --entity" in capsys.readouterr().err
        assert built == []

    def test_a_failure_leaves_the_instance(
        self, load, built, tmp_path, monkeypatch, capsys
    ) -> None:
        def fail(*_: Any) -> None:
            raise play.PlayError("at 0:00:01: no")

        monkeypatch.setattr("harness.plugins.household.play_in", fail)
        load()
        options = ("--with", "household", "--entity", "binary_sensor.{area}_x")
        assert self._run(tmp_path, *options) == 2
        assert "at 0:00:01: no" in capsys.readouterr().err
        assert len(list((tmp_path / "instances").iterdir())) == 1


class Running:
    """An instance that is already up, as ``play_in`` handles one."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.calls: list[str] = []

    def start(self) -> str:
        self.calls.append("start")
        return self.path.name

    def wait_until_ready(self) -> None: ...

    def wait_for_running(self) -> None: ...

    def stop(self) -> None:
        self.calls.append("stop")


class TestSideBySide:
    @pytest.fixture
    def stages(self, tmp_path, monkeypatch) -> list[household.Stage]:
        monkeypatch.setattr(play, "settle", lambda *_a, **_k: [])
        monkeypatch.setattr(play, "write_truth", lambda *_: None)
        monkeypatch.setattr(play, "results", lambda path, *_: [path.name])
        return [
            household.Stage(name, Running(tmp_path / name), entity_for)  # type: ignore[arg-type]
            for name in ("a", "b")
        ]

    def test_every_version_plays_at_the_same_moment(
        self, load, stages, monkeypatch
    ) -> None:
        together = threading.Barrier(2)

        def played(*_a: Any, **_k: Any) -> play.Played:
            together.wait(timeout=10)  # breaks if they take turns
            return NEVER

        monkeypatch.setattr(play, "play", played)
        runs = household.play_in(stages, load())
        assert [run.rooms for run in runs] == [["a"], ["b"]]
        assert [stage.instance.calls for stage in stages] == [["start", "stop"]] * 2

    def test_one_failure_ends_the_others_at_once(
        self, load, stages, monkeypatch
    ) -> None:
        def played(client: str, *_a: Any, sleep: Any, **_k: Any) -> play.Played:
            if client == "b":
                raise play.PlayError("b broke")
            sleep(20)
            return NEVER

        monkeypatch.setattr(play, "play", played)
        began = time.monotonic()
        with pytest.raises(play.PlayError, match="^b: b broke"):
            household.play_in(stages, load())
        assert time.monotonic() - began < 10
        assert [stage.instance.calls for stage in stages] == [["start", "stop"]] * 2

    def test_they_settle_at_once_and_a_failure_there_ends_it_too(
        self, load, stages, monkeypatch
    ) -> None:
        together = threading.Barrier(2)

        def settled(client: str, *_a: Any, sleep: Any, **_k: Any) -> list[str]:
            together.wait(timeout=10)
            if client == "a":
                raise ApiError("a broke")
            sleep(20)
            return []

        monkeypatch.setattr(play, "settle", settled)
        began = time.monotonic()
        with pytest.raises(play.PlayError, match="^a: a broke"):
            household.play_in(stages, load())
        assert time.monotonic() - began < 10

    def test_one_of_them_tells_the_events_and_every_truth_is_written(
        self, load, stages, monkeypatch, capsys
    ) -> None:
        def played(client: str, *_a: Any, log: Any, **_k: Any) -> play.Played:
            log(f"event in {client}")
            return play.Played(NEVER.start, NEVER.end, 2.0 if client == "b" else 0.0)

        written: list[str] = []
        monkeypatch.setattr(play, "play", played)
        monkeypatch.setattr(
            play, "write_truth", lambda path, *_: written.append(path.name)
        )
        a, b = household.play_in(stages, load())
        assert capsys.readouterr().out.count("event in") == 1
        assert written == ["a", "b"]
        assert a.warnings == []
        assert "2.0s late" in b.warnings[0]

    def test_a_room_that_never_cleared_is_told_of_its_own_version(
        self, load, stages, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            play, "settle", lambda client, *_a, **_k: ["x"] if client == "b" else []
        )
        monkeypatch.setattr(play, "play", lambda *_a, **_k: NEVER)
        a, b = household.play_in(stages, load())
        assert a.warnings == []
        assert "still not clear" in b.warnings[0]

    def test_a_restart_that_held_things_up_is_told(
        self, load, stages, monkeypatch
    ) -> None:
        held = replace(NEVER, held_up=7.0)
        monkeypatch.setattr(play, "play", lambda *_a, **_k: held)
        a, _ = household.play_in(stages, load())
        assert "still starting after a restart" in a.warnings[0]
        assert "7.0s" in a.warnings[0]

    def test_each_can_be_restarted(self, load, stages, monkeypatch) -> None:
        given: list[play.Power] = []

        def played(*_a: Any, power: play.Power, **_k: Any) -> play.Played:
            power.stop()
            given.append(power)
            return NEVER

        monkeypatch.setattr(play, "play", played)
        _ = household.play_in(stages, load())
        assert len(given) == 2
        assert all(
            stage.instance.calls.count("stop") >= 2  # type: ignore[attr-defined]
            for stage in stages
        )


def test_the_truth_is_added_to_what_was_lived(load, tmp_path) -> None:
    script = load(extra="    occupied: [{from: 1m, to: 2m}]\n")
    start = datetime.now(UTC) - timedelta(hours=1)
    lived = (start - timedelta(days=1), start - timedelta(hours=1))
    log = score.TruthLog(tmp_path / score.TRUTH_FILE)
    log.window(*lived)
    play.write_truth(
        tmp_path, script, play.Played(start, start + timedelta(minutes=10), 0.0)
    )
    truth = score.load_truth(tmp_path)
    assert truth.covered == [lived, (start, start + timedelta(minutes=10))]
    minute = timedelta(minutes=1)
    assert truth.occupied == {"Lounge": [(start + minute, start + 2 * minute)]}


class PersonClient:
    """Home Assistant with one person's helpers and home sensor."""

    def __init__(self, *, stuck: bool = False) -> None:
        self.moves: list[tuple[str, str]] = []
        self.stuck = stuck

    def set_state(self, knob: str, state: str) -> None:
        self.moves.append((knob, state))

    def state(self, entity: str) -> dict[str, str]:
        assert entity == "binary_sensor.ann_home"
        return {"state": "on" if self.stuck else dict(self.moves)[ANN_HOME]}


ANN_HOME = "input_boolean.mock_person_ann_home"


def _ann(tmp_path: Path) -> scenario.Scenario:
    (tmp_path / "tiny.yaml").write_text(
        HOUSE + "people:\n  - {id: ann, name: Ann, "
        "role: home_worker, phone: true, bedroom: lounge}\n"
    )
    path = tmp_path / "it.yaml"
    path.write_text(
        "profile: tiny.yaml\nduration: 10m\nrooms: {lounge: {}}\n"
        "people: {ann: [{at: 1m, state: away}, {at: 2m, state: home}]}\n"
    )
    return scenario.load(path)


def test_a_phone_leaves_first_and_comes_back_last(tmp_path: Path) -> None:
    clock, client, lines = Clock(), PersonClient(), []
    play.play(
        client,  # type: ignore[arg-type]
        _ann(tmp_path),
        log=lines.append,
        sleep=clock.sleep,
        clock=clock,
    )
    phone = "input_boolean.mock_person_ann_phone_home"
    room = "input_select.mock_person_ann_area"
    assert client.moves == [
        (room, "Away"),
        (phone, "off"),
        (ANN_HOME, "off"),
        (ANN_HOME, "on"),
        (phone, "on"),
        (room, "Unknown"),
    ]
    assert [line.split("  ")[-1] for line in lines] == [
        "Ann leaves home",
        "Ann comes home",
    ]


def test_someone_who_does_not_leave_stops_the_run(tmp_path: Path) -> None:
    clock = Clock()
    with pytest.raises(play.PlayError, match="0:01:00: binary_sensor.ann_home shows"):
        play.play(
            PersonClient(stuck=True),  # type: ignore[arg-type]
            _ann(tmp_path),
            log=lambda _line: None,
            sleep=clock.sleep,
            clock=clock,
        )


class Machine:
    """What stops and starts ``House``, taking its time over both."""

    def __init__(self, house: House, *, forgets: bool = False) -> None:
        self.house = house
        self.forgets = forgets
        self.log: list[tuple[str, float]] = []
        self.started_with: dict[str, str] = {}

    def stop(self) -> None:
        self.log.append(("stop", self.house.clock() - 100))
        self.house.clock.sleep(2)

    def start(self, helpers: dict[str, str]) -> None:
        self.log.append(("start", self.house.clock() - 100))
        self.started_with = helpers
        if not self.forgets:
            self.house.found |= helpers
        for knob, entity in self.house.mirrors.items():
            self.house.found[entity] = self.house.found[knob]
        self.house.clock.sleep(10)


def _restart(script: scenario.Scenario, *, forgets: bool = False):
    clock = Clock()
    house = House(script.profile, clock)
    machine = Machine(house, forgets=forgets)
    lines: list[str] = []
    played = play.play(
        house,  # type: ignore[arg-type]
        script,
        power=play.Power(machine.stop, machine.start),
        log=lines.append,
        sleep=clock.sleep,
        clock=clock,
    )
    return house, machine, played, lines


MOTION = "input_boolean.mock_lounge_motion_1"


def test_what_happens_while_it_is_down_is_there_when_it_is_back(load) -> None:
    script = load(
        "[{at: 1m, sensor: motion_1, state: on}, {at: 1m, sensor: media_1, "
        "state: playing}, {at: 3m, sensor: media_1, state: paused}, "
        "{at: 6m, sensor: motion_1, state: off}]",
        top="restarts: [{at: 2m, for: 2m}]",
    )
    house, machine, played, lines = _restart(script)
    assert machine.log == [("stop", 120), ("start", 240)]
    # Still on from before, and paused meanwhile without being told so.
    assert machine.started_with[MOTION] == "on"
    assert machine.started_with["input_select.mock_lounge_media_1"] == "paused"
    assert [at for at, knob, _ in house.calls] == [60, 60, 360]
    assert len(played.stopped) == 1
    assert played.latest == 0
    assert any("paused (while it is down)" in line for line in lines)
    assert any("0:04:10  Home Assistant is back" in line for line in lines)


def test_what_is_due_before_it_is_back_lands_late(load) -> None:
    script = load(
        "[{at: 65s, sensor: motion_1, state: on}]", top="restarts: [{at: 1m}]"
    )
    house, machine, played, lines = _restart(script)
    assert machine.log == [("stop", 60), ("start", 62)]
    assert house.calls == [(72, MOTION, "on")]
    # Its own fault, not that of a busy machine.
    assert (played.held_up, played.latest) == (7, 0)
    assert any("(7.0s late)" in line for line in lines)


def test_a_helper_that_comes_back_wrong_stops_the_run(load) -> None:
    script = load(
        "[{at: 90s, sensor: motion_1, state: on}]", top="restarts: [{at: 1m, for: 1m}]"
    )
    with pytest.raises(play.PlayError, match="0:01:00: .*motion_1 came back as 'off'"):
        _restart(script, forgets=True)


def test_a_restart_as_the_script_ends_is_told(load) -> None:
    script = load(top="restarts: [{at: 1m}, {at: 9m55s}]")
    _, _, played, _ = _restart(script)
    assert played.held_up == 7  # back at 10:07, in a ten minute script


def test_a_sensor_unavailable_only_while_it_is_down(load) -> None:
    """It never reaches the helper, or a button's would be nonsense."""
    script = load(
        "[{at: 70s, sensor: motion_1, state: unavailable, for: 10s}, "
        "{at: 71s, sensor: media_1, state: unknown, for: 5s}, "
        # Nothing comes after this one to put its helper right again.
        "{at: 72s, sensor: button_1, state: unavailable, for: 5s}]",
        top="restarts: [{at: 1m, for: 1m}]",
    )
    house, machine, _, _ = _restart(script)
    assert not {"unavailable", "unknown"} & set(machine.started_with.values())
    assert machine.started_with[MOTION] == "off"
    assert house.calls == []


def test_a_restart_comes_first_and_takes_all_until_it_is_over(load) -> None:
    script = load(
        "[{at: 1m, sensor: motion_1, state: on}, "
        "{at: 2m, sensor: motion_1, state: off}]",
        top="restarts: [{at: 1m, for: 1m}]",
    )
    house, machine, played, _ = _restart(script)
    assert house.calls == []
    assert machine.started_with[MOTION] == "off"
    assert played.held_up == 0


def test_a_restart_needs_something_to_restart(load) -> None:
    with pytest.raises(play.PlayError, match="can't be done here"):
        _play(load(top="restarts: [{at: 1m}]"))


def test_helpers_start_as_they_were_and_the_file_is_put_back(tmp_path: Path) -> None:
    path = tmp_path / "configuration.yaml"
    original = (
        "# a comment\ninput_boolean:\n  a: {name: A, initial: 'off'}\n  b: {name: B}\n"
        "input_number:\n  n: {initial: 1}\n"
    )
    path.write_text(original)
    helpers = {
        "input_boolean.a": "on",
        "input_boolean.b": "off",
        "input_number.n": "7.5",
        "input_select.elsewhere": "x",
    }
    instance: Any = SimpleNamespace(path=tmp_path)
    with household.starting_with(instance, helpers):
        config = yaml.safe_load(path.read_text())
    assert config["input_boolean"]["a"]["initial"] == "on"
    assert config["input_boolean"]["b"]["initial"] == "off"
    assert config["input_number"]["n"]["initial"] == 7.5
    assert "input_select" not in config
    assert path.read_text() == original


def test_restarting_waits_until_it_is_ready_with_the_helpers_in_place(
    tmp_path: Path,
) -> None:
    path = tmp_path / "configuration.yaml"
    path.write_text("input_boolean:\n  a: {initial: 'off'}\n")
    done: list[str] = []

    def start() -> None:
        config = yaml.safe_load(path.read_text())
        done.append(f"start with {config['input_boolean']['a']['initial']}")

    instance: Any = SimpleNamespace(
        path=tmp_path,
        stop=lambda: done.append("stop"),
        start=start,
        wait_until_ready=lambda: done.append("ready"),
        wait_for_running=lambda: done.append("running"),
    )
    power = household._power(instance)  # noqa: SLF001
    power.stop()
    power.start({"input_boolean.a": "on"})
    assert done == ["stop", "start with on", "ready", "running"]


def test_a_helper_that_says_nothing_is_not_started_with_it() -> None:
    states = {
        "input_boolean.a": "on",
        "input_number.b": "unavailable",
        "input_select.c": "unknown",
        "input_button.d": "2026-12-01T00:00:00+00:00",
        "sensor.e": "1",
    }
    client: Any = SimpleNamespace(
        states=lambda: [{"entity_id": e, "state": s} for e, s in states.items()]
    )
    assert play._helper_states(client) == {"input_boolean.a": "on"}  # noqa: SLF001
