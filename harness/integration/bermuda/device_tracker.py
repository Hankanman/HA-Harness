"""Whether each phone is home."""

from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker import BaseScannerEntity, SourceType
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import PhoneEntity, tracked


class PhoneTracker(PhoneEntity, BaseScannerEntity):
    """A phone's tracker, with the same unique id as its Area sensor."""

    _attr_name = "Bermuda Tracker"
    _attr_source_type = SourceType.BLUETOOTH_LE

    def __init__(self, entry: ConfigEntry, phone: dict[str, Any]) -> None:
        """Build it."""
        super().__init__(entry, phone, "")

    @property
    def is_connected(self) -> bool | None:
        """Home unless the helper says they are out."""
        room = self.room()
        return None if room is None else room != self._house["away"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The room, as Bermuda gives it."""
        area = self.area()
        return {"area": area[1] if area else None}


async def async_setup_entry(
    _hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add a tracker per phone."""
    async_add_entities(PhoneTracker(entry, phone) for phone in tracked(entry))
