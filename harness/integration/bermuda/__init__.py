"""A stand-in for Bermuda: which room each phone is in, and how far from what.

It has the domain, devices, unique ids, names and attributes of Bermuda BLE
Trilateration (checked against v0.8.7), so an integration that reads those
finds what it would in a real home. Nothing is received: a phone's room is
the helper behind its owner's room tracker, which the harness moves, and its
distances are worked out from that room.

The config entry's data is written by the harness (``plugins/bermuda.py``):
``phones``, ``receivers``, ``areas`` (by name), ``metres`` (by area, then
receiver) and ``noise``.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

DOMAIN = "bermuda"

#: The option listing the tracked devices' addresses, as Bermuda calls it.
CONF_DEVICES = "configured_devices"

PLATFORMS: list[Platform] = [Platform.DEVICE_TRACKER, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up every phone that is tracked."""
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def _reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Start again with the devices now chosen."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the phones."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
