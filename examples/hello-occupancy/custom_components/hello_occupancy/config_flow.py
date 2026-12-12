"""The config flow: Hello Occupancy has nothing to ask.

The harness seeds the config entry itself, with each area and its motion
sensors, so this only has to exist (Home Assistant won't set up an entry for
an integration that has no flow) and to let a person add it by hand.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

DOMAIN = "hello_occupancy"


class HelloOccupancyFlow(ConfigFlow, domain=DOMAIN):
    """Add Hello Occupancy, once."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create an entry with no areas; the harness's own lists them."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title="Hello Occupancy", data={"areas": {}})
