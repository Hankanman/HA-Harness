"""The dialogs the terminal UI asks questions in."""

from __future__ import annotations

from collections.abc import Collection, Sequence
import re

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, Select

from .operations import NewInstance

DIALOG_CSS = """
ConfirmScreen, PromptScreen, NewScreen {
    align: center middle;
}
.dialog {
    width: 70;
    height: auto;
    max-height: 90%;
    padding: 1 2;
    border: thick $primary;
    background: $surface;
}
.dialog Label {
    width: 100%;
}
.dialog .row {
    height: auto;
}
.dialog .col {
    width: 1fr;
    height: auto;
    margin-right: 2;
}
.dialog .title {
    text-style: bold;
    margin-bottom: 1;
}
.dialog .field {
    margin-top: 1;
    color: $text-muted;
}
.dialog .problem {
    color: $error;
    margin-top: 1;
}
.dialog .buttons {
    height: auto;
    margin-top: 1;
    align-horizontal: right;
}
.dialog .buttons Button {
    margin-left: 2;
}
"""


class ConfirmScreen(ModalScreen[bool]):
    """Asks a yes/no question; dismisses with the answer."""

    BINDINGS = [("escape", "answer(False)", "Cancel"), ("y", "answer(True)", "Yes")]

    def __init__(
        self, question: str, *, yes: str = "Yes", danger: bool = False
    ) -> None:
        """Create the dialog.

        Args:
            question: What to ask.
            yes: The confirming button's label.
            danger: Style the confirming button as destructive.
        """
        super().__init__()
        self.question = question
        self.yes = yes
        self.danger = danger

    def compose(self) -> ComposeResult:
        """Lay out the question and its buttons."""
        with Vertical(classes="dialog"):
            yield Label(self.question, classes="title")
            with Horizontal(classes="buttons"):
                yield Button("Cancel (Esc)", id="no")
                yield Button(
                    f"{self.yes} (y)",
                    id="yes",
                    variant="error" if self.danger else "primary",
                )

    def on_mount(self) -> None:
        """Focus the safe answer."""
        self.query_one("#no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Answer with the button pressed."""
        self.dismiss(event.button.id == "yes")

    def action_answer(self, answer: bool) -> None:
        """Answer from the keyboard."""
        self.dismiss(answer)


class PromptScreen(ModalScreen[str | None]):
    """Asks for one line of text; dismisses with it, or ``None`` if cancelled."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(
        self,
        title: str,
        *,
        value: str = "",
        placeholder: str = "",
        taken: Collection[str] = (),
        taken_message: str = "that name is taken",
        valid: re.Pattern[str] | None = None,
        invalid_message: str = "that isn't allowed",
    ) -> None:
        """Create the dialog.

        Args:
            title: What is being asked.
            value: The text to start with.
            placeholder: Shown while the field is empty.
            taken: Answers that are refused.
            taken_message: What to say when one of those is given.
            valid: If given, an answer has to match all of it.
            invalid_message: What to say when it doesn't.
        """
        super().__init__()
        self.title_text = title
        self.value = value
        self.placeholder = placeholder
        self.taken = set(taken)
        self.taken_message = taken_message
        self.valid: re.Pattern[str] | None = valid
        self.invalid_message: str = invalid_message

    def compose(self) -> ComposeResult:
        """Lay out the field and its buttons."""
        with Vertical(classes="dialog"):
            yield Label(self.title_text, classes="title")
            yield Input(value=self.value, placeholder=self.placeholder, id="answer")
            yield Label("", id="error", classes="problem")
            with Horizontal(classes="buttons"):
                yield Button("Cancel (Esc)", id="cancel")
                yield Button("OK (Enter)", id="ok", variant="primary")

    def on_mount(self) -> None:
        """Focus the field."""
        self.query_one("#answer", Input).focus()

    def _accept(self) -> None:
        """Answer with the text, or say what is wrong with it."""
        text = self.query_one("#answer", Input).value.strip()
        if not text:
            self.query_one("#error", Label).update("enter something")
        elif self.valid is not None and not self.valid.fullmatch(text):
            self.query_one("#error", Label).update(self.invalid_message)
        elif text in self.taken:
            self.query_one("#error", Label).update(self.taken_message)
        else:
            self.dismiss(text)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Accept on Enter."""
        event.stop()
        self._accept()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Accept or cancel with the button pressed."""
        if event.button.id == "ok":
            self._accept()
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        """Cancel from the keyboard."""
        self.dismiss(None)


class NewScreen(ModalScreen[NewInstance | None]):
    """The new-instance form; dismisses with what to build, or ``None``."""

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("ctrl+t", "toggle('#start')", "Start once built"),
        ("ctrl+s", "toggle('#simulate')", "Simulate live"),
    ]

    def __init__(
        self,
        *,
        profiles: Sequence[tuple[str, str]],
        default_profile: str,
        default_integrations: str,
        plugin_names: Sequence[str],
        taken: Collection[str],
        name: str,
    ) -> None:
        """Create the form.

        Args:
            profiles: ``(label, key)`` for each profile on offer.
            default_profile: The key chosen to begin with.
            default_integrations: What a blank integrations field means.
            plugin_names: The plugins, listed as a hint.
            taken: Instance names already in use.
            name: The name suggested.
        """
        super().__init__()
        self.profiles = list(profiles)
        self.default_profile = default_profile
        self.default_integrations = default_integrations
        self.plugin_names = list(plugin_names)
        self.taken = set(taken)
        self.suggested = name

    def compose(self) -> ComposeResult:
        """Lay out the form."""
        with Vertical(classes="dialog"):
            yield Label("New instance", classes="title")
            yield Label("Name", classes="field")
            yield Input(value=self.suggested, id="name")
            yield Label("Profile", classes="field")
            yield Select(
                self.profiles,
                value=self.default_profile,
                allow_blank=False,
                id="profile",
            )
            with Horizontal(classes="row"):
                with Vertical(classes="col"):
                    yield Label("Days of history (0 for none)", classes="field")
                    yield Input(value="14", type="integer", id="days")
                with Vertical(classes="col"):
                    yield Label("Time zone", classes="field")
                    yield Input(value="Europe/London", id="time-zone")
            plugins = ", ".join(self.plugin_names) or "none installed"
            yield Label(
                f"Integrations: blank for the default ({self.default_integrations}), "
                f"'none' for a bare house, or comma-separated. Plugins: {plugins}",
                classes="field",
            )
            yield Input(placeholder=self.default_integrations, id="integrations")
            with Horizontal(classes="row"):
                yield Checkbox("Start it once built (ctrl+t)", value=True, id="start")
                yield Checkbox("Simulate live (ctrl+s)", value=True, id="simulate")
            yield Label("Tab / Shift+Tab: next / previous field", classes="field")
            yield Label("", id="error", classes="problem")
            with Horizontal(classes="buttons"):
                yield Button("Cancel (Esc)", id="cancel")
                yield Button("Create (Enter)", id="create", variant="primary")

    def on_mount(self) -> None:
        """Focus the name."""
        self.query_one("#name", Input).focus()

    def _form(self) -> NewInstance | None:
        """Read the form, showing what is wrong with it if anything."""
        days_text = self.query_one("#days", Input).value.strip()
        if not days_text:
            self.query_one("#error", Label).update("days: enter a number (0 for none)")
            return None
        spec = NewInstance(
            name=self.query_one("#name", Input).value.strip(),
            profile=str(self.query_one("#profile", Select).value),
            days=int(days_text) if days_text.lstrip("-").isdigit() else -1,
            time_zone=self.query_one("#time-zone", Input).value.strip(),
            integrations=[
                part.strip()
                for part in self.query_one("#integrations", Input).value.split(",")
                if part.strip()
            ],
            start=self.query_one("#start", Checkbox).value,
            simulate=self.query_one("#simulate", Checkbox).value,
        )
        problems = spec.problems()
        if spec.name in self.taken:
            problems.append(f"{spec.name} already exists")
        if problems:
            self.query_one("#error", Label).update("; ".join(problems))
            return None
        return spec

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Create on Enter, if the form is complete."""
        event.stop()
        if spec := self._form():
            self.dismiss(spec)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Create or cancel with the button pressed."""
        if event.button.id == "create":
            if spec := self._form():
                self.dismiss(spec)
        else:
            self.dismiss(None)

    def action_toggle(self, selector: str) -> None:
        """Tick or untick a checkbox from the keyboard."""
        self.query_one(selector, Checkbox).toggle()

    def action_cancel(self) -> None:
        """Cancel from the keyboard."""
        self.dismiss(None)
