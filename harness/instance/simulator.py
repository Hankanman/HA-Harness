"""The live simulation run beside an instance."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from .base import (
    SIMULATOR_MARKER,
    Record,
    alive,
    child_environment,
    is_started_by_harness,
)


class Simulated(Record):
    """The live simulation run beside an instance."""

    __slots__ = ()

    # -- the live simulation companion -----------------------------------

    @property
    def simulator_log_path(self) -> Path:
        """Where the companion simulation writes its progress."""
        return self.path / "simulator.log"

    def simulator_running(self) -> bool:
        """Whether the companion simulation's process is alive."""
        pid = self.meta.get("simulator_pid")
        try:
            return (
                bool(pid)
                and alive(int(pid))
                and is_started_by_harness(int(pid), SIMULATOR_MARKER, self.path)
            )
        except ValueError:
            return False

    def start_simulator(self) -> int:
        """Run the live simulation alongside the instance until it stops.

        ``harness simulate --endless`` in its own session, so it keeps going
        after the command that started it returns; ``stop`` ends it.
        Turning ``input_boolean.harness_pause_simulation`` on in Home
        Assistant pauses it.

        Returns:
            Its pid.
        """
        if self.simulator_running():
            return int(self.meta["simulator_pid"])
        log = self.simulator_log_path.open("a", encoding="utf-8")
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "harness",
                "simulate",
                "--dir",
                str(self.path.absolute()),
                "--endless",
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            env=child_environment(),
            start_new_session=True,
        )
        self.meta["simulator_pid"] = process.pid
        self.save()
        return process.pid

    def stop_simulator(self, *, timeout: float = 10.0) -> None:
        """End the companion simulation, if one is running."""
        pid = self.meta.get("simulator_pid")
        # Only a process that is the companion: after a reboot the recorded pid
        # may be anything of the user's, and is then only forgotten.
        if pid and self.simulator_running():
            with contextlib.suppress(OSError, ValueError):
                os.kill(int(pid), signal.SIGTERM)
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline and alive(int(pid)):
                    time.sleep(0.2)
                if alive(int(pid)):
                    os.kill(int(pid), signal.SIGKILL)
        if "simulator_pid" in self.meta:
            self.meta["simulator_pid"] = None
            self.save()
