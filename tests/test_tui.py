"""The terminal UI: its data, the commands it runs, and the app itself."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
import re
import subprocess
import threading

import pytest
from textual.binding import Binding
from textual.widgets import Button, Checkbox, DataTable, Input, TabbedContent
from textual.widgets._tabs import Tab

from harness import cli
from harness.instance import MARKER
from harness.tui import logo, model, operations
from harness.tui.app import HarnessApp
from harness.tui.screens import ConfirmScreen, NewScreen


def make_instance(root: Path, name: str, **meta: object) -> Path:
    """Write the marker file of an instance that is not running."""
    path = root / name
    path.mkdir(parents=True)
    notes = {
        "profile": "house",
        "port": 18123,
        "days": 14,
        "seed": 1,
        "time_zone": "Europe/London",
        "integrations": {},
        **meta,
    }
    (path / MARKER).write_text(json.dumps(notes), encoding="utf-8")
    return path


class TestDiscover:
    def test_no_directory_means_no_instances(self, tmp_path: Path) -> None:
        assert model.discover(tmp_path / "instances") == []

    def test_instances_are_found_by_their_marker(self, tmp_path: Path) -> None:
        root = tmp_path / "instances"
        make_instance(root, "b")
        make_instance(root, "a", profile="minimal")
        (root / "snapshots").mkdir()
        (root / "stray").mkdir()
        rows = model.discover(root)
        assert [row.name for row in rows] == ["a", "b"]
        assert rows[0].profile == "minimal"
        assert rows[0].state == "stopped"
        assert rows[0].integrations == "none"
        assert rows[0].url == "http://127.0.0.1:18123"

    def test_an_unreadable_marker_is_broken_not_an_error(self, tmp_path: Path) -> None:
        root = tmp_path / "instances"
        (root / "bad").mkdir(parents=True)
        (root / "bad" / MARKER).write_text("{not json", encoding="utf-8")
        (row,) = model.discover(root)
        assert row.state == "broken"
        assert row.problem

    def test_an_instance_still_being_built_says_so(self, tmp_path: Path) -> None:
        root = tmp_path / "instances"
        make_instance(root, "new", building=True)
        assert model.discover(root)[0].state == "building"


class TestLogFollower:
    def test_the_first_poll_is_the_last_lines(self, tmp_path: Path) -> None:
        log = tmp_path / "a.log"
        log.write_text("".join(f"line {n}\n" for n in range(10)), encoding="utf-8")
        assert model.LogFollower(log, history=3).poll() == [
            "line 7",
            "line 8",
            "line 9",
        ]

    def test_later_polls_are_only_what_is_new(self, tmp_path: Path) -> None:
        log = tmp_path / "a.log"
        log.write_text("one\n", encoding="utf-8")
        follower = model.LogFollower(log)
        assert follower.poll() == ["one"]
        assert follower.poll() == []
        with log.open("a", encoding="utf-8") as handle:
            handle.write("two\nthree\n")
        assert follower.poll() == ["two", "three"]

    def test_a_half_written_line_waits_for_its_end(self, tmp_path: Path) -> None:
        log = tmp_path / "a.log"
        log.write_text("", encoding="utf-8")
        follower = model.LogFollower(log)
        follower.poll()
        with log.open("a", encoding="utf-8") as handle:
            handle.write("par")
        assert follower.poll() == []
        with log.open("a", encoding="utf-8") as handle:
            handle.write("tial\n")
        assert follower.poll() == ["partial"]

    def test_a_missing_file_is_quiet_until_it_appears(self, tmp_path: Path) -> None:
        log = tmp_path / "later.log"
        follower = model.LogFollower(log)
        assert follower.poll() == []
        log.write_text("hello\n", encoding="utf-8")
        assert follower.poll() == ["hello"]

    def test_a_replaced_file_starts_over(self, tmp_path: Path) -> None:
        log = tmp_path / "a.log"
        log.write_text("a long first line\nand another\n", encoding="utf-8")
        follower = model.LogFollower(log)
        follower.poll()
        log.write_text("new\n", encoding="utf-8")
        assert follower.poll() == ["new"]
        assert follower.restarted

    def test_a_huge_log_is_read_from_its_end(self, tmp_path: Path) -> None:
        log = tmp_path / "big.log"
        log.write_text(
            "".join(f"row {n:07d}\n" for n in range(60_000)), encoding="utf-8"
        )
        lines = model.LogFollower(log, history=2).poll()
        assert lines == ["row 0059998", "row 0059999"]


class TestEntityRows:
    STATES = [
        {
            "entity_id": "light.kitchen",
            "state": "on",
            "attributes": {"friendly_name": "Kitchen Light"},
            "last_changed": "2026-12-09T10:00:00+00:00",
        },
        {"entity_id": "binary_sensor.hall_motion", "state": "off", "attributes": {}},
    ]

    def test_rows_are_sorted_by_entity_id(self) -> None:
        rows = model.entity_rows(self.STATES)
        assert [row[0] for row in rows] == [
            "binary_sensor.hall_motion",
            "light.kitchen",
        ]

    @pytest.mark.parametrize("needle", ["KITCHEN", "kitchen light", "light."])
    def test_the_filter_matches_id_or_name_ignoring_case(self, needle: str) -> None:
        assert [row[0] for row in model.entity_rows(self.STATES, needle)] == [
            "light.kitchen"
        ]

    def test_the_filter_matches_state_too(self) -> None:
        assert [row[0] for row in model.entity_rows(self.STATES, "off")] == [
            "binary_sensor.hall_motion"
        ]

    def test_a_missing_time_is_blank(self) -> None:
        rows = model.entity_rows(self.STATES)
        assert rows[0][3] == ""
        assert rows[1][3] != ""


class TestOperations:
    def test_a_form_is_checked(self) -> None:
        assert operations.NewInstance().problems() == []
        bad = operations.NewInstance(name="a b", days=-1, time_zone=" ")
        assert len(bad.problems()) == 3

    @pytest.mark.parametrize(
        "argv",
        [
            operations.new_argv(operations.NewInstance()),
            operations.new_argv(
                operations.NewInstance(
                    integrations=["none"], start=False, simulate=False
                ),
                force=True,
            ),
            operations.new_argv(operations.NewInstance(simulate=False)),
            operations.start_argv(Path("instances/dev")),
            operations.start_argv(Path("instances/dev"), simulate=False),
            operations.stop_argv(Path("instances/dev")),
            operations.destroy_argv(Path("instances/dev")),
            operations.snapshot_argv(Path("instances/dev"), "before"),
            operations.restore_argv("before", "again"),
            operations.restore_argv("before", "again", simulate=False),
            operations.score_argv(Path("instances/dev")),
            operations.score_argv(
                Path("instances/dev"), hours=24, entity="binary_sensor.{area}_occupied"
            ),
        ],
    )
    def test_every_command_it_builds_is_one_the_cli_accepts(
        self, argv: list[str]
    ) -> None:
        args = cli.build_parser().parse_args(argv)
        assert args.command == argv[0]

    def test_a_new_instance_is_built_from_the_form(self) -> None:
        spec = operations.NewInstance(
            name="x", profile="minimal", days=3, integrations=["aod@latest", "none"]
        )
        args = cli.build_parser().parse_args(operations.new_argv(spec))
        assert (args.name, args.profile, args.days) == ("x", "minimal", 3)
        assert args.integrations == ["aod@latest", "none"]
        assert args.detach
        assert not args.no_start

    def test_output_is_streamed_and_success_reported(self) -> None:
        lines: list[str] = []
        assert operations.run_operation("profiles", ["profiles"], lines.append)
        assert lines[0] == "$ harness profiles"
        assert any("minimal" in line for line in lines)
        assert lines[-1] == "profiles: done"

    def test_a_failure_is_reported_with_its_output(self, tmp_path: Path) -> None:
        lines: list[str] = []
        ok = operations.run_operation(
            "stopping", ["stop", "--dir", str(tmp_path / "nothing")], lines.append
        )
        assert not ok
        assert "not a harness instance" in "\n".join(lines)
        assert lines[-1].startswith("stopping: failed (exit")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """An instances directory holding two stopped instances."""
    root = tmp_path / "instances"
    make_instance(root, "alpha")
    make_instance(root, "beta", profile="minimal")
    return root


SIZE = (150, 45)


class TestApp:
    async def test_the_instances_are_listed_and_the_first_selected(
        self, root: Path
    ) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            table = app.query_one("#instances", DataTable)
            assert [key.value for key in table.rows] == ["alpha", "beta"]
            assert app.selected == "alpha"

    async def test_moving_down_selects_the_next_instance(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press("down")
            await pilot.pause()
            assert app.selected == "beta"

    async def test_an_empty_root_says_how_to_start(self, tmp_path: Path) -> None:
        app = HarnessApp(tmp_path / "instances")
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            assert app.selected is None
            hint = app.query_one("#empty-hint")
            assert "Press n" in str(hint.render())

    async def test_only_what_makes_sense_can_be_done(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            assert app.check_action("start", ())  # stopped
            assert not app.check_action("stop", ())  # not running
            assert not app.check_action("simulation", ())
            assert not app.check_action("open", ())
            assert app.check_action("destroy", ())

    async def test_number_keys_switch_tabs(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            for key, tab in (("2", "log"), ("3", "entities"), ("7", "activity")):
                await pilot.press(key)
                await pilot.pause()
                assert app.query_one("#tabs", TabbedContent).active == tab

    async def test_the_overview_describes_the_selection(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            text = str(app.query_one("#overview-text").render())
            assert "alpha" in text
            assert "stopped" in text
            await pilot.press("down")
            await pilot.pause()
            assert "minimal" in str(app.query_one("#overview-text").render())

    async def test_the_log_tab_follows_the_selected_instance(self, root: Path) -> None:
        (root / "alpha" / "home-assistant.log").write_text(
            "boot ok\n", encoding="utf-8"
        )
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press("2")
            await pilot.pause()
            log = app.query_one("#ha-log")
            assert [line.text for line in log.lines] == ["boot ok"]
            with (root / "alpha" / "home-assistant.log").open(
                "a", encoding="utf-8"
            ) as handle:
                handle.write("more\n")
            app.follow_logs()
            await pilot.pause()
            assert [line.text for line in log.lines] == ["boot ok", "more"]
            await pilot.press("down")  # beta has no log
            await pilot.pause()
            assert not log.lines

    async def test_the_new_form_opens_and_cancels(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press("n")
            await pilot.pause()
            assert isinstance(app.screen, NewScreen)
            assert app.screen.query_one("#name", Input).value == "dev"
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, NewScreen)
            assert not app.busy

    async def test_the_new_form_refuses_a_name_in_use(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press("n")
            await pilot.pause()
            app.screen.query_one("#name", Input).value = "alpha"
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, NewScreen)
            assert "already exists" in str(app.screen.query_one("#error").render())

    async def test_destroy_asks_first(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press("d")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("escape")
            await pilot.pause()
            assert (root / "alpha").exists()
            assert not app.busy

    async def test_an_operation_runs_and_is_logged(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press("7")  # a hidden log defers its writes until shown
            await pilot.pause()
            app.operate("listing", ["profiles"], subject="alpha")
            assert "alpha" in app.busy
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert not app.busy
            logged = "\n".join(
                line.text for line in app.query_one("#activity-log").lines
            )
            assert "-- listing" in logged
            assert "listing: done" in logged

    async def test_a_second_operation_on_the_same_instance_waits(
        self, root: Path
    ) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press("7")
            await pilot.pause()
            app.operate("first", ["profiles"], subject="alpha")
            app.operate("second", ["profiles"], subject="alpha")
            await app.workers.wait_for_complete()
            await pilot.pause()
            logged = "\n".join(
                line.text for line in app.query_one("#activity-log").lines
            )
            assert "first: done" in logged
            assert "-- second" not in logged
            assert "second: done" not in logged

    async def test_quitting_while_busy_asks(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            app.busy.add("alpha")
            await pilot.press("q")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("escape")
            await pilot.pause()
            app.busy.clear()


HINT = re.compile(r"\((?:\^\w|[A-Za-z]|Esc|Enter)\)")


class TestShortcuts:
    """Every control says which key reaches it."""

    async def test_the_tabs_show_their_numbers(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            labels = [str(tab.label) for tab in app.query(Tab)]
            assert labels == [
                f"{number} {title}"
                for number, title in enumerate(
                    [
                        "Overview",
                        "Log",
                        "Entities",
                        "Simulation",
                        "Snapshots",
                        "Score",
                        "Activity",
                    ],
                    start=1,
                )
            ]

    async def test_every_button_shows_its_key(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            buttons = list(app.query(Button))
            assert len(buttons) == 4
            for button in buttons:
                assert HINT.search(str(button.label)), button.label

    async def test_every_field_and_list_shows_its_key(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            for field in app.query(Input):
                assert re.search(r"\([^)]+\)", field.placeholder), field.id
            for widget in app.query(".titled"):
                assert re.search(r"\([^)]+\)", widget.border_title), widget.id
            assert "(i)" in str(app.query_one("#sidebar-title").render())

    async def test_every_binding_is_reachable_and_unique(self) -> None:
        keys = [binding.key for binding in HarnessApp.BINDINGS]
        assert len(keys) == len(set(keys))

    async def test_dialog_buttons_show_their_keys(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            for key in ("n", "d"):
                await pilot.press(key)
                await pilot.pause()
                buttons = list(app.screen.query(Button))
                assert buttons
                for button in buttons:
                    assert HINT.search(str(button.label)), button.label
                await pilot.press("escape")
                await pilot.pause()

    @pytest.mark.parametrize(
        ("key", "focused", "tab"),
        [
            ("i", "instances", "overview"),
            ("slash", "entity-filter", "entities"),
            ("e", "entity-table", "entities"),
            ("g", "snapshot-table", "snapshots"),
            ("h", "score-hours", "score"),
            ("m", "score-entity", "score"),
        ],
    )
    async def test_a_key_moves_the_keyboard_to_its_widget(
        self, root: Path, key: str, focused: str, tab: str
    ) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press(key)
            await pilot.pause()
            assert app.focused is not None
            assert app.focused.id == focused
            assert app.query_one("#tabs", TabbedContent).active in {tab, "overview"}

    async def test_l_scrolls_the_visible_tabs_log(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press("2", "l")
            await pilot.pause()
            assert app.focused is not None
            assert app.focused.id == "ha-log"

    async def test_typing_in_a_field_does_not_press_the_keys(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press("slash")
            await pilot.pause()
            # Every one of these is also an action key.
            await pilot.press(*"nsxdptuciogRq")
            await pilot.pause()
            assert app.query_one("#entity-filter", Input).value == "nsxdptuciogRq"
            assert not app.busy
            assert app.screen is app.screen_stack[0]

    @pytest.mark.parametrize("key", ["slash", "h", "e", "g", "2"])
    async def test_escape_leaves_any_widget_for_the_list(
        self, root: Path, key: str
    ) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press(key, "l" if key == "2" else "escape")
            await pilot.pause()
            if key == "2":
                await pilot.press("escape")
                await pilot.pause()
            assert app.focused is not None
            assert app.focused.id == "instances"
            await pilot.press("n")  # the action keys work again
            await pilot.pause()
            assert isinstance(app.screen, NewScreen)

    async def test_the_new_forms_checkboxes_have_keys(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press("n")
            await pilot.pause()
            start = app.screen.query_one("#start", Checkbox)
            simulate = app.screen.query_one("#simulate", Checkbox)
            assert start.value and simulate.value
            await pilot.press("ctrl+t", "ctrl+s")
            await pilot.pause()
            assert not start.value
            assert not simulate.value


class TestKeyNames:
    async def test_control_keys_are_spelled_out_in_the_footer(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=(150, 40)) as pilot:
            await pilot.pause()
            shown = " ".join(str(key.key_display) for key in app.query("FooterKey"))
            assert "ctrl+p" in shown
            assert "^" not in shown

    def test_other_keys_are_untouched(self, root: Path) -> None:
        app = HarnessApp(root)
        assert app.get_key_display(Binding("n", "new", "New")) == "n"
        assert app.get_key_display(Binding("ctrl+t", "x", "X")) == "ctrl+t"


class TestLogo:
    def test_the_banner_fits_the_sidebar(self) -> None:
        assert logo.HOUSE
        for line in logo.HOUSE:
            assert len(line) <= 40  # the sidebar is 44 wide, less its border
        assert "ha-harness" in logo.banner().plain

    def test_the_banner_is_a_block_with_its_caption_centred_under_it(self) -> None:
        lines = logo.banner().plain.splitlines()
        assert len(lines) == len(logo.HOUSE) + 1
        assert len({len(line) for line in lines}) == 1  # one block
        caption = lines[-1]
        assert caption.strip() == f"ha-harness {logo.version()}"  # not clipped
        house = max(len(line) for line in logo.HOUSE)
        house_centre = (len(lines[0]) - house) / 2 + house / 2
        caption_centre = len(caption) - len(caption.lstrip()) + len(caption.strip()) / 2
        assert abs(house_centre - caption_centre) <= 1

    def test_the_house_is_not_reshaped(self) -> None:
        shown = logo.banner().plain.splitlines()[:-1]
        shift = (
            len(shown[3])
            - len(shown[3].lstrip())
            - (len(logo.HOUSE[3]) - len(logo.HOUSE[3].lstrip()))
        )
        assert shift >= 0
        for original, line in zip(logo.HOUSE, shown, strict=True):
            assert line[shift:].rstrip() == original.rstrip()

    async def test_the_banner_shows_on_a_tall_terminal(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=(150, 46)) as pilot:
            await pilot.pause()
            assert app.query_one("#logo").display

    async def test_the_banner_gives_way_on_a_short_terminal(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=(150, 24)) as pilot:
            await pilot.pause()
            assert not app.query_one("#logo").display
            await pilot.resize_terminal(150, 46)
            await pilot.pause()
            assert app.query_one("#logo").display


class TestRestart:
    def test_steps_run_in_order_and_stop_at_the_first_failure(
        self, tmp_path: Path
    ) -> None:
        lines: list[str] = []
        ok = operations.run_steps(
            "restarting x",
            [["profiles"], ["stop", "--dir", str(tmp_path / "none")], ["profiles"]],
            lines.append,
        )
        assert not ok
        assert lines.count("$ harness profiles") == 1  # the third never ran
        assert any(line.startswith("restarting x (stop): failed") for line in lines)

    def test_one_step_keeps_the_plain_label(self) -> None:
        lines: list[str] = []
        assert operations.run_steps("listing", [["profiles"]], lines.append)
        assert lines[-1] == "listing: done"

    async def test_only_a_running_instance_can_be_restarted(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            assert not app.check_action("restart", ())  # alpha is stopped
            await pilot.press("R")
            await pilot.pause()
            assert not app.busy

    async def test_restart_stops_then_starts_keeping_the_simulation(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            row = app.rows["alpha"]
            app.rows["alpha"] = dataclasses.replace(
                row, state="running", simulating=True
            )
            seen: list[list[list[str]]] = []
            monkeypatch.setattr(
                app, "operate_steps", lambda label, steps, **kw: seen.append(steps)
            )
            await pilot.press("R")
            await pilot.pause()
            assert len(seen) == 1
            stop, start = seen[0]
            assert stop[0] == "stop"
            assert start[0] == "start"
            assert "--no-simulate" not in start
            app.rows["alpha"] = dataclasses.replace(app.rows["alpha"], simulating=False)
            await pilot.press("R")
            await pilot.pause()
            assert "--no-simulate" in seen[1][1]


class TestRoot:
    def test_a_relative_root_is_made_absolute_with_one_project_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        app = HarnessApp(Path("proj/instances"))
        assert app.root == (tmp_path / "proj" / "instances").resolve()
        assert app.cwd == (tmp_path / "proj").resolve()
        # What the children are told, so it means the same from their cwd.
        assert operations.stop_argv(app.root / "alpha")[2].startswith(str(tmp_path))

    def test_running_in_another_projects_instances_works_from_that_project(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from harness import tui  # noqa: PLC0415
        from harness.profiles import PROFILES  # noqa: PLC0415

        project = tmp_path / "proj"
        (project / "instances").mkdir(parents=True)
        (project / "profiles").mkdir()
        (project / "profiles" / "mine.yaml").write_text(
            "name: tui-mine\ndescription: One room\nrooms:\n  den:\n"
            "    purpose: sleeping\n    sensors: {motion: 1}\n"
            "people:\n  - id: sam\n    name: Sam\n    bedroom: den\n"
            "    routine:\n      - wake: '07:00'\n        bed: '23:00'\n",
            encoding="utf-8",
        )
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        PROFILES.pop("tui-mine", None)
        ran: list[Path] = []
        monkeypatch.setattr(
            HarnessApp, "run", lambda self, *a, **k: ran.append(self.cwd)
        )

        assert tui.run(Path("../proj/instances")) == 0

        assert ran == [project.resolve()]
        assert Path.cwd() == project.resolve()
        assert "tui-mine" in PROFILES, "the form offers the project's own houses"
        PROFILES.pop("tui-mine", None)


class TestTypedCommands:
    def test_a_command_about_an_instance_locks_that_instance(self, root: Path) -> None:
        rows = {row.name: row for row in model.discover(root)}
        assert (
            operations.subject_of(["stop", "--dir", str(root / "alpha")], rows)
            == "alpha"
        )
        assert operations.subject_of(["score", "--name", "beta"], rows) == "beta"
        assert operations.subject_of(["plugins"], rows) == "command:plugins"
        assert (
            operations.subject_of(["stop", "--name", "ghost"], rows) == "command:stop"
        )

    @pytest.mark.parametrize(
        "argv",
        [["start", "--dir", "x"], ["new", "--name", "x"], ["simulate", "--endless"]],
    )
    def test_what_never_ends_is_called_out(self, argv: list[str]) -> None:
        assert operations.never_ends(argv)

    @pytest.mark.parametrize(
        "argv",
        [["start", "--detach"], ["stop"], ["score", "--dir", "x"], ["plugins"], []],
    )
    def test_what_finishes_is_not(self, argv: list[str]) -> None:
        assert operations.never_ends(argv) is None

    async def _type_command(self, app, pilot, text: str) -> None:
        await pilot.press("colon")
        await pilot.pause()
        for key in text:
            await pilot.press("space" if key == " " else key)
        await pilot.press("enter")
        await pilot.pause()

    async def test_the_tui_cannot_be_run_inside_itself(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            told: list[str] = []
            monkeypatch.setattr(
                app, "notify", lambda message, **k: told.append(message)
            )
            ran: list[object] = []
            monkeypatch.setattr(app, "operate", lambda *a, **k: ran.append(a))

            await self._type_command(app, pilot, "tui")

            assert ran == []
            assert any("can't run inside itself" in message for message in told)

    async def test_a_command_is_not_teed_into_the_activity_log_twice(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            seen: list[dict] = []
            monkeypatch.setattr(app, "operate", lambda *a, **k: seen.append(k))

            await self._type_command(app, pilot, "plugins")

            assert seen and "tee" not in seen[0]
            assert seen[0]["subject"] == "command:plugins"


class TestDamagedMarker:
    @pytest.mark.parametrize(
        "damage",
        [{"integrations": {"x": 3}}, {"rows": [1]}, {"integrations": ["a"]}],
    )
    async def test_a_hand_damaged_marker_does_not_take_the_app_down(
        self, tmp_path: Path, damage: dict
    ) -> None:
        root = tmp_path / "instances"
        make_instance(root, "alpha", **damage)
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            app.show_overview()  # the 2-second refresh does this too
            await pilot.pause()
            assert app.is_running
            assert "alpha" in app.rows


class TestBusyLocks:
    async def test_the_simulation_toggle_marks_the_instance_busy(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from harness.instance import Instance  # noqa: PLC0415

        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            app.rows["alpha"] = dataclasses.replace(app.rows["alpha"], state="running")
            app.refresh_bindings()
            release = threading.Event()

            def slow(_self: Instance) -> int:
                assert release.wait(10)
                return 1

            monkeypatch.setattr(Instance, "start_simulator", slow)

            await pilot.press("p")
            assert "alpha" in app.busy
            assert not app.check_action("stop", ()), "nothing else runs meanwhile"
            release.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert "alpha" not in app.busy


class TestKeysThatCannotApply:
    async def test_restore_is_greyed_out_without_snapshots(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            assert not app.check_action("restore", ())

    async def test_score_is_greyed_out_for_a_broken_or_missing_instance(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "instances"
        (root / "bad").mkdir(parents=True)
        (root / "bad" / MARKER).write_text("{nope", encoding="utf-8")
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            assert not app.check_action("score", ())

    async def test_score_is_offered_for_a_readable_instance(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            assert app.check_action("score", ())


class TestPrompts:
    async def test_a_snapshot_label_must_be_new_and_plain(self, root: Path) -> None:
        from textual.widgets import Label  # noqa: PLC0415

        from harness.tui.screens import PromptScreen  # noqa: PLC0415

        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            app.push_screen(
                PromptScreen(
                    "Snapshot",
                    taken={"old"},
                    taken_message="exists",
                    valid=operations.NAME,
                    invalid_message="plain only",
                )
            )
            await pilot.pause()
            answer = app.screen.query_one("#answer", Input)
            for text, message in (("old", "exists"), ("../x", "plain only")):
                answer.value = text
                await pilot.press("enter")
                await pilot.pause()
                assert message in str(app.screen.query_one("#error", Label).render())

    async def test_an_empty_days_field_asks_for_a_number(self, root: Path) -> None:
        from textual.widgets import Label  # noqa: PLC0415

        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await pilot.press("n")
            await pilot.pause()
            app.screen.query_one("#days", Input).value = ""
            await pilot.press("enter")
            await pilot.pause()
            error = str(app.screen.query_one("#error", Label).render())
            assert "enter a number" in error
            assert "negative" not in error


class TestPartsAreNotListedWithEmptyBrackets:
    def test_a_part_has_no_empty_domain(self) -> None:
        from harness import plugins  # noqa: PLC0415

        found = plugins.available(Path("/nonexistent"))
        labels = [plugins.plugin_label(p) for p in found.values()]
        assert not any(label.endswith("()") for label in labels)
        assert any("(" in label for label in labels), "integrations keep their domain"

    def test_the_command_line_list_agrees(self, capsys) -> None:
        assert cli.main(["plugins"]) == 0
        assert "()" not in capsys.readouterr().out


class _Sleeper:
    """Stands in for ``run_cli``: a command that never ends by itself."""

    def __init__(self) -> None:
        self.process: subprocess.Popen[str] | None = None

    def __call__(self, argv, log, *, cwd=None, started=None) -> int:
        self.process = subprocess.Popen(["sleep", "300"], text=True)
        if started is not None:
            started(self.process)
        return self.process.wait()


class TestCancelAndQuit:
    async def _wait_for_child(self, pilot, sleeper: _Sleeper) -> None:
        for _ in range(100):
            if sleeper.process is not None:
                return
            await pilot.pause(0.05)
        raise AssertionError("the command never started")

    async def test_a_running_operation_can_be_cancelled(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sleeper = _Sleeper()
        monkeypatch.setattr(operations, "run_cli", sleeper)
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            app.operate("sleeping", ["start"], subject="alpha")
            await self._wait_for_child(pilot, sleeper)
            assert app.check_action("cancel", ())

            await pilot.press("X")
            await app.workers.wait_for_complete()
            await pilot.pause()

            assert sleeper.process is not None
            assert sleeper.process.poll() is not None, "the child was ended"
            assert "alpha" not in app.busy
            assert not app.cancelled

    async def test_cancel_with_nothing_running_says_so(self, root: Path) -> None:
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            assert not app.check_action("cancel", ())
            assert app.cancel("alpha") is False

    async def test_quitting_ends_what_is_running_rather_than_abandoning_it(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sleeper = _Sleeper()
        monkeypatch.setattr(operations, "run_cli", sleeper)
        app = HarnessApp(root)
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            app.operate("sleeping", ["start"], subject="alpha")
            await self._wait_for_child(pilot, sleeper)

            await pilot.press("q")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            question = str(app.screen.query_one(".title").render())
            assert "cancels them first" in question
            await pilot.press("y")
            await pilot.pause()

            assert sleeper.process is not None
            assert sleeper.process.poll() is not None, "no child is left behind"
