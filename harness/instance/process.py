"""The instance's Home Assistant process."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time

from .. import sources
from ..client import ApiError, Client
from .base import (
    DEFAULT_PASSWORD,
    DEFAULT_USERNAME,
    LAUNCH_MODULE,
    InstanceError,
    alive,
    child_environment,
    is_started_by_harness,
)
from .simulator import Simulated


class Running(Simulated):
    """The instance's Home Assistant process."""

    __slots__ = ()

    # -- process --------------------------------------------------------

    def is_running(self) -> bool:
        """Whether the recorded process is still alive.

        Returns:
            True if a pid is recorded and that process is the Home Assistant
            this harness started for the instance, not whatever now has the
            recorded pid after a reboot or a crash.
        """
        pid = self.meta.get("pid")
        if not pid:
            return False
        try:
            return alive(int(pid)) and is_started_by_harness(
                int(pid), LAUNCH_MODULE, self.path
            )
        except ValueError:
            return False

    def start(self, *, timeout: float = 240.0, debug: bool = False) -> Client:
        """Start Home Assistant and return a ready, authenticated client.

        Args:
            timeout: Seconds to wait for the API to answer.
            debug: Pass ``--debug`` to Home Assistant.

        Returns:
            A client with a bearer token for the instance.

        Raises:
            InstanceError: If the instance is already running, the process
                exits during startup, or the API never answers.
        """
        if self.is_running():
            raise InstanceError(f"instance already running (pid {self.meta['pid']})")

        command = [
            sys.executable,
            "-m",
            LAUNCH_MODULE,
            str(self.path.absolute()),
            "--log-file",
            str(self.path.absolute() / "home-assistant.log"),
        ]
        if debug:
            command.append("--debug")

        # A linked checkout may have moved since the last start: note what this
        # one loads. Saved with the pid.
        for notes in self.integrations.values():
            sources.record_checkout(notes)

        log = self.log_path.open("w", encoding="utf-8")
        process = subprocess.Popen(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=child_environment(),
            start_new_session=True,
        )
        self.meta["pid"] = process.pid
        self.save()

        try:
            self._wait_for_api(process, timeout)
            client = self.client()
            needs_token = not client.onboarding_done()
            if needs_token:
                self.meta["token"] = client.onboard(
                    username=DEFAULT_USERNAME, password=DEFAULT_PASSWORD
                )
                self.meta["refresh_token"] = client.refresh_token
                self.save()
        except Exception:
            self.stop()
            raise

        if not needs_token and not self.meta.get("token"):
            self.stop()
            raise InstanceError(
                "instance is already onboarded but the harness has no token; "
                "rebuild it with `new --force`"
            )

        return self.client()

    def _wait_for_api(self, process: subprocess.Popen[bytes], timeout: float) -> None:
        """Block until the HTTP API answers at all.

        Any HTTP response counts as ready, including an error one: what is
        being waited for is the server, not a particular endpoint. Probing a
        specific endpoint would be wrong here -- ``/api/onboarding`` stops
        existing once onboarding is done, so an instance being restarted
        would never look ready.

        Args:
            process: The launched Home Assistant process.
            timeout: Seconds to wait.

        Raises:
            InstanceError: If the process exits first or the wait times out,
                with the tail of the log to explain why.
        """
        client = Client(base_url=self.base_url, timeout=5.0)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if (code := process.poll()) is not None:
                raise InstanceError(
                    f"Home Assistant exited with code {code} during startup:\n"
                    f"{self.log_tail()}"
                )
            try:
                client.request("GET", "/auth/providers", authenticated=False)
            except ApiError as err:
                if err.status:
                    return
                time.sleep(1.0)
                continue
            return
        raise InstanceError(
            f"Home Assistant did not answer on {self.base_url} within {timeout:.0f}s:\n"
            f"{self.log_tail()}"
        )

    def wait_for_running(self, *, timeout: float = 180.0) -> None:
        """Block until Home Assistant reports that it has finished starting.

        Worth waiting for before reading anything off disk: Home Assistant
        holds back store and registry writes until it is running, so
        ``.storage`` shows pre-startup state until then -- which reads as a
        migration that never happened.

        Args:
            timeout: Seconds to wait.

        Raises:
            InstanceError: If it never reports running.
        """
        client = self.client()
        deadline = time.monotonic() + timeout
        state = "unknown"
        while time.monotonic() < deadline:
            try:
                state = client.get("/api/core/state").get("state", "unknown")
            except ApiError:
                state = "unreachable"
            if state.upper() == "RUNNING":
                # The started event fires the deferred writes; give them a
                # moment to reach disk before anyone reads them.
                time.sleep(2.0)
                return
            time.sleep(1.0)
        raise InstanceError(
            f"Home Assistant stayed in state {state!r} for {timeout:.0f}s:\n{self.log_tail()}"
        )

    def stop(self, *, timeout: float = 90.0) -> None:
        """Stop the instance, waiting for a clean shutdown.

        Waiting matters: Home Assistant defers registry and store writes
        while it is still starting, so a killed instance can leave ``.storage``
        showing pre-migration state even though the migration ran. A clean
        shutdown flushes everything. The companion simulation, if any, is
        stopped first.

        Args:
            timeout: Seconds to wait before escalating to SIGKILL.
        """
        self.stop_simulator()
        pid = self.meta.get("pid")
        if not pid:
            return
        pid = int(pid)
        if not is_started_by_harness(pid, LAUNCH_MODULE, self.path):
            # Not ours any more (a reboot or crash left the pid for another
            # process): forget it rather than signal something else.
            self.meta["pid"] = None
            self.save()
            return
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError, ValueError:
            self.meta["pid"] = None
            self.save()
            return

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not alive(pid):
                break
            time.sleep(0.5)
        else:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
            with contextlib.suppress(ChildProcessError):
                os.waitpid(pid, 0)

        self.meta["pid"] = None
        self.save()
