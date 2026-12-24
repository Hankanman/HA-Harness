"""Changing the version of an integration an instance has installed.

The instance keeps everything it has saved, its stores and its recorder, so
what a user goes through when they update can be tried: whether the entry
migrates, and what the new code makes of the old code's data.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import re
from typing import Any

from . import sources
from .instance import Instance, InstanceError
from .plugins import LocalIntegration, Plugin
from .sources import Source

ERROR_LINE = re.compile(r"^\d{4}-\d\d-\d\d \S+ (?:ERROR|CRITICAL) ")
"""How a line of Home Assistant's log that reports an error begins."""


def check(instance: Instance, plugin: Plugin) -> None:
    """Refuse an integration that can't replace one the instance has.

    Raises:
        InstanceError: If it isn't installed there, or not in the same way.
    """
    notes = instance.integrations.get(plugin.name)
    if notes is None or plugin.part:
        installed = ", ".join(instance.integrations) or "nothing"
        raise InstanceError(
            f"{instance.path} doesn't have {plugin.name} installed (it has {installed})"
        )
    if bool(notes.get("local")) != isinstance(plugin, LocalIntegration):
        raise InstanceError(
            f"{plugin.name} was installed "
            + ("by path" if notes.get("local") else "through its plugin")
            + ", so it has to be swapped that way too"
        )


def replace_code(instance: Instance, plugin: Plugin, source: Source) -> None:
    """Install other code for an integration.

    If it can't be installed, the old code and notes are put back.

    Args:
        instance: The instance, stopped.
        plugin: The integration.
        source: Where its new code comes from.
    """
    code = instance.path / "custom_components" / plugin.domain
    aside = instance.path / f".{plugin.domain}.swapped-out"
    notes: dict[str, Any] = instance.meta["integrations"][plugin.name]
    before = copy.deepcopy(notes)
    sources.remove(aside)
    _ = code.rename(aside)
    try:
        notes["version"] = sources.install(
            source, plugin.domain, instance.path, plugin.release_asset
        )
        notes["source"] = source.to_meta()
        notes["asset"] = plugin.release_asset
        sources.record_checkout(notes)
        instance.save()
    except BaseException:
        sources.remove(code)
        _ = aside.rename(code)
        instance.meta["integrations"][plugin.name] = before
        instance.save()
        raise
    sources.remove(aside)


def set_log_aside(instance: Instance) -> None:
    """Keep the old code's errors out of the new code's log.

    The old log stays in the instance, as ``home-assistant.before-swap.log``.
    """
    log = instance.path / "home-assistant.log"
    if log.is_file():
        _ = log.replace(instance.path / "home-assistant.before-swap.log")


def entry_versions(config_dir: Path, domain: str) -> dict[str, str]:
    """The version of each of an integration's saved config entries, by title."""
    path = config_dir / ".storage" / "core.config_entries"
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))["data"]["entries"]
    except FileNotFoundError:
        return {}
    return {
        entry["title"]: f"{entry['version']}.{entry.get('minor_version', 1)}"
        for entry in entries
        if entry["domain"] == domain
    }


def logged_errors(config_dir: Path) -> list[str]:
    """The first line of each error in Home Assistant's log, once each."""
    log = config_dir / "home-assistant.log"
    if not log.is_file():
        return []
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    # Without the time, or an error that repeats would be listed every time.
    found = [line.split(" ", 2)[2] for line in lines if ERROR_LINE.match(line)]
    return list(dict.fromkeys(found))


def problems(
    domain: str, entries: list[dict[str, Any]], errors: list[str]
) -> list[str]:
    """What is wrong with an integration after a swap.

    Args:
        domain: The integration's domain.
        entries: Its config entries, as the API reports them.
        errors: Every error logged; only the integration's own count.
    """
    found: list[str] = []
    for entry in entries:
        state = entry.get("state")
        if state == "loaded" or entry.get("disabled_by"):
            continue
        text = f"the config entry {entry.get('title')!r} is {state}"
        if state == "migration_error":
            text += (
                ": this code can't use the version of the entry that is saved, "
                "as when going back to an older release"
            )
        elif reason := entry.get("reason"):
            text += f": {reason}"
        found.append(text)
    own = [e for e in errors if re.search(rf"\b{re.escape(domain)}\b", e)]
    if own:
        found.append(f"it logged {len(own)} error{'s' if len(own) > 1 else ''}")
    return found
