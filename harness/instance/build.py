"""The steps of building a new instance's directory."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from .. import history, mock_config, plugins, sections, sources, storage
from ..plugins import BuildContext, LocalIntegration, Plugin, PluginError
from ..profiles import ProfileError, leave_out
from ..sources import Source
from .base import InstanceError

Integrations = Sequence[tuple[Plugin, Source]]


@dataclass(slots=True)
class Setup:
    """What the parts and integrations asked to have in the instance.

    Attributes:
        installed: Each integration's notes for ``harness.json``, by name.
        contexts: What each integration was told, for its later hooks.
        entries: Config entries to seed.
        sections: Sections to add to ``configuration.yaml``.
    """

    installed: dict[str, dict[str, Any]] = field(default_factory=dict)
    contexts: dict[str, BuildContext] = field(default_factory=dict)
    entries: list[dict[str, Any]] = field(default_factory=list)
    sections: dict[str, Any] = field(default_factory=dict)


def parts_for(
    profile_name: str | None, integrations: Integrations
) -> tuple[list[Plugin], Integrations]:
    """The harness's parts to build with, and the integrations to install."""
    wanted = ["household"] if profile_name is not None else []
    for plugin, _source in integrations:
        wanted += [plugin.name, *plugin.requires]
    return plugins.parts(wanted), [(p, s) for p, s in integrations if not p.part]


def _add_sections(setup: Setup, config: dict[str, Any], who: str) -> None:
    """Merge one plugin's sections into the rest, refusing a clash."""
    try:
        sections.merge(setup.sections, config, who=who)
    except sections.SectionError as err:
        raise InstanceError(str(err)) from err


def configure(
    base: BuildContext,
    builtins: Sequence[Plugin],
    integrations: Integrations,
    *,
    without: Sequence[str] = (),
) -> Setup:
    """Install each integration and have everything describe what it needs.

    The integrations aren't told of the sensors ``without`` names, which the
    harness's own parts build all the same.

    Raises:
        InstanceError: If an integration can't be installed or set up.
    """
    setup = Setup()
    for builtin in builtins:
        configured = builtin.configure(base)
        setup.entries.extend(configured.entries)
        _add_sections(setup, configured.config, builtin.name)
    told = base
    if without:
        if base.profile is None:
            raise InstanceError("--without leaves out a house's sensors; give a house")
        try:
            told = replace(base, profile=leave_out(base.profile, without))
        except ProfileError as err:
            raise InstanceError(f"--without: {err}") from err
    try:
        for plugin, source in integrations:
            if plugin.name in setup.installed:
                raise InstanceError(f"{plugin.name} is installed twice")
            version = sources.install(
                source, plugin.domain, base.config_dir, plugin.release_asset
            )
            context = replace(told, code_dir=base.code_dir / plugin.domain)
            configured = plugin.configure(context)
            setup.entries.extend(configured.entries)
            _add_sections(setup, configured.config, plugin.name)
            setup.contexts[plugin.name] = context
            setup.installed[plugin.name] = {
                # The plugin's own notes first, so they can't overwrite the
                # harness's (a plugin's ``version`` once replaced the pinned one).
                **configured.meta,
                "domain": plugin.domain,
                "asset": plugin.release_asset,
                "source": source.to_meta(),
                "version": version,
                "local": isinstance(plugin, LocalIntegration),
            }
            sources.record_checkout(setup.installed[plugin.name])
    except PluginError as err:
        raise InstanceError(str(err)) from err
    return setup


def write_configuration(
    base: BuildContext, setup: Setup, *, port: int, frontend: bool
) -> None:
    """Write ``configuration.yaml`` and the storage seeded before first start.

    Raises:
        InstanceError: If a plugin's sections clash with the harness's own.
    """
    try:
        text = mock_config.render(
            base.profile,
            time_zone=base.time_zone,
            frontend=frontend,
            port=port,
            history_days=base.days,
            history_until=base.until,
            domains=[item["domain"] for item in setup.installed.values()],
            sections=setup.sections,
        )
    except sections.SectionError as err:
        raise InstanceError(str(err)) from err
    (base.config_dir / "configuration.yaml").write_text(text, encoding="utf-8")
    storage.write_http_config(base.config_dir, port)
    storage.write_config_entries(base.config_dir, setup.entries)


def seed_database(
    base: BuildContext, setup: Setup, integrations: Integrations
) -> dict[str, int]:
    """Write generated history straight into the integrations' own stores.

    Returns:
        Rows written per table.

    Raises:
        InstanceError: If none of those installed has a store to take it.
    """
    assert base.profile is not None
    histories = history.generate(
        base.profile,
        days=base.days,
        time_zone=base.time_zone,
        seed=base.seed,
        end=base.until,
    )
    counts: dict[str, int] = {}
    seeded = False
    for plugin, _source in integrations:
        rows = plugin.seed_history(
            setup.contexts[plugin.name], histories, setup.installed[plugin.name]
        )
        if rows is not None:
            seeded = True
            counts.update(rows)
    if not seeded:
        raise InstanceError(
            "--seed-db writes history into an integration's own store, "
            "and none of those installed can take it; drop --seed-db to "
            "live the history through Home Assistant"
        )
    return counts
