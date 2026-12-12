"""What every part of an instance shares: its directory and its notes."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
import json
import os
from pathlib import Path
import socket
import subprocess
from typing import Any

from .. import plugins
from ..client import Client
from ..house.loader import load_profile
from ..plugins import PluginError
from ..profiles import PROFILES, Profile, ProfileError, get_profile, register_directory

#: Marker file identifying a directory as a harness instance. ``destroy``
#: refuses to touch a directory without it.
MARKER = "harness.json"

#: A profile file the instance was built from, kept inside it.
PROFILE_FILE = "profile.yaml"

#: Default credentials for the throwaway owner account. The instance listens
#: on localhost and is meant to be deleted, so these are fixed on purpose.
DEFAULT_USERNAME = "dev"
DEFAULT_PASSWORD = "devpassword"

#: The directory the ``harness`` package is in, put on the path of the
#: processes the harness starts so they import the same harness.
HARNESS_ROOT = Path(__file__).resolve().parents[2]

#: What the command lines of the processes the harness starts hold, which is
#: how a recorded pid is checked to still be one of them.
LAUNCH_MODULE = "harness._launch"
SIMULATOR_MARKER = "-m harness simulate"


def child_environment() -> dict[str, str]:
    """The environment for a process the harness starts.

    Unbuffered, so its log keeps up, and with the harness importable
    wherever it is started from.
    """
    path = os.pathsep.join(
        part for part in (str(HARNESS_ROOT), os.environ.get("PYTHONPATH")) if part
    )
    return {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONPATH": path}


class InstanceError(RuntimeError):
    """The instance could not be built, started, or inspected."""


def alive(pid: int) -> bool:
    """Whether a process is running, reaping it first if it is our child.

    An instance started by this same process (``verify``, ``upgrade``) is
    our child, and a child that has exited stays a zombie until it is
    waited on -- and ``kill(pid, 0)`` succeeds on a zombie. Without the
    reap, ``stop`` waited out its whole timeout on a process that had
    already exited. A pid that is not our child (an instance started by an
    earlier invocation) raises ``ChildProcessError`` and falls through to
    the signal probe.

    Args:
        pid: Process id to check.

    Returns:
        True if the process exists and has not exited.
    """
    with contextlib.suppress(ChildProcessError):
        reaped, _status = os.waitpid(pid, os.WNOHANG)
        if reaped:
            return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def command_line(pid: int) -> str | None:
    """The command line a process was started with, or ``None``.

    Read from ``/proc`` where there is one, else from ``ps`` (macOS).

    Args:
        pid: Process id.

    Returns:
        The arguments joined by spaces; ``None`` if there is no such process
        or it can't be read.
    """
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        raw = b""
    if raw:
        return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()
    if Path("/proc/self").exists():
        return None  # Linux: a process that has gone, or is a zombie
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "command="],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() or None


def is_started_by_harness(pid: int, marker: str, path: Path) -> bool:
    """Whether a pid is the process the harness started for an instance.

    ``harness.json`` records a bare pid. After a reboot or a crash that pid
    can belong to anything of the user's, so a signal to it, or "already
    running", would be about the wrong process. This looks at what the process
    really is: its command line names the harness module it was launched with
    and the instance directory.

    Args:
        pid: The recorded process id.
        marker: What the harness's own command line holds
            (``harness._launch``, or ``simulate``).
        path: The instance directory.

    Returns:
        True if the process exists and is that process.
    """
    line = command_line(pid)
    if line is None or marker not in line:
        return False
    return str(path) in line or str(path.absolute()) in line


def safe_name(value: str, what: str) -> str:
    r"""A name that is one path component, for a directory or a file.

    Instance names and snapshot labels become paths under a fixed folder, so
    a ``/``, a ``\\`` or a ``..`` in one would write somewhere else.

    Args:
        value: The name.
        what: What it is called in the message (``instance name``, ``label``).

    Returns:
        The name, unchanged.

    Raises:
        InstanceError: If it is empty or would leave its folder.
    """
    if not value or value in {".", ".."} or any(c in value for c in "/\\\0"):
        raise InstanceError(
            f"{what} {value!r} can't be used: it must be a plain name, with no "
            "'/', '\\' or '..' (use --dir for a path)"
        )
    return value


def free_port() -> int:
    """Pick a free TCP port on localhost.

    Returns:
        A port number that was free a moment ago.
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass(slots=True)
class Record:
    """A harness instance on disk, and the notes kept about it.

    Attributes:
        path: The instance's configuration directory.
        meta: Contents of the marker file.
    """

    path: Path
    meta: dict[str, Any]

    def save(self) -> None:
        """Write the marker file back to disk.

        Written aside and moved into place, so a reader (the terminal UI,
        the simulation) never sees it half written, and a crash leaves the
        old one.
        """
        target = self.path / MARKER
        partial = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        _ = partial.write_text(json.dumps(self.meta, indent=2), encoding="utf-8")
        _ = partial.replace(target)

    # -- integrations ---------------------------------------------------

    @property
    def integrations(self) -> dict[str, dict[str, Any]]:
        """Each installed integration's notes, by plugin name."""
        return dict(self.meta.get("integrations") or {})

    def integration(self, name: str) -> dict[str, Any]:
        """One installed integration's notes.

        Raises:
            InstanceError: If it isn't installed.
        """
        try:
            return self.integrations[name]
        except KeyError:
            raise InstanceError(f"{self.path} has no {name} installed") from None

    # -- properties -----------------------------------------------------

    @property
    def profile(self) -> Profile:
        """The profile the instance was built from.

        Raises:
            InstanceError: If it is plain Home Assistant, built from none.
        """
        if self.meta["profile"] is None:
            raise InstanceError(
                f"{self.path} has no house; build one with --profile to use this"
            )
        if (self.path / PROFILE_FILE).is_file():
            return load_profile(self.path / PROFILE_FILE)
        name = self.meta["profile"]
        if name not in PROFILES:
            # Looked for from here, then from the project that built it.
            for root in self.project_roots():
                try:
                    plugins.register_profiles(plugins.available(root))
                    register_directory(root / "profiles")
                except PluginError, ProfileError:
                    continue
                if name in PROFILES:
                    break
            else:
                home = self.meta.get("project")
                raise InstanceError(
                    f"{self.path} was built from the house {name!r}, which a "
                    "plugin or a profiles/ folder offers, and it can't be found "
                    "from here" + (f"; run the harness from {home}" if home else "")
                )
        return get_profile(self.meta["profile"])

    def project_roots(self) -> list[Path]:
        """Where to look for what built it: here, then the project that did."""
        roots = [Path.cwd()]
        home = self.meta.get("project")
        if home and Path(home).is_dir() and Path(home) != roots[0]:
            roots.append(Path(home))
        return roots

    @property
    def port(self) -> int:
        """The port the instance listens on."""
        return int(self.meta["port"])

    @property
    def base_url(self) -> str:
        """The instance's HTTP root."""
        return f"http://127.0.0.1:{self.port}"

    @property
    def log_path(self) -> Path:
        """Where the launcher's own output is written."""
        return self.path / "harness.log"

    def client(self) -> Client:
        """A client bound to this instance, carrying its saved token.

        Returns:
            The client.
        """
        return Client(
            base_url=self.base_url,
            token=self.meta.get("token"),
            refresh_token=self.meta.get("refresh_token"),
        )

    def log_tail(self, lines: int = 25) -> str:
        """The tail of the instance's Home Assistant log.

        Args:
            lines: How many lines to return.

        Returns:
            The last lines of the log, or a note if there is none yet.
        """
        for candidate in (self.path / "home-assistant.log", self.log_path):
            if candidate.is_file():
                content = candidate.read_text(encoding="utf-8", errors="replace")
                if tail := content.splitlines()[-lines:]:
                    return "\n".join(tail)
        return "(no log output yet)"
