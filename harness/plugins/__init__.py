"""Integrations the harness installs into an instance, and how it finds them.

The harness itself knows nothing about any integration. It builds a house
(areas, floors, mock devices, a household living in it), lives its history
through Home Assistant and keeps the truth of who was where. What goes into
that house to watch it is chosen per instance with ``--with``:

- ``--with aod`` -- a *plugin*: an integration the harness knows how to set
  up, here Area Occupancy Detection. A plugin writes the integration's config
  entry for the profile, says when it has finished loading, and names the
  entity per area that ``score`` grades against the truth. One plugin ships
  with the harness (``harness.plugins.aod``); a project adds or replaces
  plugins in its ``pyproject.toml``, or a package through the
  ``harness.plugins`` entry point group.
- ``--with path/to/custom_components/my_domain`` -- any custom integration,
  linked in as it is. The harness can't configure it, so it is set up in the
  UI like on a real install; the house, the history and ``score --entity``
  all still work.

Where a plugin's code comes from is the part after ``@``: ``aod@local`` (a
checkout), ``aod@latest`` (the newest GitHub release), ``aod@pre`` (the newest
release, pre-releases included), ``aod@2026.11.3`` (one release),
``aod@ref:next`` (a git ref of the checkout) or ``aod@/path/to/code``. See
``harness.sources``.

A project's defaults live in its ``pyproject.toml``::

    [tool.harness]
    integrations = ["aod"]               # what ``new`` installs without --with

    [tool.harness.plugins]
    aod = "harness_aod:plugin"           # replace or add a plugin
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from importlib import import_module, metadata
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
import tomllib
from types import ModuleType
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from ..history import AreaHistory
    from ..instance import Instance
    from ..profiles import Profile

#: Plugins that ship with the harness, by name.
BUNDLED: dict[str, str] = {
    "aod": "harness.plugins.aod:plugin",
    "backfill": "harness.plugins.backfill:plugin",
    "bermuda": "harness.plugins.bermuda:plugin",
    "devices": "harness.plugins.devices:plugin",
    "household": "harness.plugins.household:plugin",
}

#: The entry point group installed packages register plugins under.
ENTRY_POINT_GROUP = "harness.plugins"


class PluginError(RuntimeError):
    """A plugin is unknown, can't be loaded, or can't set its integration up."""


@dataclass(frozen=True, slots=True)
class BuildContext:
    """What a plugin is told when an instance is built.

    Attributes:
        config_dir: The instance directory, not yet started.
        profile: The profile being built.
        code_dir: The installed integration's code
            (``custom_components/<domain>``), whatever its source.
        options: Every parsed command line option (``vars(args)``), so a
            plugin reads the options it added itself.
        time_zone: The instance's time zone.
        days: Days of history the instance is built with.
        seed: The history's seed.
        until: Where the history ends, if not now.
        backfill: Whether the days are to be lived through Home Assistant,
            rather than written straight into stores (``new --seed-db``).
    """

    config_dir: Path
    profile: Profile | None
    code_dir: Path
    options: Mapping[str, Any] = field(default_factory=dict)
    time_zone: str = "Europe/London"
    days: int = 0
    seed: int = 1234
    until: datetime | None = None
    backfill: bool = False


@dataclass(frozen=True, slots=True)
class Configured:
    """What a plugin's ``configure`` set up.

    Attributes:
        entries: Config entries to seed, as ``storage.config_entry`` builds
            them; written beside the harness's own before the first start.
        meta: Notes kept in the instance's ``harness.json`` under the
            integration's name (an entry id, say), handed back to the
            plugin's later calls.
        config: Top-level sections to add to ``configuration.yaml``.
    """

    entries: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    config: dict[str, Any] = field(default_factory=dict)


def plugin_label(plugin: Plugin) -> str:
    """How to name a plugin in a list: its title, and its domain if it has one.

    The harness's own parts have no domain, so they are not shown as
    ``Backfill ()``.
    """
    title = plugin.title or plugin.name
    return f"{title} ({plugin.domain})" if plugin.domain else title


class Plugin:
    """An integration the harness can install and set up.

    Subclass it and set the attributes; every method has a default that
    does nothing, so a plugin overrides only what its integration needs.

    Attributes:
        name: What ``--with`` calls it.
        domain: The integration's Home Assistant domain.
        title: Its name, for messages.
        github: ``owner/repo`` its releases are published in, for
            ``@latest``, ``@pre`` and ``@<tag>``.
        release_asset: The release asset holding the integration (a HACS
            ``zip_release``); without one, the release's source archive.
    """

    name: str = ""
    domain: str = ""
    title: str = ""
    github: str | None = None
    release_asset: str | None = None
    #: Parts of the harness it is built on, installed with it. An integration
    #: needs a lived-in house unless it says otherwise.
    requires: tuple[str, ...] = ("household",)
    #: A part of the harness rather than an integration with code to install.
    part: bool = False

    def local_path(self, project: Path) -> Path | None:
        """Where the integration's code is in a checkout, for ``@local``.

        Args:
            project: The directory the harness runs in.

        Returns:
            ``custom_components/<domain>`` there, if it holds a manifest.
        """
        candidate = project / "custom_components" / self.domain
        return candidate if (candidate / "manifest.json").is_file() else None

    def add_build_arguments(self, parser: argparse.ArgumentParser) -> None:
        """Add options to the commands that build an instance (``new``)."""

    def profiles(self) -> list[Profile]:
        """Houses the plugin offers to ``new --profile``."""
        return []

    def configure(self, context: BuildContext) -> Configured:
        """Set the integration up for a new instance, before it first starts.

        Returns:
            The config entries to seed and the notes to keep. The default
            seeds nothing: the integration is set up in the UI.
        """
        del context
        return Configured()

    def after_create(self, instance: Instance, context: BuildContext) -> None:
        """Act on the finished instance, saved to disk but not yet started."""

    def before_start(self, config_dir: Path) -> None:
        """Check, just before every start, that the instance is safe to start.

        Args:
            config_dir: The instance directory, not running.

        Raises:
            PluginError: If it must not be started as it is.
        """

    def restore_code(self, config_dir: Path) -> None:
        """Put code the plugin links in back, after a snapshot is restored."""

    def seed_history(
        self,
        context: BuildContext,
        histories: Mapping[str, AreaHistory],
        meta: Mapping[str, Any],
    ) -> dict[str, int] | None:
        """Write generated history straight into the integration's own store.

        Only for ``new --seed-db``, which skips living the history through
        Home Assistant. Most integrations learn from the recorder and can't.

        Returns:
            Rows written per table for the report, or ``None`` if the
            integration has no store to seed.
        """
        del context, histories, meta
        return None

    def wait_until_ready(self, instance: Instance, meta: Mapping[str, Any]) -> str:
        """Block until the integration has finished setting up.

        The default waits for its config entries, if any, to leave the
        setup states.

        Returns:
            A short status for the start report.
        """
        entry_id = meta.get("entry_id")
        if entry_id is None and not instance.client().config_entries(self.domain):
            return "installed (no config entry; add it in the UI)"
        entry = instance.wait_for_config_entry(self.domain, entry_id)
        return f"config entry {entry.get('state')}"

    def occupancy_entity(self, area_slug: str) -> str | None:
        """The entity whose ``on`` means an area is occupied, for ``score``.

        Returns:
            Its entity id, or ``None`` if the integration has none.
        """
        del area_slug
        return None

    def add_commands(self, subparsers: Any, available: Mapping[str, Plugin]) -> None:
        """Add the integration's own commands to the command line.

        Args:
            subparsers: The command line's subcommands.
            available: Every plugin, for a command that builds instances
                (``harness.cli.add_build_arguments``).
        """

    def add_command_arguments(
        self, command: str, parser: argparse.ArgumentParser
    ) -> None:
        """Add options to one of the harness's commands (``score``, say)."""

    def after_command(
        self, command: str, args: argparse.Namespace, instance: Instance
    ) -> int:
        """Run after one of the harness's commands, for options it added.

        Returns:
            An exit code; non-zero fails the command.
        """
        del command, args, instance
        return 0

    def migrate_meta(self, meta: dict[str, Any]) -> None:
        """Bring an older instance's ``harness.json`` up to date, in place."""


class LocalIntegration(Plugin):
    """A custom integration the harness has no plugin for: linked in as it is.

    Args:
        path: Its directory, ``custom_components/<domain>``.
    """

    requires = ()

    def __init__(self, path: Path) -> None:
        """Describe the integration at ``path``."""
        self.path = path.resolve()
        self.name = self.domain = self.title = self.path.name

    def local_path(self, project: Path) -> Path | None:
        """Its own directory, wherever the harness runs."""
        del project
        return self.path


def parts(names: Iterable[str]) -> list[Plugin]:
    """The named parts of the harness and all they require, in build order.

    They use the same hooks as any plugin, but have no code to install and
    are not recorded in ``harness.json``. A part is built after what it
    requires, apart from ``backfill``, which only acts once the instance
    exists.

    Args:
        names: What was asked for; names that are not parts are ignored.

    Raises:
        PluginError: If a part can't be loaded.
    """
    found: dict[str, Plugin] = {}

    def add(name: str) -> None:
        if name in found or name not in BUNDLED:
            return
        plugin = _load(BUNDLED[name])
        if not plugin.part:
            return
        for required in plugin.requires:
            add(required)
        found[name] = plugin

    for name in names:
        add(name)
    return list(found.values())


def project_config(project: Path) -> dict[str, Any]:
    """The project's ``[tool.harness]`` table, empty without one.

    Args:
        project: The directory the harness runs in.

    Returns:
        The table.

    Raises:
        PluginError: If ``pyproject.toml`` can't be read, or the table or
            what it holds is not the shape the harness expects.
    """
    path = project / "pyproject.toml"
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as handle:
            document = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as err:
        raise PluginError(f"{path}: can't read it: {err}") from err
    table: Any = document.get("tool", {}).get("harness", {})
    if not isinstance(table, dict):
        raise PluginError(f"{path}: [tool.harness] must be a table")
    table = cast("dict[str, Any]", table)
    registered: Any = table.get("plugins", {})
    if not isinstance(registered, dict) or not all(
        isinstance(ref, str) for ref in cast("dict[str, Any]", registered).values()
    ):
        raise PluginError(
            f"{path}: [tool.harness.plugins] must be a table of "
            '`name = "module:attribute"` (or "file.py:attribute")'
        )
    integrations: Any = table.get("integrations", [])
    if not isinstance(integrations, list) or not all(
        isinstance(spec, str) for spec in cast("list[Any]", integrations)
    ):
        raise PluginError(
            f'{path}: [tool.harness] integrations must be a list of strings, e.g. ["aod"]'
        )
    return dict(table)


def _load_file(path: Path) -> ModuleType:
    """Import a plugin kept in a file, not an installed package.

    Raises:
        ImportError: If the file can't be imported.
        OSError: If it can't be read.
    """
    name = f"harness_local_plugin_{path.stem}"
    spec = spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"can't import {path}")
    module = module_from_spec(spec)
    # Dataclasses look their module up while it is being executed.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load(reference: str, name: str | None = None) -> Plugin:
    """Import a plugin from ``module:attribute`` or ``path/to/file.py:attribute``.

    Args:
        reference: Where it is.
        name: What it is registered as, to say so when it fails.

    Raises:
        PluginError: If it can't be imported or isn't a plugin.
    """
    module_name, _, attribute = reference.rpartition(":")
    if not module_name:
        module_name, attribute = reference, ""
    try:
        module = (
            _load_file(Path(module_name))
            if module_name.endswith(".py")
            else import_module(module_name)
        )
        found = getattr(module, attribute or "plugin")
        plugin = found() if isinstance(found, type) else found
    except Exception as err:
        label = f"plugin {name!r} ({reference!r})" if name else f"plugin {reference!r}"
        raise PluginError(
            f"{label} failed to load: {type(err).__name__}: {err}"
        ) from err
    if not isinstance(plugin, Plugin):
        label = f"plugin {name!r} ({reference!r})" if name else repr(reference)
        raise PluginError(f"{label} is not a harness plugin")
    return plugin


def references(project: Path) -> dict[str, str]:
    """Every plugin's import reference by name, later sources winning.

    The bundled plugins, then installed packages' entry points, then the
    project's ``[tool.harness.plugins]``.
    """
    found = dict(BUNDLED)
    for entry_point in metadata.entry_points(group=ENTRY_POINT_GROUP):
        found[entry_point.name] = entry_point.value
    for name, reference in project_config(project).get("plugins", {}).items():
        # A file is named relative to the project, wherever it is run from.
        module, colon, attribute = reference.partition(":")
        if module.endswith(".py"):
            module = str(project / Path(module).expanduser())
        found[name] = f"{module}{colon}{attribute}"
    return found


def register_profiles(found: Mapping[str, Plugin]) -> None:
    """Add every plugin's profiles to those ``--profile`` chooses from.

    Raises:
        PluginError: If one reuses another profile's name.
    """
    from ..profiles import PROFILES  # noqa: PLC0415 - profiles are heavy

    for plugin in found.values():
        for profile in plugin.profiles():
            if PROFILES.setdefault(profile.name, profile) != profile:
                raise PluginError(
                    f"{plugin.name}: there is already a profile {profile.name!r}"
                )


def _checked(key: str, ref: str) -> Plugin:
    """The plugin registered as ``key``, if it is what the harness assumes."""
    plugin = _load(ref, key)
    if not plugin.name:
        # Nothing else to call it: the key it is registered under.
        plugin.name = key
    if plugin.name != key:
        raise PluginError(
            f"plugin {key!r} ({ref!r}) calls itself {plugin.name!r}: the name "
            f"must be the key it is registered under, so set name = {key!r}"
        )
    if plugin.part and BUNDLED.get(key) != ref:
        raise PluginError(
            f"plugin {key!r} ({ref!r}) sets part = True, which is only for "
            "the harness's own parts (household, devices, backfill), and "
            "can't be replaced; leave part off"
        )
    return plugin


def available(project: Path, *, problems: list[str] | None = None) -> dict[str, Plugin]:
    """Every plugin the project can use, loaded, by name.

    Each is held to what the rest of the harness assumes of it: its ``name``
    is the key it is registered under (the instance records the name and finds
    the plugin again by that key), and only the harness's own plugins are
    parts, since a part is built from the bundled set.

    Args:
        project: The directory the harness runs in.
        problems: When given, a plugin that can't be loaded or breaks those
            rules (or a ``pyproject.toml`` that can't be read) is skipped and
            its error added here, so one broken plugin doesn't stop every
            command.

    Raises:
        PluginError: If one of them can't be loaded or breaks those rules and
            ``problems`` is not given.
    """
    try:
        named = references(project)
    except PluginError as err:
        if problems is None:
            raise
        problems.append(str(err))
        named = dict(BUNDLED)
    found: dict[str, Plugin] = {}
    for key, ref in named.items():
        try:
            found[key] = _checked(key, ref)
        except PluginError as err:
            if problems is None:
                raise
            problems.append(str(err))
    return found


def default_integrations(project: Path) -> list[str]:
    """What ``new`` installs without ``--with``: the project's choice, or none."""
    return [str(spec) for spec in project_config(project).get("integrations", [])]


def split_spec(spec: str) -> tuple[str, str | None]:
    """Split ``name@source`` into its parts.

    Args:
        spec: A ``--with`` value.

    Returns:
        ``(name, source)``, the source ``None`` when not given.
    """
    name, at, source = spec.partition("@")
    return name, (source if at else None)


def is_path_spec(spec: str) -> bool:
    """Whether a ``--with`` value is a directory rather than a plugin name.

    Only the part before any ``@`` counts: ``aod@ref:feature/x`` and
    ``aod@/home/me/code`` name a plugin, a source after it may hold slashes.
    """
    name = split_spec(spec)[0]
    return "/" in name or name.startswith((".", "~"))


def resolve(spec: str, plugins: Mapping[str, Plugin]) -> tuple[Plugin, str | None]:
    """The plugin a ``--with`` value means, and the source it asks for.

    Args:
        spec: ``name``, ``name@source``, or a path to an integration.
        plugins: The available plugins.

    Returns:
        ``(plugin, source)``.

    Raises:
        PluginError: If the name is not a plugin, or the path holds no
            integration.
    """
    if is_path_spec(spec):
        path = Path(spec).expanduser()
        if not (path / "manifest.json").is_file():
            raise PluginError(f"{spec}: no manifest.json, so not an integration")
        return LocalIntegration(path), "local"
    name, source = split_spec(spec)
    if name not in plugins:
        # A directory in the current one, named without a leading ``./``.
        bare = Path(spec).expanduser()
        if source is None and (bare / "manifest.json").is_file():
            return LocalIntegration(bare), "local"
        known = ", ".join(sorted(plugins)) or "none"
        raise PluginError(
            f"no plugin {name!r} (available: {known}); pass a path to link any "
            "custom integration as it is"
        )
    return plugins[name], source
