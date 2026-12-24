"""The integrations installed in an instance."""

from __future__ import annotations

from pathlib import Path
import time
from typing import TYPE_CHECKING, Any, cast, override

from .. import plugins, sources
from ..plugins import LocalIntegration, Plugin, PluginError
from ..sources import Source
from .base import InstanceError
from .process import Running

if TYPE_CHECKING:
    from ..client import Client
    from .instance import Instance


class Installed(Running):
    """The integrations installed in an instance."""

    __slots__ = ()

    def plugins(self) -> list[tuple[Plugin, dict[str, Any]]]:
        """The plugin behind each installed integration, with its notes.

        An integration linked by path has no plugin; it gets a stand-in that
        sets nothing up.

        Raises:
            InstanceError: If an integration's plugin is no longer available.
        """
        available: dict[str, Plugin] = {}
        errors: list[str] = []
        for root in reversed(self.project_roots()):
            try:
                available.update(plugins.available(root))
            except PluginError as err:
                errors.append(str(err))
        found: list[tuple[Plugin, dict[str, Any]]] = []
        for name, notes in self.integrations.items():
            if notes.get("local"):
                found.append((LocalIntegration(Path(notes["source"]["value"])), notes))
            elif name in available:
                found.append((available[name], notes))
            else:
                raise InstanceError(
                    f"{self.path} has {name} installed, but no plugin for it"
                    + "".join(f"; {error}" for error in errors)
                )
        return found

    def install_code(self) -> None:
        """Put every integration's code back in place.

        Links the mock devices and reinstalls each integration from the
        source it was built with: a checkout is linked again, a release
        copied again from the cache. A snapshot leaves the code out, so
        restoring one runs today's checkout.

        Raises:
            InstanceError: If an integration can't be reinstalled.
        """
        for builtin in plugins.parts(["household"] if self.meta["profile"] else []):
            builtin.restore_code(self.path)
        for name, notes in self.integrations.items():
            try:
                version = sources.install(
                    Source.from_meta(notes["source"]),
                    notes["domain"],
                    self.path,
                    notes.get("asset"),
                )
            except PluginError as err:
                raise InstanceError(f"{name}: {err}") from err
            self.meta["integrations"][name]["version"] = version
            sources.record_checkout(self.meta["integrations"][name])
        for plugin, _notes in self.plugins():
            plugin.restore_code(self.path)
        self.save()

    @override
    def start(self, *, timeout: float = 240.0, debug: bool = False) -> Client:
        """Start Home Assistant, unless a plugin says it isn't safe to.

        Raises:
            PluginError: If one does.
        """
        if not self.is_running():
            for plugin, _notes in self.plugins():
                plugin.before_start(self.path)
        return super().start(timeout=timeout, debug=debug)

    def wait_until_ready(self) -> dict[str, str]:
        """Block until every installed integration has finished setting up.

        Returns:
            Each integration's status, by name.
        """
        return {
            plugin.name: plugin.wait_until_ready(cast("Instance", self), notes)
            for plugin, notes in self.plugins()
        }

    def wait_for_config_entry(
        self, domain: str, entry_id: str | None = None, *, timeout: float = 120.0
    ) -> dict[str, Any]:
        """Block until a config entry finishes setting up.

        Args:
            domain: The integration's domain.
            entry_id: The entry, or ``None`` for the domain's first.
            timeout: Seconds to wait.

        Returns:
            The entry as the API reports it.

        Raises:
            InstanceError: If the entry never leaves a transitional state, or
                is not present at all.
        """
        client = self.client()
        deadline = time.monotonic() + timeout
        last: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            entries = [
                entry
                for entry in client.config_entries(domain)
                if entry_id is None or entry["entry_id"] == entry_id
            ]
            if entries:
                last = entries[0]
                if last.get("state") not in ("setup_in_progress", "not_loaded"):
                    return last
            time.sleep(1.0)
        state = last.get("state") if last else "missing"
        raise InstanceError(
            f"{domain} config entry did not finish setting up (state: {state}):\n"
            f"{self.log_tail()}"
        )
