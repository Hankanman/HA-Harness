"""Config flow: the harness writes the entries itself."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from . import DOMAIN


class BluetoothFlow(ConfigFlow, domain=DOMAIN):
    """Home Assistant needs a flow for an integration with entries; this refuses."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Refuse: the harness adds a receiver per room."""
        del user_input
        return self.async_abort(reason="harness_only")
