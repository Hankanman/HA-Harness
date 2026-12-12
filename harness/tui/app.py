"""The terminal UI: instances on the left, what they are doing on the right."""

from __future__ import annotations

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
)

from . import logo
from .actions import Actions
from .screens import DIALOG_CSS
from .views import FOLLOW_EVERY, LIST_EVERY

TABS = [
    ("overview", "Overview"),
    ("log", "Log"),
    ("entities", "Entities"),
    ("simulation", "Simulation"),
    ("snapshots", "Snapshots"),
    ("score", "Score"),
    ("activity", "Activity"),
]


CSS = (
    DIALOG_CSS
    + """
#sidebar { width: 44; border-right: tall $primary-background; }
#logo { height: auto; width: 100%; content-align: center middle; padding: 1 0; }
#sidebar-title { padding: 0 1; text-style: bold; background: $primary-background; }
#instances { height: 1fr; }
#empty-hint { height: auto; padding: 1; color: $text-muted; }
TabbedContent { width: 1fr; }
#overview-text, #sim-status { padding: 1 2; }
.toolbar { height: auto; padding: 0 1; }
.toolbar Button { margin-right: 1; }
#entity-filter, #score-hours, #score-entity { margin: 0 1; }
#score-hours { width: 18; }
#entity-table, #snapshot-table { height: 1fr; }
RichLog { height: 1fr; padding: 0 1; }
#score-out { height: 1fr; }
.titled { border: round $primary-background; border-title-color: $text-muted; }
.titled:focus { border: round $accent; border-title-color: $accent; }
"""
)


class HarnessApp(Actions):
    """The terminal UI: instances on the left, what they are doing on the right."""

    TITLE = "ha-harness"
    CSS = CSS
    BINDINGS = [
        Binding("n", "new", "New"),
        Binding("s", "start", "Start"),
        Binding("x", "stop", "Stop"),
        Binding("R", "restart", "Restart"),
        Binding("d", "destroy", "Destroy"),
        Binding("p", "simulation", "Sim on/off"),
        Binding("t", "snapshot", "Snapshot"),
        Binding("u", "restore", "Restore"),
        Binding("c", "score", "Score"),
        Binding("o", "open", "Open"),
        Binding("colon", "command", "Command"),
        Binding("X", "cancel", "Cancel"),
        Binding("r", "refresh", "Refresh"),
        Binding("q", "quit", "Quit"),
        *(
            Binding(str(number), f"tab('{tab_id}')", label, show=False)
            for number, (tab_id, label) in enumerate(TABS, start=1)
        ),
        # Where the keyboard goes; each widget says its key in its own title.
        # Escape leaves a field (or a log or table) for the instance list.
        Binding("escape", "focus_on('#instances')", "Back"),
        Binding("i", "focus_on('#instances')", "Instances", show=False),
        Binding(
            "slash", "focus_on('#entity-filter', 'entities')", "Filter", show=False
        ),
        Binding("e", "focus_on('#entity-table', 'entities')", "Entities", show=False),
        Binding(
            "g", "focus_on('#snapshot-table', 'snapshots')", "Snapshots", show=False
        ),
        Binding("h", "focus_on('#score-hours', 'score')", "Hours", show=False),
        Binding("m", "focus_on('#score-entity', 'score')", "Entity", show=False),
        Binding("l", "focus_log", "Scroll the log", show=False),
    ]

    def get_key_display(self, binding: Binding) -> str:
        """Spell control keys out: ``ctrl+p``, not Textual's ``^p``.

        Returns:
            The key as the footer shows it.
        """
        shown = super().get_key_display(binding)
        return f"ctrl+{shown[1:]}" if shown.startswith("^") else shown

    # -- layout ---------------------------------------------------------

    def compose(self) -> ComposeResult:
        """Lay out the instance list and its tabs."""
        yield Header(show_clock=True)
        with Horizontal():
            with Vertical(id="sidebar"):
                yield Static(logo.banner(), id="logo")
                yield Label("Instances (i)", id="sidebar-title")
                yield DataTable(id="instances", cursor_type="row", zebra_stripes=True)
                yield Static("", id="empty-hint")
            with TabbedContent(id="tabs", initial="overview"):
                for number, (tab_id, title) in enumerate(TABS, start=1):
                    with TabPane(f"{number} {title}", id=tab_id):
                        yield from self._tab(tab_id)
        yield Footer()

    def _tab(self, tab_id: str) -> ComposeResult:
        """The widgets of one tab."""
        if tab_id == "overview":
            yield Static(id="overview-text")
        elif tab_id == "log":
            yield RichLog(
                id="ha-log", max_lines=5000, wrap=False, markup=False, classes="titled"
            )
        elif tab_id == "entities":
            yield Input(
                placeholder="filter by id, name or state (/; Esc to leave)",
                id="entity-filter",
            )
            yield DataTable(
                id="entity-table",
                cursor_type="row",
                zebra_stripes=True,
                classes="titled",
            )
        elif tab_id == "simulation":
            yield Static(id="sim-status")
            with Horizontal(classes="toolbar"):
                yield Button("Start simulation (p)", id="sim-toggle", variant="success")
            yield RichLog(
                id="sim-log",
                max_lines=5000,
                wrap=False,
                markup=False,
                classes="titled",
            )
        elif tab_id == "snapshots":
            with Horizontal(classes="toolbar"):
                yield Button("Snapshot instance (t)", id="snap-take", variant="primary")
                yield Button("Restore snapshot (u)", id="snap-restore")
            yield DataTable(
                id="snapshot-table",
                cursor_type="row",
                zebra_stripes=True,
                classes="titled",
            )
        elif tab_id == "score":
            with Horizontal(classes="toolbar"):
                yield Input(
                    placeholder="last N hours (h; Esc to leave)",
                    id="score-hours",
                    type="number",
                )
                yield Input(
                    placeholder="entity, e.g. binary_sensor.{area}_occupied "
                    "(m; Esc to leave; blank: the plugin's)",
                    id="score-entity",
                )
                yield Button("Score (c)", id="score-run", variant="primary")
            yield RichLog(id="score-out", wrap=False, markup=False, classes="titled")
        else:
            yield RichLog(
                id="activity-log",
                max_lines=5000,
                wrap=True,
                markup=False,
                classes="titled",
            )

    def on_mount(self) -> None:
        """Set up the tables and start refreshing."""
        table = self.query_one("#instances", DataTable)
        table.add_column("name", key="name")
        table.add_column("state", key="state")
        table.add_column("profile", key="profile")
        table.add_column("sim", key="sim")
        entities = self.query_one("#entity-table", DataTable)
        for key, label in (
            ("id", "entity"),
            ("state", "state"),
            ("at", "changed"),
            ("name", "name"),
        ):
            entities.add_column(label, key=key)
        snaps = self.query_one("#snapshot-table", DataTable)
        for key, label in (
            ("label", "label"),
            ("profile", "profile"),
            ("lived", "lived until"),
            ("size", "size"),
        ):
            snaps.add_column(label, key=key)
        for widget_id, title in (
            ("ha-log", "Home Assistant log (l to scroll)"),
            ("entity-table", "Entities (e)"),
            ("sim-log", "Simulator log (l to scroll)"),
            ("snapshot-table", "Snapshots (g)"),
            ("score-out", "Score (l to scroll)"),
            ("activity-log", "Activity (l to scroll)"),
        ):
            self.query_one(f"#{widget_id}").border_title = title
        self.refresh_instances()
        self.refresh_snapshots()
        self.set_interval(LIST_EVERY, self.refresh_instances)
        self.set_interval(LIST_EVERY, self.refresh_entities)
        self.set_interval(FOLLOW_EVERY, self.follow_logs)
        table.focus()

    def on_resize(self, event: events.Resize) -> None:
        """Drop the banner on a short terminal, where the list needs the room."""
        self.query_one("#logo").display = event.size.height >= logo.MIN_ROWS

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Grey out what can't be done to the highlighted instance."""
        del parameters
        row = self.row
        if action in {
            "start",
            "stop",
            "restart",
            "destroy",
            "simulation",
            "snapshot",
            "open",
        }:
            if row is None or (
                row.state in {"building", "broken"} and action != "destroy"
            ):
                return False
            if row.name in self.busy:
                return False
            if action == "start":
                return row.state == "stopped"
            if action in {"stop", "restart", "open", "simulation"}:
                return row.state == "running"
        if action == "score":
            # Needs an instance with a recorder to read.
            return row is not None and row.state not in {"building", "broken"}
        if action == "restore":
            return bool(self.query_one("#snapshot-table", DataTable).row_count)
        if action == "cancel":
            return row is not None and row.name in self.busy
        return True
