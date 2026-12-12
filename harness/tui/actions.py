"""What the keys and buttons do."""

from __future__ import annotations

from pathlib import Path
import shlex
import webbrowser

from textual import on, work
from textual.widgets import Button, DataTable, Input, TabbedContent

from .. import plugins
from ..instance import Instance, InstanceError
from ..plugins import PluginError
from ..profiles import DEFAULT_PROFILE, PROFILES
from . import operations
from .running import Running
from .screens import ConfirmScreen, NewScreen, PromptScreen

#: The log widget each tab's ``l`` key focuses, to scroll it.
TAB_LOGS = {
    "log": "#ha-log",
    "simulation": "#sim-log",
    "score": "#score-out",
    "activity": "#activity-log",
}


class Actions(Running):
    """What the keys and buttons do."""

    # -- actions --------------------------------------------------------

    def action_tab(self, tab_id: str) -> None:
        """Show a tab."""
        self.query_one("#tabs", TabbedContent).active = tab_id

    def action_refresh(self) -> None:
        """Re-read everything now."""
        self.refresh_instances()
        self.show_active_tab()

    def action_new(self) -> None:
        """Ask what to build, then build it."""
        try:
            defaults = (
                ", ".join(plugins.default_integrations(self.cwd.resolve())) or "none"
            )
        except PluginError:
            defaults = "none"
        name = "dev"
        count = 2
        while name in self.rows:
            name, count = f"dev{count}", count + 1
        screen = NewScreen(
            profiles=[
                (f"{key}: {PROFILES[key].description[:50]}", key)
                for key in sorted(PROFILES)
            ],
            default_profile=DEFAULT_PROFILE,
            default_integrations=defaults,
            plugin_names=sorted(self._plugins()),
            taken=set(self.rows),
            name=name,
        )

        def build(spec: operations.NewInstance | None) -> None:
            if spec is not None:
                self.selected = spec.name
                self.operate(
                    f"building {spec.name}",
                    operations.new_argv(spec),
                    subject=spec.name,
                )

        self.push_screen(screen, build)

    def action_start(self) -> None:
        """Start the highlighted instance."""
        if (row := self.row) and self.check_action("start", ()):
            self.operate(
                f"starting {row.name}",
                operations.start_argv(row.path),
                subject=row.name,
            )

    def action_stop(self) -> None:
        """Stop the highlighted instance."""
        if (row := self.row) and self.check_action("stop", ()):
            self.operate(
                f"stopping {row.name}", operations.stop_argv(row.path), subject=row.name
            )

    def action_restart(self) -> None:
        """Stop the highlighted instance and start it again, keeping its simulation."""
        if (row := self.row) and self.check_action("restart", ()):
            self.operate_steps(
                f"restarting {row.name}",
                [
                    operations.stop_argv(row.path),
                    operations.start_argv(row.path, simulate=row.simulating),
                ],
                subject=row.name,
            )

    def action_focus_on(self, selector: str, tab: str | None = None) -> None:
        """Move the keyboard to a widget, showing its tab first.

        Args:
            selector: The widget's CSS selector.
            tab: The tab it is on, if it isn't always showing.
        """
        if tab:
            self.action_tab(tab)
        self.call_after_refresh(self.query_one(selector).focus)

    def action_focus_log(self) -> None:
        """Move the keyboard to the visible tab's log, to scroll it."""
        if selector := TAB_LOGS.get(self.active_tab):
            self.call_after_refresh(self.query_one(selector).focus)

    def action_destroy(self) -> None:
        """Delete the highlighted instance, after asking."""
        if not (row := self.row) or row.name in self.busy:
            return

        def destroy(sure: bool | None) -> None:
            if sure:
                self.operate(
                    f"destroying {row.name}",
                    operations.destroy_argv(row.path),
                    subject=row.name,
                )

        self.push_screen(
            ConfirmScreen(
                f"Destroy {row.name}? This deletes its directory.",
                yes="Destroy",
                danger=True,
            ),
            destroy,
        )

    def action_snapshot(self) -> None:
        """Snapshot the highlighted instance (stopping it for the copy), asking its name."""
        if not (row := self.row) or not self.check_action("snapshot", ()):
            return

        def take(label: str | None) -> None:
            if label:
                self.operate(
                    f"snapshotting {row.name}",
                    operations.snapshot_argv(row.path, label),
                    subject=row.name,
                )

        self.push_screen(
            PromptScreen(
                f"Snapshot {row.name} as",
                value=row.name,
                placeholder="a label",
                taken=self._snapshot_labels(),
                taken_message="a snapshot with that label exists; pick another",
                valid=operations.NAME,
                invalid_message="letters, digits, '.', '_' or '-' only",
            ),
            take,
        )

    def action_simulation(self) -> None:
        """Turn the live simulation on or off for the highlighted instance."""
        if (row := self.row) and self.check_action("simulation", ()):
            # Busy while it happens, so a start, stop or destroy can't run on
            # the same instance at the same moment.
            self.busy.add(row.name)
            self.refresh_instances()
            self.set_simulation(row.name, row.path, not row.simulating)

    @work(thread=True, group="simulation")
    def set_simulation(self, name: str, path: Path, on: bool) -> None:
        """Start or stop the simulation companion (off the UI thread)."""
        try:
            try:
                instance = Instance.load(path)
                if on:
                    _ = instance.start_simulator()
                else:
                    instance.stop_simulator()
            except (InstanceError, OSError, ValueError) as err:
                self.call_from_thread(self.notify, f"{name}: {err}", severity="error")
                return
            self.call_from_thread(
                self.notify, f"{name}: simulation {'on' if on else 'off'}"
            )
        finally:
            self.call_from_thread(self.busy.discard, name)
            self.call_from_thread(self.refresh_instances)
            self.call_from_thread(self.show_active_tab)

    def action_open(self) -> None:
        """Open the highlighted instance in the browser."""
        if (row := self.row) and row.url and self.check_action("open", ()):
            webbrowser.open(row.url)
            self.notify(f"opened {row.url} (login dev / devpassword)")

    def action_command(self) -> None:
        """Run any harness command, such as one a plugin adds."""
        suggestion = f"--dir {shlex.quote(str(self.row.path))}" if self.row else ""

        def run(text: str | None) -> None:
            if not text:
                return
            try:
                argv = shlex.split(text)
            except ValueError as err:
                self.notify(f"can't read that command: {err}", severity="error")
                return
            if not argv:
                return
            if argv[0] == "tui":
                self.notify("the terminal UI can't run inside itself", severity="error")
                return
            if (why := operations.never_ends(argv)) is not None:
                self.notify(f"{why}; X cancels it", severity="warning")
            self.operate(
                f"harness {argv[0]}",
                argv,
                subject=operations.subject_of(argv, self.rows),
            )

        self.push_screen(
            PromptScreen(
                "harness (any command, such as one a plugin adds)",
                placeholder=f"e.g. score {suggestion}".strip(),
            ),
            run,
        )

    def action_quit(self) -> None:
        """Quit, asking first if something is still running."""
        if not self.busy:
            self.exit()
            return

        def leave(sure: bool | None) -> None:
            if sure:
                # Cancelled and waited for, not abandoned: a command left
                # with nobody reading its output dies on its next print.
                self.notify("stopping what is running ...")
                self.stop_children()
                self.exit()

        self.push_screen(
            ConfirmScreen(
                f"Still running: {', '.join(sorted(self.busy))}. Quit anyway? "
                "Quitting cancels them first (a build is left half-made, a "
                "snapshot is stopped); instances keep running.",
                yes="Quit",
                danger=True,
            ),
            leave,
        )

    def action_cancel(self) -> None:
        """Cancel what is running on the highlighted instance."""
        row = self.row
        if row is None or not self.cancel(row.name):
            self.notify("nothing running here to cancel", severity="warning")
            return
        self.notify(f"cancelling what is running on {row.name} ...")

    # -- buttons --------------------------------------------------------

    @on(Button.Pressed, "#sim-toggle")
    def _sim_toggle(self) -> None:
        self.action_simulation()

    @on(Button.Pressed, "#snap-take")
    def _snap_take(self) -> None:
        self.action_snapshot()

    @on(Button.Pressed, "#snap-restore")
    def _snap_restore(self) -> None:
        self.action_restore()

    def _snapshot_labels(self) -> set[str]:
        """The labels of the snapshots there are."""
        table = self.query_one("#snapshot-table", DataTable)
        return {str(key.value) for key in table.rows}

    def action_restore(self) -> None:
        """Restore the highlighted snapshot into a new instance, asking its name."""
        self.action_tab("snapshots")
        table = self.query_one("#snapshot-table", DataTable)
        if not table.row_count:
            self.notify("no snapshots to restore", severity="warning")
            return
        label = (
            table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value or ""
        )
        name = label
        while name in self.rows:
            name += "-2"
        if not operations.NAME.fullmatch(name):
            name = ""

        def restore(answer: str | None) -> None:
            if answer:
                self.selected = answer
                self.operate(
                    f"restoring {label}",
                    operations.restore_argv(label, answer),
                    subject=answer,
                )

        self.push_screen(
            PromptScreen(
                f"Restore {label} into a new instance",
                value=name,
                taken=set(self.rows),
                taken_message="an instance with that name exists",
                valid=operations.NAME,
                invalid_message="letters, digits, '.', '_' or '-' only",
            ),
            restore,
        )

    @on(Button.Pressed, "#score-run")
    @on(Input.Submitted, "#score-hours")
    @on(Input.Submitted, "#score-entity")
    def _score(self) -> None:
        self.action_score()

    def action_score(self) -> None:
        """Score the highlighted instance with what the Score tab's fields say."""
        self.action_tab("score")
        row = self.row
        if row is None or row.state == "broken":
            self.notify("select an instance to score", severity="warning")
            return
        hours_text = self.query_one("#score-hours", Input).value.strip()
        try:
            hours = float(hours_text) if hours_text else None
        except ValueError:
            self.notify("hours must be a number", severity="error")
            return
        entity = self.query_one("#score-entity", Input).value.strip() or None
        self.operate(
            f"scoring {row.name}",
            operations.score_argv(row.path, hours=hours, entity=entity),
            subject=row.name,
            tee="score-out",
        )
