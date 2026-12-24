"""Config flow, and the options a user picks their devices in."""

from __future__ import annotations

from typing import Any

import probatio as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
)

from . import CONF_DEVICES, DOMAIN


class BermudaFlow(ConfigFlow, domain=DOMAIN):
    """The harness adds the entry itself; this only leads to its options."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """The options, with the same steps as Bermuda's."""
        del config_entry
        return BermudaOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Refuse: the harness builds this entry from the house."""
        del user_input
        return self.async_abort(reason="harness_only")


class BermudaOptionsFlow(OptionsFlow):
    """Bermuda's menu, with the one step that does something here."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the menu."""
        del user_input
        return self.async_show_menu(
            step_id="init", menu_options={"selectdevices": "Select devices"}
        )

    async def async_step_selectdevices(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose which devices are tracked."""
        if user_input is not None:
            return self.async_create_entry(
                data={**self.config_entry.options, **user_input}
            )
        choices = [
            SelectOptionDict(value=phone["address"], label=phone["name"])
            for phone in self.config_entry.data["phones"]
        ]
        chosen = self.config_entry.options.get(CONF_DEVICES, [])
        return self.async_show_form(
            step_id="selectdevices",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_DEVICES, default=chosen): SelectSelector(
                        SelectSelectorConfig(options=choices, multiple=True)
                    )
                }
            ),
        )
