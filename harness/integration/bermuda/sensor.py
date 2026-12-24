"""Which area each phone is in, and how far it is from each receiver."""

from __future__ import annotations

from datetime import datetime, timedelta
import math
import random
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfLength
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .entity import PhoneEntity, tracked

#: How often a distance is measured. Bermuda's come about once a second,
#: which a month on the fast clock could not afford.
EVERY = timedelta(seconds=10)


def measured(
    metres: float, noise: float, phone: str, receiver: str, tick: int, seed: int = 0
) -> float:
    """A true distance as Bluetooth would have it.

    The error multiplies the distance (it is log-normal), as signal strength
    falls off with its logarithm. Half its variance is shared by every
    receiver at that moment, as when a body is between the phone and them all.
    The same moment always gives the same reading.

    Args:
        metres: The true distance.
        noise: The spread of the error's logarithm; 0 for none.
        phone: The phone's address.
        receiver: The receiver's address.
        tick: Which measurement this is.
        seed: The history's seed; another gives other errors.
    """
    shared = random.Random(f"{seed}:{phone}:{tick}").gauss(0, 1)
    own = random.Random(f"{seed}:{phone}:{receiver}:{tick}").gauss(0, 1)
    return metres * math.exp(noise * (shared + own) / math.sqrt(2))


class AreaSensor(PhoneEntity, SensorEntity):
    """The area a phone is in."""

    _attr_name = "Area"

    def __init__(self, entry: ConfigEntry, phone: dict[str, Any]) -> None:
        """Build it."""
        super().__init__(entry, phone, "")

    @property
    def native_value(self) -> str | None:
        """The area's name; unknown when the phone is in none."""
        area = self.area()
        return area[1] if area else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The area's id, which is what an integration should read."""
        area = self.area()
        return {
            "area_id": area[0] if area else None,
            "area_name": area[1] if area else None,
            "current_mac": self._phone["address"],
        }


class ReceiverDistance(PhoneEntity, SensorEntity):
    """The distance from a phone to one receiver, off until it is enabled."""

    _attr_device_class = SensorDeviceClass.DISTANCE
    _attr_native_unit_of_measurement = UnitOfLength.METERS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        entry: ConfigEntry,
        phone: dict[str, Any],
        receiver: dict[str, Any],
        *,
        raw: bool,
    ) -> None:
        """Build it, or its unfiltered twin."""
        suffix = "_range_raw" if raw else "_range"
        super().__init__(entry, phone, f"_{receiver['address']}{suffix}")
        self._attr_name = (
            f"{'Unfiltered ' if raw else ''}Distance to {receiver['name']}"
        )
        self._receiver = receiver

    async def async_added_to_hass(self) -> None:
        """Measure at once, then regularly: a real one reports unchanged too."""
        await super().async_added_to_hass()
        self.async_on_remove(async_track_time_interval(self.hass, self._measure, EVERY))

    @callback
    def _measure(self, _now: datetime) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> float | None:
        """The distance now, unknown when the phone is in no known area."""
        area = self.area()
        if area is None:
            return None
        receiver = self._receiver["address"]
        tick = int(dt_util.utcnow().timestamp() // EVERY.total_seconds())
        return round(
            measured(
                self._house["metres"][area[0]][receiver],
                self._house["noise"],
                self._phone["address"],
                receiver,
                tick,
                self._house["seed"],
            ),
            3,
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Where the receiver is."""
        return {
            "area_id": self._receiver["area_id"],
            "area_name": self._receiver["area_name"],
            "area_scanner_mac": self._receiver["address"],
            "area_scanner_name": self._receiver["name"],
        }


async def async_setup_entry(
    _hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add each phone's area, and its distance to every receiver."""
    entities: list[SensorEntity] = []
    for phone in tracked(entry):
        entities.append(AreaSensor(entry, phone))
        entities.extend(
            ReceiverDistance(entry, phone, receiver, raw=raw)
            for receiver in entry.data["receivers"]
            for raw in (False, True)
        )
    async_add_entities(entities)
