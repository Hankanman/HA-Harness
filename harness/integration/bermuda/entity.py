"""What every entity of a tracked phone shares."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.event import async_track_state_change_event

from . import CONF_DEVICES, DOMAIN


def tracked(entry: ConfigEntry) -> list[dict[str, Any]]:
    """The phones the options say to track."""
    chosen = entry.options.get(CONF_DEVICES, [])
    return [phone for phone in entry.data["phones"] if phone["address"] in chosen]


class PhoneEntity(Entity):
    """An entity on a phone's device that follows the room its owner is in."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, entry: ConfigEntry, phone: dict[str, Any], suffix: str) -> None:
        """Put it on the phone's device, under Bermuda's unique id for it."""
        self._house = entry.data
        self._phone = phone
        address = phone["address"]
        self._attr_unique_id = f"{address}{suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, address)},
            connections={(dr.CONNECTION_BLUETOOTH, address.upper())},
            name=phone["name"],
        )

    async def async_added_to_hass(self) -> None:
        """Follow the helper from now on."""
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, [self._phone["room"]], self._moved
            )
        )

    @callback
    def _moved(self, _event: Event[EventStateChangedData]) -> None:
        self.async_write_ha_state()

    def room(self) -> str | None:
        """What the helper says: a room's name, ``Away`` or ``Unknown``."""
        state = self.hass.states.get(self._phone["room"])
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None
        return state.state

    def area(self) -> tuple[str, str] | None:
        """The id and name of the area the phone is in, if it is in one."""
        name = self.room()
        area_id = self._house["areas"].get(name)
        return None if name is None or area_id is None else (area_id, name)
