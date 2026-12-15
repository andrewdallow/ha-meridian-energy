"""Unit tests for the statistics import and billing."""

from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.meridian_energy.api import (
    BillingInfo,
    DailyReading,
    HourlyReading,
    MeridianApiError,
    MeridianAuthError,
)
from custom_components.meridian_energy.const import (
    STAT_CONSUMPTION,
    STAT_COST,
    STAT_FIXED_COST,
    STAT_TOTAL_COST,
    TIMEZONE,
)
from custom_components.meridian_energy.coordinator import (
    MeridianCoordinator,
    build_statistics,
    latest_price,
)

T0 = datetime(2026, 12, 10, 0, tzinfo=TIMEZONE)
LONG_AGO = datetime(2026, 1, 1, tzinfo=TIMEZONE)
FAR_FUTURE = datetime(2030, 1, 1, tzinfo=TIMEZONE)
TODAY = date(2026, 12, 15)


def hour(n, kwh=1.0, actual=True, cost=0.25, fixed=0.16):
    """Return a reading n hours after T0."""
    return HourlyReading(
        start=T0 + timedelta(hours=n), kwh=kwh, actual=actual, cost=cost, fixed_cost=fixed
    )


def test_build_continues_running_sum():
    """Sums continue from the last stored value."""
    stats = build_statistics([hour(0, 1.5), hour(1, 2.0)], None, 100.0, LONG_AGO)
    assert [s["sum"] for s in stats] == [101.5, 103.5]


def test_build_uses_value_function():
    """Each statistic picks its own value from the reading."""
    stats = build_statistics(
        [hour(0), hour(1)], None, 10.0, LONG_AGO, lambda r: r.cost + r.fixed_cost
    )
    assert [s["sum"] for s in stats] == pytest.approx([10.41, 10.82])


def test_build_skips_hours_already_imported():
    """Readings at or before the last imported hour are ignored."""
    stats = build_statistics([hour(0), hour(1), hour(2)], T0 + timedelta(hours=1), 5.0, LONG_AGO)
    assert [s["start"] for s in stats] == [T0 + timedelta(hours=2)]
    assert stats[0]["sum"] == 6.0


def test_build_stops_at_recent_estimate():
    """A recent estimate stops the import so it is retried later."""
    stats = build_statistics([hour(0), hour(1, actual=False), hour(2)], None, 0.0, LONG_AGO)
    assert len(stats) == 1


def test_build_stops_at_recent_gap():
    """A recent missing hour stops the import."""
    stats = build_statistics([hour(0), hour(2)], T0 - timedelta(hours=1), 0.0, LONG_AGO)
    assert len(stats) == 1


def test_build_accepts_settled_estimates_and_gaps():
    """Old estimates and gaps are taken as they are."""
    stats = build_statistics(
        [hour(0), hour(2, actual=False)], T0 - timedelta(hours=1), 0.0, FAR_FUTURE
    )
    assert len(stats) == 2


def test_latest_price():
    """Price comes from the latest actual hour with usage and a cost."""
    readings = [hour(0, 2.0, cost=0.5), hour(1, 0.0, cost=0.0), hour(2, actual=False)]
    assert latest_price(readings) == 0.25
    assert latest_price([hour(0, cost=None)]) is None


BILLING = BillingInfo(
    balance=-393.99,
    payments=[],
    last_bill_issued=date(2026, 12, 13),
    last_bill_from=date(2026, 11, 13),
    last_bill_to=date(2026, 12, 12),
    period_start=date(2026, 12, 12),
    period_end=date(2027, 1, 11),
)


@pytest.fixture
def coordinator(mock_hass, config_entry):
    """Return a coordinator with a mocked API."""
    with patch("homeassistant.helpers.frame.report_usage"):
        coord = MeridianCoordinator(mock_hass, config_entry, Mock())
    coord.config_entry = config_entry
    coord.api.async_get_hourly_usage = AsyncMock(return_value=[hour(0), hour(1)])
    coord.api.async_get_billing = AsyncMock(return_value=BILLING)
    coord.api.async_get_daily_usage = AsyncMock(
        return_value=[
            DailyReading(date(2026, 12, 14), 30.0, True, 10.0),
            DailyReading(date(2026, 12, 15), 30.0, False, 12.0),
            DailyReading(date(2026, 12, 16), 30.0, False, 12.5),
        ]
    )
    return coord


def last_stats(values):
    """Patch the last-statistic lookup with a dict of id -> (start, sum)."""

    async def fake(self, statistic_id):
        return values.get(statistic_id)

    return patch.object(MeridianCoordinator, "_async_last_stat", fake)


@pytest.fixture
def add_stats():
    """Patch statistics writes and the issue registry."""
    with (
        patch("custom_components.meridian_energy.coordinator.async_add_external_statistics") as add,
        patch("custom_components.meridian_energy.coordinator.ir") as ir,
    ):
        add.ir = ir
        yield add


def written(add_stats):
    """Return statistic id -> rows written."""
    return {c.args[1]["statistic_id"]: c.args[2] for c in add_stats.call_args_list}


async def test_first_run_starts_after_legacy_stats(add_stats, coordinator):
    """New statistics start where day/night stopped, sums from zero."""
    legacy_end = T0 - timedelta(hours=1)
    with last_stats({"meridian_energy:consumption_day": (legacy_end, 500.0)}):
        data = await coordinator._async_update_data()
    assert coordinator.api.async_get_hourly_usage.call_args_list[0].args[2] == legacy_end.date()
    rows = written(add_stats)
    assert set(rows) == {STAT_CONSUMPTION, STAT_COST, STAT_FIXED_COST, STAT_TOTAL_COST}
    assert rows[STAT_CONSUMPTION][-1]["sum"] == 2.0
    assert rows[STAT_TOTAL_COST][-1]["sum"] == pytest.approx(0.82)
    assert data.last_reading == T0 + timedelta(hours=1)
    assert data.price == 0.25


async def test_new_statistics_backfill_on_existing_install(add_stats, coordinator):
    """Fixed and total cost backfill from the legacy end while others continue."""
    legacy_end = T0 - timedelta(hours=1)
    with last_stats(
        {
            "meridian_energy:consumption_night": (legacy_end, 1.0),
            STAT_CONSUMPTION: (T0, 50.0),
            STAT_COST: (T0, 12.0),
        }
    ):
        await coordinator._async_update_data()
    rows = written(add_stats)
    assert [r["sum"] for r in rows[STAT_CONSUMPTION]] == [51.0]
    assert [r["sum"] for r in rows[STAT_FIXED_COST]] == pytest.approx([0.16, 0.32])


async def test_fresh_install_fetches_a_year_in_windows(add_stats, coordinator):
    """With no statistics at all, a year is fetched in 31-day windows."""
    with last_stats({}):
        await coordinator._async_update_data()
    calls = coordinator.api.async_get_hourly_usage.call_args_list
    assert len(calls) >= 12
    assert all((c.args[3] - c.args[2]).days <= 30 for c in calls)


async def test_nothing_new_keeps_last_hour(add_stats, coordinator):
    """No new readings leaves statistics alone."""
    last = T0 + timedelta(hours=5)
    with last_stats(dict.fromkeys((STAT_CONSUMPTION, STAT_COST, STAT_FIXED_COST, STAT_TOTAL_COST), (last, 1.0))):
        data = await coordinator._async_update_data()
    assert data.last_reading == last
    add_stats.assert_not_called()


@patch("custom_components.meridian_energy.coordinator.dt_util.now")
async def test_bill_so_far_and_estimate(now, add_stats, coordinator):
    """Bill so far counts days to today; the estimate counts the whole period."""
    now.return_value = datetime(2026, 12, 15, 12, tzinfo=TIMEZONE)
    with last_stats({}):
        data = await coordinator._async_update_data()
    assert data.billing is BILLING
    assert data.period_cost_to_date == 22.0
    assert data.period_cost_estimate == 34.5
    args = coordinator.api.async_get_daily_usage.call_args.args
    assert args[2:4] == (date(2026, 12, 12), date(2027, 1, 11))


async def test_stale_data_raises_issue(add_stats, coordinator):
    """Old data raises a repair issue; fresh data clears it."""
    old = datetime(2026, 1, 1, tzinfo=TIMEZONE)
    with last_stats(dict.fromkeys((STAT_CONSUMPTION, STAT_COST, STAT_FIXED_COST, STAT_TOTAL_COST), (old, 1.0))):
        coordinator.api.async_get_hourly_usage.return_value = []
        await coordinator._async_update_data()
    add_stats.ir.async_create_issue.assert_called_once()
    add_stats.ir.async_delete_issue.assert_not_called()


async def test_auth_error_starts_reauth(coordinator):
    """An expired sign-in raises ConfigEntryAuthFailed."""
    coordinator.api.async_get_hourly_usage.side_effect = MeridianAuthError("expired")
    with last_stats({}), pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_api_error_is_update_failed(add_stats, coordinator):
    """Network or API errors raise UpdateFailed."""
    coordinator.api.async_get_billing.side_effect = MeridianApiError("down")
    with last_stats({}), pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
