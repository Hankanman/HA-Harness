"""One occupancy sensor per area, following that area's motion sensors."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Create a sensor for each area in the entry's data."""
    areas: dict[str, list[str]] = entry.data["areas"]
    async_add_entities(
        AreaOccupied(entry, slug, motion) for slug, motion in areas.items()
    )


class AreaOccupied(BinarySensorEntity):
    """On while any of an area's motion sensors is on."""

    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, slug: str, motion: list[str]) -> None:
        """Watch ``motion`` for the area ``slug``."""
        self._motion = motion
        # The entity id comes from the name: binary_sensor.<slug>_hello_occupied.
        self._attr_name = f"{slug.replace('_', ' ').title()} Hello Occupied"
        self._attr_unique_id = f"{entry.entry_id}_{slug}"

    async def async_added_to_hass(self) -> None:
        """Start following the motion sensors."""
        self._update()
        self.async_on_remove(
            async_track_state_change_event(self.hass, self._motion, self._changed)
        )

    @callback
    def _changed(self, _event: Event[EventStateChangedData]) -> None:
        self._update()
        self.async_write_ha_state()

    def _update(self) -> None:
        self._attr_is_on = any(
            (state := self.hass.states.get(entity_id)) is not None
            and state.state == "on"
            for entity_id in self._motion
        )
