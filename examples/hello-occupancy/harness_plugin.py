"""The harness plugin for Hello Occupancy.

This is everything the harness needs to know about the integration. It is
ordinary Python, found through ``pyproject.toml`` (see
``[tool.harness.plugins]`` there).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from harness import storage
from harness.plugins import BuildContext, Configured, Plugin
from harness.profiles import area_entities


class HelloOccupancy(Plugin):
    """Sets Hello Occupancy up for whichever house is being built."""

    name = "hello"  # what --with calls it, and the key in pyproject.toml
    domain = "hello_occupancy"  # the directory under custom_components/
    title = "Hello Occupancy"
    # No `github`: this one is only ever used from this checkout (@local).

    def configure(self, context: BuildContext) -> Configured:
        """Seed the config entry: each area, and the motion sensors in it."""
        assert context.profile is not None  # the household part gives us a house
        areas = {
            area.slug: area_entities(area).get("motion", [])
            for area in context.profile.areas
        }
        # An area with no motion sensor has nothing to follow.
        areas = {slug: motion for slug, motion in areas.items() if motion}
        entry = storage.config_entry(
            self.domain, title=self.title, data={"areas": areas}
        )
        return Configured(entries=[entry], meta={"entry_id": entry["entry_id"]})

    def wait_until_ready(self, instance: Any, meta: Mapping[str, Any]) -> str:
        """Wait for the entry to load, and say how it went."""
        entry = instance.wait_for_config_entry(self.domain, meta.get("entry_id"))
        return f"config entry {entry.get('state')}"

    def occupancy_entity(self, area_slug: str) -> str | None:
        """The entity `harness score` grades for an area."""
        return f"binary_sensor.{area_slug}_hello_occupied"


plugin = HelloOccupancy()
