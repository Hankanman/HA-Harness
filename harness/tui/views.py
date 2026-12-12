"""What the screen shows: the instance list and each tab."""

from __future__ import annotations

from pathlib import Path
import subprocess
import threading
from typing import Any

from rich.text import Text
from textual import on, work
from textual.app import App
from textual.widgets import Button, DataTable, Input, RichLog, Static, TabbedContent

from .. import plugins, snapshots
from ..client import ApiError
from ..instance import Instance, InstanceError
from ..plugins import PluginError
from . import model

#: How the instance list and the entities table refresh, in seconds.
LIST_EVERY = 2.0
FOLLOW_EVERY = 1.0

STATE_STYLE = {
    "running": "bold green",
    "stopped": "dim",
    "building": "yellow",
    "broken": "bold red",
}


class Views(App[None]):
    """What the screen shows: the instance list and each tab."""

    def __init__(self, root: Path | None = None) -> None:
        """Create the app.

        Args:
            root: The directory instances live in; ``instances`` in the
                current directory if omitted. Snapshots and commands run
                relative to its parent.
        """
        super().__init__()
        self.root = (root or Path("instances")).resolve()
        self.cwd = self.root.parent
        self.rows: dict[str, model.InstanceRow] = {}
        self.selected: str | None = None
        self.busy: set[str] = set()
        # The command running for each busy subject, and those asked to stop.
        self.processes: dict[str, subprocess.Popen[str]] = {}
        self.cancelled: set[str] = set()
        self._process_lock: threading.Lock = threading.Lock()
        self._followers: dict[str, model.LogFollower] = {}
        self._states: list[dict[str, Any]] = []
        self._states_for: str | None = None
        self._snapshot_problems: list[str] = []

    # -- what is selected -----------------------------------------------

    @property
    def row(self) -> model.InstanceRow | None:
        """The highlighted instance, if there is one."""
        return self.rows.get(self.selected) if self.selected else None

    @property
    def active_tab(self) -> str:
        """Which tab is showing."""
        return self.query_one("#tabs", TabbedContent).active

    @on(DataTable.RowHighlighted, "#instances")
    def _highlighted(self, event: DataTable.RowHighlighted) -> None:
        name = event.row_key.value if event.row_key else None
        if name != self.selected:
            self.selected = name
            self.refresh_bindings()
            self.show_active_tab()

    @on(TabbedContent.TabActivated)
    def _tab_activated(self, event: TabbedContent.TabActivated) -> None:
        del event
        self.show_active_tab()

    def show_active_tab(self) -> None:
        """Bring the visible tab up to date for the highlighted instance."""
        tab = self.active_tab
        if tab == "overview":
            self.show_overview()
        elif tab == "log":
            self.follow_logs()
        elif tab == "entities":
            self.refresh_entities()
        elif tab == "simulation":
            self.show_simulation()
            self.follow_logs()
        elif tab == "snapshots":
            self.refresh_snapshots()

    # -- the instance list ----------------------------------------------

    def refresh_instances(self) -> None:
        """Re-read the instances on disk and update the list in place."""
        # Timers outlive the widgets while the app closes.
        if not self.is_running:
            return
        rows = {row.name: row for row in model.discover(self.root)}
        self.rows = rows
        table = self.query_one("#instances", DataTable)
        names = list(rows)
        if names != [key.value for key in table.rows]:
            table.clear()
            for name in names:
                table.add_row(*self._cells(rows[name]), key=name)
            if self.selected in rows:
                table.move_cursor(row=names.index(self.selected))
            elif names:
                table.move_cursor(row=0)
        else:
            for name in names:
                for column, cell in zip(
                    ("name", "state", "profile", "sim"),
                    self._cells(rows[name]),
                    strict=True,
                ):
                    table.update_cell(name, column, cell)
        hint = self.query_one("#empty-hint", Static)
        hint.update(f"No instances in {self.root}. Press n to build one.")
        hint.display = not names
        if self.selected is None and names:
            self.selected = names[0]
        elif self.selected not in rows:
            self.selected = names[0] if names else None
        self.refresh_bindings()
        if self.active_tab == "overview":
            self.show_overview()

    def _cells(self, row: model.InstanceRow) -> list[Text]:
        """An instance's cells in the list."""
        state = "working..." if row.name in self.busy else row.state
        style = "yellow" if row.name in self.busy else STATE_STYLE.get(row.state, "")
        return [
            Text(row.name),
            Text(state, style=style),
            Text(row.profile or "-"),
            Text("on" if row.simulating else "", style="cyan"),
        ]

    # -- tabs -----------------------------------------------------------

    def show_overview(self) -> None:
        """Describe the highlighted instance."""
        out = Text()
        row = self.row
        if row is None:
            out.append("No instance selected.\n", style="dim")
        elif row.state == "broken":
            out.append(f"{row.name} can't be read\n", style="bold red")
            out.append(f"{row.problem}\n")
        else:
            try:
                pairs = model.overview(Instance.load(row.path))
            except (
                InstanceError,
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
            ) as err:
                # A marker edited by hand into something odd is shown, not
                # allowed to take the app down on every refresh.
                pairs = [("error", f"can't read its notes: {err}")]
            out.append(f"{row.name}\n\n", style="bold")
            for label, value in pairs:
                out.append(f"{label:<14}", style="dim")
                out.append(f"{value}\n")
        out.append("\nPlugins\n", style="bold")
        for name, plugin in self._plugins().items():
            out.append(f"{name:<14}", style="dim")
            out.append(f"{plugins.plugin_label(plugin)}\n")
        self.query_one("#overview-text", Static).update(out)

    def _plugins(self) -> dict[str, plugins.Plugin]:
        """The plugins of the project the UI runs in."""
        try:
            return plugins.available(self.cwd.resolve(), problems=[])
        except PluginError:
            return {}

    def follow_logs(self) -> None:
        """Show what the visible log tab's file has gained."""
        # Timers outlive the widgets while the app closes.
        if not self.is_running:
            return
        row = self.row
        tab = self.active_tab
        if tab == "log":
            self._follow("ha-log", row.path / "home-assistant.log" if row else None)
        elif tab == "simulation":
            self._follow("sim-log", row.path / "simulator.log" if row else None)
            self.show_simulation()

    def _follow(self, widget_id: str, path: Path | None) -> None:
        """Keep a log widget showing the end of one file."""
        widget = self.query_one(f"#{widget_id}", RichLog)
        follower = self._followers.get(widget_id)
        if path is None:
            self._followers.pop(widget_id, None)
            widget.clear()
            return
        if follower is None or follower.path != path:
            follower = self._followers[widget_id] = model.LogFollower(path)
            widget.clear()
        lines = follower.poll()
        if follower.restarted:
            widget.clear()
        for line in lines:
            widget.write(Text(line))

    def refresh_entities(self) -> None:
        """Fetch the highlighted instance's entity states, if it is running."""
        # Timers outlive the widgets while the app closes.
        if not self.is_running:
            return
        row = self.row
        if self.active_tab != "entities":
            return
        if row is None or row.state != "running":
            self._states, self._states_for = [], None
            self.render_entities()
            return
        self.fetch_entities(row.name, row.path)

    @work(thread=True, exclusive=True, group="entities")
    def fetch_entities(self, name: str, path: Path) -> None:
        """Ask Home Assistant for every state (off the UI thread)."""
        try:
            states = Instance.load(path).client().states()
        except InstanceError, ApiError, OSError, ValueError, KeyError:
            return
        self.call_from_thread(self._entities_arrived, name, states)

    def _entities_arrived(self, name: str, states: list[dict[str, Any]]) -> None:
        if name == self.selected:
            self._states, self._states_for = states, name
            self.render_entities()

    @on(Input.Changed, "#entity-filter")
    def _filter_changed(self) -> None:
        self.render_entities()

    def render_entities(self) -> None:
        """Fill the entities table from the latest states and the filter."""
        table = self.query_one("#entity-table", DataTable)
        needle = self.query_one("#entity-filter", Input).value
        rows = (
            model.entity_rows(self._states, needle)
            if self._states_for == self.selected
            else []
        )
        keep: str | None = None
        if table.row_count:
            keep = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        table.clear()
        for entity_id, state, name, changed in rows:
            table.add_row(entity_id, state, changed, name, key=entity_id)
        if keep is not None and keep in {row[0] for row in rows}:
            table.move_cursor(row=table.get_row_index(keep))

    def show_simulation(self) -> None:
        """Say whether the highlighted instance is being simulated."""
        row = self.row
        if row is None:
            text = "No instance selected."
        elif row.state != "running":
            text = f"{row.name} is not running, so nothing is simulated."
        elif row.simulating:
            text = (
                f"{row.name} is simulating: the mock sensors follow the profile's "
                "routine in real time.\nTurn input_boolean.harness_pause_simulation "
                "on in Home Assistant to pause it."
            )
        else:
            text = f"{row.name} is running without the live simulation."
        self.query_one("#sim-status", Static).update(text)
        button = self.query_one("#sim-toggle", Button)
        button.label = f"{'Stop' if row and row.simulating else 'Start'} simulation (p)"
        button.variant = "warning" if row and row.simulating else "success"
        button.disabled = not self.check_action("simulation", ())

    def refresh_snapshots(self) -> None:
        """List the snapshots on disk."""
        table = self.query_one("#snapshot-table", DataTable)
        table.clear()
        problems: list[str] = []
        try:
            found = snapshots.all_snapshots(
                self.cwd / snapshots.SNAPSHOT_DIR, problems=problems
            )
        except (OSError, ValueError, KeyError) as err:
            self.notify(f"can't read the snapshots: {err}", severity="error")
            return
        if problems and problems != self._snapshot_problems:
            self.notify(f"left out: {'; '.join(problems)}", severity="warning")
        self._snapshot_problems = problems
        for snapshot in found:
            until = snapshot.lived_until
            lived = f"{until.astimezone():%a %d %b %H:%M}" if until else "no history"
            size = f"{snapshot.path.stat().st_size / 1e6:.0f} MB"
            table.add_row(
                snapshot.label,
                str(snapshot.manifest.get("profile") or "?"),
                lived,
                size,
                key=snapshot.label,
            )
        # `u` is greyed out until there is something to restore.
        self.refresh_bindings()
