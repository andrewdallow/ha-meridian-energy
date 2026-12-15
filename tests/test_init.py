"""Tests for integration setup and migration."""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed

from custom_components.meridian_energy import (
    async_migrate_entry,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.meridian_energy.const import PLATFORMS

MOD = "custom_components.meridian_energy"


async def test_setup_without_token_starts_reauth(mock_hass, config_entry):
    """An entry with no refresh token (from 2.x) asks to sign in again."""
    config_entry.data = {"email": "me@example.com"}
    with pytest.raises(ConfigEntryAuthFailed):
        await async_setup_entry(mock_hass, config_entry)


@patch(f"{MOD}.async_get_clientsession")
@patch(f"{MOD}.MeridianCoordinator")
async def test_setup_refreshes_and_forwards(coordinator_cls, _session, mock_hass, config_entry):
    """Setup does a first refresh and sets up the sensor."""
    coordinator_cls.return_value.async_config_entry_first_refresh = AsyncMock()
    mock_hass.config_entries.async_forward_entry_setups = AsyncMock(return_value=True)

    assert await async_setup_entry(mock_hass, config_entry) is True
    coordinator_cls.return_value.async_config_entry_first_refresh.assert_awaited_once()
    mock_hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(config_entry, PLATFORMS)
    assert config_entry.runtime_data is coordinator_cls.return_value


@patch(f"{MOD}.async_get_clientsession")
@patch(f"{MOD}.MeridianCoordinator")
@patch(f"{MOD}.MeridianEnergyApi")
async def test_rotated_token_is_saved(api_cls, coordinator_cls, _session, mock_hass, config_entry):
    """A rotated refresh token is written back to the entry."""
    coordinator_cls.return_value.async_config_entry_first_refresh = AsyncMock()
    mock_hass.config_entries.async_forward_entry_setups = AsyncMock()
    await async_setup_entry(mock_hass, config_entry)

    save = api_cls.call_args.args[2]
    save("refresh-2")
    data = mock_hass.config_entries.async_update_entry.call_args.kwargs["data"]
    assert data["refresh_token"] == "refresh-2"
    assert data["account_number"] == "A-123"


async def test_unload(mock_hass, config_entry):
    """Unloading unloads the platforms."""
    mock_hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    assert await async_unload_entry(mock_hass, config_entry) is True


async def test_migrate_v1_drops_password(mock_hass):
    """Version 1 entries keep the email and lose the password."""
    entry = Mock(version=1, data={"email": "me@example.com", "password": "secret"})
    assert await async_migrate_entry(mock_hass, entry) is True
    kwargs = mock_hass.config_entries.async_update_entry.call_args.kwargs
    assert kwargs == {"data": {"email": "me@example.com"}, "version": 2}


async def test_migrate_from_future_version_fails(mock_hass):
    """An entry from a newer version cannot be downgraded."""
    assert await async_migrate_entry(mock_hass, Mock(version=3)) is False
