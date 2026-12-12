"""Running operations off the UI thread, and logging them."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
import subprocess
import time

from rich.text import Text
from textual import work
from textual.widgets import RichLog

from . import operations
from .views import Views


class Running(Views):
    """Running operations off the UI thread, and logging them."""

    # -- running things -------------------------------------------------

    def operate(
        self,
        label: str,
        argv: Sequence[str],
        *,
        subject: str,
        tee: str | None = None,
    ) -> None:
        """Run a harness command in the background, logging it on the Activity tab.

        Args:
            label: What it is ("starting dev").
            argv: The arguments after ``harness``.
            subject: The instance it concerns; one operation at a time on it.
            tee: A log widget that also gets the output, cleared first.
        """
        self.operate_steps(label, [argv], subject=subject, tee=tee)

    def operate_steps(
        self,
        label: str,
        steps: Sequence[Sequence[str]],
        *,
        subject: str,
        tee: str | None = None,
    ) -> None:
        """Run harness commands one after another, as one operation.

        It stops at the first that fails. Arguments as for ``operate``, with
        a list of commands in place of one.
        """
        if subject in self.busy:
            self.notify(f"{subject} is busy", severity="warning")
            return
        self.busy.add(subject)
        self.cancelled.discard(subject)
        if tee:
            self.query_one(f"#{tee}", RichLog).clear()
        self.refresh_instances()
        self.write_activity(f"-- {label}", tee=None)
        self._run(label, [list(argv) for argv in steps], subject, tee)

    @work(thread=True, group="operations")
    def _run(
        self, label: str, steps: list[list[str]], subject: str, tee: str | None
    ) -> None:
        def log(line: str) -> None:
            self.call_from_thread(self.write_activity, line, tee)

        def started(process: subprocess.Popen[str]) -> None:
            with self._process_lock:
                self.processes[subject] = process
            # Cancelled in the instant before it existed: end it now.
            if subject in self.cancelled:
                process.terminate()

        try:
            ok = operations.run_steps(label, steps, log, cwd=self.cwd, started=started)
        finally:
            with self._process_lock:
                _ = self.processes.pop(subject, None)
        self.call_from_thread(self._finished, label, subject, ok)

    def _finished(self, label: str, subject: str, ok: bool) -> None:
        self.busy.discard(subject)
        stopped = subject in self.cancelled
        self.cancelled.discard(subject)
        self.notify(
            f"{label}: cancelled"
            if stopped
            else f"{label}: {'done' if ok else 'failed, see Activity'}",
            severity="information" if ok or stopped else "error",
        )
        self.refresh_instances()
        self.refresh_snapshots()
        self.show_active_tab()

    def cancel(self, subject: str) -> bool:
        """Ask a running operation to stop (SIGTERM, which the harness handles).

        Returns:
            Whether there was one to ask.
        """
        with self._process_lock:
            process = self.processes.get(subject)
        if subject not in self.busy:
            return False
        self.cancelled.add(subject)
        if process is not None and process.poll() is None:
            process.terminate()
        return True

    def stop_children(self, *, wait: float = 20.0) -> None:
        """End every command still running, and wait for them.

        Quitting leaves no child behind: one abandoned with no reader on its
        output would die on its next print, part-way through whatever it was
        doing. SIGTERM lets a start or a build stop cleanly; what is still
        running after ``wait`` seconds is killed.
        """
        with self._process_lock:
            running = [p for p in self.processes.values() if p.poll() is None]
        for process in running:
            process.terminate()
        deadline = time.monotonic() + wait
        for process in running:
            try:
                _ = process.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                _ = process.wait()

    def write_activity(self, line: str, tee: str | None = None) -> None:
        """Add a line to the Activity tab (and a second log, if asked)."""
        stamp = datetime.now().strftime("%H:%M:%S")
        self.query_one("#activity-log", RichLog).write(Text(f"{stamp}  {line}"))
        if tee:
            self.query_one(f"#{tee}", RichLog).write(Text(line))
