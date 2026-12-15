"""Pytest configuration and fixtures."""

from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant


@pytest.fixture
def mock_hass():
    """Return a mock Home Assistant instance for unit tests."""
    hass = Mock(spec=HomeAssistant)
    hass.data = {}
    hass.async_add_executor_job = AsyncMock()
    hass.config_entries = Mock()
    return hass


@pytest.fixture
def config_entry():
    """Return a mock config entry."""
    entry = Mock(spec=ConfigEntry)
    entry.entry_id = "test_entry_id"
    entry.version = 2
    entry.data = {
        "email": "test@example.com",
        "refresh_token": "refresh-1",
        "account_number": "A-123",
        "property_id": "42",
        "icp": "0000123456AB123",
    }
    return entry


def measurement(start, value, quality="ACTUAL", cost_cents=None):
    """Build one measurement node as the API returns it."""
    stats = []
    if cost_cents is not None:
        stats = [
            {"type": "STANDING_CHARGE_COST", "costInclTax": {"estimatedAmount": "16.2"}},
            {"type": "CONSUMPTION_COST", "costInclTax": {"estimatedAmount": str(cost_cents)}},
        ]
    return {
        "node": {
            "value": str(value),
            "unit": "kwh",
            "startAt": start,
            "endAt": start,
            "metaData": {
                "utilityFilters": {"readingQuality": quality},
                "statistics": stats,
            },
        }
    }
