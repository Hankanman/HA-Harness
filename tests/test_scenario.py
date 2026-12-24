"""Tests for scenario files."""

from __future__ import annotations

from pathlib import Path
import re

import pytest

from harness import cli, scenario
from harness.profiles import PROFILES, ProfileError

DOCS = Path(__file__).resolve().parent.parent / "docs" / "scenarios.md"

HOUSE = """
name: tiny
description: One room and a broken one
rooms:
  lounge:
    purpose: social
    sensors: {motion: 2, media: 1, temperature: 1, button: 1, cover: 1}
    occupancy: {night: 0, morning: 0.5, day: 0.5, evening: 0.5}
  shed:
    purpose: utility
    sensors: {motion: 1}
    faults: [{sensor: motion, kind: offline}]
    occupancy: {night: 0, morning: 0, day: 0, evening: 0}
"""


@pytest.fixture
def load(tmp_path: Path):
    """Load a scenario whose lounge has these events."""
    (tmp_path / "tiny.yaml").write_text(HOUSE)

    def _load(events: str = "[]", *, room: str = "lounge", extra: str = "", top=""):
        path = tmp_path / "it.yaml"
        path.write_text(
            f"profile: tiny.yaml\nduration: 10m\n{top}\n"
            f"rooms:\n  {room}:\n    events: {events}\n{extra}"
        )
        return scenario.load(path)

    return _load


def _steps(found: scenario.Scenario) -> list[tuple[float, str, str | None]]:
    return [
        (e.at, e.entity.split("lounge_")[1], e.state) for e in found.rooms[0].events
    ]


class TestReading:
    def test_the_guides_example_does_what_the_guide_says(self, tmp_path) -> None:
        blocks = re.findall(r"```(yaml|text)\n(.*?)```", DOCS.read_text(), re.DOTALL)
        path = tmp_path / "x.yaml"
        path.write_text(next(text for kind, text in blocks if kind == "yaml"))
        shown = next(text for kind, text in blocks if kind == "text")
        assert scenario.describe(scenario.load(path)) == shown.rstrip()

    def test_for_puts_back_what_was_there_before(self, load) -> None:
        found = load(
            "[{at: 1s, sensor: media_1, state: playing},"
            " {at: 5s, sensor: media_1, state: unavailable, for: 2s},"
            " {at: 9s, sensor: motion_1, state: on, for: 1.5s}]"
        )
        assert _steps(found) == [
            (1, "media_1", "playing"),
            (5, "media_1", "unavailable"),
            (7, "media_1", "playing"),
            (9, "motion_1", "on"),
            (10.5, "motion_1", "off"),
        ]

    def test_a_number_goes_back_to_whatever_it_read(self, load) -> None:
        found = load("[{at: 1s, sensor: temperature_1, state: 25, for: 1m}]")
        assert _steps(found) == [
            (1, "temperature_1", "25"),
            (61, "temperature_1", None),
        ]

    def test_a_hold_may_end_as_the_next_begins(self, load) -> None:
        found = load(
            "[{at: 0s, sensor: motion_1, state: on, for: 5s},"
            " {at: 5s, sensor: motion_1, state: unavailable}]"
        )
        assert [state for _, _, state in _steps(found)] == ["on", "off", "unavailable"]

    @pytest.mark.parametrize(
        ("text", "seconds"), [("3s", 3), ("5m", 300), ("1h30m", 5400), ("0.5s", 0.5)]
    )
    def test_times(self, load, text: str, seconds: float) -> None:
        assert load(top=f"settle: {text}").settle == seconds

    def test_a_quoted_and_a_bare_on_are_the_same(self, load) -> None:
        events = "[{at: 0s, sensor: motion_1, state: %s}]"
        assert load(events % "on") == load(events % '"on"')


class TestRefusing:
    @pytest.mark.parametrize(
        ("events", "message"),
        [
            (
                "[{at: 0s, sensor: mmwave_1, state: on}]",
                "no 'mmwave_1' (it has motion_1",
            ),
            ("[{at: 0s, sensor: motion_3, state: on}]", "no 'motion_3'"),
            ("[{at: 0s, sensor: motion_0, state: on}]", "no 'motion_0'"),
            ("[{at: 0s, sensor: motion, state: on}]", "no 'motion'"),
            ("[{at: 0s, sensor: motion_1, state: playing}]", "one of on, off"),
            ("[{at: 0s, sensor: temperature_1, state: on}]", "a number from"),
            ("[{at: 0s, sensor: temperature_1, state: 900}]", "a number from"),
            ("[{at: 0s, sensor: button_1, state: on}]", "one of press"),
            ("[{at: 0s, sensor: button_1, state: press, for: 1s}]", "no length"),
            ("[{at: 5, sensor: motion_1, state: on}]", "with its unit"),
            ("[{at: 10m, sensor: motion_1, state: on}]", "the script ends"),
            ("[{at: 9m, sensor: motion_1, state: on, for: 2m}]", "the script ends"),
            ("[{at: 0s, sensor: motion_1, state: on, for: 0s}]", "more than nothing"),
            ("[{at: 0s, sensor: motion_1}]", "needs state"),
            ("[{at: 0s, sensor: motion_1, state: on, hold: 1s}]", "unknown key 'hold'"),
            (
                (
                    "[{at: 9s, sensor: motion_1, state: on},"
                    " {at: 3s, sensor: motion_1, state: off}]"
                ),
                "in order",
            ),
            (
                (
                    "[{at: 1s, sensor: motion_1, state: on, for: 9s},"
                    " {at: 3s, sensor: motion_1, state: off}]"
                ),
                "still held",
            ),
        ],
    )
    def test_events_that_would_not_do_what_they_say(
        self, load, events: str, message: str
    ) -> None:
        with pytest.raises(scenario.ScenarioError, match=re.escape(message)) as err:
            load(events)
        assert "rooms.lounge.events[" in str(err.value)

    def test_a_room_the_house_does_not_have(self, load) -> None:
        with pytest.raises(ProfileError, match=r"no such room \(lounge, shed\)"):
            load(room="attic")

    def test_a_sensor_the_house_has_offline(self, load) -> None:
        with pytest.raises(ProfileError, match="permanently offline"):
            load("[{at: 0s, sensor: motion_1, state: on}]", room="shed")

    @pytest.mark.parametrize(
        ("spans", "message"),
        [
            ("[{from: 5s, to: 5s}]", "must come before"),
            ("[{from: 5s, to: 11m}]", "by the end"),
            ("[{from: 0s, to: 9s}, {from: 5s, to: 20s}]", "above it ends"),
        ],
    )
    def test_occupancy_that_makes_no_sense(self, load, spans, message) -> None:
        with pytest.raises(ProfileError, match=message):
            load(extra=f"    occupied: {spans}\n")

    def test_a_house_nobody_knows(self, tmp_path) -> None:
        path = tmp_path / "x.yaml"
        path.write_text("profile: nope\nduration: 1m\nrooms: {}\n")
        with pytest.raises(ProfileError, match="no profile 'nope'"):
            scenario.load(path)


class TestCommand:
    def test_it_prints_the_timeline(self, load, tmp_path, capsys) -> None:
        load("[{at: 0s, sensor: motion_1, state: on}]")
        assert cli.main(["scenario", str(tmp_path / "it.yaml")]) == 0
        out = capsys.readouterr().out
        assert "binary_sensor.lounge_motion_1 -> on" in out
        assert "nobody is ever there" in out

    def test_a_bad_file_is_one_line_and_status_2(self, tmp_path, capsys) -> None:
        assert cli.main(["scenario", str(tmp_path / "missing.yaml")]) == 2
        assert "missing.yaml" in capsys.readouterr().err


def _people(tmp_path: Path, people: str) -> scenario.Scenario:
    path = tmp_path / "people.yaml"
    path.write_text(
        "profile: couple\nduration: 10m\nrooms: {living_kitchen: {}}\n"
        f"people: {people}\n"
    )
    return scenario.load(path)


def test_people_come_and_go_in_one_order(tmp_path: Path) -> None:
    first, second = (p.slug for p in PROFILES["couple"].household.people[:2])
    script = _people(
        tmp_path,
        f"{{{first}: [{{at: 1m, state: away}}, {{at: 5m, state: home}}], "
        f"{second}: [{{at: 2m, state: away}}]}}",
    )
    assert [(e.at, e.person.slug, e.home) for e in script.people] == [
        (60, first, False),
        (120, second, False),
        (300, first, True),
    ]
    assert "0:01:00  " in scenario.describe(script)
    assert "leaves home" in scenario.describe(script)


@pytest.mark.parametrize(
    ("moves", "message"),
    [
        ("[{at: 1m, state: home}]", "already home"),
        ("[{at: 1m, state: away}, {at: 2m, state: away}]", "already away"),
        ("[{at: 1m, state: away}, {at: 1m, state: home}]", "in order"),
        ("[{at: 10m, state: away}]", "the script ends"),
        ("[{at: 1m, state: on}]", "home or away"),
        ("[{at: 1m, state: away, for: 1m}]", "for"),
        ("{at: 1m}", "expected a list"),
    ],
)
def test_moves_nobody_could_make_are_refused(
    tmp_path: Path, moves: str, message: str
) -> None:
    slug = PROFILES["couple"].household.people[0].slug
    with pytest.raises(scenario.ScenarioError, match=message):
        _people(tmp_path, f"{{{slug}: {moves}}}")


def test_a_stranger_is_refused(tmp_path: Path) -> None:
    with pytest.raises(scenario.ScenarioError, match="nobody of that name"):
        _people(tmp_path, "{stranger: [{at: 1m, state: away}]}")


def _restarts(tmp_path: Path, restarts: str, events: str = "[]") -> scenario.Scenario:
    path = tmp_path / "restarts.yaml"
    path.write_text(
        "profile: couple\nduration: 10m\n"
        f"rooms: {{office: {{events: {events}}}}}\nrestarts: {restarts}\n"
    )
    return scenario.load(path)


def test_restarts_at_once_and_after_a_while(tmp_path: Path) -> None:
    script = _restarts(tmp_path, "[{at: 1m}, {at: 2m, for: 5m}]")
    assert [(r.at, r.until) for r in script.restarts] == [(60, 60), (120, 420)]
    shown = scenario.describe(script)
    assert "0:01:00  Home Assistant restarts" in shown
    assert "0:02:00  Home Assistant is down until 0:07:00" in shown


@pytest.mark.parametrize(
    ("restarts", "message"),
    [
        ("[{at: 5m, for: 5m}]", "back before the script ends"),
        ("[{at: 10m}]", "back before the script ends"),
        ("[{at: 1m, for: 2m}, {at: 3m}]", "the one above it is over"),
        ("[{at: 1m, for: 0s}]", "more than nothing"),
        ("[{for: 1m}]", "at"),
        ("{at: 1m}", "expected a list"),
    ],
)
def test_restarts_that_cannot_be_are_refused(
    tmp_path: Path, restarts: str, message: str
) -> None:
    with pytest.raises(scenario.ScenarioError, match=message):
        _restarts(tmp_path, restarts)


@pytest.mark.parametrize(
    ("events", "refused"),
    [
        ("[{at: 1m, sensor: motion_1, state: unavailable}]", True),
        ("[{at: 3m, sensor: motion_1, state: unknown}]", True),
        ("[{at: 1m, sensor: motion_1, state: unavailable, for: 30s}]", False),
        ("[{at: 1m, sensor: motion_1, state: unavailable, for: 2m}]", False),
        ("[{at: 5m, sensor: motion_1, state: unavailable}]", False),
        ("[{at: 4m, sensor: motion_1, state: unavailable}]", True),
    ],
)
def test_nothing_is_unavailable_across_a_restart(
    tmp_path: Path, events: str, refused: bool
) -> None:
    if refused:
        with pytest.raises(scenario.ScenarioError, match="once Home Assistant is back"):
            _restarts(tmp_path, "[{at: 2m, for: 2m}]", events)
    else:
        _restarts(tmp_path, "[{at: 2m, for: 2m}]", events)


@pytest.mark.parametrize(
    ("at", "refused"), [("1m", False), ("2m", True), ("4m", True), ("5m", False)]
)
def test_a_button_is_not_pressed_while_it_is_down(
    tmp_path: Path, at: str, refused: bool
) -> None:
    path = tmp_path / "pressed.yaml"
    path.write_text(
        "name: pressed\nprofile: house.yaml\nduration: 10m\n"
        f"rooms: {{den: {{events: [{{at: {at}, sensor: button_1, state: press}}]}}}}\n"
        # The first is over by then: every one of them has to be checked.
        "restarts: [{at: 10s}, {at: 2m, for: 2m}]\n"
    )
    (tmp_path / "house.yaml").write_text(
        "name: den\ndescription: x\nrooms:\n"
        "  den: {purpose: work, sensors: {button: 1}, occupancy: {night: 0, morning: 0, day: 0, evening: 0}}\n"
    )
    if refused:
        with pytest.raises(scenario.ScenarioError, match="is pressed at"):
            scenario.load(path)
    else:
        assert len(scenario.load(path).restarts) == 2
