"""Tests for the statistics import."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.meridian_energy.api import (
    HourlyReading,
    MeridianApiError,
    MeridianAuthError,
)
from custom_components.meridian_energy.const import STAT_CONSUMPTION, STAT_COST, TIMEZONE
from custom_components.meridian_energy.coordinator import (
    MeridianCoordinator,
    build_statistics,
)

T0 = datetime(2026, 12, 10, 0, tzinfo=TIMEZONE)
LONG_AGO = datetime(2026, 1, 1, tzinfo=TIMEZONE)
FAR_FUTURE = datetime(2030, 1, 1, tzinfo=TIMEZONE)


def hour(n, kwh=1.0, actual=True, cost=0.25):
    """Return a reading n hours after T0."""
    return HourlyReading(start=T0 + timedelta(hours=n), kwh=kwh, actual=actual, cost=cost)


def test_build_continues_running_sum():
    """Sums continue from the last stored values."""
    cons, cost = build_statistics([hour(0, 1.5), hour(1, 2.0)], None, 100.0, 10.0, LONG_AGO)
    assert [s["sum"] for s in cons] == [101.5, 103.5]
    assert [s["sum"] for s in cost] == [10.25, 10.5]


def test_build_skips_hours_already_imported():
    """Readings at or before the last imported hour are ignored."""
    cons, _ = build_statistics([hour(0), hour(1), hour(2)], T0 + timedelta(hours=1), 5.0, 0.0, LONG_AGO)
    assert [s["start"] for s in cons] == [T0 + timedelta(hours=2)]
    assert cons[0]["sum"] == 6.0


def test_build_stops_at_recent_estimate():
    """A recent estimate stops the import so it is retried later."""
    cons, _ = build_statistics([hour(0), hour(1, actual=False), hour(2)], None, 0.0, 0.0, LONG_AGO)
    assert len(cons) == 1


def test_build_stops_at_recent_gap():
    """A recent missing hour stops the import."""
    cons, _ = build_statistics([hour(0), hour(2)], T0 - timedelta(hours=1), 0.0, 0.0, LONG_AGO)
    assert len(cons) == 1


def test_build_accepts_settled_estimates_and_gaps():
    """Old estimates and gaps are taken as they are."""
    cons, _ = build_statistics(
        [hour(0), hour(2, actual=False)], T0 - timedelta(hours=1), 0.0, 0.0, FAR_FUTURE
    )
    assert len(cons) == 2


def test_build_missing_cost_counts_as_zero():
    """Hours without cost data (before the Kraken move) add nothing to cost."""
    _, cost = build_statistics([hour(0, cost=None), hour(1, cost=0.3)], None, 0.0, 1.0, LONG_AGO)
    assert [s["sum"] for s in cost] == [1.0, 1.3]


@pytest.fixture
def coordinator(hass, config_entry):
    """Return a coordinator with a mocked API."""
    with patch("homeassistant.helpers.frame.report_usage"):
        coord = MeridianCoordinator(hass, config_entry, Mock())
    coord.config_entry = config_entry
    coord.api.async_get_hourly_usage = AsyncMock(return_value=[hour(0), hour(1)])
    return coord


def last_stats(values):
    """Patch the last-statistic lookup with a dict of id -> (start, sum)."""
    async def fake(self, statistic_id):
        return values.get(statistic_id)
    return patch.object(MeridianCoordinator, "_async_last_stat", fake)


@patch("custom_components.meridian_energy.coordinator.async_add_external_statistics")
async def test_first_run_starts_after_legacy_stats(add_stats, coordinator):
    """With no new statistics yet, import starts where day/night stopped."""
    legacy_end = T0 - timedelta(hours=1)
    with last_stats({"meridian_energy:consumption_day": (legacy_end, 500.0)}):
        result = await coordinator._async_update_data()
    first_call = coordinator.api.async_get_hourly_usage.call_args_list[0]
    assert first_call.args[2] == legacy_end.date()
    ids = [c.args[1]["statistic_id"] for c in add_stats.call_args_list]
    assert ids == [STAT_CONSUMPTION, STAT_COST]
    # New statistic starts its own sum at zero.
    assert add_stats.call_args_list[0].args[2][0]["sum"] == 1.0
    assert result == T0 + timedelta(hours=1)


@patch("custom_components.meridian_energy.coordinator.async_add_external_statistics")
async def test_later_run_continues_sums(add_stats, coordinator):
    """Later runs continue from the stored statistics."""
    last = T0 - timedelta(hours=1)
    with last_stats({STAT_CONSUMPTION: (last, 50.0), STAT_COST: (last, 12.0)}):
        await coordinator._async_update_data()
    assert add_stats.call_args_list[0].args[2][-1]["sum"] == 52.0
    assert add_stats.call_args_list[1].args[2][-1]["sum"] == 12.5


@patch("custom_components.meridian_energy.coordinator.async_add_external_statistics")
async def test_fresh_install_fetches_a_year_in_windows(add_stats, coordinator):
    """With no statistics at all, a year is fetched in 31-day windows."""
    with last_stats({}):
        await coordinator._async_update_data()
    calls = coordinator.api.async_get_hourly_usage.call_args_list
    assert len(calls) >= 12
    assert all((c.args[3] - c.args[2]).days <= 30 for c in calls)
    assert all(calls[i + 1].args[2] == calls[i].args[3] + timedelta(days=1) for i in range(len(calls) - 1))


@patch("custom_components.meridian_energy.coordinator.async_add_external_statistics")
async def test_nothing_new_returns_last_hour(add_stats, coordinator):
    """No new readings leaves statistics alone."""
    last = T0 + timedelta(hours=5)
    with last_stats({STAT_CONSUMPTION: (last, 1.0)}):
        assert await coordinator._async_update_data() == last
    add_stats.assert_not_called()


async def test_auth_error_starts_reauth(coordinator):
    """An expired sign-in raises ConfigEntryAuthFailed."""
    coordinator.api.async_get_hourly_usage.side_effect = MeridianAuthError("expired")
    with last_stats({}), pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_api_error_is_update_failed(coordinator):
    """Network or API errors raise UpdateFailed."""
    coordinator.api.async_get_hourly_usage.side_effect = MeridianApiError("down")
    with last_stats({}), pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
