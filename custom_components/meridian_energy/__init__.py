"""The Meridian Energy integration."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import MeridianEnergyApi
from .const import CONF_REFRESH_TOKEN, PLATFORMS
from .coordinator import MeridianCoordinator

_LOGGER = logging.getLogger(__name__)

MeridianConfigEntry = ConfigEntry[MeridianCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: MeridianConfigEntry) -> bool:
    """Set up Meridian Energy from a config entry."""
    refresh_token = entry.data.get(CONF_REFRESH_TOKEN)
    if not refresh_token:
        # Entries from version 2.x used a password, which the new site no longer accepts.
        raise ConfigEntryAuthFailed("Sign in again with an emailed code")

    @callback
    def _save_refresh_token(token: str) -> None:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_REFRESH_TOKEN: token}
        )

    api = MeridianEnergyApi(
        async_get_clientsession(hass), refresh_token, _save_refresh_token
    )
    coordinator = MeridianCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MeridianConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate entries from the password-based version 1."""
    if entry.version > 2:
        return False
    if entry.version == 1:
        # Keep the email so re-authentication can offer it; drop the password.
        hass.config_entries.async_update_entry(
            entry, data={CONF_EMAIL: entry.data.get(CONF_EMAIL, "")}, version=2
        )
        _LOGGER.info("Meridian Energy needs you to sign in again with an emailed code")
    return True
