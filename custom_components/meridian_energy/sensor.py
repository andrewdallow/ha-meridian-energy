"""Meridian Energy sensor: when usage was last imported."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import MeridianConfigEntry
from .const import CONF_ICP, DOMAIN, SENSOR_NAME
from .coordinator import MeridianCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MeridianConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensor."""
    async_add_entities([MeridianLastReadingSensor(entry.runtime_data)])


class MeridianLastReadingSensor(CoordinatorEntity[MeridianCoordinator], SensorEntity):
    """Start of the latest hour of usage imported from Meridian.

    The usage itself is stored as long-term statistics
    (meridian_energy:consumption and meridian_energy:cost) for the Energy dashboard.
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:meter-electric"
    _attr_has_entity_name = True
    _attr_translation_key = "last_reading"

    def __init__(self, coordinator: MeridianCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator)
        entry = coordinator.config_entry
        # Same unique id as the old usage sensor, so the entity id is kept.
        self._attr_unique_id = DOMAIN
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
            name=SENSOR_NAME,
            manufacturer="Meridian Energy",
            model=f"ICP {entry.data.get(CONF_ICP)}" if entry.data.get(CONF_ICP) else None,
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> datetime | None:
        """Return the latest imported hour."""
        return self.coordinator.data
