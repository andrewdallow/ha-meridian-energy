"""Meridian Energy sensors: import status, price and billing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import MeridianConfigEntry
from .api import Payment
from .const import CONF_ICP, DOMAIN, SENSOR_NAME, TIMEZONE
from .coordinator import MeridianCoordinator, MeridianData

CURRENCY = "NZD"
# Payments Meridian has not taken yet.
UPCOMING_STATUSES = {"SCHEDULED", "REQUESTED", "PENDING", "PROMISED"}


def next_payment(data: MeridianData) -> Payment | None:
    """Return the earliest payment still to come, if any."""
    if not data.billing:
        return None
    today = dt_util.now(TIMEZONE).date()
    upcoming = [
        p
        for p in data.billing.payments
        if p.status in UPCOMING_STATUSES and p.date >= today
    ]
    return min(upcoming, key=lambda p: p.date, default=None)


def _billing(fn: Callable[[Any], Any]) -> Callable[[MeridianData], Any]:
    return lambda data: fn(data.billing) if data.billing else None


@dataclass(frozen=True, kw_only=True)
class MeridianSensorDescription(SensorEntityDescription):
    """Describes a Meridian sensor."""

    value_fn: Callable[[MeridianData], datetime | date | float | None]
    attrs_fn: Callable[[MeridianData], dict[str, Any] | None] = lambda _: None


SENSORS: tuple[MeridianSensorDescription, ...] = (
    MeridianSensorDescription(
        key="last_reading",
        translation_key="last_reading",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:meter-electric",
        value_fn=lambda d: d.last_reading,
    ),
    MeridianSensorDescription(
        key="price",
        translation_key="price",
        native_unit_of_measurement=f"{CURRENCY}/kWh",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=4,
        icon="mdi:cash-clock",
        value_fn=lambda d: d.price,
    ),
    MeridianSensorDescription(
        key="balance",
        translation_key="balance",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=_billing(lambda b: b.balance),
    ),
    MeridianSensorDescription(
        key="amount_due",
        translation_key="amount_due",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=_billing(lambda b: round(max(-b.balance, 0.0), 2)),
    ),
    MeridianSensorDescription(
        key="next_payment_amount",
        translation_key="next_payment_amount",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=lambda d: p.amount if (p := next_payment(d)) else None,
        attrs_fn=lambda d: {"status": p.status} if (p := next_payment(d)) else None,
    ),
    MeridianSensorDescription(
        key="next_payment_date",
        translation_key="next_payment_date",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda d: p.date if (p := next_payment(d)) else None,
    ),
    MeridianSensorDescription(
        key="last_bill_issued",
        translation_key="last_bill_issued",
        device_class=SensorDeviceClass.DATE,
        icon="mdi:file-document-outline",
        value_fn=_billing(lambda b: b.last_bill_issued),
        attrs_fn=_billing(
            lambda b: {"period_start": b.last_bill_from, "period_end": b.last_bill_to}
        ),
    ),
    MeridianSensorDescription(
        key="period_cost_to_date",
        translation_key="period_cost_to_date",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=lambda d: d.period_cost_to_date,
        attrs_fn=_billing(
            lambda b: {"period_start": b.period_start, "period_end": b.period_end}
        ),
    ),
    MeridianSensorDescription(
        key="period_cost_estimate",
        translation_key="period_cost_estimate",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=lambda d: d.period_cost_estimate,
        attrs_fn=_billing(
            lambda b: {"period_start": b.period_start, "period_end": b.period_end}
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MeridianConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    async_add_entities(
        MeridianSensor(entry.runtime_data, description) for description in SENSORS
    )


class MeridianSensor(CoordinatorEntity[MeridianCoordinator], SensorEntity):
    """A Meridian Energy sensor.

    Usage itself is stored as long-term statistics (meridian_energy:consumption,
    :cost, :fixed_cost and :total_cost) for the Energy dashboard.
    """

    _attr_has_entity_name = True
    entity_description: MeridianSensorDescription

    def __init__(
        self, coordinator: MeridianCoordinator, description: MeridianSensorDescription
    ) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        entry = coordinator.config_entry
        base = entry.unique_id or entry.entry_id
        # The last-reading sensor keeps the old usage sensor's unique id,
        # so its entity id does not change.
        self._attr_unique_id = (
            DOMAIN if description.key == "last_reading" else f"{base}_{description.key}"
        )
        icp = entry.data.get(CONF_ICP)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, base)},
            name=SENSOR_NAME,
            manufacturer="Meridian Energy",
            model=f"ICP {icp}" if icp else None,
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> datetime | date | float | None:
        """Return the sensor value."""
        if self.coordinator.data is None:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes."""
        if self.coordinator.data is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)
