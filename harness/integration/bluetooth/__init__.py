"""Bluetooth receivers that receive nothing, for the Bermuda stand-in.

In an instance this takes the place of Home Assistant's own ``bluetooth``,
which would find the computer's real adapter and listen to the real devices
around it. It only gives each receiver its device, as the real one does.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType

DOMAIN = "bluetooth"

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(_hass: HomeAssistant, _config: ConfigType) -> bool:
    """Nothing to do: every receiver is a config entry."""
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Register one receiver's device, in its room."""
    address = entry.unique_id
    assert address is not None
    _ = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_BLUETOOTH, address.upper())},
        name=entry.title,
        manufacturer="Harness",
        model="Bluetooth receiver",
        suggested_area=entry.data["area_name"],
    )
    return True


async def async_unload_entry(_hass: HomeAssistant, _entry: ConfigEntry) -> bool:
    """Nothing to stop."""
    return True
