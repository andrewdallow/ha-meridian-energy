"""Diagnostics for Meridian Energy."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant

from . import MeridianConfigEntry
from .const import CONF_ACCOUNT_NUMBER, CONF_ICP, CONF_PROPERTY_ID, CONF_REFRESH_TOKEN

TO_REDACT = {CONF_EMAIL, CONF_REFRESH_TOKEN, CONF_ACCOUNT_NUMBER, CONF_ICP, CONF_PROPERTY_ID}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MeridianConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry, without personal details."""
    coordinator = entry.runtime_data
    data = asdict(coordinator.data) if coordinator.data else None
    return {
        "entry": {
            "version": entry.version,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
        },
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "last_exception": repr(coordinator.last_exception)
            if coordinator.last_exception
            else None,
            "data": data,
        },
    }
